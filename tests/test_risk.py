"""Risk tiers: decided by the diff, never by the agent (PLAN.md, phase 5.1)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from speckfish import cli as C
from speckfish import risk as R
from speckfish.config import Config


def tier(changes: dict, extra=()) -> int:
    return R.classify(changes, tuple(extra)).tier


# ---------------- the table, both ways ----------------

@pytest.mark.parametrize("path", [
    "src/auth/login.py", "src/auth.py", "app/AuthService.cs", "lib/auth_utils.js", "src/payments/charge.ts",
    "db/migrations/0001_init.sql", "alembic/versions/ab12.py", ".github/workflows/ci.yml", ".gitlab-ci.yml",
    ".env", ".env.production", "certs/server.pem", "Dockerfile", "docker-compose.prod.yml", "infra/main.tf",
    "src/session.py", "config/secrets.yaml", "deploy/run.sh",
])
def test_known_sensitive_paths_are_tier_2(path):
    assert tier({path: []}) == R.SENSITIVE, path


@pytest.mark.parametrize("path", [
    "src/app.py", "src/author.py", "src/authority.go", "src/utils/strings.ts", "lib/Parser.cs",
    "src/authors/list.py", ".env.example", "src/oauthless.py", "README.md", "src/discussion.py",
])
def test_plain_code_is_tier_1_and_names_that_only_look_alike_are_not_sensitive(path):
    expect = R.DOC if path.endswith(".md") else R.CODE
    assert tier({path: ["x = 1"]}) == expect, path


def test_docs_only_is_tier_0():
    assert tier({"README.md": ["# hi"], "docs/guide.rst": [], "notes/todo.txt": [], "docs/auth.md": []}) == R.DOC
    assert tier({}) == R.DOC


def test_one_sensitive_file_makes_the_whole_change_tier_2():
    risk = R.classify({"src/app.py": [], "README.md": [], ".github/workflows/ci.yml": []})
    assert risk.tier == 2 and [r["path"] for r in risk.reasons] == [".github/workflows/ci.yml"]


def test_tests_about_auth_are_tier_1():
    assert tier({"tests/test_auth.py": ['password = "hunter2hunter2"', "bcrypt.hashpw"]}) == R.CODE
    assert tier({"src/auth.test.ts": []}) == R.CODE


# ---------------- content patterns ----------------

@pytest.mark.parametrize("line", [
    "hashed = bcrypt.hashpw(pw, bcrypt.gensalt())",
    "resp.set_cookie('sid', value, httponly=True)",
    'API_KEY = "abcd1234efgh5678"',
    'client_secret: "s3cr3t-value-123"',
    "token = jwt.encode(payload, key)",
    "-----BEGIN RSA PRIVATE KEY-----",
    "ALTER TABLE users ADD COLUMN x int",
])
def test_auth_code_in_a_generic_file_is_tier_2(line):
    risk = R.classify({"src/app.py": ["x = 1", line]})
    assert risk.tier == 2 and "added lines" in risk.reasons[0]["why"]


def test_ordinary_lines_do_not_trigger_content_patterns():
    lines = ["total = price * qty", "# the user can log in", 'name = "bob"', "password = None",
             'secret = os.environ["SECRET"]', "def hash_color(c): ..."]
    assert tier({"src/app.py": lines}) == R.CODE


# ---------------- risk_paths only adds ----------------

def test_risk_paths_raise_a_change_and_never_lower_one():
    assert tier({"src/billing_report.py": []}, ["src/legacy/*", "ledger/"]) == 2           # already by name
    assert tier({"src/legacy/old.py": []}) == 1
    assert tier({"src/legacy/old.py": []}, ["src/legacy/*"]) == 2
    assert tier({"ledger/a.py": []}, ["ledger/"]) == 2
    assert tier({"vendor/x.py": []}, ["*.py"]) == 2
    # a pattern cannot make a default tier-2 path tier 1: there is no way to say "lower"
    assert tier({".github/workflows/ci.yml": []}, ["!.github/*", "docs/*"]) == 2


def test_config_risk_paths_round_trip(tmp_path):
    assert C.main(["--root", str(tmp_path), "config", "risk_paths=src/legacy/*,ledger/"]) == C.EXIT_OK
    cfg = Config.load(tmp_path)
    assert R.extra_patterns(cfg) == ("src/legacy/*", "ledger/")


# ---------------- from git ----------------

def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# r\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path


def _risk(tmp_path, *extra) -> tuple[int, dict]:
    import io
    from contextlib import redirect_stdout
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = C.main(["--root", str(tmp_path), "--json", "risk", *extra])
    return code, json.loads(buf.getvalue())


def test_risk_command_reads_the_working_tree(tmp_path):
    _repo(tmp_path)
    assert _risk(tmp_path)[1]["tier"] == 0
    (tmp_path / "README.md").write_text("# r\nmore\n", encoding="utf-8")
    assert _risk(tmp_path)[1]["tier"] == 0
    (tmp_path / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    assert _risk(tmp_path)[1]["tier"] == 1
    (tmp_path / "src" / "app.py").write_text("x = 2\nh = bcrypt.hashpw(a, b)\n", encoding="utf-8")
    code, out = _risk(tmp_path)
    assert code == 0 and out["tier"] == 2 and out["reasons"][0]["path"] == "src/app.py"


def test_risk_base_compares_with_a_ref_and_sees_untracked_files(tmp_path):
    _repo(tmp_path)
    (tmp_path / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    _git(tmp_path, "commit", "-qam", "change")
    assert _risk(tmp_path)[1]["tier"] == 0                       # nothing left to commit
    out = _risk(tmp_path, "--base", "HEAD~1")[1]
    assert out["tier"] == 1 and out["paths"] == ["src/app.py"]
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text("on: push\n", encoding="utf-8")
    assert _risk(tmp_path, "--base", "HEAD~1")[1]["tier"] == 2


def test_risk_with_an_unknown_ref_is_an_error(tmp_path, capsys):
    _repo(tmp_path)
    assert C.main(["--root", str(tmp_path), "risk", "--base", "nope"]) == C.EXIT_ENV


def test_chunk_diff_is_what_changed_since_the_baseline_not_what_was_already_dirty(tmp_path):
    _repo(tmp_path)
    (tmp_path / "src" / "app.py").write_text("x = 1\ndirty = True\n", encoding="utf-8")      # before the chunk
    base = R.capture(tmp_path)
    (tmp_path / "src" / "app.py").write_text("x = 1\ndirty = True\nnew = 3\n", encoding="utf-8")
    (tmp_path / "src" / "new.py").write_text("y = 1\n", encoding="utf-8")
    changes = R.diff_since(base)
    assert sorted(changes) == ["src/app.py", "src/new.py"]
    assert changes["src/app.py"]["added"] == ["new = 3"]
    assert "dirty" not in "".join(ln for ln in changes["src/app.py"]["diff"].splitlines() if ln.startswith("+"))
    assert changes["src/new.py"]["added"] == ["y = 1"]


def test_added_lines_of_a_crlf_file_carry_no_carriage_return(tmp_path):
    _repo(tmp_path)
    base = R.capture(tmp_path)
    (tmp_path / "src" / "app.py").write_bytes(b"x = 1\r\nnew = 3\r\n")
    changes = R.diff_since(base)
    assert "new = 3" in changes["src/app.py"]["added"]
    assert not any(ln.endswith("\r") for ln in changes["src/app.py"]["added"])


def test_a_commit_made_during_the_chunk_is_still_seen(tmp_path):
    _repo(tmp_path)
    base = R.capture(tmp_path)
    (tmp_path / "src" / "app.py").write_text("x = 9\n", encoding="utf-8")
    _git(tmp_path, "commit", "-qam", "agent committed")
    assert list(R.diff_since(base)) == ["src/app.py"]


def test_no_git_means_unknown_not_tier_0(tmp_path):
    assert R.capture(tmp_path) is None
    assert C.main(["--root", str(tmp_path), "risk"]) == C.EXIT_ERROR
