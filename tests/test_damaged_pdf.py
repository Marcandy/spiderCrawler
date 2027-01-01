"""A PDF that opens but cannot be read must cost one document, never the whole run."""

import pytest
from conftest import FIXTURES, NEW_ROW, with_new_proposed_row
from test_pipeline import CRIM, NEW_PDF, FakeLLM, Site, run

from spidercrawler import pdf_text
from spidercrawler.pdf_text import PdfError, extract_pdf_text
from spidercrawler.records import Document, Extraction, Item, RecordStore, Run

GOOD = (FIXTURES / "pdfs" / "rule632-ruletext.pdf").read_bytes()


def path(url: str) -> str:
    return url.split("pacourts.us", 1)[1]


def damaged_pdf(content_filter: bytes = b"/NoSuchFilter", box: bytes = b"[0 0 612 792]") -> bytes:
    """Synthetic: the file opens and has one page, which cannot be read."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox " + box + b" /Contents 4 0 R >>",
        b"<< /Length 5 /Filter " + content_filter + b" >>\nstream\nxxxxx\nendstream",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 5\n0000000000 65535 f \n"
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer << /Size 5 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % start


@pytest.mark.parametrize(
    ("data", "what"),
    [
        (damaged_pdf(), "page 1"),  # its content cannot be decoded
        (damaged_pdf(box=b"[0 0]"), "the page list"),  # closing the file fails on this again
    ],
)
def test_unreadable_page_is_a_pdf_error_that_says_where(data, what):
    with pytest.raises(PdfError, match=rf"^cannot read {what}: \w+$"):
        extract_pdf_text(data)


def test_our_own_bugs_are_not_reported_as_a_damaged_pdf(monkeypatch):
    def bug(page):
        raise TypeError("our bug")

    monkeypatch.setattr(pdf_text, "_mark_page", bug)
    with pytest.raises(TypeError, match="our bug"):
        extract_pdf_text(GOOD)


def test_damaged_pdf_waits_and_the_rest_of_the_run_goes_on(tmp_path, crim_html, evidence_html):
    site, store = Site(crim_html, evidence_html), RecordStore(tmp_path)
    run(site, store, seed=True)
    # A second new item, listed after the damaged one, must still be summarized.
    other = NEW_PDF.replace(".pdf", "-second.pdf")
    row = NEW_ROW.replace(path(NEW_PDF), path(other))
    page = with_new_proposed_row(site.pages[CRIM])
    site.pages[CRIM] = page.replace(NEW_ROW, NEW_ROW.replace("</table>", "") + row)
    site.pdfs[other], site.pdfs[NEW_PDF] = GOOD, damaged_pdf()

    result = run(site, store, llm=FakeLLM())

    new = {u: i.id for i in store.iter(Item) if not i.seeded for u in i.doc_urls}
    assert set(new) == {NEW_PDF, other}
    assert result.status == "ok"
    assert [d.url for d in store.iter(Document)] == [other]
    assert [e.item_id for e in store.iter(Extraction)] == [new[other]]
    assert any(e.startswith(f"{new[NEW_PDF]}: cannot read page 1: ") for e in result.errors)

    # Once the court replaces the file, the waiting item is picked up.
    site.pdfs[NEW_PDF] = (FIXTURES / "pdfs" / "rule702-publication-report.pdf").read_bytes()
    assert run(site, store, llm=FakeLLM()).documents_fetched == 1
    assert {e.item_id for e in store.iter(Extraction)} == set(new.values())
    assert all(r.status == "ok" for r in store.iter(Run))
