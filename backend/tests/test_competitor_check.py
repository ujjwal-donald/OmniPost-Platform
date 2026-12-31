"""The competitor check (tools/competitor_check.py), against made-up answers in
the shape Meta documents. Nothing here calls the real API."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.services.insights import InsightsError
from tools import competitor_check as cc

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
TOKEN = "EAA-secret-page-token"


def media(days_ago, likes=10, comments=2, kind="IMAGE", product="FEED", **extra):
    row = {"timestamp": (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S+0000"), "media_type": kind,
           "media_product_type": product, "comments_count": comments, "caption": "Hello",
           "permalink": "https://www.instagram.com/p/abc/", **extra}
    return row if likes is None else {**row, "like_count": likes}


def business(*rows, followers=1000, name="cafe", days=90):
    return cc.parse(name, {"followers_count": followers, "media_count": 99, "media": {"data": list(rows)}}, NOW, days)


def ask(status, body):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(status, json=body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return cc.read(client, "17", TOKEN, "cafe", NOW, 90), seen


def test_it_asks_business_discovery_and_reads_the_answer():
    got, seen = ask(200, {"business_discovery": {"followers_count": 500, "media_count": 3, "media": {"data": [media(5)]}}})
    assert seen[0].method == "GET" and seen[0].url.path.endswith("/17")
    assert seen[0].url.params["fields"].startswith("business_discovery.username(cafe){")
    assert (got.followers, len(got.posts), got.problem) == (500, 1, "")


def test_one_unreadable_account_is_noted_but_a_dead_connection_stops_everything():
    got, _ = ask(400, {"error": {"code": 110, "error_subcode": 2207013}})
    assert "personal" in got.problem and got.followers is None
    for code in (190, 10, 4):
        with pytest.raises(InsightsError):
            ask(400, {"error": {"code": code}})


def test_hidden_likes_are_unknown_not_zero():
    b = business(media(5, likes=None), media(6, likes=20, comments=0))
    assert cc.summary(b, 90)["hidden_likes"] == 1
    assert cc.summary(b, 90)["likes"] == 20
    assert cc.summary(b, 90)["rate"] == 2.0
    assert [p.likes for p in cc.top(b)] == [20]


def test_old_posts_are_left_out_and_new_ones_do_not_change_the_usual():
    b = business(media(1, likes=900), media(5, likes=10), media(9, likes=30), media(200, likes=5000))
    s = cc.summary(b, 90)
    assert (s["posts"], s["likes"]) == (3, 20)
    assert cc.top(b)[0].likes == 900            # still shown as a top post


def test_a_full_page_inside_the_period_is_marked_and_the_pace_uses_the_days_covered():
    b = business(*[media(d / 2) for d in range(cc.MAX_POSTS)])      # 50 posts in 24 days
    assert b.cut_short
    assert cc.summary(b, 90)["per_week"] == pytest.approx(50 * 7 / 24)
    assert not business(media(5)).cut_short


def test_types_and_fair_rate():
    b = business(media(5, likes=48, kind="VIDEO", product="REELS", view_count=900),
                 media(6, likes=8, kind="CAROUSEL_ALBUM"), followers=100)
    kinds = cc.by_kind(b)
    assert kinds["Reel"] == (1, 50.0) and kinds["Carousel"] == (1, 10.0) and kinds["Photo"] == (0, None)
    assert cc.summary(b, 90)["reel_views"] == 900


def test_the_day_is_indian_time_and_a_big_account_does_not_decide():
    # 30 December 2026 is a Wednesday; 20:00 UTC on the 21st (Monday) is Tuesday in India.
    late = media(5, likes=98, comments=2) | {"timestamp": "2026-12-21T20:00:00+0000"}
    small, big = [late] * cc.FEW, [late | {"like_count": 99998}] * cc.FEW
    assert cc.by_day([business(*small)])["Tuesday"] == (cc.FEW, 1.0)
    assert cc.by_day([business(*small), business(*big)])["Tuesday"] == (2 * cc.FEW, 1.0)


def test_the_report_escapes_captions_and_drops_foreign_links():
    b = business(media(5, caption="<script>alert(1)</script>", permalink="javascript:alert(1)"))
    page = cc.report([b, cc.Business("gone", problem=cc.WHY["refused"])], NOW, 90)
    assert "<script>" not in page and "javascript:" not in page and "&lt;script&gt;" in page
    assert "@gone: Instagram gave nothing" in page


def test_an_account_that_hides_most_likes_is_not_ranked_on_the_few_left():
    hides = business(*[media(d, likes=None) for d in range(5, 25)], media(30, likes=900), name="hides")
    open_ = business(*[media(d) for d in range(5, 12)], name="open")
    page = cc.report([hides, open_], NOW, 90)
    assert "too few posts (1)" in page and "hides likes on 20 of 21 posts" in page
    assert page.index("@open</a>") < page.index("@hides</a>")
    assert sum(n for n, _ in cc.by_day([hides, open_]).values()) == 7


def test_missing_reel_views_are_explained():
    page = cc.report([business(media(5, kind="VIDEO", product="REELS"))], NOW, 90)
    assert "did not give the views of its Reels" in page


def test_an_empty_account_still_makes_a_report():
    page = cc.report([business(followers=0)], NOW, 90)
    assert "No posts to rank" in page and "not available" in page


@pytest.mark.parametrize("name", ["a){id}", "a b", "", "x" * 31])
def test_nothing_but_a_username_reaches_the_query(name):
    assert not cc.USERNAME.fullmatch(name)
