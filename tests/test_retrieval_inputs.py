"""Synthetic link records should never silently change the reported score."""

import pytest
from test_retrieval import add_item, link
from typer.testing import CliRunner

from spidercrawler import eval_links
from spidercrawler.cli import app
from spidercrawler.records import RecordStore


@pytest.mark.parametrize("problem", ["duplicate", "missing adoption", "missing proposal"])
def test_invalid_retrieval_input_preserves_report(tmp_path, problem, monkeypatch):
    store = RecordStore(tmp_path / "data")
    adopted = add_item(store, "synthetic-a", "Synthetic adoption", "approved")
    proposal = add_item(store, "synthetic-p", "Synthetic proposal")
    pair = link(
        "missing" if problem == "missing adoption" else adopted.id,
        "missing" if problem == "missing proposal" else proposal.id,
    )
    links = tmp_path / "links"
    links.mkdir()
    (links / "one.json").touch()
    if problem == "duplicate":
        (links / "two.json").touch()
    monkeypatch.setattr(eval_links.LinkLabel, "model_validate_json", lambda raw: pair)
    report = tmp_path / "retrieval.md"
    report.write_text("previous")
    args = ["--data-dir", str(store.root), "--links-dir", str(links)]
    result = CliRunner().invoke(app, ["eval-retrieval", *args, "--reports-dir", str(tmp_path)])
    assert result.exit_code == 2 and problem.split()[0] in result.output
    assert report.read_text() == "previous"
    if problem == "duplicate":
        assert CliRunner().invoke(app, ["eval-link", *args]).exit_code == 2
