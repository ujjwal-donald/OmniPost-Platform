"""Competitor check: public Instagram numbers of other businesses, side by side.

A small test before any app page is built. It asks Instagram's Business
Discovery (official, read-only) about each username, through an Instagram
account that is already connected in the app, and writes:

  report.html   the comparison, to open in a browser
  data.json     the numbers and captions behind it

It reads the database and changes nothing. No AI is called, so it is free.

What Instagram does not give: the text of comments, views of photos, likes the
owner has hidden, and anything about personal or age-restricted accounts. Reel
views include views from paid ads.

Run from backend/ (backend/.env is read):

    venv/Scripts/python.exe -m tools.competitor_check cafe_one cafe_two
    venv/Scripts/python.exe -m tools.competitor_check cafe_one --days 30 --account @our_account

Output goes to docs/competitor-check/<date>/ (git-ignored: it is about other
businesses, and the GitHub repo is public).
"""
import argparse
import html
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

import httpx
from sqlalchemy import select

from app.db.session import worker_session
from app.models import SocialAccount
from app.models.enums import SocialPlatform
from app.services.encryption import decrypt_token
from app.services.insights import InsightsError, _count, _get
from app.services.meta_oauth import meta_auth_params

REPO = Path(__file__).resolve().parents[2]
OUT_ROOT = REPO / "docs" / "competitor-check"
IST = timezone(timedelta(hours=5, minutes=30))
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
TYPES = ("Reel", "Carousel", "Photo", "Video")

MAX_POSTS = 50                      # one page of Business Discovery
SETTLED = timedelta(days=2)         # a newer post is still collecting likes
FEW = 5                             # fewer posts than this is a hint, not a pattern

# The username goes inside the `fields` expression, so nothing else may pass.
USERNAME = re.compile(r"[A-Za-z0-9._]{1,30}")
FIELDS = ("username,name,followers_count,media_count,media.limit(%d){caption,timestamp,permalink,"
          "media_type,media_product_type,like_count,comments_count,view_count}" % MAX_POSTS)

WHY = {
    "refused": "Instagram gave nothing: the username is wrong, or the account is personal or age-restricted",
    "gone": "Instagram gave nothing: the account no longer exists or is hidden from us",
    "transient": "Instagram did not answer; try again later",
}
STOP = {
    "auth": "Instagram no longer accepts the connected account. Connect it again in the app.",
    "permission": "The connected account lacks a permission (instagram_basic, instagram_manage_insights, "
                  "pages_read_engagement).",
    "limited": "Instagram's limit is reached. Try again in an hour.",
}


@dataclass
class Post:
    when: datetime
    kind: str
    caption: str
    link: str
    likes: int | None
    comments: int | None
    views: int | None
    settled: bool

    @property
    def reactions(self) -> int | None:
        """Likes + comments; unknown when either is hidden, never a guess."""
        return None if self.likes is None or self.comments is None else self.likes + self.comments


@dataclass
class Business:
    username: str
    name: str = ""
    followers: int | None = None
    total_posts: int | None = None
    posts: list[Post] = field(default_factory=list)
    cut_short: bool = False         # posted more than one page holds in the period
    problem: str = ""

    def rate(self, reactions: int | None) -> float | None:
        """Reactions per 100 followers: fair between small and large accounts."""
        return None if reactions is None or not self.followers else reactions * 100 / self.followers

    def counted(self) -> list[Post]:
        return [p for p in self.posts if p.settled and p.reactions is not None]

    def enough(self) -> bool:
        """With most likes hidden, the few visible ones say nothing about the account."""
        return len(self.counted()) >= FEW


# ── Reading ────────────────────────────────────────────────────────────
def _kind(row: dict) -> str:
    if row.get("media_product_type") == "REELS":
        return "Reel"
    return {"CAROUSEL_ALBUM": "Carousel", "VIDEO": "Video"}.get(row.get("media_type"), "Photo")


def parse(username: str, found: dict, now: datetime, days: int) -> Business:
    business = Business(username, found.get("name") or "", _count(found.get("followers_count")),
                        _count(found.get("media_count")))
    rows = (found.get("media") or {}).get("data") or []
    since = now - timedelta(days=days)
    dates = []
    for row in rows:
        try:
            when = datetime.fromisoformat(row["timestamp"])
        except (KeyError, TypeError, ValueError):
            continue
        dates.append(when)
        if when < since:
            continue
        link = row.get("permalink") or ""
        business.posts.append(Post(
            when, _kind(row), row.get("caption") or "",
            link if link.startswith("https://www.instagram.com/") else "",
            _count(row.get("like_count")), _count(row.get("comments_count")), _count(row.get("view_count")),
            settled=now - when >= SETTLED))
    business.cut_short = len(rows) >= MAX_POSTS and bool(dates) and min(dates) >= since
    return business


def read(client: httpx.Client, ig_user_id: str, token: str, username: str, now: datetime, days: int) -> Business:
    try:
        body = _get(client, f"/{ig_user_id}",
                    {"fields": f"business_discovery.username({username}){{{FIELDS}}}"}, meta_auth_params(token))
    except InsightsError as exc:
        if exc.kind in STOP:
            raise
        return Business(username, problem=WHY.get(exc.kind, WHY["refused"]))
    found = body.get("business_discovery")
    return parse(username, found, now, days) if found else Business(username, problem=WHY["refused"])


def connected_account(wanted: str | None) -> tuple[str, str, str]:
    """(name, Instagram id, token) of a real connected account."""
    with worker_session() as db:
        rows = db.scalars(select(SocialAccount).where(
            SocialAccount.platform == SocialPlatform.INSTAGRAM, SocialAccount.is_active,
            ~SocialAccount.needs_reauth).order_by(SocialAccount.connected_at))
        real = [(a.account_name, a.platform_account_id, token) for a in rows
                if not (token := decrypt_token(a.access_token_encrypted)).startswith("mock-")]
    if wanted:
        real = [r for r in real if r[0].lstrip("@").lower() == wanted.lstrip("@").lower()]
    if not real:
        raise SystemExit("No real Instagram account is connected"
                         + (f" with the name {wanted}." if wanted else ". Connect one in the app first."))
    if len(real) > 1:
        raise SystemExit("Several accounts are connected. Pick one with --account: " + ", ".join(r[0] for r in real))
    return real[0]


# ── Comparing ──────────────────────────────────────────────────────────
def middle(values) -> float | None:
    """The middle value, so one viral post doesn't hide what is usual."""
    known = [v for v in values if v is not None]
    return median(known) if known else None


def summary(b: Business, days: int) -> dict:
    counted = b.counted()
    # A cut-short list covers fewer days than asked: divide by what it covers.
    covered = (max(p.when for p in b.posts) - min(p.when for p in b.posts)).days if b.cut_short else days
    return {
        "posts": len(b.posts), "per_week": len(b.posts) * 7 / max(covered, 1),
        "likes": middle(p.likes for p in b.posts if p.settled),
        "comments": middle(p.comments for p in b.posts if p.settled),
        "rate": middle(b.rate(p.reactions) for p in counted),
        "reel_views": middle(p.views for p in b.posts if p.settled and p.kind == "Reel"),
        "hidden_likes": sum(p.likes is None for p in b.posts),
    }


def by_kind(b: Business) -> dict[str, tuple[int, float | None]]:
    found = {k: [p for p in b.counted() if p.kind == k] for k in TYPES}
    return {k: (len(ps), middle(b.rate(p.reactions) for p in ps)) for k, ps in found.items()}


def by_day(businesses: list[Business]) -> dict[str, tuple[int, float | None]]:
    """Each post against its own account's usual post (1.0 = usual), so that a
    big account doesn't decide the answer."""
    found: dict[str, list[float]] = {d: [] for d in DAYS}
    for b in businesses:
        usual = middle(p.reactions for p in b.counted())
        if usual and b.enough():
            for p in b.counted():
                found[DAYS[p.when.astimezone(IST).weekday()]].append(p.reactions / usual)
    return {d: (len(v), middle(v)) for d, v in found.items()}


def top(b: Business, n: int = 5) -> list[Post]:
    known = [p for p in b.posts if p.reactions is not None]
    return sorted(known, key=lambda p: p.reactions, reverse=True)[:n]


# ── Writing ────────────────────────────────────────────────────────────
def num(value: float | None, digits: int = 0) -> str:
    return "not available" if value is None else f"{value:,.{digits}f}"


def _table(head: list[str], rows: list[list[str]]) -> str:
    """Cells are ready-made HTML: everything from Instagram is escaped before it gets here."""
    return ("<div class='wrap'><table><thead><tr>" + "".join(f"<th>{h}</th>" for h in head) + "</tr></thead><tbody>"
            + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</tbody></table></div>")


STYLE = """
body{font:16px/1.5 system-ui,sans-serif;color:#1f2328;background:#fff;max-width:1000px;margin:0 auto;padding:32px 20px}
h1{font-size:28px;margin:0 0 4px}h2{font-size:20px;margin:40px 0 8px}h3{font-size:16px;margin:24px 0 8px}
p{margin:8px 0;max-width:70ch}.quiet{color:#59636e}.wrap{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:15px}
th,td{text-align:left;padding:8px 12px 8px 0;border-bottom:1px solid #d1d9e0;vertical-align:top}
th{font-weight:600}td{font-variant-numeric:tabular-nums}a{color:#0b5cad}
"""


def report(businesses: list[Business], now: datetime, days: int) -> str:
    good = [b for b in businesses if not b.problem]
    sums = {b.username: summary(b, days) for b in good}
    good.sort(key=lambda b: (b.enough(), sums[b.username]["rate"] or 0), reverse=True)
    esc = html.escape

    def split(cell: tuple[int, float | None], unit: str, digits: int = 2) -> str:
        n, value = cell
        return "none" if not n else f"{num(value, digits)}{unit} <span class='quiet'>({n})</span>"

    def usual(b: Business, name: str, digits: int = 0) -> str:
        return num(sums[b.username][name], digits) if b.enough() else f"too few posts ({len(b.counted())})"

    parts = [
        "<!DOCTYPE html><html lang='en'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Instagram comparison</title><style>{STYLE}</style>",
        "<h1>Instagram comparison</h1>",
        f"<p class='quiet'>Posts of the last {days} days, read on {now.astimezone(IST):%d %B %Y, %H:%M} IST. "
        "Best result per follower first.</p>",
        "<h2>Side by side</h2>",
        _table(["Account", "Followers", "Posts", "Posts a week", "Usual likes", "Usual comments",
                "Likes + comments per 100 followers", "Usual Reel views"],
               [[f"<a href='https://www.instagram.com/{esc(b.username)}/'>@{esc(b.username)}</a>", num(b.followers),
                 str(s["posts"]) + (" or more" if b.cut_short else ""), num(s["per_week"], 1), usual(b, "likes"),
                 num(s["comments"]), usual(b, "rate", 2), num(s["reel_views"])]
                for b in good for s in [sums[b.username]]]),
        "<p class='quiet'>“Usual” is the middle post, so one viral post does not change it. "
        "Posts less than two days old are left out of the usual numbers. Reel views include paid ads.</p>",
    ]
    notes = [f"@{esc(b.username)}: {esc(b.problem)}." for b in businesses if b.problem]
    notes += [f"@{esc(b.username)} hides likes on {sums[b.username]['hidden_likes']} of {len(b.posts)} posts. "
              + ("Those are left out, so its real usual numbers may be different." if b.enough()
                 else "Too few are left to compare it fairly.")
              for b in good if sums[b.username]["hidden_likes"]]
    notes += [f"@{esc(b.username)}: Instagram did not give the views of its Reels." for b in good
              if sums[b.username]["reel_views"] is None and any(p.kind == "Reel" and p.settled for p in b.posts)]
    notes += [f"@{esc(b.username)} posted more than we can read at once: only the latest {MAX_POSTS} are here."
              for b in good if b.cut_short]
    parts += [f"<p>{n}</p>" for n in notes]
    parts += [
        "<h2>What kind of post works</h2>",
        "<p class='quiet'>Likes + comments per 100 followers, with the number of posts in brackets. "
        f"Fewer than {FEW} posts is only a hint.</p>",
        _table(["Account", *TYPES],
               [[f"@{esc(b.username)}", *(split(c, "") for c in by_kind(b).values())] for b in good]),
        "<h2>Which day works</h2>",
        "<p class='quiet'>All accounts together. 1.0 is each account's usual post; 1.5 means half as much again. "
        "Days are in Indian time.</p>",
        _table(["Day", "Compared with usual"], [[d, split(c, "×", 1)] for d, c in by_day(good).items()]),
        "<h2>Top posts</h2>",
    ]
    for b in good:
        parts.append(f"<h3>@{esc(b.username)}</h3>")
        rows = []
        for p in top(b):
            text = " ".join(p.caption.split())
            text = esc(text[:160] + ("…" if len(text) > 160 else "")) or "No caption"
            opened = f"<a href='{esc(p.link)}'>Open</a>" if p.link else "no link"
            rows.append([f"{p.when.astimezone(IST):%d %b}", p.kind, num(p.likes), num(p.comments),
                         num(p.views) if p.kind == "Reel" else "–", text, opened])
        parts.append(_table(["Date", "Type", "Likes", "Comments", "Views", "Caption", "Post"], rows) if rows
                     else "<p>No posts to rank in this period.</p>")
    parts.append("<h2>What this cannot show</h2><p>Instagram does not give the text of comments on other accounts, "
                 "views of photos, or likes an owner has hidden. Open a top post to read its comments. These numbers "
                 "show what gets attention, not what brings customers in.</p></html>")
    return "\n".join(parts)


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare the public Instagram numbers of other businesses.")
    parser.add_argument("usernames", nargs="+")
    parser.add_argument("--days", type=int, default=90)
    parser.add_argument("--account", help="which connected Instagram account to ask through")
    args = parser.parse_args()
    names = list(dict.fromkeys(u.lstrip("@").lower() for u in args.usernames))
    if bad := [u for u in names if not USERNAME.fullmatch(u)]:
        parser.error("not an Instagram username: " + ", ".join(bad))
    if args.days < 7:
        parser.error("--days must be 7 or more")

    account, ig_user_id, token = connected_account(args.account)
    now = datetime.now(timezone.utc)
    print(f"Asking through {account}")
    businesses = []
    with httpx.Client(timeout=30.0) as client:
        for name in names:
            try:
                b = read(client, ig_user_id, token, name, now, args.days)
            except InsightsError as exc:
                raise SystemExit(STOP[exc.kind]) from None
            businesses.append(b)
            print(f"  @{name}: " + (b.problem or f"{num(b.followers)} followers, {len(b.posts)} posts in {args.days} days"))

    out = OUT_ROOT / f"{now.astimezone(IST):%Y-%m-%d}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "data.json").write_text(json.dumps([asdict(b) for b in businesses], default=str, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
    (out / "report.html").write_text(report(businesses, now, args.days), encoding="utf-8")
    print(f"Report: {out / 'report.html'}")


if __name__ == "__main__":
    main()
