"""Replies the model can give that are not a usable output, through the real SDK.

The other tests fake `messages.parse`, which hid that the real one raises on such replies.
Here the SDK is real and only its transport is fake: nothing leaves the process.
"""

import json

import anthropic
import httpx2
import pytest
from conftest import with_new_proposed_row
from pydantic import ValidationError
from test_assistant import PROPOSED, store  # noqa: F401 (fixture)
from test_pipeline import CRIM, FakeLLM, run, site  # noqa: F401 (fixture)

from spidercrawler.assist_eval import single_call_baseline
from spidercrawler.assistant import Bounds, ReviewBrief, assist
from spidercrawler.extractor import build_user_message, call_conversation
from spidercrawler.records import Extraction, RecordStore
from spidercrawler.schema import ChangeSummary
from spidercrawler.tools import Toolbox

GOOD = FakeLLM().parse().parsed_output.model_dump_json()
BRIEF = json.dumps({"findings": [], "related_proposal_item_id": None})
UNUSABLE = {
    "truncated": (GOOD[:40], "max_tokens", "truncated at max_tokens"),
    "refused in words": ("SYNTHETIC refusal.", "refusal", "refusal (None)"),
    "not json": ("SYNTHETIC prose.", "end_turn", "schema: 1 errors"),
    "wrong shape": ('{"summary": 1}', "end_turn", "schema: "),
    "schema not enforced": (GOOD, "schema_enforcement_failed", "schema enforcement failed"),
}


def text(value):
    return {"type": "text", "text": value}


def sdk(*turns):
    """A real client whose transport answers with (content blocks, stop reason) in order."""
    sent, script = [], list(turns)

    def handle(request):
        sent.append(json.loads(request.content))
        content, stop = script.pop(0)
        body = {
            "id": "msg_synthetic",
            "type": "message",
            "role": "assistant",
            "model": "synthetic",
            "content": content,
            "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": 900, "output_tokens": 70},
        }
        return httpx2.Response(200, json=body)

    transport = httpx2.MockTransport(handle)
    client = anthropic.Anthropic(
        api_key="synthetic", max_retries=0, http_client=httpx2.Client(transport=transport)
    )
    return client, sent


def ask(client):
    messages = [{"role": "user", "content": build_user_message("SYNTHETIC", PROPOSED)}]
    return call_conversation(client, "system", messages, "m", "medium", 8000)[0]


@pytest.mark.parametrize("name", UNUSABLE)
def test_an_unusable_reply_is_an_extraction_error_with_its_tokens(name):
    reply, stop, error = UNUSABLE[name]
    result = ask(sdk(([text(reply)], stop))[0])
    assert result.output is None and result.error.startswith(error)
    assert "SYNTHETIC" not in result.error  # the model's text is not repeated
    assert (result.input_tokens, result.output_tokens) == (900, 70)


def test_a_good_reply_still_parses_and_the_request_is_what_the_sdk_would_send():
    client, sent = sdk(([text(GOOD)], "end_turn"), ([text(GOOD)], "end_turn"))
    assert ask(client).output == json.loads(GOOD)
    client.messages.parse(
        model="m",
        max_tokens=8000,
        system=sent[0]["system"],
        messages=sent[0]["messages"],
        output_config={"effort": "medium"},
        output_format=ChangeSummary,
    )
    assert sent[0] == sent[1]


def test_one_truncated_reply_does_not_stop_the_weekly_run(tmp_path, site):  # noqa: F811
    records = RecordStore(tmp_path)
    run(site, records, seed=True)
    site.pages[CRIM] = with_new_proposed_row(site.pages[CRIM])
    client, sent = sdk(([text(GOOD[:40])], "max_tokens"))
    first = run(site, records, llm=client)
    assert first.status == "ok" and first.tokens_used == 970
    (ext,) = records.iter(Extraction)
    assert ext.error == "truncated at max_tokens" and ext.queue_status == "needs_attention"
    run(site, records, llm=client)  # it waits for a person; it is not paid for every week
    assert len(sent) == 1


def test_the_assistant_may_write_text_before_a_tool_call(store):  # noqa: F811
    (ext,) = store.iter(Extraction)
    call = {
        "type": "tool_use",
        "id": "toolu_synthetic",
        "name": "get_item",
        "input": {"item_id": ext.item_id},
    }
    client, sent = sdk(
        ([text("SYNTHETIC: I will look first."), call], "tool_use"), ([text(BRIEF)], "end_turn")
    )
    config = _config()
    brief = assist(
        client, store, Toolbox(store, config), ext, model="m", effort="low", bounds=Bounds()
    )
    assert brief.status == "complete" and brief.tool_calls == 1
    replayed = sent[1]["messages"][1]["content"]  # sent back exactly as it came
    assert replayed == [text("SYNTHETIC: I will look first."), call]


def test_a_truncated_brief_is_cut_short_not_a_crash(store):  # noqa: F811
    (ext,) = store.iter(Extraction)
    client, _ = sdk(([text(BRIEF[:9])], "max_tokens"))
    brief = assist(
        client, store, Toolbox(store, _config()), ext, model="m", effort="low", bounds=Bounds()
    )
    assert (brief.status, brief.cut_reason) == ("cut_short", "model stopped: max_tokens")
    client, _ = sdk(([text(BRIEF[:9])], "max_tokens"))
    single = single_call_baseline(client, {}, "SYNTHETIC", model="m", effort="low", max_tokens=9)
    assert single.status == "cut_short" and single.output_tokens == 70


def test_the_sdk_still_raises_when_it_does_the_parsing():
    """Why `request_structured` exists. If this fails, the SDK changed and it may not be needed."""
    client, _ = sdk(([text(BRIEF[:9])], "max_tokens"))
    with pytest.raises(ValidationError):
        client.messages.parse(model="m", max_tokens=9, messages=[], output_format=ReviewBrief)


def _config():
    from test_retrieval import CONFIG

    return CONFIG
