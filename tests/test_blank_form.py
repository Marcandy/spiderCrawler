"""An item the model could not summarize: the page gives a form to fill in, and saves only
what a person completed."""

import json
from html import unescape

from test_digest import setup as digest_setup
from test_review_app import CONFIG, URL, post, setup
from test_verifier import ROW, SOURCE, make

from spidercrawler.digest import collect
from spidercrawler.extractor import CallResult, build_extraction
from spidercrawler.records import Review
from spidercrawler.review_app import BLANK_OUTPUT
from spidercrawler.schema import ChangeSummary, Claim


def failed(store, text=SOURCE):
    ext = build_extraction(
        "item-1",
        text,
        CallResult(None, "refusal", 1, 1),
        model="claude-sonnet-5-5",
        effort="medium",
        prompt_version="other",
        row=ROW,
        rule_prefix="Pa.R.Crim.P.",
        document_flags=[],
    )
    store.write(ext)
    return ext


def box(page):
    return unescape(page.split("<textarea")[1].split(">", 1)[1].split("</textarea>")[0])


def test_the_form_names_every_field_and_fills_in_none(tmp_path):
    store, _, client = setup(tmp_path)
    ext = failed(store)
    page = client.get(f"/extraction/{ext.id}").text
    form = json.loads(box(page))
    assert set(form) == set(ChangeSummary.model_fields)
    assert set(form["claims"][0]) == set(Claim.model_fields)
    assert not any(v for k, v in form.items() if k != "claims")
    assert not any(form["claims"][0].values())
    help_text = page.split('class="by-hand"')[1].split("</div>")[0]
    schema = ChangeSummary.model_json_schema()
    choices = [
        *schema["properties"]["stage"]["enum"],
        *schema["properties"]["expungement_relevance"]["enum"],
        *schema["properties"]["confidence"]["enum"],
        *schema["$defs"]["Claim"]["properties"]["field"]["enum"],
    ]
    assert [c for c in choices if c not in help_text] == []


def test_an_unfilled_form_is_refused(tmp_path):
    store, _, client = setup(tmp_path)
    ext = failed(store)
    response = post(client, ext, decision="edit", edited_json=json.dumps(BLANK_OUTPUT))
    assert response.status_code == 400 and "stage" in response.text
    assert list(store.iter(Review)) == []


def test_a_completed_form_is_saved_and_published(tmp_path):
    from fastapi.testclient import TestClient

    from spidercrawler.review_app import create_app

    store, _ = digest_setup(tmp_path)
    ext = failed(store)
    client = TestClient(create_app(store, CONFIG))
    form = json.loads(box(client.get(f"/extraction/{ext.id}").text))
    form.update(make().model_dump(mode="json"))
    assert post(client, ext, decision="edit", edited_json=json.dumps(form)).status_code == 303
    (entry,) = collect(store)
    assert entry.extraction.id == ext.id and entry.output == form


def test_a_source_without_text_does_not_ask_for_a_summary(tmp_path):
    store, _, client = setup(tmp_path, text=" ")
    ext = failed(store, text=" ")
    page = client.get(f"/extraction/{ext.id}").text
    assert "cannot be saved" in page and "fill in the form" not in page


def test_an_item_with_output_is_unchanged(tmp_path):
    _, ext, client = setup(tmp_path)
    page = client.get(f"/extraction/{ext.id}").text
    assert json.loads(box(page)) == ext.output and 'class="by-hand"' not in page
    assert URL in page
