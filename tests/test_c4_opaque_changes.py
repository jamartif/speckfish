"""C4: binary and large changes are tier 2 opaque changes, never empty or tier 0."""
from __future__ import annotations

import subprocess
from pathlib import Path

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


def test_a_new_binary_is_opaque_and_tier_2(tmp_path):
    repo = _repo(tmp_path / "repo")
    data = b"\x00\x01binary\xff"
    (repo / "tool.bin").write_bytes(data)
    changes = R.diff_against(repo, None)
    assert changes is not None
    change = changes["tool.bin"]
    assert change["kind"] == "binary" and change["sha256"]
    assert "binary" in change["diff"] and "sha256:" in change["diff"]
    assert R.classify_diff(changes).tier == R.SENSITIVE


def test_changing_two_bytes_of_a_committed_binary_changes_the_hash(tmp_path):
    repo = _repo(tmp_path / "repo")
    binary = repo / "tool.bin"
    binary.write_bytes(b"\x00\x01AAAA")
    subprocess.run(["git", "add", "tool.bin"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "binary"], cwd=repo, check=True)
    binary.write_bytes(b"\x00\x01BBAA")
    changes = R.diff_against(repo, "HEAD")
    assert changes is not None and changes["tool.bin"]["sha256"]
    assert R.classify_diff(changes).tier == R.SENSITIVE


def test_a_large_file_is_not_loaded_as_text_and_is_tier_2(tmp_path):
    repo = _repo(tmp_path / "repo")
    (repo / "model.bin").write_bytes(b"x" * (R._MAX_FILE + 1))
    changes = R.diff_against(repo, None)
    assert changes is not None
    change = changes["model.bin"]
    assert change["kind"] == "large" and change["size"] > R._MAX_FILE
    assert "<contenido redactado>" in change["diff"] and "sha256:" in change["diff"]
    assert R.classify_diff(changes).tier == R.SENSITIVE


def test_a_stable_binary_is_not_a_chunk_change(tmp_path):
    repo = _repo(tmp_path / "repo")
    (repo / "tool.bin").write_bytes(b"\x00stable")
    base = R.capture(repo)
    assert base is not None
    (repo / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    changes = R.diff_since(base)
    assert changes is not None and "tool.bin" not in changes


def test_a_dirty_tracked_binary_rewritten_with_the_same_bytes_is_not_a_change(tmp_path):
    repo = _repo(tmp_path / "repo")
    binary = repo / "tool.bin"
    binary.write_bytes(b"\x00original")
    subprocess.run(["git", "add", "tool.bin"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "binary"], cwd=repo, check=True)
    changed = b"\x00changed"
    binary.write_bytes(changed)
    base = R.capture(repo)
    assert base is not None and "tool.bin" in base.dirty
    binary.write_bytes(changed)                          # same bytes, new metadata only
    changes = R.diff_since(base)
    assert changes is not None and "tool.bin" not in changes
    assert R.classify_diff(changes).tier == R.DOC


def test_large_text_and_binary_are_distinguished(tmp_path):
    repo = _repo(tmp_path / "repo")
    (repo / "big.txt").write_bytes(b"a" * (R._MAX_FILE + 1))
    (repo / "small.bin").write_bytes(b"\x00a")
    changes = R.diff_against(repo, None)
    assert changes is not None
    assert changes["big.txt"]["kind"] == "large"
    assert changes["small.bin"]["kind"] == "binary"
