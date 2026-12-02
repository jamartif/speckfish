"""C5: trusted EGM hashes are recomputed at every trust decision."""
from __future__ import annotations

import json
from pathlib import Path

from speckfish import trust
from speckfish.config import Config


def _egm(root: Path) -> Path:
    (root / "skills" / "egm-review").mkdir(parents=True)
    (root / "plugin.json").write_text(json.dumps({"name": "egm"}), encoding="utf-8")
    (root / "skills" / "egm-review" / "SKILL.md").write_text("review", encoding="utf-8")
    return root


def test_same_process_status_rechecks_content_and_restoring_allows_it_again(tmp_path, monkeypatch):
    monkeypatch.delenv("SPECKFISH_TRUST_ALL", raising=False)
    egm = _egm(tmp_path / "vendor" / "egm")
    cfg = Config(root=tmp_path)
    trust.record(egm)
    assert trust.status(cfg, egm) == (True, "")
    skill = egm / "skills" / "egm-review" / "SKILL.md"
    original = skill.read_text(encoding="utf-8")
    skill.write_text("modified", encoding="utf-8")
    assert trust.status(cfg, egm)[0] is False
    skill.write_text(original, encoding="utf-8")
    assert trust.status(cfg, egm) == (True, "")


def test_record_uses_the_new_content_not_the_old_hash(tmp_path, monkeypatch):
    monkeypatch.delenv("SPECKFISH_TRUST_ALL", raising=False)
    egm = _egm(tmp_path / "vendor" / "egm")
    trust.record(egm)
    (egm / "agent.md").write_text("new", encoding="utf-8")
    updated = trust.record(egm, "new-commit")
    assert updated["commit"] == "new-commit"
    assert trust.status(Config(root=tmp_path), egm) == (True, "")
