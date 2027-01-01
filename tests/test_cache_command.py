"""`spidercrawler cache` is run again after every data pull, so a second run must work."""

import sqlite3

import pytest
from test_retrieval import SOURCES, add_item
from typer.testing import CliRunner

from spidercrawler.cli import app
from spidercrawler.corpus import build_chunks
from spidercrawler.records import RecordStore
from spidercrawler.retrieval import FtsIndex


@pytest.fixture
def store(tmp_path):
    store = RecordStore(tmp_path / "data")
    add_item(store, "first", "Proposed Amendment of Rule 632 on invented jurors")
    return store


def refresh(store, db):
    return CliRunner().invoke(app, ["cache", "--data-dir", str(store.root), "--db", str(db)])


def found(db, word):
    conn = sqlite3.connect(db)
    hits = [h.chunk.item_id for h in FtsIndex(conn).search(word, 5)]
    conn.close()
    return hits


def test_cache_can_be_refreshed_and_search_sees_new_records(store, tmp_path):
    db = tmp_path / "cache.sqlite"
    assert refresh(store, db).exit_code == 0
    add_item(store, "second", "Proposed Adoption of Rule 700 on invented bail")
    again = refresh(store, db)
    assert again.exit_code == 0, again.exception
    assert "2 items" in again.output and "2 chunks" in again.output
    assert found(db, "bail") == ["item-synthetic-second"]
    assert found(db, "jurors") == ["item-synthetic-first"]  # once, not twice
    assert refresh(store, db).exit_code == 0


def test_failed_index_build_keeps_the_previous_index(store, tmp_path):
    db = tmp_path / "cache.sqlite"
    assert refresh(store, db).exit_code == 0
    chunks = build_chunks(store, SOURCES)
    conn = sqlite3.connect(db)
    with pytest.raises(sqlite3.IntegrityError):
        FtsIndex.build([*chunks, *chunks], conn)  # the same ids twice
    conn.close()
    assert found(db, "jurors") == ["item-synthetic-first"]
