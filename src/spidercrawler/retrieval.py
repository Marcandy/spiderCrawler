"""Lexical retrieval over the corpus: SQLite FTS5 with BM25 (docs/AGENTIC.md section 2).

No embeddings and no second vendor: this finds shared words, not shared meaning. The index
is a cache rebuilt from the records, in memory or beside `store.rebuild`; it is never
committed. Rule-id filters compare whole rule numbers on chunk metadata, never text, so
"Pa.R.Crim.P. 632" cannot match 6320 or 63. It does match a cited range that contains it.
"""

import re
import sqlite3
import threading
from dataclasses import dataclass
from typing import Protocol

from spidercrawler.canonical import rule_ids
from spidercrawler.config import Source
from spidercrawler.corpus import Chunk, build_chunks
from spidercrawler.records import Document, Item, ItemEvent, RecordStore

SCHEMA = """
CREATE TABLE chunks (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, item_id TEXT NOT NULL, document_id TEXT,
    source_id TEXT NOT NULL, table_name TEXT NOT NULL, row_date TEXT,
    first_seen_run TEXT NOT NULL, url TEXT, rule_ids TEXT NOT NULL, text TEXT NOT NULL
);
CREATE TABLE chunk_rules (chunk_id TEXT NOT NULL, rule_id TEXT NOT NULL);
CREATE INDEX chunk_rules_rule ON chunk_rules (rule_id);
CREATE VIRTUAL TABLE chunk_fts USING fts5(text, chunk_id UNINDEXED, tokenize = 'porter');
"""
_WORD = re.compile(r"\w+")
_SEP = "\x1f"


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float  # BM25, higher is better; 0.0 when only a filter was given


@dataclass(frozen=True)
class Link:
    item_id: str
    title: str
    reason: str  # why the two items are linked, in words a reviewer can check


class Retriever(Protocol):
    def search(
        self,
        query: str,
        k: int = 5,
        *,
        rule_ids: list[str] | None = None,
        kind: str | None = None,
        exclude_item: str | None = None,
        not_after_run: str | None = None,
        exact: bool = False,
    ) -> list[Hit]: ...


class Embedder(Protocol):
    """Left unimplemented on purpose: adding a vendor is a decision, and it should arrive
    with a comparison against the BM25 numbers."""

    def embed(self, texts: list[str]) -> list[list[float]]: ...


# Rule sets by letters alone, so a typed id matches whatever its case, spaces, and periods.
_PREFIX_BY_LETTERS = {
    re.sub(r"[^a-z]", "", prefix.lower()): prefix
    for prefix in (
        "Pa.R.Crim.P.",
        "Pa.R.A.P.",
        "Pa.R.Civ.P.",
        "Pa.R.E.",
        "Pa.R.J.C.P.",
        "Pa.R.O.C.P.",
        "Pa.R.J.A.",
        "Pa.R.Civ.P.M.D.J.",
    )
}
_TYPED_ID = re.compile(r"([A-Za-z.\s]*?)\s*(\d[\d.\s-]*)(?:\([\w().]*\))?")


def canonical_rule_filter(value: str, default_prefix: str = "Pa.R.Crim.P.") -> str:
    """'632', 'rule 632(A)', or 'pa.r.crim.p. 632' -> 'Pa.R.Crim.P. 632'."""
    value = value.strip()
    if typed := _TYPED_ID.fullmatch(value):
        letters = re.sub(r"[^a-z]", "", typed[1].lower())
        prefix = default_prefix if letters in ("", "rule", "rules") else None
        if prefix := prefix or _PREFIX_BY_LETTERS.get(letters):
            value = f"{prefix} {typed[2]}"
    found = rule_ids(value, default_prefix)
    return found[0] if found else value


def _span(rule: str) -> tuple[str, tuple[int, ...], tuple[int, ...]] | None:
    """(rule set, first, last). Ends of unequal depth are one number: "1910.16-4" is a rule."""
    prefix, _, number = rule.rpartition(" ")
    first, dash, last = number.partition("-")
    try:
        start = tuple(int(n) for n in first.split("."))
        end = tuple(int(n) for n in last.split(".")) if dash else start
    except ValueError:
        return None
    if dash and (len(start) != len(end) or start[:-1] != end[:-1] or start >= end):
        return None
    return prefix, start, end


def overlaps(a: str, b: str) -> bool:
    """Do two canonical ids share a rule? "520.5" and "520.1-520.19" do."""
    if a == b:
        return True
    x, y = _span(a), _span(b)
    if x is None or y is None or x[0] != y[0] or x[1][:-1] != y[1][:-1]:
        return False
    return x[1] <= y[2] and y[1] <= x[2]


class FtsIndex:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    @classmethod
    def build(cls, chunks: list[Chunk], conn: sqlite3.Connection | None = None) -> "FtsIndex":
        conn = conn or sqlite3.connect(":memory:")
        with conn:
            conn.executescript(SCHEMA)
            conn.executemany(
                "INSERT INTO chunks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        c.id,
                        c.kind,
                        c.item_id,
                        c.document_id,
                        c.source_id,
                        c.table,
                        c.row_date,
                        c.first_seen_run,
                        c.url,
                        _SEP.join(c.rule_ids),
                        c.text,
                    )
                    for c in chunks
                ],
            )
            conn.executemany(
                "INSERT INTO chunk_rules VALUES (?, ?)",
                [(c.id, rule) for c in chunks for rule in c.rule_ids],
            )
            conn.executemany(
                "INSERT INTO chunk_fts (text, chunk_id) VALUES (?, ?)",
                [(c.text, c.id) for c in chunks],
            )
        return cls(conn)

    def _with_ranges(self, wanted: list[str]) -> list[str]:
        cited = [r for (r,) in self.conn.execute("SELECT DISTINCT rule_id FROM chunk_rules")]
        return [*wanted, *(c for c in cited if any(overlaps(c, w) for w in wanted if c != w))]

    def search(
        self,
        query: str,
        k: int = 5,
        *,
        rule_ids: list[str] | None = None,
        kind: str | None = None,
        exclude_item: str | None = None,
        not_after_run: str | None = None,
        exact: bool = False,
    ) -> list[Hit]:
        """Best chunks first. Ties break on chunk id, so the order is deterministic.

        A rule id also finds chunks that cite it inside a range, unless `exact`."""
        if rule_ids and not exact:
            rule_ids = self._with_ranges(rule_ids)
        # Each word is quoted, so nothing in the query is read as FTS5 syntax.
        words = " OR ".join(f'"{w}"' for w in _WORD.findall(query))
        where, params = [], []
        if words:
            sql = (
                "SELECT c.*, -bm25(chunk_fts) AS score FROM chunk_fts "
                "JOIN chunks c ON c.id = chunk_fts.chunk_id WHERE chunk_fts MATCH ?"
            )
            params.append(words)
        elif rule_ids:
            sql = "SELECT c.*, 0.0 AS score FROM chunks c WHERE 1"
        else:
            return []
        if rule_ids:
            marks = ", ".join("?" * len(rule_ids))
            where.append(f"c.id IN (SELECT chunk_id FROM chunk_rules WHERE rule_id IN ({marks}))")
            params += rule_ids
        for column, value, op in (
            ("c.kind", kind, "="),
            ("c.item_id", exclude_item, "!="),
            ("c.first_seen_run", not_after_run, "<="),
        ):
            if value is not None:
                where.append(f"{column} {op} ?")
                params.append(value)
        sql += "".join(f" AND {w}" for w in where) + " ORDER BY score DESC, c.id LIMIT ?"
        rows = self.conn.execute(sql, [*params, max(1, min(k, 50))]).fetchall()
        return [
            Hit(Chunk(*row[:9], tuple(filter(None, row[9].split(_SEP))), row[10]), row[11])
            for row in rows
        ]


def open_index(records: RecordStore, sources: list[Source]) -> FtsIndex:
    """An in-memory index built from the records. The corpus is small; this takes moments."""
    return FtsIndex.build(build_chunks(records, sources))


class IndexCache:
    """One index for a long-lived process (the review page, the MCP server), rebuilt when a
    record it is built from is added. Records are append-only, so file counts show that.

    Safe across threads: the web server answers requests from a pool, so the connection is
    shared (sqlite3 is serialized) and rebuilds take a lock.
    """

    _KINDS = (Item, ItemEvent, Document)

    def __init__(self, records: RecordStore, sources: list[Source]) -> None:
        self.records, self.sources = records, sources
        self._lock = threading.Lock()
        self._key: tuple[int, ...] | None = None
        self._index: FtsIndex | None = None

    def _counts(self) -> tuple[int, ...]:
        return tuple(
            sum(1 for _ in (self.records.root / kind.kind).glob("*.json")) for kind in self._KINDS
        )

    def get(self) -> FtsIndex:
        with self._lock:
            key = self._counts()
            if self._index is None or key != self._key:
                conn = sqlite3.connect(":memory:", check_same_thread=False)
                self._index = FtsIndex.build(build_chunks(self.records, self.sources), conn)
                self._key = key
            return self._index


def _prefix(item: Item, sources: list[Source]) -> str:
    return next((s.rule_prefix for s in sources if s.id == item.source_id), "Pa.R.Crim.P.")


def related_items(
    item: Item, index: Retriever, items: dict[str, Item], sources: list[Source], limit: int = 5
) -> list[Link]:
    """Items seen no later than this one that touch the same rules, then similar titles.

    Deterministic: exact rule-id matches first, then BM25 on the title for what is left.
    Every link says why it was made.
    """
    links: dict[str, Link] = {}
    scope = {"exclude_item": item.id, "not_after_run": item.first_seen_run}
    wanted = rule_ids(item.title, _prefix(item, sources))
    if wanted:
        # Exact ids before ranges. In each, ranked by the title's words first, then any chunk
        # the words missed.
        hits = [
            hit
            for exact in (True, False)
            for words in (item.title, "")
            for hit in index.search(words, 50, rule_ids=wanted, exact=exact, **scope)
        ]
        for hit in hits:
            cited = hit.chunk.rule_ids
            shared = ", ".join(r for r in wanted if r in cited)
            ranges = ", ".join(c for c in cited if any(overlaps(c, w) for w in wanted))
            if hit.chunk.item_id in items:
                links.setdefault(
                    hit.chunk.item_id,
                    Link(
                        hit.chunk.item_id,
                        items[hit.chunk.item_id].title,
                        f"same rule id: {shared}" if shared else f"overlapping rules: {ranges}",
                    ),
                )
    for hit in index.search(item.title, 50, kind="title", **scope):
        if hit.chunk.item_id in items:
            links.setdefault(
                hit.chunk.item_id,
                Link(
                    hit.chunk.item_id,
                    items[hit.chunk.item_id].title,
                    f"title match, score {hit.score:.2f}",
                ),
            )
    return list(links.values())[:limit]


def related_context(item: Item, index: Retriever, sources: list[Source], n: int) -> list[Chunk]:
    """Up to `n` chunks of other items' source documents about the same rules.

    Document chunks only: never a title, and never a model output (none is ever indexed).
    """
    wanted = rule_ids(item.title, _prefix(item, sources))
    if not wanted or n <= 0:
        return []
    hits = index.search(
        item.title,
        n,
        rule_ids=wanted,
        kind="document",
        exclude_item=item.id,
        not_after_run=item.first_seen_run,
    )
    return [h.chunk for h in hits]
