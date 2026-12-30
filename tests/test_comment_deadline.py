"""The digest shows the comment deadline of an approved proposal that is still open."""

import json

import pytest
from test_digest import T0, review, setup

from spidercrawler.digest import build
from spidercrawler.records import Item, ItemEvent, RecordStore


def page(tmp_path, table="proposed", date="December 30, 2026", move_to=None, decision="approve"):
    source, ext = setup(tmp_path / "source")
    store = RecordStore(tmp_path / "data")
    (item,) = source.iter(Item)
    store.write(item.model_copy(update={"table": table, "row_date_literal": date}))
    store.write(ext)
    if move_to:
        store.write(
            ItemEvent(
                id="event-1",
                item_id=item.id,
                run_id="run-2",
                event="table_moved",
                from_table=table,
                to_table=move_to,
            )
        )
    review(store, ext, decision)
    build(store, tmp_path / "out", T0)
    return (tmp_path / "out" / "index.html").read_text(encoding="utf-8")


def test_an_open_proposal_shows_its_deadline(tmp_path):
    html = page(tmp_path)
    assert "Deadline when first listed: December 30, 2026." in html
    assert "Check the committee page for changes." in html


@pytest.mark.parametrize(
    "case",
    [
        {"table": "approved"},  # the column is an effective date there
        {"table": "prior_proposed"},
        {"move_to": "prior_proposed"},
        {"move_to": "approved"},
        {"table": "prior_proposed", "move_to": "proposed"},  # the recorded date is the old one
        {"date": None},
        {"decision": "reject"},
    ],
)
def test_no_deadline_is_shown(tmp_path, case):
    html = page(tmp_path, **case)
    assert "Open for public comment" not in html and "December 30" not in html


def test_website_text_is_escaped(tmp_path):
    html = page(tmp_path, date="<b>soon</b>")
    assert "&lt;b&gt;soon&lt;/b&gt;" in html and "<b>soon" not in html


def test_digest_json_keeps_its_fields(tmp_path):
    page(tmp_path)
    (entry,) = json.loads((tmp_path / "out" / "digest.json").read_text())["entries"]
    assert not [k for k in entry if "deadline" in k or "comment" in k]
