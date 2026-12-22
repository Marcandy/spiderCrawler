"""Exercise the checkout shell steps without contacting GitHub."""

import subprocess
from pathlib import Path

import pytest
import yaml


@pytest.mark.parametrize(
    ("workflow", "job"), [("weekly", "run"), ("weekly", "notify"), ("pages", "build")]
)
@pytest.mark.parametrize("status", [0, 2, 128])
def test_data_branch_checkout(tmp_path, workflow, job, status):
    path = Path(__file__).parents[1] / ".github/workflows" / f"{workflow}.yml"
    steps = yaml.safe_load(path.read_text())["jobs"][job]["steps"]
    script = next(s["run"] for s in steps if "data branch" in s.get("name", ""))
    mock = """
git() {
    echo "$*" >> git-log
    if [[ "$1" == ls-remote ]]; then return "EXIT_CODE"; fi
}
""".replace("EXIT_CODE", str(status))
    result = subprocess.run(["bash", "-e", "-c", mock + script], cwd=tmp_path)
    calls = (tmp_path / "git-log").read_text()
    if status == 0:
        assert result.returncode == 0 and "worktree add data-branch FETCH_HEAD" in calls
    elif status == 2 and job == "run":
        assert result.returncode == 0 and "--orphan" in calls
    else:
        assert result.returncode != 0
        assert "worktree add" not in calls and not (tmp_path / "data-branch").exists()
