"""P1: verify checks get a small environment and bounded output, and shown commands are sanitized."""
from __future__ import annotations

import io
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

from speckfish import cli as C
from speckfish import flow
from speckfish import verify as V
from speckfish.config import Config


def py(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


def _feature(root: Path, tasks: str) -> Path:
    d = root / "specs" / "001-a"
    d.mkdir(parents=True, exist_ok=True)
    for name, body in (("spec.md", "# s"), ("plan.md", "# p"), ("tasks.md", tasks)):
        (d / name).write_text(body, encoding="utf-8")
    return d


def _repo_config(root: Path, **data) -> None:
    (root / ".speckfish").mkdir(exist_ok=True)
    (root / ".speckfish" / "config.json").write_text(json.dumps(data), encoding="utf-8")


def test_verify_env_hides_cloud_and_ci_secrets_by_default(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-canary")
    monkeypatch.setenv("GITHUB_TOKEN", "github-canary")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")
    cmd = py("import os; print(os.environ.get('AWS_SECRET_ACCESS_KEY', 'missing')); "
             "print(os.environ.get('GITHUB_TOKEN', 'missing')); "
             "print(os.environ.get('SSH_AUTH_SOCK', 'missing'))")
    hidden = V.run_check(cmd, tmp_path, 60, echo=False)
    assert hidden.output.count("missing") == 3
    assert "aws-canary" not in hidden.output and "github-canary" not in hidden.output

    shown = V.run_check(cmd, tmp_path, 60, echo=False,
                        env=V.verify_env("AWS_SECRET_ACCESS_KEY,GITHUB_TOKEN"))
    assert "aws-canary" in shown.output and "github-canary" in shown.output
    assert "SSH_AUTH_SOCK" not in shown.output or "agent.sock" not in shown.output


def test_verify_allows_an_explicit_prefix_from_the_person(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_BUILD_TOKEN", "build-canary")
    res = V.run_check(py("import os; print(os.environ.get('MY_BUILD_TOKEN', 'missing'))"),
                      tmp_path, 60, echo=False, env=V.verify_env("MY_*"))
    assert "build-canary" in res.output


def test_output_is_bounded_and_the_reader_does_not_block(tmp_path):
    t0 = time.monotonic()
    res = V.run_check(py("print('x' * 300000)"), tmp_path, 60, echo=False)
    assert not res.timed_out and res.ok
    assert len(res.output.encode("utf-8")) <= V._MAX_OUTPUT + 40
    assert "[output truncated]" in res.output
    assert time.monotonic() - t0 < 20


def test_display_command_removes_ansi_osc_and_controls_but_the_log_keeps_them(tmp_path, capsys):
    raw = "echo safe \x1b[31mred\x1b[0m \x1b]0;title\x07\x01"
    assert V.display_command(raw) == "echo safe red"
    res = V.run_check(raw, tmp_path, 60)
    err = capsys.readouterr().err
    assert "\x1b" not in err and "\x07" not in err and "title" not in err
    path = V.write_log(tmp_path, "T001", "after", res)
    log = path.read_text(encoding="utf-8")
    assert "\x1b" in log and "\x07" in log


def test_before_and_after_measurements_share_the_same_environment(tmp_path, monkeypatch):
    seen = []

    def fake_run(cmd, cwd, timeout, echo=True, env=None):
        seen.append(env)
        return V.CheckResult(cmd, True, 0, output="ok")

    monkeypatch.setattr(V, "run_check", fake_run)
    folder = tmp_path / "evidence"
    folder.mkdir()
    env = {"PATH": os.defpath, "MARK": "same"}
    tasks = [{"id": "T001", "check": "echo ok"}]
    flow._measure(Config(root=tmp_path), tasks, "before", folder, env=env)
    flow._measure(Config(root=tmp_path), tasks, "after", folder, env=env)
    assert seen == [env, env]


def test_verify_env_allowlist_is_saved_in_the_users_home_not_the_repo(tmp_path):
    assert C.main(["--root", str(tmp_path), "config", "verify_env_allowlist=AWS_SECRET_ACCESS_KEY"]) == C.EXIT_OK
    cfg = Config.load(tmp_path)
    assert cfg.verify_env_allowlist == "AWS_SECRET_ACCESS_KEY"
    stored = json.loads((tmp_path / ".speckfish" / "config.json").read_text(encoding="utf-8"))
    assert "verify_env_allowlist" not in stored
    home = Path(os.environ["SPECKFISH_HOME"])
    data = json.loads((home / "verify-env.json").read_text(encoding="utf-8"))
    assert data["projects"][str(tmp_path.resolve())] == "AWS_SECRET_ACCESS_KEY"


def test_a_repository_cannot_open_its_own_verify_environment(tmp_path):
    _repo_config(tmp_path, verify_env_allowlist="AWS_SECRET_ACCESS_KEY")
    cfg = Config.load(tmp_path)
    assert cfg.verify_env_allowlist == ""
    assert cfg.verify_env_allowlist_in_repo == "AWS_SECRET_ACCESS_KEY"


class _TTYErr(io.StringIO):
    def isatty(self):
        return True


def test_verify_with_a_tty_asks_and_yes_skips_the_question(tmp_path, monkeypatch):
    marker = tmp_path / "ran.txt"
    cmd = py("open('ran.txt', 'w').write('x')")
    _feature(tmp_path, f"- [x] T001 Done check: `{cmd}`\n")
    monkeypatch.setattr(sys, "stdin", NS(isatty=lambda: True))
    monkeypatch.setattr(sys, "stderr", _TTYErr())
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    assert C.main(["--root", str(tmp_path), "--json", "verify"]) == C.EXIT_ENV
    assert not marker.exists()
    assert "environment:" in sys.stderr.getvalue() and "PATH" in sys.stderr.getvalue()

    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert C.main(["--root", str(tmp_path), "--json", "verify"]) == C.EXIT_OK
    assert marker.exists()

    marker.unlink()
    monkeypatch.setattr("builtins.input", lambda prompt="": (_ for _ in ()).throw(AssertionError("asked")))
    assert C.main(["--root", str(tmp_path), "--json", "verify", "--yes"]) == C.EXIT_OK
    assert marker.exists()
