"""SQLite cache rebuilt from the JSON records, for ad-hoc queries. Never committed; safe to delete.

The pipeline, review app, and digest read the JSON records directly; this cache exists so the
maintainer can ask questions with plain SQL (`spidercrawler cache`, then `sqlite3`).
"""

import json
import sqlite3
from pathlib import Path

from spidercrawler.records import (
    Brief,
    Document,
    Extraction,
    Item,
    ItemEvent,
    RecordStore,
    Review,
    Run,
)
from spidercrawler.router import effective_status

SCHEMA = """
CREATE TABLE items (
    id TEXT PRIMARY KEY,
    item_key TEXT NOT NULL UNIQUE,
    source_id TEXT NOT NULL,
    table_name TEXT NOT NULL,
    title TEXT NOT NULL,
    row_date_literal TEXT,
    doc_urls TEXT NOT NULL,
    first_seen_run TEXT NOT NULL,
    seeded INTEGER NOT NULL
);
CREATE TABLE item_events (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES items(id),
    run_id TEXT NOT NULL,
    event TEXT NOT NULL,
    from_table TEXT NOT NULL,
    to_table TEXT NOT NULL
);
CREATE TABLE documents (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES items(id),
    url TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    text TEXT NOT NULL,
    text_len INTEGER NOT NULL,
    markup_lost INTEGER NOT NULL,
    no_text INTEGER NOT NULL
);
CREATE TABLE runs (
    id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    seed INTEGER NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE extractions (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES items(id),
    model_id TEXT NOT NULL,
    effort TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    verifier_status TEXT NOT NULL,
    queue_status TEXT NOT NULL,
    confidence TEXT,
    error TEXT,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE reviews (
    id TEXT PRIMARY KEY,
    extraction_id TEXT NOT NULL REFERENCES extractions(id),
    reviewer TEXT NOT NULL,
    decision TEXT NOT NULL,
    edited_verifier_status TEXT,
    note TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
-- Newest extraction per item with its newest decision: the review queue as SQL.
CREATE VIEW queue AS
SELECT e.item_id, e.id AS extraction_id, e.queue_status, e.verifier_status,
       (SELECT r.decision FROM reviews r WHERE r.extraction_id = e.id
        ORDER BY r.decided_at DESC LIMIT 1) AS decision
FROM extractions e
-- RecordStore reads IDs in ascending order and the review page keeps the first tie.
WHERE e.id = (SELECT e2.id FROM extractions e2 WHERE e2.item_id = e.item_id
              ORDER BY e2.created_at DESC, e2.id ASC LIMIT 1);
CREATE VIEW item_current AS
SELECT i.*,
       COALESCE(
           (SELECT e.to_table FROM item_events e WHERE e.item_id = i.id
            ORDER BY e.run_id DESC LIMIT 1),
           i.table_name) AS current_table
FROM items i;
"""


def rebuild(records: RecordStore, db_path: Path) -> sqlite3.Connection:
    """Rebuild in one transaction; failures preserve the previous cache.

    Returns an open connection on success. The caller is responsible for closing it.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        with conn:
            # executescript commits any pending transaction first, so BEGIN must be
            # inside the script. Schema changes and record inserts then roll back together.
            conn.executescript(
                """
                BEGIN IMMEDIATE;
                DROP VIEW IF EXISTS queue;
                DROP VIEW IF EXISTS item_current;
                DROP TABLE IF EXISTS reviews;
                DROP TABLE IF EXISTS extractions;
                DROP TABLE IF EXISTS documents;
                DROP TABLE IF EXISTS item_events;
                DROP TABLE IF EXISTS runs;
                DROP TABLE IF EXISTS items;
                """
                + SCHEMA
            )
            conn.executemany(
                "INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        i.id,
                        i.item_key,
                        i.source_id,
                        i.table,
                        i.title,
                        i.row_date_literal,
                        json.dumps(i.doc_urls),
                        i.first_seen_run,
                        int(i.seeded),
                    )
                    for i in records.iter(Item)
                ],
            )
            conn.executemany(
                "INSERT INTO item_events VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (e.id, e.item_id, e.run_id, e.event, e.from_table, e.to_table)
                    for e in records.iter(ItemEvent)
                ],
            )
            conn.executemany(
                "INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        d.id,
                        d.item_id,
                        d.url,
                        d.fetched_at.isoformat(),
                        d.content_hash,
                        d.text,
                        d.text_len,
                        int(d.markup_lost),
                        int(d.no_text),
                    )
                    for d in records.iter(Document)
                ],
            )
            # The SQL queue uses the review page's status. The payload keeps the raw record.
            briefs: dict[str, list[Brief]] = {}
            for brief in records.iter(Brief):
                briefs.setdefault(brief.extraction_id, []).append(brief)
            conn.executemany(
                "INSERT INTO extractions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        e.id,
                        e.item_id,
                        e.model_id,
                        e.effort,
                        e.prompt_version,
                        e.schema_version,
                        e.input_hash,
                        e.verifier_status,
                        effective_status(e, briefs.get(e.id, [])),
                        e.confidence,
                        e.error,
                        e.input_tokens,
                        e.output_tokens,
                        e.created_at.isoformat(),
                        e.model_dump_json(),
                    )
                    for e in records.iter(Extraction)
                ],
            )
            conn.executemany(
                "INSERT INTO reviews VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        r.id,
                        r.extraction_id,
                        r.reviewer,
                        r.decision,
                        r.edited_verifier_status,
                        r.note,
                        r.decided_at.isoformat(),
                        r.model_dump_json(),
                    )
                    for r in records.iter(Review)
                ],
            )
            conn.executemany(
                "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        r.id,
                        r.started_at.isoformat(),
                        r.finished_at.isoformat(),
                        int(r.seed),
                        r.status,
                        r.model_dump_json(),
                    )
                    for r in records.iter(Run)
                ],
            )
    except BaseException:
        conn.close()
        raise
    return conn
