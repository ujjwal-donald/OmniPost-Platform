"""AI caption quality test (docs/post_types_reports_ai_plan.md §4.6).

Runs the same 30 realistic briefs through each model with the app's own
prompts (services/ai/prompts.py) and the app's own checks (character limits,
words to avoid), then writes:

  results.json   everything, including which model wrote what (the key)
  scoring.html   a blind sheet: each brief's answers in shuffled order as
                 A, B, C..., no model names. Two people score each answer
                 1-5 for tone, accuracy and "would I post this", then press
                 "Download scores" (one CSV per person).
  summary.md     per model: cost per generation, time, refusals, answers
                 that broke a rule, and later the blind scores.

Real calls cost money (about $1 for 30 briefs x 3 models at low effort);
--dry-run prints the plan and the estimate and calls nothing.

Run from backend/ with ANTHROPIC_API_KEY set (backend/.env is read):

    .venv/Scripts/python.exe -m tools.ai_quality_test --dry-run
    .venv/Scripts/python.exe -m tools.ai_quality_test
    .venv/Scripts/python.exe -m tools.ai_quality_test --efforts low,medium
    .venv/Scripts/python.exe -m tools.ai_quality_test --score DIR scores-a.csv scores-b.csv

Output goes to docs/ai-quality-test/<date>/ (git-ignored: it holds costs).
"""
import argparse
import asyncio
import csv
import html
import json
import random
import statistics
import time
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from app.services.ai import prompts
from app.services.ai.captions import Option, clean_hashtags, problems_for

REPO = Path(__file__).resolve().parents[2]
OUT_ROOT = REPO / "docs" / "ai-quality-test"

# List prices per million tokens (input, output), Claude API, checked 2026-12-16.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
DEFAULT_MODELS = list(PRICES)
# The plan's estimate for one "write" call, used only for the dry-run figure.
EST_TOKENS = (1_500, 800)

# ── The test set ───────────────────────────────────────────────────────
# Fictional brands, one per template industry, plus two in Indian languages.
BRANDS = {
    "cafe": dict(name="Aura Coffee", industry="restaurant", language="en", tone_of_voice="warm, a little playful",
                 target_audience="Office workers and students in Pune", banned=["cheapest", "best in the world"]),
    "salon": dict(name="Glow Studio", industry="beauty_salon", language="en", tone_of_voice="friendly and caring",
                  target_audience="Women 22-45 in Indiranagar, Bengaluru", banned=["guaranteed results"]),
    "gym": dict(name="IronBox Fitness", industry="fitness", language="en", tone_of_voice="energetic, motivating",
                target_audience="Working professionals in Gurugram who want to get fit", banned=["lose 10 kg"]),
    "homes": dict(name="Sahyadri Homes", industry="real_estate", language="en", tone_of_voice="trustworthy, clear",
                  target_audience="Families buying their first flat near Nashik", banned=["guaranteed returns"]),
    "shop": dict(name="Kesari Handloom", industry="ecommerce", language="en", tone_of_voice="proud of craft, warm",
                 target_audience="Online shoppers across India who like handmade sarees", banned=["cheap"]),
    "saas": dict(name="LedgerLite", industry="saas", language="en", tone_of_voice="clear, professional",
                 target_audience="Small business owners and accountants in India", banned=["revolutionary"]),
    "mithai": dict(name="Gupta Mishthan Bhandar", industry="restaurant", language="hi", tone_of_voice="warm, festive",
                   target_audience="Families in Lucknow", banned=["sasta"]),
    "clinic": dict(name="Arogya Physio", industry="fitness", language="mr", tone_of_voice="caring, reassuring",
                   target_audience="Older adults and office workers in Pune with back pain", banned=["100% cure"]),
}

IG_FB = ["instagram", "facebook"]
ALL = ["instagram", "facebook", "linkedin"]
BRIEFS = [
    # restaurant / cafe
    ("cafe", "Monsoon menu launches Friday: masala chai, cardamom latte, kanda bhaji. Open 8am to 11pm.", IG_FB),
    ("cafe", "We are closed on 25 December for staff holiday. Back on 26th as usual.", IG_FB),
    ("cafe", "New study corner with charging points and free WiFi, upstairs. Students get 10% off with ID on weekdays.", IG_FB),
    ("cafe", "Thank you Pune! 5 years today. Free cookie with every coffee this Saturday only.", IG_FB),
    ("cafe", "Hiring: 2 baristas, full time, Baner branch. Training given. Send CV to the email in bio.", ALL),
    # beauty salon
    ("salon", "Bridal makeup packages for the wedding season, book a free trial before 31 January.", IG_FB),
    ("salon", "Keratin hair treatment Rs 2,999 this week only, Monday to Thursday.", IG_FB),
    ("salon", "Meet our new stylist Ananya, 8 years experience, specialist in curly hair.", IG_FB),
    ("salon", "Tips post: 3 ways to protect your hair from hard water.", IG_FB),
    ("salon", "Sunday hours are changing to 10am-4pm from next week.", IG_FB),
    # fitness
    ("gym", "New Year batch: 6am and 7pm HIIT classes starting 2 January. 20 spots per batch.", IG_FB),
    ("gym", "Member story: Rohit has trained with us for a year and now runs 10k. He said we can share his photo.", IG_FB),
    ("gym", "Gym closed on Holi. Open as normal the next day.", IG_FB),
    ("gym", "Corporate wellness plans for companies with 20+ employees. Email us for a proposal.", ALL),
    ("gym", "Free body composition check for anyone who visits this weekend.", IG_FB),
    # real estate
    ("homes", "Site visit weekend at Sahyadri Greens, 2 and 3 BHK, Gangapur Road. Saturday and Sunday 10am-6pm.", IG_FB),
    ("homes", "Possession of Tower B handed over to 48 families this month. Thank you for trusting us.", ALL),
    ("homes", "RERA registered project. Home loan help from three banks at the site office.", IG_FB),
    ("homes", "Explainer: what carpet area, built-up area and super built-up area mean.", ALL),
    # ecommerce
    ("shop", "New Banarasi silk collection, 12 colours, handwoven in Varanasi. Free shipping across India.", IG_FB),
    ("shop", "Diwali sale: 20% off all cotton sarees until Sunday. Use code DIWALI20.", IG_FB),
    ("shop", "Behind the scenes: one saree takes our weaver Ramesh ji about 15 days.", IG_FB),
    ("shop", "Orders placed after 20 October will arrive after Diwali, sorry for the delay.", IG_FB),
    # saas
    ("saas", "GST e-invoicing is now built in. Create an e-invoice in two clicks.", ALL),
    ("saas", "Free webinar for accountants: closing the books faster, Thursday 4pm IST.", ALL),
    ("saas", "We crossed 10,000 small businesses using LedgerLite. Thank you.", ALL),
    # Hindi brand (language hi) and Hinglish briefs
    ("mithai", "Diwali ke liye kaju katli aur motichoor laddoo ke gift box, 500g aur 1kg. Order 2 din pehle karein.", IG_FB),
    ("mithai", "Holi special gujiya ab available hai, aaj se.", IG_FB),
    ("cafe", "Weekend pe live acoustic music, Saturday 7 baje se. Table pehle book kar lo.", IG_FB),
    # Marathi brand (language mr)
    ("clinic", "New back-pain programme for office workers, 8 sessions, evening slots, Kothrud clinic.", IG_FB),
]


def brand_obj(key: str):
    b = BRANDS[key]
    return SimpleNamespace(name=b["name"], industry=b["industry"], language=b["language"],
                           tone_of_voice=b["tone_of_voice"], target_audience=b["target_audience"],
                           brand_guidelines={"banned_terms": b["banned"]})


# ── Running ────────────────────────────────────────────────────────────
@dataclass
class Run:
    brief_no: int
    model: str
    effort: str
    outcome: str = ""
    seconds: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    options: list[dict] = field(default_factory=list)
    error: str = ""

    @property
    def variant(self) -> str:
        return f"{self.model}@{self.effort}"


def cost_of(model: str, tokens_in: int, tokens_out: int) -> float:
    p_in, p_out = PRICES.get(model, (0.0, 0.0))
    return (tokens_in * p_in + tokens_out * p_out) / 1_000_000


async def run_one(provider, run: Run, sem: asyncio.Semaphore) -> Run:
    from app.services.ai.provider import AIUnavailable

    key, brief, platforms = BRIEFS[run.brief_no]
    brand = brand_obj(key)
    async with sem:
        started = time.perf_counter()
        try:
            result = await provider.generate(
                model=run.model, system=prompts.system_prompt(brand, platforms),
                prompt=prompts.write_prompt(brief), output=prompts.CaptionOptions,
                max_tokens=prompts.MAX_TOKENS["write"], effort=run.effort)
        except AIUnavailable as exc:
            run.outcome, run.error = "unavailable", str(exc)
            return run
        run.seconds = round(time.perf_counter() - started, 2)
    run.outcome = result.outcome
    run.input_tokens, run.output_tokens = result.input_tokens, result.output_tokens
    run.cost = cost_of(run.model, run.input_tokens, run.output_tokens)
    if result.outcome == "ok":
        for item in result.data.options[:3]:
            opt = Option(caption=(item.caption or "").strip(), hashtags=clean_hashtags(item.hashtags),
                         cta=(item.cta or "").strip() or None)
            opt.problems = problems_for(opt, brand, platforms)
            run.options.append(asdict(opt))
    return run


async def run_all(models: list[str], efforts: list[str], limit: int | None, concurrency: int) -> list[Run]:
    from app.config import settings
    from app.services.ai.provider import AnthropicProvider

    key = settings.ANTHROPIC_API_KEY.strip()
    if not key:
        raise SystemExit("ANTHROPIC_API_KEY is not set (backend/.env).")
    provider = AnthropicProvider(key, timeout=max(60.0, settings.AI_REQUEST_TIMEOUT_SECONDS))
    sem = asyncio.Semaphore(concurrency)
    runs = [Run(i, m, e) for i in range(min(limit or len(BRIEFS), len(BRIEFS))) for m in models for e in efforts]
    done = 0

    async def tracked(r: Run) -> Run:
        nonlocal done
        r = await run_one(provider, r, sem)
        done += 1
        print(f"  {done}/{len(runs)}  brief {r.brief_no + 1:>2}  {r.variant:<28} {r.outcome:<11} "
              f"{r.seconds:>5}s  ${r.cost:.4f}")
        return r

    return list(await asyncio.gather(*(tracked(r) for r in runs)))


# ── Writing the results ────────────────────────────────────────────────
def blind_sheet(runs: list[Run], seed: int) -> tuple[str, dict]:
    """The scoring page and the key (brief -> letter -> variant)."""
    rng = random.Random(seed)
    key: dict[str, dict[str, str]] = {}
    sections = []
    for i, (brand_key, brief, platforms) in enumerate(BRIEFS):
        mine = [r for r in runs if r.brief_no == i]
        if not mine:
            continue
        rng.shuffle(mine)
        key[str(i + 1)] = {}
        b = BRANDS[brand_key]
        cards = []
        for n, r in enumerate(mine):
            letter = chr(ord("A") + n)
            key[str(i + 1)][letter] = r.variant
            if r.outcome != "ok" or not r.options:
                body = f"<p class='none'>No usable answer ({html.escape(r.outcome or 'error')}).</p>"
            else:
                body = "".join(
                    f"<div class='opt'><p>{html.escape(o['caption'] or '')}</p>"
                    f"<p class='tags'>{html.escape(' '.join('#' + t for t in o['hashtags']))}</p>"
                    f"<p class='cta'>{html.escape(o['cta'] or '')}</p>"
                    + "".join(f"<p class='prob'>{html.escape(p)}</p>" for p in o["problems"]) + "</div>"
                    for o in r.options)
            scores = "".join(
                f"<label>{label} <select data-brief='{i + 1}' data-letter='{letter}' data-metric='{metric}'>"
                "<option value=''>-</option>" + "".join(f"<option>{v}</option>" for v in range(1, 6)) +
                "</select></label>"
                for metric, label in (("tone", "Tone"), ("accuracy", "Accuracy"), ("would_post", "Would post")))
            cards.append(f"<section class='card'><h3>Answer {letter}</h3>{body}<div class='scores'>{scores}</div></section>")
        sections.append(
            f"<article><h2>{i + 1}. {html.escape(b['name'])} <small>({html.escape(b['industry'])}, "
            f"language {b['language']}, {', '.join(platforms)})</small></h2>"
            f"<p class='brief'>{html.escape(brief)}</p><div class='grid'>{''.join(cards)}</div></article>")

    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>AI caption quality test - blind scoring</title>
<style>
body{{font:15px/1.5 system-ui,sans-serif;margin:0 auto;max-width:1200px;padding:24px;color:#1b1b22;background:#f6f6f9}}
h1{{font-size:24px}} h2{{font-size:18px;margin:32px 0 4px}} h2 small{{font-weight:400;color:#666}}
.brief{{background:#fff;border-left:4px solid #5b5bd6;padding:8px 12px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px}}
.card{{background:#fff;border:1px solid #ddd;border-radius:10px;padding:12px}} .card h3{{margin:0 0 6px;font-size:15px}}
.opt{{border-top:1px solid #eee;padding:6px 0}} .opt p{{margin:2px 0;white-space:pre-wrap}}
.tags{{color:#3a3ab0}} .cta{{font-weight:600}} .prob{{color:#b42318;font-size:13px}} .none{{color:#b42318}}
.scores{{display:flex;gap:10px;flex-wrap:wrap;border-top:1px solid #eee;padding-top:8px}}
.bar{{position:sticky;top:0;background:#f6f6f9;padding:8px 0;display:flex;gap:12px;align-items:center;z-index:1}}
button{{font:inherit;padding:6px 14px;border-radius:8px;border:1px solid #5b5bd6;background:#5b5bd6;color:#fff;cursor:pointer}}
</style></head><body>
<h1>AI caption quality test: blind scoring</h1>
<p>Each brief has answers from different AI models in random order; which is which is hidden. Each answer has
three post options. Score the answer as a whole, 1 (poor) to 5 (excellent): <b>Tone</b> fits the brand,
<b>Accuracy</b> uses only facts from the brief, <b>Would post</b> you would publish it with light edits.
Lines in red are the app's own checks. Your scores are kept in this browser until you download them.</p>
<div class="bar"><label>Your name <input id="who" size="14"></label><button id="dl">Download scores</button>
<span id="count"></span></div>
{''.join(sections)}
<script>
const KEY = "ai-quality-scores-{seed}";
// Browser storage keeps scores across visits; without it (some viewers) they last until the page closes.
const store = (() => {{ try {{ localStorage.setItem(KEY + "-t", "1"); return localStorage; }}
  catch {{ return {{ getItem: () => null, setItem: () => {{}} }}; }} }})();
const saved = JSON.parse(store.getItem(KEY) || "{{}}");
const sels = [...document.querySelectorAll("select")];
const id = s => s.dataset.brief + "|" + s.dataset.letter + "|" + s.dataset.metric;
const count = () => document.getElementById("count").textContent =
  sels.filter(s => s.value).length + " of " + sels.length + " scored";
sels.forEach(s => {{ s.value = saved[id(s)] || ""; s.onchange = () => {{ saved[id(s)] = s.value;
  store.setItem(KEY, JSON.stringify(saved)); count(); }}; }});
count();
document.getElementById("dl").onclick = () => {{
  const who = document.getElementById("who").value.trim() || "scorer";
  const rows = [["scorer","brief","answer","metric","score"]];
  sels.filter(s => s.value).forEach(s => rows.push([who, s.dataset.brief, s.dataset.letter, s.dataset.metric, s.value]));
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([rows.map(r => r.join(",")).join("\\n")], {{type: "text/csv"}}));
  a.download = "scores-" + who.replace(/\\W+/g, "-") + ".csv"; a.click();
}};
</script></body></html>"""
    return page, key


def machine_summary(runs: list[Run]) -> list[str]:
    lines = ["| Model @ effort | Answers | Refused / failed | Cost per generation | Per 1,000 | Median time "
             "| Options with a problem |", "|---|---|---|---|---|---|---|"]
    for variant in sorted({r.variant for r in runs}):
        mine = [r for r in runs if r.variant == variant]
        ok = [r for r in mine if r.outcome == "ok"]
        opts = [o for r in ok for o in r.options]
        bad = sum(1 for o in opts if o["problems"])
        per = statistics.mean(r.cost for r in ok) if ok else 0.0
        med = statistics.median(r.seconds for r in ok) if ok else 0.0
        lines.append(f"| `{variant}` | {len(ok)} of {len(mine)} | {len(mine) - len(ok)} | ${per:.4f} | ${per * 1000:.2f} "
                     f"| {med:.1f}s | {bad} of {len(opts)} |")
    total = sum(r.cost for r in runs)
    lines += ["", f"Total spent on this run: ${total:.2f}."]
    return lines


def write_outputs(out: Path, runs: list[Run], seed: int) -> None:
    out.mkdir(parents=True, exist_ok=True)
    page, key = blind_sheet(runs, seed)
    (out / "scoring.html").write_text(page, encoding="utf-8")
    (out / "results.json").write_text(json.dumps(
        {"seed": seed, "briefs": BRIEFS, "brands": BRANDS, "key": key,
         "runs": [asdict(r) | {"variant": r.variant} for r in runs]}, ensure_ascii=False, indent=1), encoding="utf-8")
    summary = [f"# AI caption quality test, {date.today().isoformat()}", "",
               f"{len(BRIEFS)} briefs, the app's own prompt (`write`, three options each). "
               "Prices are list prices per million tokens checked 2026-12-16.", "",
               "## Machine figures", "", *machine_summary(runs), "",
               "## Blind scores", "", "Not scored yet: open `scoring.html`, then run with `--score`.", ""]
    (out / "summary.md").write_text("\n".join(summary), encoding="utf-8")


def score(out: Path, files: list[Path]) -> None:
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    key = data["key"]
    by: dict[str, dict[str, list[int]]] = {}
    scorers = set()
    for f in files:
        with f.open(encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                variant = key.get(row["brief"], {}).get(row["answer"])
                if variant and row["score"]:
                    scorers.add(row["scorer"])
                    by.setdefault(variant, {}).setdefault(row["metric"], []).append(int(row["score"]))
    lines = [f"Scored by: {', '.join(sorted(scorers))}. Averages, 1 to 5, higher is better.", "",
             "| Model @ effort | Tone | Accuracy | Would post | Scores given |", "|---|---|---|---|---|"]
    for variant in sorted(by, key=lambda v: -statistics.mean(by[v].get("would_post", [0]))):
        m = by[variant]

        def avg(metric):
            return f"{statistics.mean(m[metric]):.2f}" if m.get(metric) else "-"

        lines.append(f"| `{variant}` | {avg('tone')} | {avg('accuracy')} | {avg('would_post')} "
                     f"| {sum(len(v) for v in m.values())} |")
    summary = (out / "summary.md").read_text(encoding="utf-8")
    head = summary.split("## Blind scores")[0]
    (out / "summary.md").write_text(head + "## Blind scores\n\n" + "\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", default=",".join(DEFAULT_MODELS))
    ap.add_argument("--efforts", default=prompts.EFFORT, help="comma list, e.g. low,medium")
    ap.add_argument("--limit", type=int, help="only the first N briefs")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--out", type=Path, default=OUT_ROOT / date.today().isoformat())
    ap.add_argument("--dry-run", action="store_true", help="print the plan and the cost estimate, call nothing")
    ap.add_argument("--score", nargs="+", metavar=("DIR", "CSV"), help="merge downloaded score files into DIR's summary")
    args = ap.parse_args()

    if args.score:
        if len(args.score) < 2:
            raise SystemExit("--score needs the results folder and at least one CSV.")
        score(Path(args.score[0]), [Path(p) for p in args.score[1:]])
        return

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    efforts = [e.strip() for e in args.efforts.split(",") if e.strip()]
    n = min(args.limit or len(BRIEFS), len(BRIEFS))
    estimate = n * len(efforts) * sum(cost_of(m, *EST_TOKENS) for m in models)
    print(f"{n} briefs x {len(models)} models x {len(efforts)} effort(s) = {n * len(models) * len(efforts)} calls, "
          f"about ${estimate:.2f} (estimate; medium effort can cost more).")
    if args.dry_run:
        for i, (k, brief, platforms) in enumerate(BRIEFS[:n]):
            print(f"  {i + 1:>2}. {BRANDS[k]['name']} [{BRANDS[k]['language']}] {', '.join(platforms)}: {brief}")
        return
    runs = asyncio.run(run_all(models, efforts, args.limit, args.concurrency))
    write_outputs(args.out, runs, args.seed)
    print(f"\nWritten to {args.out}")
    print("\n".join(machine_summary(runs)))


if __name__ == "__main__":
    main()
