"""AI caption writing without a database: prompts, cleaning, and how the
Anthropic provider reads each kind of reply (stop reason before parsing)."""
import asyncio
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from app.models import Brand
from app.services.ai import captions, prompts
from app.services.ai.provider import AIUnavailable, AnthropicProvider


def brand(**over) -> Brand:
    fields = dict(name="Aura Coffee", industry="restaurant", target_audience="Office workers in Pune",
                  tone_of_voice="warm", language="hi", brand_guidelines={"banned_terms": ["cheap", "best in town"]})
    fields.update(over)
    return Brand(**fields)


# ── Prompts ────────────────────────────────────────────────────────────
def test_system_prompt_carries_the_brand_and_the_rules():
    text = prompts.system_prompt(brand(), ["instagram", "facebook"])
    for expected in ("Aura Coffee", "restaurant", "Office workers in Pune", "warm", "Hindi",
                     "cheap, best in town", "Instagram, Facebook", "2,200", "Never invent prices"):
        assert expected in text


def test_brief_and_caption_are_wrapped_as_material():
    assert "<brief>\nDiwali offer\n</brief>" in prompts.write_prompt("Diwali offer")
    assert "<caption>\nHello\n</caption>" in prompts.rewrite_prompt("Hello", "shorter")
    assert "shorter" in prompts.rewrite_prompt("Hello", "shorter").lower()


def test_client_rules_reach_the_ai_without_contact_details():
    assert "client_rules" not in prompts.system_prompt(brand(), [])
    text = prompts.system_prompt(brand(), [], ["No prices", "Festival posts in Marathi"])
    assert "<client_rules>\n1. No prices\n2. Festival posts in Marathi\n</client_rules>" in text
    for rule, sent in (("Call 98765 43210 first", "Call [number] first"), ("Call +91-98765-43210", "Call [number]"),
                       ("Mail ravi.k@shop.co.in", "Mail [email]"), ("No posts from 24-12-2026 to 01-01-2027",) * 2,
                       ("Never under ₹1,00,000",) * 2, ("Open 24/7, since 1998",) * 2):
        assert prompts.rule_text(rule) == sent


def test_the_provider_accepts_the_schema_that_also_checks_photos():
    schema = anthropic.transform_schema(prompts.CheckedCaptionOptions)
    assert set(schema["required"]) == {"options", "photo_notes"}


def test_strictest_limit_wins_and_no_choice_means_all_networks():
    assert prompts.character_limit(["facebook", "linkedin"]) == 3_000
    assert prompts.character_limit([]) == 2_200


def test_banned_terms_accept_a_list_or_a_comma_string():
    assert prompts.banned_terms(brand(brand_guidelines={"banned_terms": "cheap, free , "})) == ["cheap", "free"]
    assert prompts.banned_terms(brand(brand_guidelines={})) == []


# ── Checking what came back ────────────────────────────────────────────
def test_hashtags_are_cleaned_like_a_saved_post():
    assert captions.clean_hashtags(["#Coffee", "coffee", "two words", "", "#Pune"]) == ["Coffee", "Pune"]


def test_problems_name_the_network_and_the_banned_word():
    option = captions.Option(caption="x" * 2_195, hashtags=["Coffee"], cta="Order now")
    problems = captions.problems_for(option, brand(), ["instagram", "facebook"])
    assert any("Instagram limit" in p for p in problems)
    assert not any("Facebook" in p for p in problems)
    option = captions.Option(caption="The best in town brew", hashtags=[], cta=None)
    assert captions.problems_for(option, brand(), ["facebook"]) == ["Uses “best in town”, which this brand avoids."]


def test_a_past_year_nobody_gave_is_pointed_out():
    now = captions.datetime.now(captions.timezone.utc).year

    def said(given="Diwali post", **text):
        return captions.old_years(captions.Option(**{"caption": "", **text}), given)

    assert said(hashtags=[f"दीवाली{now - 2}"]) == [f"Mentions the year {now - 2}. Check that it's right."]
    assert said(caption="दिवाली २०२४ की शुभकामनाएँ") == ["Mentions the year 2024. Check that it's right."]
    assert said(given="Our 2024 award", caption="Proud of our 2024 award") == []
    assert said(caption=f"See you in {now} and {now + 1}. Since 1998, for ₹2024, call 9820242024.", cta=None) == []


def test_every_write_request_asks_for_three_full_options():
    for prompt in (prompts.write_prompt("Diwali offer"), prompts.write_prompt("", 1)):
        assert prompts.ALL_THREE in prompt


def test_month_boundaries():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 31, 23, 0, tzinfo=timezone.utc)
    assert captions.month_start(now) == datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert captions.next_month_start(now) == datetime(2027, 1, 1, tzinfo=timezone.utc)


# ── The Anthropic provider ─────────────────────────────────────────────
class FakeMessages:
    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.calls = reply, error, []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.reply


def reply(stop_reason="end_turn", text='{"hashtags": ["Coffee"]}', model="claude-opus-5-5"):
    content = [SimpleNamespace(type="text", text=text)] if text is not None else []
    return SimpleNamespace(stop_reason=stop_reason, content=content, model=model,
                           usage=SimpleNamespace(input_tokens=120, output_tokens=40))


def run(provider, output=prompts.HashtagSuggestion):
    return asyncio.run(provider.generate(model="claude-opus-5-5", system="s", prompt="p", output=output,
                                         max_tokens=100, effort="low"))


def provider_with(messages) -> AnthropicProvider:
    provider = AnthropicProvider("test-key", timeout=5)
    provider._client = SimpleNamespace(messages=messages)
    return provider


def test_ok_reply_is_parsed_and_the_request_asks_for_the_schema_at_low_effort():
    messages = FakeMessages(reply())
    result = run(provider_with(messages))
    assert result.outcome == "ok" and result.data.hashtags == ["Coffee"]
    assert (result.input_tokens, result.output_tokens) == (120, 40)
    sent = messages.calls[0]
    assert sent["output_config"]["effort"] == "low"
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert "hashtags" in sent["output_config"]["format"]["schema"]["properties"]


@pytest.mark.parametrize("stop_reason,text,outcome", [
    ("refusal", None, "refused"),
    ("refusal", '{"hasht', "refused"),       # partial output before the refusal is never parsed
    ("max_tokens", '{"hashtags": ["Co', "truncated"),
    ("end_turn", '{"tags": []}', "invalid"),
])
def test_stop_reason_is_read_before_parsing(stop_reason, text, outcome):
    result = run(provider_with(FakeMessages(reply(stop_reason, text))))
    assert result.outcome == outcome and result.data is None
    assert result.input_tokens == 120


def test_provider_errors_become_a_safe_message():
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    overloaded = anthropic.APIStatusError("overloaded", response=httpx.Response(529, request=request), body=None)
    with pytest.raises(AIUnavailable) as caught:
        run(provider_with(FakeMessages(error=overloaded)))
    assert "try again" in str(caught.value).lower()
    with pytest.raises(AIUnavailable):
        run(provider_with(FakeMessages(error=anthropic.APIConnectionError(request=request))))


# ── The practice writer (development and browser tests only) ──────────
def test_practice_writer_answers_in_the_same_shapes():
    from app.services.ai.practice import PracticeProvider

    def ask(output, prompt):
        return asyncio.run(PracticeProvider().generate(model="x", system="s", prompt=prompt, output=output,
                                                       max_tokens=1, effort="low"))

    written = ask(prompts.CaptionOptions, prompts.write_prompt("Diwali offer on cakes"))
    assert [o.caption for o in written.data.options][0] == "[Practice option 1] Diwali offer on cakes"
    assert written.data.options[0].hashtags == ["Diwali", "Offer", "Cakes"]
    rewritten = ask(prompts.RewriteOptions, prompts.rewrite_prompt("One. Two.", "shorter"))
    assert rewritten.data.options[0].caption == "[Practice rewrite 1] One."
    assert ask(prompts.HashtagSuggestion, prompts.hashtags_prompt("Fresh coffee daily")).data.hashtags == \
        ["Fresh", "Coffee", "Daily"]


def test_practice_writer_says_how_many_photos_it_was_given():
    from app.services.ai.images import AIImage
    from app.services.ai.practice import PracticeProvider

    photo = AIImage(media_type="image/jpeg", data=b"x", width=56, height=28)   # 2 visual tokens
    result = asyncio.run(PracticeProvider().generate(
        model="x", system="s", prompt=prompts.write_prompt("", 2), output=prompts.CaptionOptions,
        max_tokens=1, effort="low", images=[photo, photo]))
    assert result.data.options[0].caption == "[Practice option 1] A post about your 2 photos."
    assert result.data.options[0].hashtags == ["Photo", "Practice"]
    with_brief = asyncio.run(PracticeProvider().generate(
        model="x", system="s", prompt=prompts.write_prompt("New stock", 1), output=prompts.CaptionOptions,
        max_tokens=1, effort="low", images=[photo]))
    assert with_brief.data.options[0].caption == "[Practice option 1] A post about your 1 photo. New stock"


# ── Photos ─────────────────────────────────────────────────────────────
def picture(size, mode="RGB", fmt="JPEG") -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new(mode, size, (200, 40, 40, 0) if mode == "RGBA" else (200, 40, 40)).save(buf, format=fmt)
    return buf.getvalue()


def test_a_photo_is_shrunk_and_costed_like_the_provider_does():
    from app.services.ai.images import AI_IMAGE_MAX_EDGE, prepare

    image = prepare(picture((1600, 1067)))
    assert (image.width, image.height) == (AI_IMAGE_MAX_EDGE, 854)
    assert image.tokens == 46 * 31 and image.media_type == "image/jpeg"
    small = prepare(picture((400, 300)))
    assert (small.width, small.height, small.tokens) == (400, 300, 15 * 11)   # never enlarged


def test_a_transparent_png_goes_out_as_a_jpeg_on_white():
    import io

    from PIL import Image

    from app.services.ai.images import prepare

    image = prepare(picture((100, 100), mode="RGBA", fmt="PNG"))
    sent = Image.open(io.BytesIO(image.data))
    assert sent.format == "JPEG" and sent.mode == "RGB"
    assert sent.getpixel((50, 50))[0] > 240     # the see-through part became white, not black


def test_photos_go_before_the_task_and_are_numbered_when_there_are_several():
    from app.services.ai.images import AIImage
    from app.services.ai.provider import user_content

    photo = AIImage(media_type="image/jpeg", data=b"abc", width=28, height=28)
    assert user_content("task", []) == "task"
    one = user_content("task", [photo])
    assert [b["type"] for b in one] == ["image", "text"]
    assert one[0]["source"] == {"type": "base64", "media_type": "image/jpeg", "data": "YWJj"}
    two = user_content("task", [photo, photo])
    assert [b.get("text") for b in two] == ["Photo 1:", None, "Photo 2:", None, "task"]


def test_the_provider_sends_the_photos():
    from app.services.ai.images import AIImage

    messages = FakeMessages(reply())
    photo = AIImage(media_type="image/jpeg", data=b"abc", width=28, height=28)
    asyncio.run(provider_with(messages).generate(model="m", system="s", prompt="p", output=prompts.HashtagSuggestion,
                                                 max_tokens=100, effort="low", images=[photo]))
    content = messages.calls[0]["messages"][0]["content"]
    assert content[0]["type"] == "image" and content[-1] == {"type": "text", "text": "p"}


def test_the_photo_prompt_sets_the_rules_and_keeps_the_brief_as_material():
    only = prompts.write_prompt("", 1)
    assert "photo above is" in only and "no brief" in only and "<brief>" not in only
    assert "Never name a person" in only and "price board" in only
    both = prompts.write_prompt("20% off till Sunday", 3)
    assert "3 photos above are" in both and "<brief>\n20% off till Sunday\n</brief>" in both
    assert "Photo rules" not in prompts.write_prompt("Diwali offer")
    assert "text that appears in a photo" in prompts.system_prompt(brand(), [])


def test_the_request_needs_words_or_photos_and_at_most_four_photos():
    from uuid import uuid4

    from pydantic import ValidationError

    from app.schemas.ai import AIWriteRequest

    photo = uuid4()
    assert AIWriteRequest(media_ids=[photo, photo]).media_ids == [photo]       # a repeat is dropped
    assert AIWriteRequest(brief="  Hi ").brief == "Hi"
    with pytest.raises(ValidationError, match="pick a photo"):
        AIWriteRequest(brief="   ")
    with pytest.raises(ValidationError):
        AIWriteRequest(media_ids=[uuid4() for _ in range(5)])


def test_practice_mode_is_refused_in_production():
    from pydantic import ValidationError

    from app.config import Settings

    with pytest.raises(ValidationError, match="AI_PRACTICE_MODE"):
        Settings(ENVIRONMENT="production", AI_PRACTICE_MODE=True, DEBUG=False, COOKIE_SECURE=True,
                 EMAIL_BACKEND="off", SECRET_KEY="x" * 40)
