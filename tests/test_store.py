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
