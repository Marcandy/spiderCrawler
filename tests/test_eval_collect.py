"""Exercise collection status with local records and no HTTP client."""

from test_eval_data import setup
from typer.testing import CliRunner

from spidercrawler import cli
from spidercrawler.records import Document


def test_incomplete_collection_and_retry(tmp_path, monkeypatch):
    store, item = setup(tmp_path)
    store.write(item.model_copy(update={"id": "synthetic-second", "item_key": "/second.pdf"}))
    monkeypatch.setattr(cli, "Fetcher", lambda config: None)
    monkeypatch.setattr("spidercrawler.pipeline.fetch_documents", lambda *a, **kw: 0)
    root = tmp_path / "items"
    args = [
        "eval-collect",
        item.id,
        "synthetic-second",
        "--data-dir",
        str(store.root),
        "--eval-dir",
        str(root),
    ]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 1 and "exported 1/2" in result.output
    assert (root / "dev" / item.id / "gold.json").exists()
    (doc,) = store.iter(Document)
    store.write(doc.model_copy(update={"id": "doc-second", "item_id": "synthetic-second"}))
    retry = CliRunner().invoke(cli.app, args)
    assert retry.exit_code == 0 and "exported 2/2" in retry.output


def test_empty_collection_plan(tmp_path):
    plan = tmp_path / "plan.json"
    plan.write_text(
        '{"seed":1,"known_items":0,"splits":{"dev":{"items":[],"injections":[]}},"shortfalls":[]}'
    )
    result = CliRunner().invoke(
        cli.app, ["eval-collect", "--plan", str(plan), "--eval-dir", str(tmp_path)]
    )
    assert result.exit_code == 2 and "no items" in result.output
