"""After a table move the first date seen is a comment deadline, not an effective date."""

import json

import pytest
from conftest import with_new_proposed_row
from test_pipeline import CRIM, FakeLLM, make_config, run, site  # noqa: F401 (fixture)
from test_review_app import post, setup
from test_verifier import make

from spidercrawler.detector import load_known
from spidercrawler.eval_data import GoldItem, export_item
from spidercrawler.records import Extraction, Item, ItemEvent, RecordStore, Review


def first_seen(store, table, date):
    """Replace the shared synthetic item with one first seen in `table`."""
    item = next(store.iter(Item))
    store.path_for("items", item.id).unlink()
    item = item.model_copy(update={"table": table, "row_date_literal": date})
    store.write(item)
    return item


def move(store, item, to_table):
    store.write(
        ItemEvent(
            id=ItemEvent.make_id("run-2", item.id, to_table),
            item_id=item.id,
            run_id="run-2",
            event="table_moved",
            from_table=item.table,
            to_table=to_table,
        )
    )


def test_correct_edit_is_accepted_after_a_proposal_is_adopted(tmp_path):
    store, ext, client = setup(tmp_path)
    move(store, first_seen(store, "proposed", "January 15, 2027"), "approved")
    edit = json.dumps(make().model_dump(mode="json"))  # effective April 1, 2027, as in the source
    response = post(client, ext, decision="edit", edited_json=edit)
    assert response.status_code == 303, response.text
    assert next(store.iter(Review)).edited_output["effective_date_text"] == "April 1, 2027"
    assert "date column none" in client.get(f"/extraction/{ext.id}").text


def test_wrong_date_on_an_item_that_did_not_move_is_still_refused(tmp_path):
    store, ext, client = setup(tmp_path)
    first_seen(store, "approved", "January 15, 2027")
    edit = json.dumps(make().model_dump(mode="json"))
    response = post(client, ext, decision="edit", edited_json=edit)
    assert response.status_code == 400 and "rule 8" in response.text


@pytest.mark.parametrize(
    ("first", "now", "kept"),
    [
        ("proposed", "prior_proposed", True),
        ("approved", "approved", True),
        ("proposed", "approved", False),
        ("approved", "prior_proposed", False),
    ],
)
def test_date_is_kept_only_while_it_means_the_same(tmp_path, first, now, kept):
    from spidercrawler.detector import row_date

    store, _, _ = setup(tmp_path)
    item = first_seen(store, first, "January 15, 2027")
    assert row_date(item, now) == ("January 15, 2027" if kept else None)


def test_extraction_after_the_move_is_flagged_for_a_person(tmp_path, site):  # noqa: F811
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    site.pages[CRIM] = with_new_proposed_row(site.pages[CRIM])
    run(site, store)  # found, not yet summarized
    item = next(i for i in store.iter(Item) if not i.seeded)
    assert item.row_date_literal  # or this test proves nothing
    llm = FakeLLM()
    sent = []
    parse = llm.parse
    llm.parse = lambda **kw: sent.append(kw["messages"][0]["content"]) or parse(**kw)
    site.pages[CRIM] = move_row_to_approved(site.pages[CRIM])
    run(site, store, llm=llm)
    assert load_known(store)[item.item_key].current_table == "approved"
    (ext,) = store.iter(Extraction)
    assert "page_date_unknown_after_move" in ext.flags
    assert ext.queue_status == "needs_attention"
    assert "table: approved" in sent[0] and item.row_date_literal not in sent[0].split("<source")[0]


def move_row_to_approved(html):
    start = html.rindex("<tr", 0, html.index("proposed-rule-999.pdf"))
    end = html.index("</tr>", start) + len("</tr>")
    row, rest = html[start:end], html[:start] + html[end:]
    head, sep, tail = rest.partition("<caption>Approved Rules</caption>")
    assert sep, "fixture markup changed"
    body = tail.index("<tbody>") + len("<tbody>")
    return head + sep + tail[:body] + row + tail[body:]


def test_eval_export_does_not_record_the_deadline_as_an_effective_date(tmp_path):
    store, _, _ = setup(tmp_path)
    item = first_seen(store, "proposed", "January 15, 2027")
    folder = export_item(store, item, "dev", tmp_path / "eval", "Pa.R.Crim.P.", "approved")
    gold = GoldItem.model_validate_json((folder / "gold.json").read_text())
    assert gold.row.date_literal is None and gold.labels is None
