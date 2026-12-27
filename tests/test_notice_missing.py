"""The review issue must say which document holds an item up, not only "wait"."""

from datetime import UTC, datetime

from test_status import SOURCES, add_item, add_run

from spidercrawler.notice import build_notice
from spidercrawler.records import Document, RecordStore

NOW = datetime(2026, 11, 9, 14, tzinfo=UTC)
SITE = "https://www.pacourts.us"


def add_document(store, item, url):
    store.write(
        Document(
            id=Document.make_id(url, item.id),
            item_id=item.id,
            url=url,
            fetched_at=NOW,
            content_hash=item.id,
            text="PRIVATE document text",
            text_len=21,
            markup_lost=False,
            no_text=False,
        )
    )


def test_only_the_missing_document_is_named(tmp_path):
    store = RecordStore(tmp_path)
    run = add_run(store, NOW)
    partial = add_item(store, "/order.pdf", run, title="Partial")
    store.path_for("items", partial.id).unlink()
    urls = [f"{SITE}/order.pdf", f"{SITE}/report.pdf"]
    partial = partial.model_copy(update={"doc_urls": urls})
    store.write(partial)
    add_document(store, partial, urls[0])
    complete = add_item(store, "/complete.pdf", run, title="Complete")
    add_document(store, complete, complete.doc_urls[0])
    # Another item's copy of the same URL does not count as this item's document.
    add_document(store, complete, urls[1])

    body = build_notice(store, SOURCES).body
    lines = {line.split(" (")[0]: line for line in body.splitlines() if line.startswith("- ")}
    assert lines["- Partial"].endswith(f"**Document missing:** [report.pdf]({SITE}/report.pdf)")
    assert "missing" not in lines["- Complete"]
    assert "waiting will not help" in body and "PRIVATE" not in body


def test_no_missing_document_no_extra_advice(tmp_path):
    store = RecordStore(tmp_path)
    item = add_item(store, "/a.pdf", add_run(store, NOW))
    add_document(store, item, item.doc_urls[0])
    body = build_notice(store, SOURCES).body
    assert "not yet summarized (1)" in body
    assert "missing:" not in body and "waiting will not help" not in body
