"""C7: --feature cannot escape the project root."""
from __future__ import annotations

from pathlib import Path

import pytest

from speckfish import steps as S
from speckfish.config import Config


def _project(root: Path) -> Path:
    feat = root / "specs" / "001-a"
    feat.mkdir(parents=True)
    (feat / "spec.md").write_text("# s", encoding="utf-8")
    return feat


def test_a_valid_nested_feature_path_is_accepted(tmp_path):
    root = tmp_path / "repo"
    feat = _project(root)
    assert S.find_feature(Config(root=root), "specs/001-a") == feat.resolve()


def test_absolute_parent_and_external_symlink_paths_are_rejected(tmp_path):
    root = tmp_path / "repo"
    _project(root)
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(SystemExit, match="outside the project"):
        S.find_feature(Config(root=root), str(outside))
    with pytest.raises(SystemExit, match="outside the project"):
        S.find_feature(Config(root=root), "../outside")
    link = root / "specs" / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available to this user")
    with pytest.raises(SystemExit, match="outside the project"):
        S.find_feature(Config(root=root), "linked")
