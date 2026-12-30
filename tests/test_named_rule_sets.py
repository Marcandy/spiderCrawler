"""Citations that name the rule set in words, as court orders and older titles do."""

import pytest
from test_verifier import ROW, make

from spidercrawler.canonical import canonicalize, rule_ids
from spidercrawler.verifier import RowContext, verify

CRIM = "Pa.R.Crim.P."


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Real titles from the saved criminal committee page.
        (
            "Approve the revisions of the comments to Rules of Criminal Procedure 430, 455, and 456",
            ["Pa.R.Crim.P. 430", "Pa.R.Crim.P. 455", "Pa.R.Crim.P. 456"],
        ),
        ("Adoption of new Rule of Criminal Procedure 911", ["Pa.R.Crim.P. 911"]),
        (
            "Adoption of Rules of Criminal Procedure 490 and 790 and rescind Rule 722",
            ["Pa.R.Crim.P. 490", "Pa.R.Crim.P. 790", "Pa.R.Crim.P. 722"],
        ),
        (
            "Rescission of Pa.R.Civ.P. 101-104, 106-108, & 127-153",
            ["Pa.R.Civ.P. 101-104", "Pa.R.Civ.P. 106-108", "Pa.R.Civ.P. 127-153"],
        ),
        # Other forms.
        ("Pennsylvania Rule of\nCriminal Procedure No. 632", ["Pa.R.Crim.P. 632"]),
        ("a proposal to amend Rule of Evidence 803.1", ["Pa.R.E. 803.1"]),
        ("Pennsylvania's Rules of Evidence 803 and 804", ["Pa.R.E. 803", "Pa.R.E. 804"]),
        ("Pennsylvania Rule of Juvenile Court Procedure 1120", ["Pa.R.J.C.P. 1120"]),
    ],
)
def test_named_sets_are_read(text, expected):
    assert rule_ids(text, CRIM) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Federal Rule of Criminal Procedure 11",
        "the federal Rules of Evidence 803 and 804",
        "Fed. Rule of Evidence 803",
        "New Jersey Rule of Evidence 803",
        "Delaware's Rule of Evidence 803",
        "a local Rule of Criminal Procedure 5",
        "the county Rules of Judicial Administration 10",
        "the Rules of Criminal Procedure, effective in 60 days",
    ],
)
def test_other_courts_and_plain_mentions_are_not_read(text):
    assert rule_ids(text, CRIM) == []


def test_a_named_citation_is_not_reported_missing_from_the_title():
    source = "Pennsylvania Rule of Criminal Procedure 632 now refers to persons reporting for duty."
    base = make()
    claims = [c.model_copy(update={"evidence_quote": source[:-1]}) for c in base.claims[:2]]
    summary = make(
        rule_ids=["Pennsylvania Rule of Criminal Procedure 632"],
        claims=claims,
        effective_date_text=None,
    )
    canonical = canonicalize(summary, CRIM)
    assert canonical.rule_ids == ["Pa.R.Crim.P. 632"]
    row = RowContext(ROW.table, ROW.title, None, CRIM)
    assert verify(summary, canonical, source, row).status == "pass"


def test_a_wrong_named_citation_is_still_flagged():
    source = "Pennsylvania Rule of Criminal Procedure 633 now refers to persons reporting for duty."
    claims = [c.model_copy(update={"evidence_quote": source[:-1]}) for c in make().claims[:2]]
    summary = make(
        rule_ids=["Pennsylvania Rule of Criminal Procedure 633"],
        claims=claims,
        effective_date_text=None,
    )
    row = RowContext(ROW.table, ROW.title, None, CRIM)
    result = verify(summary, canonicalize(summary, CRIM), source, row)
    assert result.flags == ["rule_ids_missing_from_title: Pa.R.Crim.P. 632"]
