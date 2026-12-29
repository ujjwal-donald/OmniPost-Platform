"""Reading numbers from Meta (services/insights.py), against made-up answers
in the shape Meta documents. Nothing here calls the real API."""
import logging

import httpx
import pytest

from app.config import settings
from app.models.enums import SocialPlatform as P
from app.services import insights, meta_oauth

TOKEN = "EAA-secret-page-token"


@pytest.fixture
def meta(monkeypatch):
    """answers: a list of (status, body) or exceptions, in call order."""
    calls: list[httpx.Request] = []
    answers: list = []
    real = httpx.Client

    def handler(request):
        calls.append(request)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer[0], json=answer[1]) if not isinstance(answer[1], str) else httpx.Response(answer[0], text=answer[1])

    monkeypatch.setattr(insights.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return calls, answers


def named(**values):
    return {"data": [{"name": k, "period": "lifetime", "values": [{"value": v}]} for k, v in values.items()]}


def error(code, status=400, subcode=None):
    return status, {"error": {"code": code, "error_subcode": subcode, "message": "no"}}


def read(platform, post_id="123_456", post_format="feed", meta_=None):
    return insights.fetch(platform, post_id=post_id, access_token=TOKEN, account_metadata=meta_ or {"page_id": "123"},
                          post_format=post_format)


def test_instagram_names_become_ours(meta):
    calls, answers = meta
    answers.append((200, named(views=1200, reach=900, likes=80, comments=7, shares=5, saved=12)))
    assert read(P.INSTAGRAM, "1789") == {"views": 1200, "reach": 900, "likes": 80, "comments": 7, "shares": 5, "saves": 12, "clicks": None}
    assert calls[0].url.path.endswith("/1789/insights")
    assert calls[0].url.params["metric"] == "views,reach,likes,comments,shares,saved"


def test_a_story_asks_only_for_what_stories_have(meta):
    calls, answers = meta
    answers.append((200, {"data": [{"name": "views", "total_value": {"value": 40}}, {"name": "reach", "values": [{"value": 31}]}]}))
    got = read(P.INSTAGRAM, "9", "story")
    assert (got["views"], got["reach"], got["shares"], got["likes"]) == (40, 31, None, None)
    assert calls[0].url.params["metric"] == "views,reach,shares"
    answers.append(error(10))
    with pytest.raises(insights.InsightsError) as e:
        read(P.INSTAGRAM, "9", "story")
    assert e.value.kind == "too_few"


def test_facebook_puts_four_answers_together(meta):
    calls, answers = meta
    answers += [(200, named(post_media_view=500, post_total_media_view_unique=420, post_clicks=9)),
                (200, named(post_reactions_by_type_total={"like": 30, "love": 2, "wow": 1})),
                (200, named(post_activity_by_action_type={"like": 33, "comment": 4, "share": 5})),
                (200, {"id": "x", "shares": {"count": 6}})]
    assert read(P.FACEBOOK) == {"views": 500, "reach": 420, "likes": 33, "comments": 4, "shares": 6, "saves": None, "clicks": 9}
    assert [c.url.path.split("/", 2)[2] for c in calls] == ["123_456/insights"] * 3 + ["123_456"]
    # These two fields need pages_read_user_content, which we don't have.
    assert not any(w in str(c.url) for c in calls for w in ("reactions.limit", "comments.limit"))


@pytest.mark.parametrize("nothing", [{}, []])
def test_a_facebook_post_nobody_touched_has_zeros(meta, nothing):
    _, answers = meta
    answers += [(200, named(post_media_view=1)), (200, named(post_reactions_by_type_total=nothing)),
                (200, named(post_activity_by_action_type=nothing)), (200, {"id": "x"})]
    got = read(P.FACEBOOK)
    assert (got["likes"], got["comments"], got["shares"]) == (0, 0, 0)


@pytest.mark.parametrize("refused,lost", [(0, "likes"), (1, "comments"), (2, "shares")])
def test_facebook_keeps_the_rest_when_one_answer_is_refused(meta, refused, lost):
    _, answers = meta
    rest = [(200, named(post_reactions_by_type_total={"like": 3})), (200, named(post_activity_by_action_type={"comment": 1})),
            (200, {"shares": {"count": 2}})]
    rest[refused] = error(10)
    answers += [(200, named(post_media_view=500)), *rest]
    got = read(P.FACEBOOK)
    expected = {"views": 500, "likes": 3, "comments": 1, "shares": 2} | {lost: None}
    assert {k: got[k] for k in expected} == expected


@pytest.mark.parametrize("answer", [{"data": []}, named(post_activity_by_action_type={"remark": 4}),
                                    named(post_activity_by_action_type={"comment": "4"}), named(post_activity_by_action_type=4)])
def test_an_unknown_answer_is_not_available_never_zero(meta, answer):
    _, answers = meta
    answers += [(200, named(post_media_view=5)), (200, {"data": []}), (200, answer), (200, {})]
    got = read(P.FACEBOOK)
    assert (got["views"], got["likes"], got["comments"]) == (5, None, None)


def test_a_facebook_video_is_read_as_the_pages_post(meta):
    calls, answers = meta
    answers += [(200, named(post_media_view=1)), (200, {}), (200, {}), (200, {})]
    read(P.FACEBOOK, post_id="777")
    assert calls[0].url.path.endswith("/123_777/insights")


@pytest.mark.parametrize("answer,kind", [
    (error(190, 401), "auth"), (error(10, 403), "permission"), (error(200, 403), "permission"), (error(4), "limited"),
    ((429, {}), "limited"), (error(2, 500), "transient"), ((502, "<html>"), "transient"),
    (error(100, subcode=33), "gone"), (error(100), "refused"), (httpx.ConnectTimeout("x"), "transient"),
    ((200, {"data": []}), "refused"), ((200, named(views="many", likes=-1)), "refused"),
])
def test_what_went_wrong(meta, answer, kind):
    _, answers = meta
    answers.append(answer)
    with pytest.raises(insights.InsightsError) as e:
        read(P.INSTAGRAM, "1")
    assert e.value.kind == kind


def test_the_token_never_reaches_a_log(meta, caplog):
    _, answers = meta
    caplog.set_level(logging.INFO)      # as the worker runs
    answers += [(200, named(views=1)), httpx.ConnectError(f"https://graph.facebook.com/?access_token={TOKEN}"), error(100)]
    read(P.INSTAGRAM, "1")
    for _ in range(2):
        with pytest.raises(insights.InsightsError):
            read(P.INSTAGRAM, "1")
    assert TOKEN not in caplog.text


def test_practice_numbers_grow_and_never_exist_in_production(monkeypatch):
    def practice(hours):
        return insights.fetch(P.FACEBOOK, post_id="fb_mock_1", access_token="mock-facebook-1", account_metadata={}, age_hours=hours)

    assert practice(1) == practice(1) and practice(200)["views"] > practice(1)["views"] > 0
    monkeypatch.setattr(type(settings), "is_production", property(lambda self: True))
    with pytest.raises(insights.InsightsError):
        practice(1)


def test_the_new_permissions_are_asked_for_only_when_switched_on(monkeypatch):
    assert "insights" not in meta_oauth.facebook_authorization_url("s")
    monkeypatch.setattr(settings, "META_INSIGHTS_ENABLED", True)
    url = meta_oauth.facebook_authorization_url("s")
    assert "read_insights" in url and "instagram_manage_insights" in url
