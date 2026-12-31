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
    async def generate(self, *, model, system, prompt, output, max_tokens, effort, images=()) -> AIResult:
        tokens = (len(system) + len(prompt)) // 4 + sum(image.tokens for image in images)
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
            if images:
                # It can't see: it only says how many photos it was given.
                seen = "1 photo" if len(images) == 1 else f"{len(images)} photos"
                text = f"A post about your {seen}." + (f" {brief}" if brief else "")
                tags = tags if brief else ["Photo", "Practice"]
            else:
                text = brief
            # Asked to check the photos too: always one made-up note, on the first photo and rule.
            notes = {"photo_notes": [{"photo": 1, "rule": 1, "shows": "Practice sign"}]} \
                if output is prompts.CheckedCaptionOptions else {}
            result.data = output(options=[
                {"caption": f"[Practice option {i}] {text}", "hashtags": tags, "cta": "Find out more"}
                for i in (1, 2, 3)
            ], **notes)
        return result
