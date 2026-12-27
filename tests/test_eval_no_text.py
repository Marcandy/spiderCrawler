"""A scanned PDF has no text to label or to score, so it must not become an eval item."""

import pytest
from test_eval_data import T0, URL, setup

from spidercrawler.eval_data import export_item, load_items
from spidercrawler.records import Document


def export(store, item, root):
    return export_item(store, item, "dev", root, "Pa.R.Crim.P.", "approved")


def add_second_pdf(store, item, **flags):
    url = URL.replace("a.pdf", "b.pdf")
    text = "" if flags.get("no_text") else "SYNTHETIC second document."
    doc = {"markup_lost": False, "no_text": False} | flags
    store.write(
        Document(
            id="doc-2",
            item_id=item.id,
            url=url,
            fetched_at=T0,
            content_hash="h2",
            text=text,
            text_len=len(text),
            **doc,
        )
    )
    return item.model_copy(update={"doc_urls": [URL, url]})


def test_a_scanned_pdf_is_refused_and_named_and_nothing_is_written(tmp_path):
    store, item = setup(tmp_path)
    item = add_second_pdf(store, item, no_text=True)  # as in the pipeline, one is enough
    root = tmp_path / "items"
    with pytest.raises(ValueError, match=r"scanned PDF without text.*b\.pdf"):
        export(store, item, root)
    assert not root.exists()


def test_a_document_with_lost_markup_is_still_exported(tmp_path):
    store, item = setup(tmp_path)
    item = add_second_pdf(store, item, markup_lost=True)
    export(store, item, tmp_path / "items")
    (exported,) = load_items(tmp_path / "items")
    assert exported.input_text.endswith("SYNTHETIC second document.")
