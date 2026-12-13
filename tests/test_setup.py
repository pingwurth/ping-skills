"""Tests for setup.sh, scripts/setup-helper.py, and extended install.sh.

Every test runs in an isolated tmp_path with a fake HOME so the host machine's
real ~/.claude, ~/.qwen, ~/.codex, ~/.grok, ~/.qoder, ~/.config/opencode are never touched.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tarfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SETUP_SH = REPO_ROOT / "setup.sh"
INSTALL_SH = REPO_ROOT / "install.sh"
HELPER_PY = REPO_ROOT / "scripts" / "setup-helper.py"


def _env(home: Path, extra: dict | None = None) -> dict:
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["XDG_CACHE_HOME"] = str(home / ".cache")
    env["NO_COLOR"] = "1"
    env["SETUP_RUN_STAMP"] = "teststamp"
    if extra:
        env.update(extra)
    return env


def _run(cmd, home: Path, cwd: Path | None = None, extra_env: dict | None = None):
    return subprocess.run(
        cmd,
        cwd=str(cwd or REPO_ROOT),
        env=_env(home, extra_env),
        capture_output=True,
        text=True,
        timeout=60,
    )


def _init_git_repo(path: Path, remote: str = "https://github.com/acme/demo.git") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "remote", "add", "origin", remote], check=True)
    return path


# ── setup.sh CLI & manifest ───────────────────────────────────────────────────

def test_setup_manifest_and_help(tmp_path: Path):
    r = _run(["bash", str(SETUP_SH), "--manifest"], tmp_path)
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert data["protocol_version"] == 1
    names = [s["name"] for s in data["stages"]]
    assert names == ["env-check", "cli-tools", "skills", "agent-config", "git-ci-hooks", "summary"]

    h = _run(["bash", str(SETUP_SH), "--help"], tmp_path)
    assert h.returncode == 0
    assert "--offline-dir" in h.stdout

    bad = _run(["bash", str(SETUP_SH), "--stage", "no-such-stage"], tmp_path)
    assert bad.returncode == 2


def test_setup_env_check_stage(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "proj", "https://gitlab.example.com/team/app.git")
    (repo / "pom.xml").write_text("<project/>", encoding="utf-8")
    r = _run(
        ["bash", str(SETUP_SH), "--stage", "env-check", "--project", str(repo), "--non-interactive"],
        tmp_path,
    )
    assert r.returncode == 0, r.stderr
    assert "git" in r.stdout and "python3" in r.stdout
    assert "host=gitlab" in r.stdout
    assert "java-spring" in r.stdout


# ── setup-helper.py: 6-agent MCP config ───────────────────────────────────────

@pytest.mark.parametrize("agent", ["claude", "qwen", "qoder", "opencode", "codex", "grok"])
def test_configure_mcp_all_six_agents_idempotent_and_preserves_existing(tmp_path: Path, agent: str):
    home = tmp_path / "home"
    home.mkdir()

    # Seed pre-existing user config with sensitive/unrelated fields & 0600 permissions
    if agent == "claude":
        cfg = home / ".claude.json"
        cfg.write_text(json.dumps({"userID": "keep-me", "mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
    elif agent == "qwen":
        cfg = home / ".qwen" / "settings.json"
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps({"env": {"QWEN_API_KEY": "secret"}, "mcpServers": {}}), encoding="utf-8")
    elif agent == "qoder":
        cfg = home / ".qoder" / "mcp.json"
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps({"mcpServers": {"keep": {"command": "y"}}}), encoding="utf-8")
    elif agent == "opencode":
        cfg = home / ".config" / "opencode" / "opencode.json"
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps({"provider": {"p1": {"name": "Keep"}}, "mcp": {}}), encoding="utf-8")
    elif agent == "codex":
        cfg = home / ".codex" / "config.toml"
        cfg.parent.mkdir(parents=True)
        cfg.write_text('# user comment\nmodel = "gpt-5"\n', encoding="utf-8")
    else:  # grok
        cfg = home / ".grok" / "config.toml"
        cfg.parent.mkdir(parents=True)
        cfg.write_text('# grok comment\n[models]\ndefault = "grok-4.5"\n', encoding="utf-8")

    os.chmod(cfg, 0o600)

    # Dry-run must not modify file or create backup
    before = cfg.read_text(encoding="utf-8")
    dr = _run(
        ["python3", str(HELPER_PY), "configure-mcp", "--agent", agent, "--scope", "user",
         "--servers", "codegraph,openwiki", "--dry-run"],
        home,
    )
    assert dr.returncode == 0, dr.stderr
    assert json.loads(dr.stdout)["status"] == "would-update"
    assert cfg.read_text(encoding="utf-8") == before
    assert not cfg.with_name(f"{cfg.name}.bak.teststamp").exists()

    # First real run: updates, creates backup, preserves 0600 mode & existing keys
    r1 = _run(
        ["python3", str(HELPER_PY), "configure-mcp", "--agent", agent, "--scope", "user",
         "--servers", "codegraph,openwiki"],
        home,
    )
    assert r1.returncode == 0, r1.stderr
    res1 = json.loads(r1.stdout)
    assert res1["status"] == "updated"
    assert Path(res1["backup"]).is_file()
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o600

    content = cfg.read_text(encoding="utf-8")
    assert "codegraph" in content and "openwiki" in content
    if agent == "claude":
        d = json.loads(content)
        assert d["userID"] == "keep-me" and "other" in d["mcpServers"]
    elif agent == "qwen":
        d = json.loads(content)
        assert d["env"]["QWEN_API_KEY"] == "secret"
    elif agent == "qoder":
        d = json.loads(content)
        assert "keep" in d["mcpServers"]
    elif agent == "opencode":
        d = json.loads(content)
        assert d["provider"]["p1"]["name"] == "Keep"
        assert d["mcp"]["codegraph"]["command"] == ["codegraph", "serve", "--mcp"]
    elif agent == "codex":
        assert "# user comment" in content and 'model = "gpt-5"' in content
        assert "[mcp_servers.codegraph]" in content
    else:
        assert "# grok comment" in content and 'default = "grok-4.5"' in content
        assert "[mcp_servers.codegraph]" in content

    # Second run: strictly idempotent
    r2 = _run(
        ["python3", str(HELPER_PY), "configure-mcp", "--agent", agent, "--scope", "user",
         "--servers", "codegraph,openwiki"],
        home,
    )
    assert r2.returncode == 0, r2.stderr
    assert json.loads(r2.stdout)["status"] == "unchanged"


def test_corrupt_json_refused_without_overwrite(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    bad = home / ".claude.json"
    bad.write_text("{not valid json", encoding="utf-8")
    r = _run(
        ["python3", str(HELPER_PY), "configure-mcp", "--agent", "claude", "--scope", "user", "--servers", "codegraph"],
        home,
    )
    assert r.returncode == 2
    assert bad.read_text(encoding="utf-8") == "{not valid json"


# ── setup-helper.py: 6-agent Hook config ──────────────────────────────────────

@pytest.mark.parametrize("agent", ["claude", "qwen", "qoder", "opencode", "codex", "grok"])
def test_configure_hook_all_six_agents_idempotent(tmp_path: Path, agent: str):
    home = tmp_path / "home"
    home.mkdir()
    kw_path = str(REPO_ROOT / "skills" / "knowledge-wiki" / "scripts" / "kw.py")

    if agent == "codex":
        cfg = home / ".codex" / "config.toml"
        cfg.parent.mkdir(parents=True)
        cfg.write_text("[features]\nother_flag = false\n", encoding="utf-8")

    r1 = _run(
        ["python3", str(HELPER_PY), "configure-hook", "--agent", agent, "--scope", "user",
         "--hooks", "kw-freshness,codegraph-prompt", "--kw-path", kw_path],
        home,
    )
    assert r1.returncode == 0, r1.stderr

    r2 = _run(
        ["python3", str(HELPER_PY), "configure-hook", "--agent", agent, "--scope", "user",
         "--hooks", "kw-freshness,codegraph-prompt", "--kw-path", kw_path],
        home,
    )
    assert r2.returncode == 0, r2.stderr
    res2 = json.loads(r2.stdout)["results"]
    assert all(x["status"] in ("unchanged", "skipped") for x in res2)

    if agent == "opencode":
        js = (home / ".config" / "opencode" / "plugins" / "kw-freshness.js").read_text(encoding="utf-8")
        assert 'id: "kw-freshness"' in js
    elif agent == "codex":
        hooks = json.loads((home / ".codex" / "hooks.json").read_text(encoding="utf-8"))
        assert len(hooks["hooks"]["SessionStart"]) == 1
        assert len(hooks["hooks"]["UserPromptSubmit"]) == 1
        toml = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
        assert "other_flag = false" in toml and "hooks = true" in toml
    elif agent == "grok":
        hooks = json.loads((home / ".grok" / "hooks" / "ping-skills.json").read_text(encoding="utf-8"))
        assert len(hooks["hooks"]["SessionStart"]) == 1
    else:
        hooks = json.loads((home / f".{agent}" / "settings.json").read_text(encoding="utf-8"))
        assert len(hooks["hooks"]["SessionStart"]) == 1
        assert len(hooks["hooks"]["UserPromptSubmit"]) == 1


# ── Local Git hooks & GitHub/GitLab CI templates ──────────────────────────────

def test_install_git_hook_respects_custom_hooks_path_and_preserves_existing(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "repo")
    custom_hooks = repo / ".myhooks"
    custom_hooks.mkdir()
    subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", ".myhooks"], check=True)
    pre_push = custom_hooks / "pre-push"
    pre_push.write_text("#!/usr/bin/env bash\necho existing-user-hook\n", encoding="utf-8")

    r1 = _run(
        ["python3", str(HELPER_PY), "install-git-hook", "--repo", str(repo),
         "--skills-root", str(REPO_ROOT / "skills"), "--gates", "psr,slr,kw-rules"],
        tmp_path,
    )
    assert r1.returncode == 0, r1.stderr
    text1 = pre_push.read_text(encoding="utf-8")
    assert "echo existing-user-hook" in text1
    assert "# >>> ping-skills:pre-push >>>" in text1
    assert "PING_SKILLS_SKIP_HOOK" in text1
    assert os.access(pre_push, os.X_OK)

    # Updating gates replaces block cleanly without duplicating
    r2 = _run(
        ["python3", str(HELPER_PY), "install-git-hook", "--repo", str(repo),
         "--skills-root", str(REPO_ROOT / "skills"), "--gates", "psr"],
        tmp_path,
    )
    assert r2.returncode == 0, r2.stderr
    text2 = pre_push.read_text(encoding="utf-8")
    assert text2.count("# >>> ping-skills:pre-push >>>") == 1
    assert "psr.py" in text2 and "slr.py" not in text2


def test_render_ci_github_and_gitlab_non_destructive(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "repo", "https://gitlab.example.com/g/p.git")
    existing_gl = repo / ".gitlab-ci.yml"
    existing_gl.write_text("stages:\n  - build\n", encoding="utf-8")

    r = _run(
        ["python3", str(HELPER_PY), "render-ci", "--repo", str(repo),
         "--platform", "both", "--gates", "psr,slr,kw-rules,kw-refresh,sk-rules"],
        tmp_path,
    )
    assert r.returncode == 0, r.stderr
    # Existing .gitlab-ci.yml must NEVER be overwritten
    assert existing_gl.read_text(encoding="utf-8") == "stages:\n  - build\n"
    assert (repo / ".gitlab" / "ci" / "ping-skills.yml").is_file()
    gh_wf = repo / ".github" / "workflows" / "ping-skills-gates.yml"
    assert gh_wf.is_file()

    # Modifying GitHub workflow then re-running without --force writes .new instead of clobbering
    gh_wf.write_text("# custom user edit\n", encoding="utf-8")
    r2 = _run(
        ["python3", str(HELPER_PY), "render-ci", "--repo", str(repo),
         "--platform", "github", "--gates", "psr"],
        tmp_path,
    )
    assert r2.returncode == 0, r2.stderr
    assert gh_wf.read_text(encoding="utf-8") == "# custom user edit\n"
    assert (repo / ".github" / "workflows" / "ping-skills-gates.yml.new").is_file()


# ── install.sh extended codex & grok targets ──────────────────────────────────

def test_install_sh_codex_and_grok(tmp_path: Path):
    proj = tmp_path / "target-proj"
    proj.mkdir()
    r = _run(
        ["bash", str(INSTALL_SH), "codex,grok", "diff-review,code-implementer", str(proj)],
        tmp_path,
        extra_env={"INSTALL_OVERWRITE": "yes"},
    )
    assert r.returncode == 0, r.stderr
    # Codex: .agents/skills/<skill> + .codex/agents/impl-reviewer.md
    assert (proj / ".agents" / "skills" / "diff-review" / "SKILL.md").is_file()
    assert (proj / ".agents" / "skills" / "code-implementer" / "SKILL.md").is_file()
    assert not (proj / ".agents" / "skills" / "code-implementer" / "tests").exists()
    assert (proj / ".codex" / "agents" / "impl-reviewer.md").is_file()
    # Grok: .grok/skills/<skill> + .grok/agents/impl-reviewer.md
    assert (proj / ".grok" / "skills" / "diff-review" / "SKILL.md").is_file()
    assert (proj / ".grok" / "agents" / "impl-reviewer.md").is_file()
    # Re-run with INSTALL_OVERWRITE=no succeeds and skips cleanly
    r2 = _run(
        ["bash", str(INSTALL_SH), "codex", "diff-review", str(proj)],
        tmp_path,
        extra_env={"INSTALL_OVERWRITE": "no"},
    )
    assert r2.returncode == 0 and "跳过" in r2.stdout


# ── Offline bundle verification & unpack ──────────────────────────────────────

def test_offline_manifest_verify_tamper_and_unpack(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    bundle = tmp_path / "bundle"
    pkgs = bundle / "packages"
    pkgs.mkdir(parents=True)

    # Create a fake cli-utils tar.gz with dummy static binaries
    stage = tmp_path / "stage" / "bin"
    stage.mkdir(parents=True)
    for name in ("uv", "rg", "jq"):
        f = stage / name
        f.write_text(f"#!/bin/sh\necho fake-{name}\n", encoding="utf-8")
        os.chmod(f, 0o755)
    tar_path = pkgs / "cli-utils-linux-x64.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        tf.add(stage, arcname="bin")

    meta = tmp_path / "meta.json"
    meta.write_text(json.dumps([
        {"name": "cli-utils", "version": "test", "file": "packages/cli-utils-linux-x64.tar.gz", "arch": "linux-x64"}
    ]), encoding="utf-8")

    bm = _run(
        ["python3", str(HELPER_PY), "build-manifest", "--bundle-dir", str(bundle), "--meta-json", str(meta)],
        home,
    )
    assert bm.returncode == 0, bm.stderr
    assert (bundle / "manifest.json").is_file()
    assert (bundle / "SHA256SUMS").is_file()

    # Verify passes
    vo = _run(["python3", str(HELPER_PY), "verify-offline", str(bundle), "--json"], home)
    assert vo.returncode == 0 and json.loads(vo.stdout)["ok"] is True

    # Offline install via setup.sh into isolated fake HOME (empty PATH except standard dirs)
    r_inst = _run(
        ["bash", str(SETUP_SH), "--stage", "cli-tools", "--offline", "--offline-dir", str(bundle),
         "--force", "--non-interactive"],
        home,
    )
    assert r_inst.returncode == 0, r_inst.stderr
    assert (home / ".local" / "bin" / "jq").is_file()

    # Tampering tar must fail verification
    tar_path.write_bytes(tar_path.read_bytes() + b"corrupt")
    vo_bad = _run(["python3", str(HELPER_PY), "verify-offline", str(bundle)], home)
    assert vo_bad.returncode == 1


def test_setup_sh_agent_config_and_git_ci_end_to_end(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    repo = _init_git_repo(tmp_path / "demo-repo", "https://github.com/acme/demo.git")

    # Dry-run writes nothing
    r_dry = _run(
        ["bash", str(SETUP_SH), "--stage", "agent-config", "--agents", "claude,qwen,opencode,codex,grok,qoder",
         "--scope", "project", "--project", str(repo), "--non-interactive", "--dry-run"],
        home,
    )
    assert r_dry.returncode == 0, r_dry.stderr
    assert not (repo / ".mcp.json").exists()
    assert not (repo / ".codex" / "hooks.json").exists()

    # Real run wires all 6 agents into project scope without touching host HOME
    r_cfg = _run(
        ["bash", str(SETUP_SH), "--stage", "agent-config", "--agents", "claude,qwen,opencode,codex,grok,qoder",
         "--scope", "project", "--project", str(repo), "--non-interactive"],
        home,
        extra_env={"PATH": "/usr/bin:/bin"},  # force helper fallback instead of invoking host codegraph/openwiki
    )
    assert r_cfg.returncode == 0, r_cfg.stderr
    assert (repo / ".mcp.json").is_file()
    assert (repo / "opencode.json").is_file()
    assert (repo / ".opencode" / "plugins" / "kw-freshness.js").is_file()
    assert (repo / ".codex" / "config.toml").is_file()
    assert (repo / ".codex" / "hooks.json").is_file()
    assert (repo / ".grok" / "config.toml").is_file()
    assert (repo / ".grok" / "hooks" / "ping-skills.json").is_file()

    # Git + CI hooks stage (Github remote -> installs release-prep post-commit + GitHub workflow)
    r_ci = _run(
        ["bash", str(SETUP_SH), "--stage", "git-ci-hooks", "--project", str(repo), "--non-interactive"],
        home,
    )
    assert r_ci.returncode == 0, r_ci.stderr
    assert (repo / ".git" / "hooks" / "post-commit").is_file()
    assert (repo / ".github" / "workflows" / "ping-skills-gates.yml").is_file()

