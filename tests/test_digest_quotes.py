"""The public entry shows the approved quotes, so a reader can check a summary."""

import json
import re

from test_digest import T0, review, setup
from test_verifier import Q_DATE, Q_RULE, Q_SUMMARY, claim, make

from spidercrawler.digest import build


def page(store, tmp_path):
    build(store, tmp_path / "site", T0)
    return (tmp_path / "site" / "index.html").read_text()


def quotes(html):
    return re.findall(r"<li>([^<]*): <q>([^<]*)</q></li>", html)


def test_approved_entry_lists_its_quotes_by_field(tmp_path):
    store, ext = setup(tmp_path)
    review(store, ext, "approve")
    assert quotes(page(store, tmp_path)) == [
        ("Summary", Q_SUMMARY),
        ("Rules", Q_RULE),
        ("Effective date", Q_DATE),
    ]


def test_nothing_is_quoted_before_a_person_decides_or_after_a_rejection(tmp_path):
    store, ext = setup(tmp_path)
    assert Q_SUMMARY not in page(store, tmp_path)
    review(store, ext, "reject")
    assert Q_SUMMARY not in page(store, tmp_path)


def test_a_saved_edit_shows_the_reviewers_quotes_not_the_models(tmp_path):
    store, ext = setup(tmp_path)
    better = "complete and verify the standard, confidential juror information questionnaire"
    edited = make(
        claims=[
            claim("summary", better),
            claim("rule_ids", Q_RULE),
            claim("effective_date", Q_DATE),
        ]
    ).model_dump(mode="json")
    review(store, ext, "edit", edited=edited)
    shown = quotes(page(store, tmp_path))
    assert ("Summary", better) in shown and ("Summary", Q_SUMMARY) not in shown


def test_quote_from_deleted_text_is_labeled_and_markup_is_dropped(tmp_path):
    store, ext = setup(tmp_path)
    removed = "questionnaire [required by paragraph (H) of this rule,]"
    added = "{+Persons reporting for jury service+} shall complete and verify the standard"
    edited = make(
        claims=[
            claim("summary", removed),
            claim("summary", added),
            claim("rule_ids", Q_RULE),
            claim("effective_date", Q_DATE),
        ]
    ).model_dump(mode="json")
    review(store, ext, "edit", edited=edited)
    shown = quotes(page(store, tmp_path))
    assert ("Summary (from text being removed)", removed) in shown
    assert ("Summary", Q_SUMMARY) in shown  # the same words without {+ +}


def test_quotes_are_escaped_and_digest_json_keeps_its_fields(tmp_path):
    store, ext = setup(tmp_path)
    review(store, ext, "approve")
    (path,) = (store.root / "extractions").glob("*.json")
    record = json.loads(path.read_text())
    record["output"]["claims"][0]["evidence_quote"] = "<img src=x onerror=alert(1)>"
    path.write_text(json.dumps(record))  # a hostile source document, already approved
    html = page(store, tmp_path)
    assert "&lt;img src=x onerror=alert(1)&gt;" in html and "<img" not in html
    (entry,) = json.loads((tmp_path / "site" / "digest.json").read_text())["entries"]
    assert not {"claims", "quotes"} & set(entry)
