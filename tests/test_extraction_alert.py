"""A run whose model calls all fail must not look like a quiet week."""

import anthropic
import httpx
import pytest
from conftest import with_new_proposed_row
from test_pipeline import CRIM, FakeLLM, make_config, run, site  # noqa: F401 (fixture)
from typer.testing import CliRunner

from spidercrawler import cli
from spidercrawler.records import Item, RecordStore, Run


class FlakyLLM(FakeLLM):
    """Fails the first `failures` calls the way the SDK reports a rejected key."""

    def __init__(self, failures):
        super().__init__()
        self.failures = failures

    def parse(self, **kwargs):
        if self.calls < self.failures:
            self.calls += 1
            request = httpx.Request("POST", "https://api.example.invalid")
            raise anthropic.AuthenticationError(
                "synthetic: key rejected", response=httpx.Response(401, request=request), body=None
            )
        return super().parse(**kwargs)


@pytest.fixture
def weekly(tmp_path, site, monkeypatch):  # noqa: F811
    """`spidercrawler run` against the fake site and a given fake model."""
    store = RecordStore(tmp_path)
    run(site, store, seed=True)
    site.pages[CRIM] = with_new_proposed_row(site.pages[CRIM])
    monkeypatch.setattr(cli, "load_config", lambda path: make_config())
    monkeypatch.setattr(cli, "Fetcher", lambda config: None)

    def invoke(llm):
        monkeypatch.setattr(
            cli,
            "run_pipeline",
            lambda config, records, fetcher, **kw: run(site, records, llm=llm),
        )
        return store, CliRunner().invoke(cli.app, ["run", "--data-dir", str(tmp_path)])

    return invoke


def test_all_calls_failing_fails_the_job_but_not_the_check(weekly):
    store, result = weekly(FlakyLLM(failures=9))
    assert result.exit_code == 1 and "every model call failed" in result.output
    last = store.latest_run()
    assert last.status == "ok" and last.sources_checked == 2  # the pages were read
    assert len([i for i in store.iter(Item) if not i.seeded]) == 1  # and the item is kept
    _, retry = weekly(FakeLLM())
    assert retry.exit_code == 0 and store.latest_run().extractions_made == 1


def test_one_failure_among_successes_is_not_an_alert(weekly):
    store, _ = weekly(None)
    first = next(i for i in store.iter(Item) if not i.seeded)
    store.write(
        first.model_copy(update={"id": "item-second", "item_key": "/2.pdf", "doc_urls": []})
    )
    store, result = weekly(FlakyLLM(failures=1))
    last = store.latest_run()
    assert last.extractions_made == 1
    assert any("extraction call failed" in e for e in last.errors)
    assert result.exit_code == 0 and "every model call failed" not in result.output


def test_no_key_is_not_a_failed_call(weekly):
    store, result = weekly(None)
    assert result.exit_code == 0
    assert any(
        "no LLM client" in e for e in max(store.iter(Run), key=lambda r: r.started_at).errors
    )
