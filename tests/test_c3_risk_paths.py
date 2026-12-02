"""C3: risk never follows symlinks, confines paths, and redacts sensitive ignored files."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from speckfish import risk as R


def _repo(root: Path) -> Path:
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True)
    return root


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True)


def _ignored_env_repo(root: Path) -> Path:
    _repo(root)
    (root / ".gitignore").write_text(".env\n", encoding="utf-8")
    (root / ".env").write_text("AWS_SECRET_ACCESS_KEY=ENV-CANARY\n", encoding="utf-8")
    _git(root, "add", ".gitignore")
    _git(root, "commit", "-q", "-m", "ignore env")
    return root


def _symlink(target: Path, link: Path) -> None:
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available to this user")


def test_external_symlink_is_not_followed_and_is_redacted(tmp_path):
    repo = _repo(tmp_path / "repo")
    secret = tmp_path / "outside-secret.txt"
    secret.write_text("TOPSECRET-CANARY", encoding="utf-8")
    _symlink(secret, repo / "src" / "link.py")
    changes = R.diff_against(repo, None)
    assert changes is not None and "src/link.py" in changes
    assert "TOPSECRET-CANARY" not in changes["src/link.py"]["diff"]
    assert "symlink ->" in changes["src/link.py"]["diff"]
    assert R.classify_diff(changes).tier == R.SENSITIVE


def test_internal_symlink_is_still_not_followed(tmp_path):
    repo = _repo(tmp_path / "repo")
    (repo / "src" / "target.py").write_text("TOPSECRET-CANARY", encoding="utf-8")
    _symlink(repo / "src" / "target.py", repo / "src" / "alias.py")
    changes = R.diff_against(repo, None)
    assert changes is not None and "symlink ->" in changes["src/alias.py"]["diff"]
    assert "TOPSECRET-CANARY" not in changes["src/alias.py"]["diff"]


def test_ignored_env_is_tier_2_and_its_value_is_redacted(tmp_path):
    repo = _repo(tmp_path / "repo")
    (repo / ".gitignore").write_text(".env\n", encoding="utf-8")
    (repo / ".env").write_text("AWS_SECRET_ACCESS_KEY=ENV-CANARY\n", encoding="utf-8")
    changes = R.diff_against(repo, None)
    assert changes is not None and ".env" in changes
    assert "ENV-CANARY" not in changes[".env"]["diff"]
    assert "<contenido redactado>" in changes[".env"]["diff"]
    assert "sha256" in changes[".env"]["diff"]
    assert R.classify_diff(changes).tier == R.SENSITIVE


@pytest.mark.parametrize("name", [".env.example", ".env.sample", ".env.template", ".env.dist"])
def test_env_templates_are_not_secrets(name):
    assert R.path_reason(name) is None


def test_non_sensitive_ignored_files_do_not_enter_the_diff(tmp_path):
    repo = _repo(tmp_path / "repo")
    (repo / ".gitignore").write_text("build/\n", encoding="utf-8")
    (repo / "build").mkdir()
    (repo / "build" / "out.bin").write_bytes(b"noise")
    changes = R.diff_against(repo, None)
    assert changes is not None and "build/out.bin" not in changes


def test_stable_ignored_env_does_not_make_every_chunk_sensitive(tmp_path):
    repo = _ignored_env_repo(tmp_path / "repo")
    base = R.capture(repo)
    assert base is not None
    (repo / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    changes = R.diff_since(base)
    assert changes is not None and ".env" not in changes
    assert R.classify_diff(changes).tier == R.CODE


def test_modified_ignored_env_is_reported_and_redacted(tmp_path):
    repo = _ignored_env_repo(tmp_path / "repo")
    base = R.capture(repo)
    assert base is not None
    (repo / ".env").write_text("AWS_SECRET_ACCESS_KEY=NEW-CANARY\n", encoding="utf-8")
    changes = R.diff_since(base)
    assert changes is not None and ".env" in changes
    assert "NEW-CANARY" not in changes[".env"]["diff"]
    assert "<contenido redactado>" in changes[".env"]["diff"]
    assert R.classify_diff(changes).tier == R.SENSITIVE


def test_new_or_deleted_ignored_env_is_reported(tmp_path):
    repo = _repo(tmp_path / "repo")
    (repo / ".gitignore").write_text(".env\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "ignore env")
    base = R.capture(repo)
    assert base is not None
    (repo / ".env").write_text("AWS_SECRET_ACCESS_KEY=NEW-CANARY\n", encoding="utf-8")
    added = R.diff_since(base)
    assert added is not None and ".env" in added
    assert "NEW-CANARY" not in added[".env"]["diff"]

    base2 = R.capture(repo)
    assert base2 is not None
    (repo / ".env").unlink()
    deleted = R.diff_since(base2)
    assert deleted is not None and ".env" in deleted
    assert "ENV-CANARY" not in deleted[".env"]["diff"]


def test_paths_that_escape_the_root_are_invalid(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    assert R._read(root, "../secret").kind == "invalid"
    assert R._read(root, "/etc/passwd").kind == "invalid"
