"""`make data-push` against real local repositories: no network, no GitHub."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

MAKEFILE = Path(__file__).parents[1] / "Makefile"
ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    **{f"GIT_{who}_NAME": "Synthetic" for who in ("AUTHOR", "COMMITTER")},
    **{f"GIT_{who}_EMAIL": "synthetic@example.org" for who in ("AUTHOR", "COMMITTER")},
}


def sh(cwd, *args):
    result = subprocess.run(args, cwd=cwd, env=ENV, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def commit_file(repo, name):
    path = repo / "data" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}\n")
    sh(repo, "git", "add", "data")
    sh(repo, "git", "commit", "-qm", name)


@pytest.fixture
def repos(tmp_path):
    """A bare origin with a `data` branch, the maintainer's checkout, and the weekly job's."""
    origin, weekly, local = tmp_path / "origin.git", tmp_path / "weekly", tmp_path / "local"
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "data", str(origin))
    sh(tmp_path, "git", "init", "-q", "-b", "data", str(weekly))
    sh(weekly, "git", "remote", "add", "origin", str(origin))
    commit_file(weekly, "runs/run-1.json")
    sh(weekly, "git", "push", "-q", "origin", "data")
    local.mkdir()
    shutil.copy(MAKEFILE, local / "Makefile")
    sh(local, "git", "clone", "-q", str(origin), "data-branch")
    return origin, weekly, local


def write_review(local, name):
    folder = local / "data-branch" / "data" / "reviews"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("{}\n")


def on_origin(origin):
    return set(sh(origin, "git", "ls-tree", "-r", "--name-only", "data").split())


def test_reviews_reach_origin_after_the_weekly_run_pushed_first(repos):
    origin, weekly, local = repos
    write_review(local, "rev-1.json")
    commit_file(weekly, "runs/run-2.json")
    sh(weekly, "git", "push", "-q", "origin", "data")
    sh(local, "make", "data-push")
    assert on_origin(origin) == {
        "data/runs/run-1.json",
        "data/runs/run-2.json",
        "data/reviews/rev-1.json",
    }


def test_decisions_committed_by_a_failed_push_go_out_on_retry(repos):
    origin, _, local = repos
    write_review(local, "rev-1.json")
    hidden = origin.with_name("offline.git")
    origin.rename(hidden)
    failed = subprocess.run(["make", "data-push"], cwd=local, env=ENV, capture_output=True)
    assert failed.returncode != 0
    hidden.rename(origin)
    sh(local, "make", "data-push")
    assert "data/reviews/rev-1.json" in on_origin(origin)
    sh(local, "make", "data-push")  # nothing new is not an error
