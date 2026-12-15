"""The practice writer: development and browser tests only (AI_PRACTICE_MODE).

It answers like the real provider, in the same shapes, but with obvious
placeholder text built from what it was given, so screens and flows can be
tried with no key, no network and no cost. Production refuses to start with
it switched on (config.py).
"""
import re

from app.services.ai import prompts
from app.services.ai.provider import AIResult

MODEL = "practice-writer"


def _between(text: str, tag: str) -> str:
    found = re.search(rf"<{tag}>\n(.*?)\n</{tag}>", text, re.S)
    return found.group(1).strip() if found else ""


def _words(text: str) -> list[str]:
    seen: list[str] = []
    for word in re.findall(r"[A-Za-z][A-Za-z0-9]{3,}", text):
        tag = word.capitalize()
        if tag.lower() not in {s.lower() for s in seen}:
            seen.append(tag)
    return seen


class PracticeProvider:
    async def generate(self, *, model, system, prompt, output, max_tokens, effort) -> AIResult:
        tokens = (len(system) + len(prompt)) // 4
        result = AIResult(outcome="ok", data=None, model=MODEL, input_tokens=tokens, output_tokens=60)
        if output is prompts.HashtagSuggestion:
            result.data = output(hashtags=(_words(_between(prompt, "caption")) or ["Practice"])[:6])
        elif output is prompts.RewriteOptions:
            caption = _between(prompt, "caption")
            short = caption.split(". ")[0].rstrip(".") + "."
            result.data = output(options=[{"caption": f"[Practice rewrite {i}] {short if i == 1 else caption}"}
                                          for i in (1, 2, 3)])
        else:
            brief = _between(prompt, "brief")
            tags = _words(brief)[:4] or ["Practice"]
            result.data = output(options=[
                {"caption": f"[Practice option {i}] {brief}", "hashtags": tags, "cta": "Find out more"}
                for i in (1, 2, 3)
            ])
        return result
