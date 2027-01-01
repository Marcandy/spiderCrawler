"""Citation forms seen on the saved committee pages and in the saved PDFs."""

import pytest
from conftest import FIXTURES
from test_verifier import make, run

from spidercrawler.canonical import rule_ids
from spidercrawler.index_parser import parse_committee_page
from spidercrawler.pdf_text import extract_pdf_text
from spidercrawler.verifier import RowContext

CRIM = "Pa.R.Crim.P."
PLEAS = (
    "Proposed Amendment of Pa.R.Crim.P. 550 (Pleas of Guilty Before Magisterial District "
    "Judge in Court Cases) and 590 (Pleas and Plea Agreements)"
)


def crim(*numbers):
    return [f"{CRIM} {n}" for n in numbers]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (PLEAS, crim("550", "590")),  # a real title
        ("Proposed new rule 771 and comment revision to rule 471", crim("771", "471")),  # real
        ("Amendment to Rules 142, 1101; Suspend 42 Pa.C.S. 4127 (c)", crim("142", "1101")),  # real
        ("Rules 462(A), 1010(B)(1) and 1030", crim("462", "1010", "1030")),
        ("Rules 600 (see Rule 590) and 700", crim("600", "590")),  # 700 is unread, as before
        ("Rule 790, 18 Pa.C.S. § 9122", crim("790")),
        ("Rule 600 and 42 Pa. C.S. § 9543", crim("600")),
        ("Rule 632, 53 Pa.B. 1234", crim("632")),
        ("Rule 632, 600 A.2d 12", crim("632")),
        ("56 Pa.B. 1697 (March 28, 2026)", []),
        # Unchanged: sets named after the numbers' comma, and subdivisions on their own.
        (
            "Pa.R.Crim.P. 101, Pa.R.J.C.P. 101 & 1101",
            [f"{CRIM} 101", "Pa.R.J.C.P. 101", "Pa.R.J.C.P. 1101"],
        ),
        ("Rules 103 and 104 Pa.R.E. 101", [*crim("103", "104"), "Pa.R.E. 101"]),
        ("Rule 404(b)", crim("404")),
        ("Rule 1910.16-4 and 520.1-.19", crim("1910.16-4", "520.1-520.19")),
        ("rules of the court, 42 of them", []),
        ("Rule 404 (1) 2", crim("404")),
    ],
)
def test_forms(text, expected):
    assert rule_ids(text, CRIM) == expected


def test_saved_pdfs_cite_no_bulletin_page_as_a_rule():
    for name in ("rule632-ruletext", "rule702-publication-report"):
        text = extract_pdf_text((FIXTURES / "pdfs" / f"{name}.pdf").read_bytes()).text
        ids = rule_ids(text, CRIM)
        assert "Pa.B." in text and ids
        assert all(i.startswith("Pa.R.") for i in ids)


def test_every_id_in_a_saved_title_belongs_to_a_rule_set():
    for page in ("crim", "evidence"):
        html = (FIXTURES / "pages" / f"{page}.html").read_text(encoding="utf-8")
        for row in parse_committee_page(html, "https://www.pacourts.us/x").rows:
            for rule in rule_ids(row.title, CRIM):
                assert rule.startswith(("Pa.R.", "Pa.O.C.", "Pa.RulesCrim.Proc.")), row.title


def test_reviewer_is_told_when_a_rule_after_a_parenthesis_is_missing():
    row = RowContext("approved", PLEAS, "April 01, 2027", CRIM)
    (flag,) = [f for f in run(make(), row=row).flags if f.startswith("rule_ids_missing")]
    assert flag == "rule_ids_missing_from_title: Pa.R.Crim.P. 550, Pa.R.Crim.P. 590"
