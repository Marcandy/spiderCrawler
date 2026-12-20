"""A failed cache refresh must leave the last successful snapshot queryable."""

import sqlite3

import pytest
from pydantic import ValidationError
from test_records import T0, make_item

from spidercrawler import store as cache
from spidercrawler.records import Document, RecordStore, Run


@pytest.fixture(params=["delete", "wal"])
def existing_cache(tmp_path, request):
    records = RecordStore(tmp_path / "records")
    records.write(make_item())
    path = tmp_path / "cache.sqlite"
    conn = cache.rebuild(records, path)
    conn.execute(f"PRAGMA journal_mode = {request.param}")
    conn.close()
    return records, path


def snapshot(path):
    conn = sqlite3.connect(path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


@pytest.mark.parametrize("failure", ["json", "foreign_key", "schema"])
def test_failed_rebuild_preserves_snapshot(existing_cache, monkeypatch, failure):
    records, path = existing_cache
    before = snapshot(path)
    records.write(make_item(key="/synthetic-new.pdf", title="Synthetic new item"))
    if failure == "json":
        folder = records.root / "runs"
        folder.mkdir()
        (folder / "broken.json").write_text("{broken")
        error = ValidationError
    elif failure == "foreign_key":
        records.write(
            Document(
                id="synthetic-orphan",
                item_id="missing-item",
                url="https://example.org/synthetic.pdf",
                fetched_at=T0,
                content_hash="synthetic",
                text="Synthetic text",
                text_len=14,
                markup_lost=False,
                no_text=False,
            )
        )
        error = sqlite3.IntegrityError
    else:
        monkeypatch.setattr(cache, "SCHEMA", cache.SCHEMA + "\nINVALID SQL;")
        error = sqlite3.OperationalError
    source_before = {p: p.read_bytes() for p in records.root.rglob("*.json")}
    connections = []
    connect = sqlite3.connect

    def tracked_connect(*args, **kwargs):
        conn = connect(*args, **kwargs)
        connections.append(conn)
        return conn

    monkeypatch.setattr(cache.sqlite3, "connect", tracked_connect)
    with pytest.raises(error):
        cache.rebuild(records, path)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")
    assert snapshot(path) == before
    assert {p: p.read_bytes() for p in records.root.rglob("*.json")} == source_before


def test_reader_sees_old_snapshot_until_commit(existing_cache, monkeypatch):
    records, path = existing_cache
    reader = sqlite3.connect(path)
    original = list(reader.execute("SELECT title FROM items"))
    records.write(make_item(key="/synthetic-new.pdf", title="Synthetic new item"))
    iterate = records.iter
    observed = []

    def observing_iter(record_type):
        if record_type is Run:  # earlier inserts have completed, but not committed
            observed.append(list(reader.execute("SELECT title FROM items")))
        yield from iterate(record_type)

    monkeypatch.setattr(records, "iter", observing_iter)
    try:
        conn = cache.rebuild(records, path)
        try:
            assert observed == [original]
            # The same reader must see the committed cache, not an unlinked old file.
            assert reader.execute("SELECT count(*) FROM items").fetchone()[0] == 2
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert conn.execute("SELECT count(*) AS n FROM item_current").fetchone()["n"] == 2
        finally:
            conn.close()
    finally:
        reader.close()


def test_failed_initial_rebuild_can_be_retried(tmp_path, monkeypatch):
    records = RecordStore(tmp_path / "records")
    path = tmp_path / "cache.sqlite"
    schema = cache.SCHEMA
    monkeypatch.setattr(cache, "SCHEMA", schema + "\nINVALID SQL;")
    with pytest.raises(sqlite3.OperationalError):
        cache.rebuild(records, path)
    monkeypatch.setattr(cache, "SCHEMA", schema)
    records.write(make_item())
    conn = cache.rebuild(records, path)
    try:
        assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 1
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("raw", "kinds", "expected"),
    [
        ("ready_for_review", [], "ready_for_review"),
        ("ready_for_review", ["contradicted"], "needs_attention"),
        ("ready_for_review", ["contradicted", None], "needs_attention"),
        ("ready_for_review", ["contradicted", "consistent"], "ready_for_review"),
        ("ready_for_review", [None], "ready_for_review"),
        ("blocked", ["contradicted"], "blocked"),
        ("needs_attention", ["consistent"], "needs_attention"),
    ],
)
def test_sql_queue_matches_review_status(tmp_path, raw, kinds, expected):
    import json
    from datetime import timedelta

    from test_router import extraction

    from spidercrawler.records import Brief, Extraction
    from spidercrawler.router import effective_status

    records = RecordStore(tmp_path / "records")
    ext = extraction(raw)
    records.write(make_item().model_copy(update={"id": ext.item_id}))
    records.write(ext)
    for i, kind in enumerate(kinds):
        records.write(
            Brief(
                id=f"synthetic-{10 - i}",
                extraction_id=ext.id,
                item_id=ext.item_id,
                model_id="synthetic",
                effort="medium",
                prompt_version="test",
                status="complete" if kind else "cut_short",
                findings=[{"kind": kind}] if kind else [],
                created_at=T0 + timedelta(seconds=i),
            )
        )
    assert effective_status(ext, list(records.iter(Brief))) == expected
    conn = cache.rebuild(records, tmp_path / "cache.sqlite")
    try:
        assert conn.execute("SELECT queue_status FROM queue").fetchone()[0] == expected
        payload = conn.execute("SELECT payload FROM extractions").fetchone()[0]
        assert json.loads(payload)["queue_status"] == raw
        assert next(records.iter(Extraction)).queue_status == raw
    finally:
        conn.close()


def test_queue_breaks_same_second_ties_like_the_review_page(tmp_path):
    from datetime import timedelta

    from test_router import extraction

    records = RecordStore(tmp_path / "records")
    first = extraction("blocked")
    records.write(make_item().model_copy(update={"id": first.item_id}))
    second = extraction().model_copy(update={"id": "ext-2", "created_at": first.created_at})
    records.write(second)
    records.write(first)
    path = tmp_path / "cache.sqlite"

    def queue():
        conn = cache.rebuild(records, path)
        try:
            return [tuple(r) for r in conn.execute("SELECT extraction_id, queue_status FROM queue")]
        finally:
            conn.close()

    assert queue() == [(first.id, "blocked")]
    records.write(
        second.model_copy(
            update={"id": "ext-3", "created_at": first.created_at + timedelta(seconds=1)}
        )
    )
    assert queue() == [("ext-3", "ready_for_review")]
