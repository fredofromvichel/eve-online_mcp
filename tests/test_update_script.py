"""Tests für deploy/update.sh mit Stub-Programmen für docker und curl (kein echtes Docker/GitHub)."""

from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "update.sh"

DOCKER_STUB = """#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
case "$*" in
  "compose ps -q eve-mcp") echo "cid123" ;;
  inspect*) echo "${STUB_HEALTH:-healthy}" ;;
  "image inspect eve-mcp:latest") exit "${STUB_NO_IMAGE:-0}" ;;
  "compose build"*) exit "${STUB_BUILD_FAIL:-0}" ;;
esac
exit 0
"""

CURL_STUB = """#!/usr/bin/env bash
echo "curl $*" >> "$STUB_LOG"
printf '%s' "${STUB_CI_JSON:-{\\"total_count\\": 1, \\"workflow_runs\\": []}}"
"""

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
}


@dataclass
class Setup:
    work: Path
    upstream: Path
    log: Path
    env: dict[str, str]

    def git(self, repo: Path, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=self.env
        ).stdout.strip()

    def push_new_commit(self, path: str = "neu.txt") -> str:
        target = self.upstream / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("neu\n")
        self.git(self.upstream, "add", path)
        self.git(self.upstream, "commit", "-q", "-m", "neuer Stand")
        self.git(self.upstream, "push", "-q", "origin", "main")
        return self.git(self.upstream, "rev-parse", "HEAD")

    def run(self, *args: str, **extra_env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env={**self.env, **extra_env},
            timeout=60,
        )

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name, body in (("docker", DOCKER_STUB), ("curl", CURL_STUB)):
        stub = stubs / name
        stub.write_text(body)
        stub.chmod(0o755)
    env = {
        **os.environ,
        **GIT_ENV,
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(tmp_path / "calls.log"),
        "GITHUB_API": "https://api.github.test",
        "GITHUB_REPO": "example/eve-mcp",
        "HEALTH_TIMEOUT": "3",
        "HEALTH_INTERVAL": "0",
        "LOCK_FILE": str(tmp_path / "update.lock"),
    }
    remote, work, upstream = tmp_path / "remote.git", tmp_path / "work", tmp_path / "upstream"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True, env=env)
    subprocess.run(["git", "clone", "-q", str(remote), str(upstream)], check=True, env=env)
    s = Setup(work, upstream, tmp_path / "calls.log", {**env, "REPO_DIR": str(work)})
    s.git(upstream, "checkout", "-q", "-b", "main")
    (upstream / "README.md").write_text("start\n")
    s.git(upstream, "add", "README.md")
    s.git(upstream, "commit", "-q", "-m", "start")
    s.git(upstream, "push", "-q", "origin", "main")
    subprocess.run(["git", "clone", "-q", str(remote), str(work)], check=True, env=env)
    return s


def test_no_new_commit_no_build(setup: Setup) -> None:
    result = setup.run()
    assert result.returncode == 0, result.stderr
    assert not any("compose build" in c for c in setup.calls())
    assert not any(c.startswith("curl") for c in setup.calls())


def test_new_commit_ci_not_green_skips(setup: Setup) -> None:
    old = setup.git(setup.work, "rev-parse", "HEAD")
    new = setup.push_new_commit()
    result = setup.run(STUB_CI_JSON='{"total_count": 0, "workflow_runs": []}')
    assert result.returncode == 0, result.stderr
    assert setup.git(setup.work, "rev-parse", "HEAD") == old
    curl = next(c for c in setup.calls() if c.startswith("curl"))
    assert f"head_sha={new}" in curl
    assert "/repos/example/eve-mcp/actions/workflows/ci.yml/runs" in curl
    assert "status=success" in curl
    assert not any("compose build" in c for c in setup.calls())


def test_new_commit_ci_green_deploys(setup: Setup) -> None:
    new = setup.push_new_commit()
    result = setup.run()
    assert result.returncode == 0, result.stderr
    assert setup.git(setup.work, "rev-parse", "HEAD") == new
    calls = setup.calls()
    assert "docker tag eve-mcp:latest eve-mcp:previous" in calls
    assert "docker compose build" in calls
    assert "docker compose up -d" in calls
    assert "docker image prune -f" in calls
    assert calls.index("docker tag eve-mcp:latest eve-mcp:previous") < calls.index("docker compose build")


@pytest.mark.parametrize("path", ["docker-compose.yml", "deploy/update.sh"])
def test_deploy_changes_need_manual_approval(setup: Setup, path: str) -> None:
    """update.sh läuft als root: Änderungen an Compose oder deploy/ nie unbeaufsichtigt übernehmen."""
    old = setup.git(setup.work, "rev-parse", "HEAD")
    setup.push_new_commit(path)
    result = setup.run()
    assert result.returncode == 1
    assert "manuell" in result.stdout + result.stderr
    assert path in result.stdout + result.stderr
    assert setup.git(setup.work, "rev-parse", "HEAD") == old
    assert not any("compose build" in c for c in setup.calls())


def test_weekly_rebuild_continues_while_deploy_change_waits(setup: Setup) -> None:
    old = setup.git(setup.work, "rev-parse", "HEAD")
    setup.push_new_commit("docker-compose.yml")
    result = setup.run("--rebuild")
    assert result.returncode == 1
    assert setup.git(setup.work, "rev-parse", "HEAD") == old
    assert "docker compose build --pull --no-cache" in setup.calls()


def test_deploy_changes_allowed_explicitly(setup: Setup) -> None:
    new = setup.push_new_commit("docker-compose.yml")
    result = setup.run(ALLOW_DEPLOY_CHANGES="1")
    assert result.returncode == 0, result.stderr
    assert setup.git(setup.work, "rev-parse", "HEAD") == new
    assert "docker compose build" in setup.calls()


def test_unhealthy_rolls_back(setup: Setup) -> None:
    old = setup.git(setup.work, "rev-parse", "HEAD")
    setup.push_new_commit()
    result = setup.run(STUB_HEALTH="unhealthy")
    assert result.returncode != 0
    assert setup.git(setup.work, "rev-parse", "HEAD") == old
    calls = setup.calls()
    assert "docker tag eve-mcp:previous eve-mcp:latest" in calls
    assert "docker compose up -d --no-build" in calls
    assert "docker image prune -f" not in calls


def test_health_timeout_rolls_back(setup: Setup) -> None:
    setup.push_new_commit()
    result = setup.run(STUB_HEALTH="starting", HEALTH_TIMEOUT="1", HEALTH_INTERVAL="1")
    assert result.returncode != 0
    assert "docker tag eve-mcp:previous eve-mcp:latest" in setup.calls()


def test_build_failure_resets_git_and_keeps_container(setup: Setup) -> None:
    old = setup.git(setup.work, "rev-parse", "HEAD")
    setup.push_new_commit()
    result = setup.run(STUB_BUILD_FAIL="1")
    assert result.returncode != 0
    assert setup.git(setup.work, "rev-parse", "HEAD") == old
    assert not any(c.startswith("docker compose up") for c in setup.calls())


def test_rebuild_uses_pull_no_cache(setup: Setup) -> None:
    result = setup.run("--rebuild")
    assert result.returncode == 0, result.stderr
    calls = setup.calls()
    assert "docker compose build --pull --no-cache" in calls
    assert "docker compose up -d" in calls


def test_first_deploy_without_previous_image(setup: Setup) -> None:
    setup.push_new_commit()
    result = setup.run(STUB_NO_IMAGE="1")
    assert result.returncode == 0, result.stderr
    assert not any(c.startswith("docker tag") for c in setup.calls())


def test_concurrent_run_is_skipped(setup: Setup) -> None:
    locker = subprocess.Popen(["flock", setup.env["LOCK_FILE"], "sleep", "10"])
    try:
        time.sleep(0.5)
        result = setup.run("--rebuild")
    finally:
        locker.kill()
        locker.wait()
    assert result.returncode == 0
    assert "läuft bereits" in result.stdout
    assert not any("compose build" in c for c in setup.calls())


def test_log_has_timestamps_and_no_token(setup: Setup) -> None:
    result = setup.run(GITHUB_TOKEN="ghp_geheim")
    lines = [line for line in result.stdout.splitlines() if line]
    assert lines
    assert all(line[:4].isdigit() and "T" in line[:20] for line in lines)
    assert "ghp_geheim" not in result.stdout + result.stderr
