"""Edge-case tests for options/tools/check_isolation.sh using ephemeral git repos."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

SCRIPT_SRC = Path(__file__).resolve().parents[1] / "tools" / "check_isolation.sh"
GITIGNORE_SRC = Path(__file__).resolve().parents[1] / ".gitignore"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")

    (repo / "breakout_scanner").mkdir()
    (repo / "breakout_scanner" / "legacy.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "README.md").write_text("legacy\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial legacy commit")
    _git(repo, "tag", "main-pre-options", "main")

    _git(repo, "switch", "-c", "options-scanner")
    (repo / "options" / "tools").mkdir(parents=True)
    shutil.copy2(SCRIPT_SRC, repo / "options" / "tools" / "check_isolation.sh")
    shutil.copy2(GITIGNORE_SRC, repo / "options" / ".gitignore")
    (repo / "options" / "__init__.py").write_text("", encoding="utf-8")
    _git(repo, "add", "options/")
    _git(repo, "commit", "-m", "options: base commit")
    return repo


def _run_check(
    repo: Path, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("OPTIONS_DATA_DIR", None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", "options/tools/check_isolation.sh"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )


def test_clean_options_changes_and_runtime_var_pass(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "options" / "var").mkdir(parents=True)
    (repo / "options" / "var" / "ledger.sqlite").write_text("runtime", encoding="utf-8")

    result = _run_check(repo)
    assert result.returncode == 0, result.stderr + result.stdout


def test_custom_options_data_dir_excluded_from_isolation_check(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    runtime_dir = repo / "runtime_out"
    runtime_dir.mkdir()
    (runtime_dir / "ledger.sqlite").write_text("runtime", encoding="utf-8")

    result = _run_check(repo, extra_env={"OPTIONS_DATA_DIR": "runtime_out"})
    assert result.returncode == 0, result.stderr + result.stdout


def test_modified_existing_file_fails(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    legacy = repo / "breakout_scanner" / "legacy.py"
    legacy.write_text("VALUE = 2\n", encoding="utf-8")

    # Fails unstaged
    res_unstaged = _run_check(repo)
    assert res_unstaged.returncode != 0
    assert "breakout_scanner/legacy.py" in res_unstaged.stderr

    # Fails committed too
    _git(repo, "add", "breakout_scanner/legacy.py")
    _git(repo, "commit", "-m", "bad edit")
    res_committed = _run_check(repo)
    assert res_committed.returncode != 0
    assert "breakout_scanner/legacy.py" in res_committed.stderr


def test_new_untracked_file_outside_options_fails(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "stray.py").write_text("x = 1\n", encoding="utf-8")

    result = _run_check(repo)
    assert result.returncode != 0
    assert "stray.py" in result.stderr


def test_deleted_existing_file_fails(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "README.md").unlink()

    res_unstaged = _run_check(repo)
    assert res_unstaged.returncode != 0
    assert "README.md" in res_unstaged.stderr

    _git(repo, "add", "-u")
    _git(repo, "commit", "-m", "bad delete")
    res_committed = _run_check(repo)
    assert res_committed.returncode != 0
    assert "README.md" in res_committed.stderr


def test_renamed_existing_file_fails_even_when_moved_into_options(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "mv", "README.md", "options/README_moved.md")

    res_staged = _run_check(repo)
    assert res_staged.returncode != 0
    assert "README.md" in res_staged.stderr

    _git(repo, "commit", "-m", "bad rename")
    res_committed = _run_check(repo)
    assert res_committed.returncode != 0
    assert "README.md" in res_committed.stderr


def test_symlink_outside_or_inside_options_fails(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)

    # 1. Untracked symlink outside options/
    outer_link = repo / "link_outside"
    outer_link.symlink_to(repo / "README.md")
    res_outer = _run_check(repo)
    assert res_outer.returncode != 0
    assert "link_outside" in res_outer.stderr
    outer_link.unlink()

    # 2. Symlink inside options/ pointing outside options/
    inner_link = repo / "options" / "sneaky_link.py"
    inner_link.symlink_to(Path("../breakout_scanner/legacy.py"))
    res_inner = _run_check(repo)
    assert res_inner.returncode != 0
    assert "sneaky_link.py" in res_inner.stderr

    # 3. Committed symlink inside options/
    _git(repo, "add", "options/sneaky_link.py")
    _git(repo, "commit", "-m", "bad symlink")
    res_committed = _run_check(repo)
    assert res_committed.returncode != 0
    assert "sneaky_link.py" in res_committed.stderr


def test_running_on_main_branch_fails(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "switch", "main")
    shutil.copy2(SCRIPT_SRC, tmp_path / "check_isolation.sh")

    result = subprocess.run(
        ["bash", str(tmp_path / "check_isolation.sh")],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "main" in result.stderr
