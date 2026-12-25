"""Run the issue update decision with stub commands and no GitHub writes."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml


@pytest.mark.parametrize(
    ("notice", "ids", "code", "actions"),
    [
        ("pending", "", 1, []),
        ("", "12", 1, []),
        ("pending", "", 0, ["label create", "issue create"]),
        ("pending", "12 15", 0, ["issue edit 12"]),
        ("", "12 15", 0, ["issue close 12", "issue close 15"]),
        ("", "", 0, []),
    ],
)
def test_notice_lookup(tmp_path, notice, ids, code, actions):
    path = Path(__file__).parents[1] / ".github/workflows/weekly.yml"
    script = yaml.safe_load(path.read_text())["jobs"]["notify"]["steps"][-1]["run"]
    mock = """
uv() { printf '%s' "$notice"; }
gh() {
    if [[ "$1 $2" == "issue list" ]]; then
        for id in $ids; do echo "$id"; done
        return "$code"
    fi
    echo "$*" >> writes
}
"""
    (tmp_path / "writes").touch()
    result = subprocess.run(
        ["bash", "-e", "-c", mock + script],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "notice": notice, "ids": ids, "code": str(code)},
    )
    assert (result.returncode == 0) == (code == 0)
    writes = (tmp_path / "writes").read_text().splitlines()
    assert len(writes) == len(actions)
    assert all(line.startswith(action) for line, action in zip(writes, actions, strict=True))


def test_only_managed_notices_are_selected():
    import json
    import shutil

    from spidercrawler.notice import MARKER

    if not shutil.which("jq"):
        pytest.skip("jq is available on the Linux CI runner")
    path = Path(__file__).parents[1] / ".github/workflows/weekly.yml"
    script = yaml.safe_load(path.read_text())["jobs"]["notify"]["steps"][-1]["run"]
    query = script.split("--jq '", 1)[1].split("'", 1)[0]
    issues = [
        {"number": 12, "body": MARKER + "\nPending"},
        {"number": 1, "body": None},
        {"number": 2, "body": "quoted " + MARKER},
        {"number": 3, "body": MARKER + "\r\nOlder"},
        {"number": 4, "body": MARKER + " extra"},
    ]
    result = subprocess.check_output(["jq", "-r", query], input=json.dumps(issues), text=True)
    assert result.splitlines() == ["3", "12"]
