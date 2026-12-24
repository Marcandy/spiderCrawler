"""An earlier record must never stand in for a missing weekly run."""

import subprocess
from pathlib import Path

import pytest
import yaml


@pytest.mark.parametrize("has_new", [False, True])
def test_summary_requires_a_new_record(tmp_path, has_new):
    path = Path(__file__).parents[1] / ".github/workflows/weekly.yml"
    steps = yaml.safe_load(path.read_text())["jobs"]["run"]["steps"]
    script = next(s["run"] for s in steps if s.get("name") == "Job summary")
    data = tmp_path / "data-branch"
    folder = data / "data/runs"
    folder.mkdir(parents=True)
    (folder / "old.json").write_text("{}")
    subprocess.run(["git", "init", "-q"], cwd=data, check=True)
    subprocess.run(["git", "add", "data"], cwd=data, check=True)
    if has_new:
        (folder / "new.json").write_text("{}")
    script = 'GITHUB_STEP_SUMMARY=summary\nuv() { echo "pipeline summary"; }\n' + script
    subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, check=True)
    body = (tmp_path / "summary").read_text()
    assert ("pipeline summary" in body) == has_new
    if not has_new:
        assert "No new run" in body
