"""A published entry must not keep implying a table the committee has moved it out of."""

from datetime import timedelta

from test_digest import T0, review, setup

from spidercrawler.digest import build, collect
from spidercrawler.records import ItemEvent


def move(store, run_id, from_table, to_table):
    store.write(
        ItemEvent(
            id=ItemEvent.make_id(run_id, "item-1", to_table),
            item_id="item-1",
            run_id=run_id,
            event="table_moved",
            from_table=from_table,
            to_table=to_table,
        )
    )


def page(store, tmp_path):
    build(store, tmp_path / "site", T0 + timedelta(days=1))
    return (tmp_path / "site" / "index.html").read_text()


def test_published_entry_names_the_table_it_moved_to(tmp_path):
    store, ext = setup(tmp_path)
    review(store, ext, "approve")
    assert "The committee page now lists this" not in page(store, tmp_path)
    before = collect(store)[0].as_json()

    move(store, "run-2", "approved", "prior_proposed")
    html = page(store, tmp_path)
    assert "now lists this under “Prior Proposed Rules”" in html
    assert "first seen under “Approved Rules”" in html
    # What the reviewer approved, and the JSON built from it, are untouched.
    assert ext.output["summary"] in html and collect(store)[0].as_json() == before

    move(store, "run-3", "prior_proposed", "approved")  # back where it started
    assert "The committee page now lists this" not in page(store, tmp_path)


def test_a_move_does_not_publish_an_unreviewed_item(tmp_path):
    store, _ = setup(tmp_path)
    move(store, "run-2", "approved", "prior_proposed")
    assert "No approved items yet" in page(store, tmp_path)
