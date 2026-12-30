"""The review page puts each claim beside its quote and marks the place in the source."""

import re
from html import unescape

import pytest
from test_review_app import blocked_output, post, setup
from test_verifier import Q_SUMMARY, SOURCE, claim, make

from spidercrawler.normalize import for_matching, normalize
from spidercrawler.quote_places import fold, locate


def marked(page):
    return [unescape(m) for m in re.findall(r"<mark>(.*?)</mark>", page, re.DOTALL)]


def shown_source(page):
    body = page.split('<pre class="source">')[1].split("</pre>")[0]
    return unescape(re.sub(r"</?(mark|a)\b[^>]*>", "", body))


def quote(text):
    return [{"field": "summary", "value": "v", "evidence_quote": text}]


def test_page_links_each_quote_to_its_place_in_the_source(tmp_path):
    _, ext, client = setup(tmp_path)
    page = client.get(f"/extraction/{ext.id}").text
    before_form = page.split("<form")[0]
    assert "Claims and their quotes (the model&#39;s output)" in before_form
    assert Q_SUMMARY in before_form
    # The first quote spans change markup and a line break; the mark covers the stored text.
    assert "Persons reporting for jury service+} shall\ncomplete and verify the standard" in marked(
        page
    )
    for number in (1, 2, 3):
        assert f'href="#quote-{number}"' in page and f'id="quote-{number}"' in page
    assert shown_source(page) == SOURCE


def test_a_quote_that_is_not_in_the_source_is_named_and_not_marked(tmp_path):
    _, ext, client = setup(tmp_path, output=blocked_output())
    page = client.get(f"/extraction/{ext.id}").text
    assert page.count("not found in the source text") == 1
    assert 'id="quote-1"' not in page and 'id="quote-2"' in page


def test_claims_follow_a_saved_edit(tmp_path):
    _, ext, client = setup(tmp_path)
    edited = make(claims=[claim("summary", Q_SUMMARY, "typed by the reviewer"), *make().claims[1:]])
    assert post(client, ext, decision="edit", edited_json=edited.model_dump_json()).status_code == (
        303
    )
    before_form = client.get(f"/extraction/{ext.id}").text.split("<form")[0]
    assert "your saved edit" in before_form and "typed by the reviewer" in before_form


def test_website_text_stays_text_inside_a_mark(tmp_path):
    hostile = SOURCE + "\nSee <script>alert('x')</script> for the complete text of the rule."
    output = make().model_dump(mode="json")
    output["claims"][0]["evidence_quote"] = (
        "<script>alert('x')</script> for the complete text of the"
    )
    _, ext, client = setup(tmp_path, output=output, text=hostile)
    page = client.get(f"/extraction/{ext.id}").text
    assert "<script>" not in page
    assert "<script>alert('x')</script> for the complete text of the" in marked(page)


@pytest.mark.parametrize(
    "text",
    [
        SOURCE,
        "Non-violent{+ offenders - or non-{+violent+} ones +}\n\nSTRASSE  a-b-c {+-+} x",
        "- starts with a dash, ends with one -",
        "Straße ﬁle “quoted” — dash",
        "",
    ],
)
def test_fold_agrees_with_the_verifiers_matching(text):
    text = normalize(text)
    folded = fold(text)
    assert folded is not None and folded[0] == for_matching(text)
    assert len(folded[0]) == len(folded[1])


def test_text_that_cannot_be_mapped_is_not_marked():
    source = "The court ( h) amends “this” rule"  # never stored like this: not normalized
    (found,), segments = locate(quote("court (h) amends"), source)
    assert found.anchor is None and found.places == 1
    assert "".join(s.text for s in segments) == source
    assert not any(s.marked for s in segments)


def test_overlapping_and_repeated_quotes():
    source = "one two three four. one two"
    claims = quote("one two") + quote("two three four") + quote("one two")
    found, segments = locate(claims, source)
    assert [c.places for c in found] == [2, 1, 2]
    assert "".join(s.text for s in segments) == source
    assert "".join(s.text for s in segments if s.marked) == "one two three four"
    assert segments[0].anchors == ("quote-1", "quote-3")
