from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

from fastapi.testclient import TestClient
from test_verifier import ROW, SOURCE, make

from spidercrawler.config import load_config
from spidercrawler.extractor import CallResult, build_extraction
from spidercrawler.records import Document, Item, RecordStore, Review
from spidercrawler.review_app import create_app

URL = "https://www.pacourts.us/Storage/media/pdfs/20260917/rule632.pdf"
CONFIG = load_config(Path(__file__).parent.parent / "sources.yaml")


def setup(tmp_path, output=None, text=SOURCE):
    store = RecordStore(tmp_path)
    store.write(
        Item(
            id="item-1",
            item_key="/a.pdf",
            source_id="crim",
            table="approved",
            title="Rule 632 is amended",
            row_date_literal="April 01, 2027",
            doc_urls=[URL],
            first_seen_run="run-1",
            seeded=False,
        )
    )
    store.write(
        Document(
            id="doc-1",
            item_id="item-1",
            url=URL,
            fetched_at=datetime(2026, 11, 2, tzinfo=UTC),
            content_hash="h",
            text=text,
            text_len=len(text),
            markup_lost=False,
            no_text=False,
        )
    )
    result = CallResult(
        output if output is not None else make().model_dump(mode="json"), None, 10, 10
    )
    ext = build_extraction(
        "item-1",
        text,
        result,
        model="claude-sonnet-5-5",
        effort="medium",
        prompt_version="v",
        row=ROW,
        rule_prefix="Pa.R.Crim.P.",
        document_flags=[],
    )
    store.write(ext)
    return store, ext, TestClient(create_app(store, CONFIG))


def token(client, ext):
    page = client.get(f"/extraction/{ext.id}").text
    return page.split('name="csrf_token" value="')[1].split('"')[0]


def post(client, ext, with_token=True, **form):
    if with_token:
        form["csrf_token"] = token(client, ext)
    return client.post(
        f"/extraction/{ext.id}/decide",
        content=urlencode(form),
        headers={"content-type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )


def blocked_output():
    bad = make().model_dump(mode="json")
    bad["claims"][0]["evidence_quote"] = (
        "Persons reporting for jury service shall be paid a daily stipend"
    )
    return bad


def test_queue_lists_extractions(tmp_path):
    _, _, client = setup(tmp_path)
    page = client.get("/").text
    assert "Rule 632 is amended" in page and "ready_for_review" in page


def add_version(store, doc_id, day):
    original = next(store.iter(Document))
    text = "Synthetic alternate version"
    store.write(
        original.model_copy(
            update={
                "id": doc_id,
                "fetched_at": datetime(2026, 11, day, tzinfo=UTC),
                "text": text,
                "text_len": len(text),
                "content_hash": "alternate",
            }
        )
    )


def test_older_document_sorted_last_is_ignored(tmp_path):
    store, ext, client = setup(tmp_path)
    add_version(store, "doc-9", 1)
    page = client.get(f"/extraction/{ext.id}").text
    assert "Synthetic alternate version" not in page
    assert "Source text the model saw" in page
    assert (
        post(client, ext, decision="edit", edited_json=make().model_dump_json()).status_code == 303
    )


def test_newer_document_sorted_first_warns_and_refuses_edit(tmp_path):
    store, ext, client = setup(tmp_path)
    add_version(store, "doc-0", 3)
    page = client.get(f"/extraction/{ext.id}").text
    assert "Synthetic alternate version" in page
    assert "differs from the extraction input" in page
    assert "Source text the model saw" not in page
    response = post(client, ext, decision="edit", edited_json=make().model_dump_json())
    assert response.status_code == 400 and "input_hash" in response.text
    assert not list(store.iter(Review))


def test_equal_fetch_time_uses_larger_document_id(tmp_path):
    store, ext, client = setup(tmp_path)
    add_version(store, "doc-9", 2)
    assert "Synthetic alternate version" in client.get(f"/extraction/{ext.id}").text


def test_website_text_is_escaped(tmp_path):
    hostile = SOURCE + "\n<script>alert('x')</script>"
    _, ext, client = setup(tmp_path, text=hostile)
    page = client.get(f"/extraction/{ext.id}").text
    assert "<script>alert" not in page and "&lt;script&gt;" in page


def test_approve_writes_a_review(tmp_path):
    store, ext, client = setup(tmp_path)
    assert post(client, ext, decision="approve", reviewer="m").status_code == 303
    (review,) = list(store.iter(Review))
    assert review.decision == "approve"
    assert "Publishable: <strong>yes" in client.get(f"/extraction/{ext.id}").text


def test_blocked_item_cannot_be_approved(tmp_path):
    store, ext, client = setup(tmp_path, output=blocked_output())
    assert ext.queue_status == "blocked"
    assert "disabled" in client.get(f"/extraction/{ext.id}").text
    response = post(client, ext, decision="approve")  # even if the button is bypassed
    assert response.status_code == 400 and "cannot approve" in response.text
    assert list(store.iter(Review)) == []


def test_failing_edit_is_refused_and_kept_for_fixing(tmp_path):
    import json

    store, ext, client = setup(tmp_path, output=blocked_output())
    response = post(client, ext, decision="edit", edited_json=json.dumps(blocked_output()))
    assert response.status_code == 400 and "rule 2" in response.text
    assert list(store.iter(Review)) == []


def test_passing_edit_unblocks(tmp_path):
    import json

    store, ext, client = setup(tmp_path, output=blocked_output())
    response = post(
        client, ext, decision="edit", edited_json=json.dumps(make().model_dump(mode="json"))
    )
    assert response.status_code == 303
    (review,) = list(store.iter(Review))
    assert review.decision == "edit" and review.edited_verifier_status == "pass"


def test_invalid_json_edit(tmp_path):
    _, ext, client = setup(tmp_path)
    response = post(client, ext, decision="edit", edited_json="{not json")
    assert response.status_code == 400 and "not valid JSON" in response.text


def test_unknown_extraction_is_404(tmp_path):
    _, _, client = setup(tmp_path)
    assert client.get("/extraction/nope").status_code == 404


def test_same_second_retry_and_conflict(tmp_path, monkeypatch):
    from html import unescape

    store, ext, client = setup(tmp_path)
    monkeypatch.setattr("spidercrawler.router.utcnow", lambda: datetime(2026, 11, 2, tzinfo=UTC))
    for _ in range(2):
        assert post(client, ext, decision="reject", note="first").status_code == 303
    (original,) = store.iter(Review)
    draft = make().model_dump_json(indent=4)
    response = post(
        client, ext, decision="edit", edited_json=draft, reviewer="Second", note="<synthetic>"
    )
    assert response.status_code == 409
    assert "reload" in response.text and "first" in response.text
    assert draft in unescape(response.text)
    assert 'value="Second"' in response.text and 'value="&lt;synthetic&gt;"' in response.text
    assert list(store.iter(Review)) == [original]


def test_reject(tmp_path):
    store, ext, client = setup(tmp_path, output=blocked_output())
    assert post(client, ext, decision="reject", note="wrong").status_code == 303
    (review,) = list(store.iter(Review))
    assert review.note == "wrong"


def test_post_without_token_is_refused(tmp_path):
    store, ext, client = setup(tmp_path)
    assert post(client, ext, with_token=False, decision="approve").status_code == 403
    assert (
        post(client, ext, with_token=False, decision="approve", csrf_token="guess").status_code
        == 403
    )
    assert list(store.iter(Review)) == []


def test_non_local_host_is_refused(tmp_path):
    _, _, client = setup(tmp_path)
    assert client.get("/", headers={"host": "evil.example"}).status_code == 403


def test_invalid_form_encoding_never_saves_a_decision(tmp_path):
    store, ext, client = setup(tmp_path)
    prefix = urlencode({"decision": "approve", "csrf_token": token(client, ext)}).encode()
    for suffix in (b"&note=\xff", b"&note=%FF"):
        response = client.post(
            f"/extraction/{ext.id}/decide", content=prefix + suffix, follow_redirects=False
        )
        assert response.status_code == 400
        assert not list(store.iter(Review))


def test_non_ascii_token_refused_but_unicode_notes_work(tmp_path):
    store, ext, client = setup(tmp_path)
    response = post(client, ext, with_token=False, decision="approve", csrf_token="é")
    assert response.status_code == 403
    assert not list(store.iter(Review))
    assert post(client, ext, decision="reject", note="café").status_code == 303
    (review,) = store.iter(Review)
    assert review.note == "café"


def test_corrections_preserve_reviewer_and_note(tmp_path):
    store, ext, client = setup(tmp_path)
    for draft in ("{bad", "{}"):
        response = post(
            client, ext, decision="edit", edited_json=draft, reviewer="Synthetic", note="<draft>"
        )
        assert response.status_code == 400
        assert 'name="reviewer" value="Synthetic"' in response.text
        assert 'name="note" size="50" value="&lt;draft&gt;"' in response.text
        assert draft in response.text
        assert not list(store.iter(Review))


def test_superseded_history_is_not_publishable(tmp_path):
    from datetime import timedelta

    store, ext, client = setup(tmp_path)
    assert post(client, ext, decision="approve").status_code == 303
    newer = ext.model_copy(
        update={"id": "synthetic-new", "created_at": ext.created_at + timedelta(seconds=1)}
    )
    store.write(newer)
    old = client.get(f"/extraction/{ext.id}").text
    assert "Publishable: <strong>no" in old
    assert 'href="/extraction/synthetic-new"' in old
    assert "superseded" not in client.get("/extraction/synthetic-new").text
    assert [r.extraction_id for r in store.iter(Review)] == [ext.id]


def test_approve_after_a_saved_edit_keeps_the_correction(tmp_path, monkeypatch):
    import json

    from spidercrawler.digest import collect

    store, ext, client = setup(tmp_path)
    times = iter(datetime(2026, 11, 2, 9, minute, tzinfo=UTC) for minute in range(9))
    monkeypatch.setattr("spidercrawler.router.utcnow", lambda: next(times))

    def published():
        return [e.output["summary"] for e in collect(store)]

    original = ext.output["summary"]
    corrected = "Rule 632 now covers persons reporting for jury service (synthetic correction)."
    edit = json.dumps(make(summary=corrected).model_dump(mode="json"))
    assert post(client, ext, decision="edit", edited_json=edit).status_code == 303

    # The page shows the correction in the edit box and does not offer Approve.
    page = client.get(f"/extraction/{ext.id}").text
    assert corrected in page.split("<textarea")[1] and original in page
    assert 'value="approve" disabled' in page

    # A tab opened before the edit can still submit Approve; the server refuses it.
    stale = post(client, ext, decision="approve", edited_json=json.dumps(ext.output))
    assert stale.status_code == 400 and "saved edit is the current decision" in stale.text
    assert published() == [corrected] and len(list(store.iter(Review))) == 1

    # The reviewer can still edit again, or go back to the original on purpose.
    again = json.dumps(make(summary=corrected + " Again.").model_dump(mode="json"))
    assert post(client, ext, decision="edit", edited_json=again).status_code == 303
    assert published() == [corrected + " Again."]
    assert post(client, ext, decision="reject").status_code == 303
    assert published() == []
    assert post(client, ext, decision="approve").status_code == 303
    assert published() == [original]


def test_approve_after_editing_a_blocked_item_is_still_refused(tmp_path):
    import json

    store, ext, client = setup(tmp_path, output=blocked_output())
    edit = json.dumps(make().model_dump(mode="json"))
    assert post(client, ext, decision="edit", edited_json=edit).status_code == 303
    response = post(client, ext, decision="approve")
    assert response.status_code == 400 and "cannot approve a blocked" in response.text
    assert [r.decision for r in store.iter(Review)] == ["edit"]
