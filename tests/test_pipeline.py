"""End to end through the pipeline with a mock network: no real requests."""

from types import SimpleNamespace

import httpx
import pytest
from conftest import (
    FIXTURES,
    with_moved_pdfs,
    with_new_proposed_row,
    with_renamed_heading,
    without_last_rows,
)
from typer.testing import CliRunner

from spidercrawler.cli import app
from spidercrawler.config import Config
from spidercrawler.fetcher import Fetcher
from spidercrawler.pipeline import run_pipeline
from spidercrawler.records import Document, Extraction, Item, RecordStore, Run
from spidercrawler.schema import ChangeSummary, Claim

BASE = "https://www.pacourts.us/courts/supreme-court/committees/rules-committees/"
CRIM = BASE + "criminal-procedural-rules-committee"
EVID = BASE + "committee-on-rules-of-evidence"
NEW_PDF = "https://www.pacourts.us/Storage/media/pdfs/20261101/120000-proposed-rule-999.pdf"
RULE632 = (FIXTURES / "pdfs" / "rule632-ruletext.pdf").read_bytes()


def make_config(cap=30):
    return Config.model_validate(
        {
            "base_url": BASE,
            "contact_email": "maintainer@example.org",
            "limits": {"min_delay_seconds": 5, "max_requests_per_run": cap},
            "sources": [
                {
                    "id": "crim",
                    "name": "Criminal",
                    "slug": "criminal-procedural-rules-committee",
                    "role": "focus",
                },
                {
                    "id": "evidence",
                    "name": "Evidence",
                    "slug": "committee-on-rules-of-evidence",
                    "role": "context",
                },
            ],
        }
    )


class Site:
    """A fake pacourts.us. Unknown URLs (including robots.txt) return 404."""

    def __init__(self, crim_html, evidence_html):
        self.pages = {CRIM: crim_html, EVID: evidence_html}
        self.pdfs = {NEW_PDF: RULE632}
        self.etags: dict[str, str] = {}
        self.requests: list[str] = []

    def handler(self, request):
        url = str(request.url)
        self.requests.append(url)
        if url in self.pages:
            etag = self.etags.get(url)
            if etag and request.headers.get("if-none-match") == etag:
                return httpx.Response(304)
            headers = {"content-type": "text/html"} | ({"etag": etag} if etag else {})
            return httpx.Response(200, text=self.pages[url], headers=headers)
        if url in self.pdfs:
            return httpx.Response(
                200, content=self.pdfs[url], headers={"content-type": "application/pdf"}
            )
        return httpx.Response(404)


def run(site, store, seed=False, cap=30, seed_only=None, llm=None, config=None):
    config = config or make_config(cap)
    client = httpx.Client(transport=httpx.MockTransport(site.handler))
    fetcher = Fetcher(config, client=client, sleep=lambda s: None)
    return run_pipeline(config, store, fetcher, seed=seed, seed_only=seed_only, llm=llm)


@pytest.fixture
def site(crim_html, evidence_html):
    return Site(crim_html, evidence_html)


def test_seed_run_records_items_without_fetching_documents(tmp_path, site):
    store = RecordStore(tmp_path)
    result = run(site, store, seed=True)
    assert result.status == "ok"
    assert result.sources_checked == 2
    # Evidence has 29 rows, 28 distinct PDFs; 4 are joint packages the criminal page lists.
    assert result.items_found == 117 + 24
    assert sum(i.source_id == "evidence" for i in store.iter(Item)) == 24
    assert result.documents_fetched == 0
    assert all(i.seeded for i in store.iter(Item))
    assert not any(".pdf" in u for u in site.requests)


def test_new_item_after_seed_gets_its_document_with_markup(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    site.pages[CRIM] = with_new_proposed_row(site.pages[CRIM])
    result = run(site, store)
    assert result.status == "ok"
    assert result.items_found == 1
    assert result.documents_fetched == 1
    (doc,) = list(store.iter(Document))
    assert doc.url == NEW_PDF
    assert "{+Persons reporting for jury service+}" in doc.text
    assert not doc.markup_lost


def test_unchanged_page_is_not_reparsed(tmp_path, site):
    store = RecordStore(tmp_path)
    site.etags[CRIM] = '"v1"'
    run(site, store, seed=True)
    result = run(site, store)
    assert result.status == "ok" and result.items_found == 0
    assert store.latest_run().page_validators["crim"].etag == '"v1"'


def test_broken_source_fails_run_without_items(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    site.pages[CRIM] = with_renamed_heading(with_new_proposed_row(site.pages[CRIM]))
    result = run(site, store)
    assert result.status == "failed"
    assert result.sources_broken == ["crim"]
    assert result.items_found == 0
    assert any("missing table: approved" in e for e in result.errors)


def test_runs_in_the_same_second_do_not_collide(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    run(site, store)
    assert len(list(store.iter(Run))) == 2


def test_one_failing_source_does_not_stop_the_others(tmp_path, site):
    del site.pages[EVID]  # 404 on a context source: others continue, run still ok
    result = run(site, RecordStore(tmp_path), seed=True)
    assert result.status == "ok"
    assert result.sources_checked == 1
    assert result.items_found == 117
    assert any(e.startswith("evidence:") and "404" in e for e in result.errors)


def test_unreachable_focus_source_fails_the_run(tmp_path, site):
    del site.pages[CRIM]
    result = run(site, RecordStore(tmp_path), seed=True)
    assert result.status == "failed"
    assert result.sources_checked == 1
    assert result.items_found == 28  # the evidence page lists one PDF twice
    assert any(e.startswith("crim:") and "404" in e for e in result.errors)


def test_request_cap_stops_cleanly_and_documents_wait(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    site.pages[CRIM] = with_new_proposed_row(site.pages[CRIM])
    # robots + crim + evidence = 3 requests; no room for the PDF.
    result = run(site, store, cap=3)
    assert result.items_found == 1 and result.documents_fetched == 0
    assert any("request cap" in e for e in result.errors)
    # Next run has room: the waiting document is fetched.
    assert run(site, store).documents_fetched == 1


def test_a_crash_mid_run_still_writes_a_failed_run_and_its_trace(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    site.pages[CRIM] = with_new_proposed_row(site.pages[CRIM])
    handler = site.handler

    def broken(request):
        if str(request.url) == NEW_PDF:
            raise RuntimeError("a bug of ours, not a fetch error")
        return handler(request)

    site.handler = broken
    with pytest.raises(RuntimeError):
        run(site, store)
    crashed = store.latest_run()
    assert crashed.status == "failed" and crashed.items_found == 1
    assert crashed.errors[-1] == "run stopped: RuntimeError"
    events = (tmp_path / "traces" / f"{crashed.id}.jsonl").read_text()
    assert '"outcome": "error:RuntimeError"' in events and "a bug of ours" not in events
    # The next run picks up where the crash left off.
    site.handler = handler
    assert run(site, store).documents_fetched == 1


def test_cli_refuses_without_contact_email(tmp_path, monkeypatch):
    monkeypatch.delenv("SPIDERCRAWLER_CONTACT_EMAIL", raising=False)
    sources = FIXTURES.parent.parent / "sources.yaml"
    result = CliRunner().invoke(app, ["run", "--config", str(sources), "--data-dir", str(tmp_path)])
    assert result.exit_code == 2
    assert "contact email" in result.output


def test_total_outage_fails_the_run(tmp_path, site):
    site.pages.clear()
    result = run(site, RecordStore(tmp_path), seed=True)
    assert result.sources_checked == 0
    assert result.status == "failed"


def count(store, record_type):
    return len(list(store.iter(record_type)))


def test_moved_pdfs_trip_flood_guard_and_record_nothing(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    items_before = count(store, Item)
    site.pages[CRIM] = with_moved_pdfs(site.pages[CRIM])
    result = run(site, store)
    assert result.status == "failed"
    assert result.sources_broken == ["crim"]
    assert result.items_found == 0
    assert count(store, Item) == items_before  # stop and record nothing
    assert any("flood: 117 new items" in e for e in result.errors)
    assert result.rows_seen["crim"] == 117  # baseline kept from the last good run


def test_seed_run_accepts_a_page_that_tripped_a_guard(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    site.pages[CRIM] = with_moved_pdfs(site.pages[CRIM])
    assert run(site, store).status == "failed"
    accepted = run(site, store, seed=True)
    assert accepted.status == "ok" and accepted.items_found == 117
    after = run(site, store)
    assert after.status == "ok" and after.items_found == 0


def test_partial_page_trips_drop_guard(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    site.pages[CRIM] = without_last_rows(site.pages[CRIM], 80)
    result = run(site, store)
    assert result.status == "failed"
    assert any("drop: 37 rows, last good run saw 117" in e for e in result.errors)


def test_first_unseeded_run_is_refused_not_flooded(tmp_path, site):
    result = run(site, RecordStore(tmp_path))
    assert result.status == "failed"
    assert result.items_found == 0
    assert count(RecordStore(tmp_path), Item) == 0


def test_seeding_one_source_does_not_swallow_new_items_elsewhere(tmp_path, site, evidence_html):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    site.pages[CRIM] = with_moved_pdfs(site.pages[CRIM])  # flood on crim
    site.pages[EVID] = with_new_proposed_row(evidence_html)  # genuinely new item on evidence
    result = run(site, store, seed=True, seed_only=frozenset({"crim"}))
    assert result.status == "ok"
    new_evidence = [
        i for i in store.iter(Item) if i.first_seen_run == result.id and i.source_id == "evidence"
    ]
    assert [i.seeded for i in new_evidence] == [False]  # still eligible for extraction


def test_cli_source_requires_seed_and_a_known_id(tmp_path, monkeypatch):
    monkeypatch.setenv("SPIDERCRAWLER_CONTACT_EMAIL", "maintainer@example.org")
    sources = FIXTURES.parent.parent / "sources.yaml"
    base = ["run", "--config", str(sources), "--data-dir", str(tmp_path)]
    assert CliRunner().invoke(app, [*base, "--source", "crim"]).exit_code == 2
    assert CliRunner().invoke(app, [*base, "--seed", "--source", "nope"]).exit_code == 2


# -- extraction ---------------------------------------------------------------------


class FakeLLM:
    """Stands in for anthropic.Anthropic(); counts calls, never touches the network."""

    def __init__(self):
        self.calls = 0
        self.messages = self

    def parse(self, **kwargs):
        self.calls += 1
        summary = ChangeSummary(
            is_substantive=True,
            stage="proposed",
            summary="Rule 632 would refer to persons reporting for jury service and to subdivision (h).",
            rule_ids=["Rule 632"],
            effective_date_text=None,
            affected_parties=[],
            expungement_relevance="no",
            confidence="high",
            abstain_reason=None,
            claims=[
                Claim(
                    field="summary",
                    value="v",
                    evidence_quote="Persons reporting for jury service shall complete and verify the standard",
                ),
                Claim(
                    field="rule_ids",
                    value="v",
                    evidence_quote="Rule 632. Juror Information Questionnaire.",
                ),
            ],
        )
        return SimpleNamespace(
            stop_reason="end_turn",
            stop_details=None,
            parsed_output=summary,
            usage=SimpleNamespace(input_tokens=5000, output_tokens=700),
        )


def test_new_item_is_extracted_verified_and_routed(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    site.pages[CRIM] = with_new_proposed_row(site.pages[CRIM])
    llm = FakeLLM()
    result = run(site, store, llm=llm)
    assert llm.calls == 1 and result.extractions_made == 1
    assert result.tokens_used == 5700
    (ext,) = list(store.iter(Extraction))
    assert ext.model_id == "claude-sonnet-5-5" and ext.prompt_version.startswith("extract_v1:")
    # Quotes are real; the page title names Rule 999, which the output lacks -> flagged.
    assert ext.verifier_status == "pass_flagged"
    assert any("Pa.R.Crim.P. 999" in f for f in ext.flags)
    assert ext.queue_status == "needs_attention"
    # Re-running does not pay twice for the same input.
    assert run(site, store, llm=llm).extractions_made == 0 and llm.calls == 1


def test_seeded_items_are_never_extracted(tmp_path, site):
    llm = FakeLLM()
    run(site, RecordStore(tmp_path), seed=True, llm=llm)
    assert llm.calls == 0


def test_budget_stops_extraction_and_items_wait(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    site.pages[CRIM] = with_new_proposed_row(site.pages[CRIM])
    config = make_config()
    config = config.model_copy(
        update={"limits": config.limits.model_copy(update={"max_extractions_per_run": 0})}
    )
    llm = FakeLLM()
    result = run(site, store, llm=llm, config=config)
    assert llm.calls == 0 and any("extraction cap" in e for e in result.errors)
    assert run(site, store, llm=llm).extractions_made == 1  # next run picks it up


def test_without_llm_client_extraction_is_skipped_and_logged(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    result = run(site, store)
    assert any(e.startswith("extraction skipped: no LLM client") for e in result.errors)
    assert result.status == "ok"


def test_summary_command_reports_latest_run(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    out = CliRunner().invoke(app, ["summary", "--data-dir", str(tmp_path)]).output
    assert "**ok**" in out and "| New items | 141 |" in out and "extraction skipped" in out
    assert (
        CliRunner()
        .invoke(app, ["summary", "--data-dir", str(tmp_path / "empty")])
        .output.startswith("No runs")
    )


def test_cap_before_focus_is_not_a_successful_check(tmp_path, site):
    config = make_config(cap=2)
    config.sources.reverse()
    store = RecordStore(tmp_path)
    result = run(site, store, seed=True, config=config)
    assert result.sources_checked == 1 and CRIM not in site.requests
    assert result.status == "failed"
    assert any("crim" in e and "request cap" in e for e in result.errors)
    assert run(site, store, seed=True).status == "ok"


@pytest.mark.parametrize("cap", [2, 30])
def test_missing_targeted_context_fails(tmp_path, site, cap):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    del site.pages[EVID]
    result = run(site, store, seed=True, seed_only=frozenset({"evidence"}), cap=cap)
    assert result.sources_checked == 1
    assert result.status == "failed"
    assert any("evidence" in error for error in result.errors)


def test_cap_after_focus_can_defer_context(tmp_path, site):
    result = run(site, RecordStore(tmp_path), seed=True, cap=2)
    assert result.sources_checked == 1 and result.status == "ok"


def test_cap_must_cover_every_focus_source(tmp_path, site):
    config = make_config(cap=2)
    config.sources[1] = config.sources[1].model_copy(update={"role": "focus"})
    assert run(site, RecordStore(tmp_path), seed=True, config=config).status == "failed"


def test_full_reseed_defers_pending_extractions(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    site.pages[CRIM] = with_new_proposed_row(site.pages[CRIM])
    assert run(site, store).documents_fetched == 1
    llm = FakeLLM()
    seeded = run(site, store, seed=True, llm=llm)
    assert llm.calls == seeded.extractions_made == seeded.tokens_used == 0
    assert not list(store.iter(Extraction))
    assert run(site, store, llm=llm).extractions_made == llm.calls == 1


def test_targeted_seed_keeps_unrelated_focus_work(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    site.pages[CRIM] = with_new_proposed_row(site.pages[CRIM])
    llm = FakeLLM()
    result = run(site, store, seed=True, seed_only=frozenset({"evidence"}), llm=llm)
    assert result.extractions_made == llm.calls == 1


@pytest.mark.parametrize("bad", ["https://[broken/", "https://example.org:bad/"])
def test_bad_committee_link_isolated(tmp_path, site, bad):
    store = RecordStore(tmp_path)
    site.pages[CRIM] = site.pages[CRIM].replace(
        'href="/Storage/media/pdfs/20260917/185751-', f'href="{bad}'
    )
    site.etags[CRIM] = '"bad"'
    result = run(site, store, seed=True)
    assert result.status == "failed" and result.sources_broken == ["crim"]
    assert CRIM in site.requests and EVID in site.requests
    assert "crim" not in result.page_validators
    assert {item.source_id for item in store.iter(Item)} == {"evidence"}


def test_pdf_shared_by_two_items_does_not_stop_the_run(tmp_path, site):
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    other_pdf = NEW_PDF.replace("999", "998")
    site.pdfs[other_pdf] = RULE632
    for name, url in (("a", NEW_PDF), ("b", NEW_PDF), ("c", other_pdf)):
        store.write(
            Item(
                id=f"item-{name}",
                item_key=f"/{name}.pdf",
                source_id="crim",
                table="proposed",
                title=f"Synthetic {name}",
                row_date_literal=None,
                doc_urls=[url],
                first_seen_run=f"run-{name}",
                seeded=False,
            )
        )
    result = run(site, store, llm=FakeLLM())
    assert result.status == "ok"
    assert [e for e in result.errors if "item-b" in e] == [
        f"item-b: PDF already recorded for another item: {NEW_PDF}"
    ]
    # The items around it still get their own document and extraction; nothing is shared.
    assert {(d.item_id, d.url) for d in store.iter(Document)} == {
        ("item-a", NEW_PDF),
        ("item-c", other_pdf),
    }
    assert {e.item_id for e in store.iter(Extraction)} == {"item-a", "item-c"}
    # The next run reports the waiting item again and does not repeat finished work.
    llm = FakeLLM()
    again = run(site, store, llm=llm)
    assert again.status == "ok" and llm.calls == 0
    assert any("item-b" in e for e in again.errors)
