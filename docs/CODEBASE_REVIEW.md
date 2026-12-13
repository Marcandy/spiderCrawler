# Autonomous improvement plan

Reviewed against `a114e5e` (main). The pipeline already has offline tests, append-only
records, bounded model calls, and mandatory human review. The candidates below need no
new dependencies, model calls, record format changes, or product decisions. They are
ranked by confidence in the diagnosis and how independently they can be delivered.

| Rank | Issue and code evidence | Proposed work | Adversarial review and acceptance check |
|---|---|---|---|
| 1 | `store.rebuild` unlinks the cache before validating records, and does not close its connection on failure. Existing readers retain the old file after a successful rebuild. | Rebuild the existing database in a transaction; roll back schema and data on error and close failed connections. | File replacement can strand readers and conflict with journals. Test transactional rollback, schema failure, foreign-key failure, connection cleanup, and reader visibility in DELETE and WAL modes. |
| 2 | `review_app.decide_route` decodes the body without handling invalid UTF-8 and passes arbitrary token strings to `secrets.compare_digest`, which rejects non-ASCII strings. | Return controlled client errors for malformed forms and invalid tokens. | Error handling must not weaken CSRF checks or write a review. Test invalid UTF-8, non-ASCII tokens, missing tokens, and valid submissions. |
| 3 | `Review.make_id` uses an extraction and a timestamp; `utcnow` truncates to seconds. Two different decisions in one second collide, and the route does not handle `RecordConflictError`. | Report a conflict with a reload/retry instruction, preserving both the stored decision and the user's submitted edit. | Do not silently overwrite, retry a human decision automatically, or change the record ID format. Test same-second conflicting submissions and identical retries. |
| 4 | Review `context` constructs a URL-to-document dictionary from records sorted by filename, so document hash order chooses the version. | Select the newest fetched document per URL explicitly; retain the extraction input-hash check. | Newest text may differ from the extraction snapshot. The existing verifier must still refuse mismatched edits. Test two versions with reversed filename/time order and matching/mismatching input hashes. |
| 5 | The SQLite `queue` view exposes raw `queue_status`; the review app uses `effective_status` to include advisory brief escalation. | Derive effective status during cache rebuild using the existing router function, without changing source records. | Advisory briefs must only escalate. Test parity with the review app for blocked, attention, ready, incomplete, and superseded briefs. |

## Selected implementation: transactional cache rebuild

Only item 1 is implemented in this PR. Items 2–5 are follow-up candidates identified by
code inspection, not claims of completed fixes. One story per PR follows `CLAUDE.md`.

The rebuild starts `BEGIN IMMEDIATE` inside `executescript`, drops dependent views and
child tables before parent tables, then recreates and populates the existing schema.
SQLite commits only when the entire load succeeds. A failure rolls back the transaction
and closes the connection; a successful call still returns an open connection owned by
the caller. The JSON records and review/publication paths are unchanged.

### Residual risks

- A rebuild holds a SQLite write reservation while reading records. Concurrent writers
  can time out; a reader holding a transaction can delay commit in DELETE mode. Errors
  propagate, with the prior cache retained.
- Append-only files are read per record kind, not from a filesystem-wide snapshot. A
  concurrent record writer can require a later rebuild to include all new records.
- A failed first rebuild can leave an empty database file. A subsequent rebuild can
  populate it. Corrupt SQLite files are not repaired by this operation.
- The query cache and the separate retrieval index are not one transaction.

### Validation

Nine new test cases cover malformed JSON, foreign-key and schema failures, closed failed
connections, unchanged source files, concurrent reader visibility in DELETE and WAL
modes, and retry after a failed initial rebuild. Eight cases fail against the old
implementation. Existing record/cache tests also cover successful loads and repeated
rebuilds. Full-project checks passed: `make lint` and `make cov` (470 tests, 95.61% coverage).
Checks used the installed environment with `UV_NO_SYNC=1`; no live API calls were made.
