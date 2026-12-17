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
    """隔离子进程的环境。除了 HOME 还必须接管 XDG_*：uv 的 tool 目录取自 XDG_DATA_HOME 而不是 HOME，
    只改 HOME 时 `uv tool install` 会写进宿主机真实的 ~/.local/share/uv/tools。"""
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("UV_"):
            env.pop(key)
    env["HOME"] = str(home)
    env["XDG_CACHE_HOME"] = str(home / ".cache")
    env["XDG_DATA_HOME"] = str(home / ".local" / "share")
    env["XDG_CONFIG_HOME"] = str(home / ".config")
    env["XDG_STATE_HOME"] = str(home / ".local" / "state")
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
        cfg = home / ".qoder" / "settings.json"     # Qoder CLI 的用户级 MCP 配置（mcp.json 是 Qoder IDE 的）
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


def test_agent_config_codegraph_native_wiring_for_all_agents_with_fallback(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    # 假 codegraph：记下参数；grok 这一家让它失败，验证会退回 setup-helper.py 写配置
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    calls = home / "calls.log"
    (fakebin / "codegraph").write_text(
        "#!/bin/sh\n"
        f'printf "codegraph %s\\n" "$*" >> "{calls}"\n'
        'case "$*" in *" -t grok "*) exit 1 ;; esac\n',
        encoding="utf-8",
    )
    os.chmod(fakebin / "codegraph", 0o755)
    # 官方离线包把 openwiki 自带的 skill 放在 integrations/ 下（skills/ 是它生成 Wiki 时用的内置技能）
    ow_skill = home / ".local" / "share" / "openwiki" / "integrations" / "openwiki"
    ow_skill.mkdir(parents=True)
    (ow_skill / "SKILL.md").write_text("---\nname: openwiki\n---\n", encoding="utf-8")

    r = _run(
        ["bash", str(SETUP_SH), "--stage", "agent-config", "--agents", "all", "--scope", "user", "--non-interactive"],
        home,
        extra_env={"PATH": f"{fakebin}:/usr/bin:/bin"},
    )
    assert r.returncode == 0, r.stderr
    wired = sorted(tuple(line.split()[1:]) for line in calls.read_text(encoding="utf-8").splitlines())
    # v1.6.7 起 codegraph 自带的接线器认得全部六款 Agent：六家都先交给它
    assert wired == sorted(("install", "-t", a, "-l", "global", "-y")
                           for a in ("claude", "qwen", "opencode", "codex", "grok", "qoder"))
    # 它失败的那一家退回 helper；qoder 走的是原生接线，不再由 helper 往 Qoder IDE 的 mcp.json 里写
    assert "[mcp_servers.codegraph]" in (home / ".grok" / "config.toml").read_text(encoding="utf-8")
    assert not (home / ".qoder" / "mcp.json").exists()
    assert "mcpServers" not in json.loads((home / ".qoder" / "settings.json").read_text(encoding="utf-8"))
    # openwiki / graphify 没有面向 qwen/qoder/grok 的原生接线器：把已装工具自带的 skill 拷给它们
    for a in ("qwen", "qoder", "grok"):
        assert (home / f".{a}" / "skills" / "openwiki" / "SKILL.md").is_file()
    assert not (home / ".claude" / "skills" / "openwiki").exists()


# ── 官方离线包：pack-offline.sh 登记 → setup.sh 转调包内安装器 ──────────────────

# 四个工具的官方离线包（自包含安装器）：归档文件名（版本紧跟工具名）、顶层目录、安装脚本、
# setup.sh 应当转传的参数、清单里登记的版本。文件名与顶层布局照真实的来。
OFFICIAL_PKGS = {
    "codegraph": ("codegraph-offline-v1.6.7-linux-x64", "codegraph-offline-v1.6.7-linux-x64", "install.sh", "", "v1.6.7"),
    "openwiki": ("openwiki-0.10.0-offline-linux-x64", "openwiki-0.10.0-offline-linux-x64", "install.sh", "--force --no-configure", "0.9.0"),
    "graphify": ("graphify-0.9.129-offline-linux-x86_64", "graphify-0.9.129-offline-linux-x86_64", "install.sh", "", "0.9.129"),
    # agent-browser 的顶层目录不带版本号，安装脚本也不叫 install.sh
    "agent-browser": ("agent-browser-0.42.0-offline-uos20-x64", "agent-browser-offline-uos20-x64", "install-offline.sh", "", "0.42.0"),
}

# 安装器桩：记下收到的参数和自己的解包目录，证明 setup.sh 确实转调了包内的安装脚本
_STUB_INSTALLER = (
    "#!/bin/sh\n"
    'printf "%s\\n" "$@" > "$HOME/.installer-args"\n'
    'printf "%s\\n" "$(dirname "$0")" > "$HOME/.installer-dir"\n'
)


def _fake_official_bundle(tmp_path: Path, installers: dict | None = None) -> Path:
    """伪造四个工具的官方离线包，放进一份离线包目录的 packages/ 下（还没登记清单）。

    installers：{工具名: 安装脚本文本}，替换默认的安装器桩。"""
    bundle = tmp_path / "bundle"
    (bundle / "packages").mkdir(parents=True)
    for name, (archive, top, script, _args, _ver) in OFFICIAL_PKGS.items():
        stage = tmp_path / "stage" / top
        stage.mkdir(parents=True)
        (stage / script).write_text((installers or {}).get(name, _STUB_INSTALLER), encoding="utf-8")
        os.chmod(stage / script, 0o755)
        if name == "openwiki":
            (stage / "manifest.env").write_text(
                'OPENWIKI_PACK_VERSION=0.9.0\nOPENWIKI_PACK_NODE_ABIS="127 137 141"\n', encoding="utf-8")
        with tarfile.open(bundle / "packages" / f"{archive}.tar.gz", "w:gz") as tf:
            tf.add(stage, arcname=top)
    return bundle


def _pack_offline(bundle: Path, names: list, home: Path):
    return _run(
        ["bash", str(REPO_ROOT / "scripts" / "pack-offline.sh"), "--only", ",".join(names), "--out", str(bundle)],
        home,
    )


def test_pack_offline_registers_official_packages(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    bundle = _fake_official_bundle(tmp_path)

    r = _pack_offline(bundle, list(OFFICIAL_PKGS), home)
    assert r.returncode == 0, r.stderr + r.stdout

    # 这四个包不由 pack-offline.sh 构建：原文件名登记进清单，版本取自文件名，openwiki 带上内置的 Node ABI
    pkgs = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))["packages"]
    for name, (archive, _top, _script, _args, ver) in OFFICIAL_PKGS.items():
        assert pkgs[name]["file"] == f"packages/{archive}.tar.gz" and pkgs[name]["version"] == ver
    assert pkgs["openwiki"]["node_abis"] == "127 137 141"
    assert len((bundle / "SHA256SUMS").read_text(encoding="utf-8").splitlines()) == 4
    assert "ABI 127 137 141" in (bundle / "README.txt").read_text(encoding="utf-8")
    vo = _run(["python3", str(HELPER_PY), "verify-offline", str(bundle), "--json"], home)
    assert vo.returncode == 0 and json.loads(vo.stdout)["ok"] is True


def test_pack_offline_refuses_missing_ambiguous_or_non_installer_packages(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()

    empty = tmp_path / "empty"
    (empty / "packages").mkdir(parents=True)
    r = _pack_offline(empty, ["codegraph"], home)
    assert r.returncode != 0 and "有且只有一个 codegraph" in r.stderr and "0 个" in r.stderr

    bundle = _fake_official_bundle(tmp_path)
    pkgs = bundle / "packages"
    # 同一个工具堆了两个版本：清单会指向错的那个
    (pkgs / "graphify-0.9.130-offline-linux-x86_64.tar.gz").write_bytes(b"x")
    r = _pack_offline(bundle, ["graphify"], home)
    assert r.returncode != 0 and "有且只有一个 graphify" in r.stderr and "2 个" in r.stderr
    (pkgs / "graphify-0.9.130-offline-linux-x86_64.tar.gz").unlink()
    # 文件名对得上，但顶层没有安装脚本：setup.sh 装不了，别等到内网机器上才发现
    not_installer = tmp_path / "plain" / "graphify-9.9.9-offline-linux-x86_64"
    (not_installer / "bin").mkdir(parents=True)
    (pkgs / "graphify-0.9.129-offline-linux-x86_64.tar.gz").unlink()
    with tarfile.open(pkgs / "graphify-9.9.9-offline-linux-x86_64.tar.gz", "w:gz") as tf:
        tf.add(not_installer, arcname=not_installer.name)
    r = _pack_offline(bundle, ["graphify"], home)
    assert r.returncode != 0 and "install.sh" in r.stderr


@pytest.mark.parametrize("name", list(OFFICIAL_PKGS))
def test_offline_install_delegates_to_official_installer(tmp_path: Path, name: str):
    home = tmp_path / "home"
    home.mkdir()
    bundle = _fake_official_bundle(tmp_path)
    assert _pack_offline(bundle, [name], home).returncode == 0
    # PATH 上没有这些工具，逼它走离线包；node 用桩（_install_openwiki 装之前只看它在不在）
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    (fakebin / "node").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(fakebin / "node", 0o755)
    _archive, _top, _script, args, _ver = OFFICIAL_PKGS[name]

    r = _run(
        ["bash", "-c", 'source ./setup.sh; OFFLINE_ONLY=true; OFFLINE_DIR="$1"; _install_"${2//-/_}"; '
                      'printf "ITEMS=%s\\n" "${INSTALLED_ITEMS[*]}"', "_", str(bundle), name],
        home,
        extra_env={"PATH": f"{fakebin}:/usr/bin:/bin"},
    )
    assert r.returncode == 0, r.stderr
    assert (home / ".installer-args").read_text(encoding="utf-8").split() == args.split()   # 参数原样转传
    assert not Path((home / ".installer-dir").read_text(encoding="utf-8").strip()).exists()  # 解包临时目录已清掉
    assert f"ITEMS={name}(offline)" in r.stdout and "离线安装完成" in r.stdout


def test_offline_installer_failure_missing_package_and_dry_run(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    # 安装器自己失败（目标机不满足要求时官方安装器就是这么退出的）
    bundle = _fake_official_bundle(tmp_path, installers={"graphify": '#!/bin/sh\necho "need python >= 3.11.5"\nexit 1\n'})
    assert _pack_offline(bundle, ["graphify"], home).returncode == 0
    drive = ('source ./setup.sh; OFFLINE_ONLY=true; OFFLINE_DIR="$1"; _install_graphify; '
             'printf "ITEMS=%s\\n" "${INSTALLED_ITEMS[*]}"')

    r = _run(["bash", "-c", drive, "_", str(bundle)], home, extra_env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 0 and r.stdout.splitlines()[-1] == "ITEMS="        # 没记成已安装
    assert "need python >= 3.11.5" in r.stdout and "graphify 离线安装失败" in r.stdout  # 安装器自己的报错原样透出
    assert not (home / ".installer-dir").exists()

    # 清单里没有这个包：告警，不去解包
    (bundle / "packages" / "graphify-0.9.129-offline-linux-x86_64.tar.gz").unlink()
    assert _pack_offline(bundle, ["codegraph"], home).returncode == 0
    r = _run(["bash", "-c", drive, "_", str(bundle)], home, extra_env={"PATH": "/usr/bin:/bin"})
    assert "graphify 离线安装失败" in r.stdout and not (home / ".installer-dir").exists()

    # 演练：只打印计划
    r = _run(["bash", "-c", 'source ./setup.sh; DRY_RUN=true; _install_graphify', "_", str(bundle)], home,
             extra_env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 0 and "[dry-run] 解包 graphify 官方离线包" in r.stdout


def test_build_manifest_keeps_packages_not_rebuilt(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    bundle = tmp_path / "bundle"
    (bundle / "packages").mkdir(parents=True)

    def rebuild(name: str) -> None:
        (bundle / "packages" / f"{name}.tar.gz").write_bytes(name.encode())
        meta = tmp_path / f"{name}.json"
        meta.write_text(json.dumps(
            [{"name": name, "version": "1", "file": f"packages/{name}.tar.gz", "arch": "linux-x64"}]), encoding="utf-8")
        assert _run(["python3", str(HELPER_PY), "build-manifest", "--bundle-dir", str(bundle),
                     "--meta-json", str(meta)], home).returncode == 0

    def listed() -> list:
        return sorted(json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))["packages"])

    rebuild("alpha")
    rebuild("beta")                                      # `--only beta` 式的增量重打
    assert listed() == ["alpha", "beta"]
    assert len((bundle / "SHA256SUMS").read_text(encoding="utf-8").splitlines()) == 2
    (bundle / "packages" / "alpha.tar.gz").unlink()      # 包文件不在了的条目随之出清单
    rebuild("beta")
    assert listed() == ["beta"]


# ── git-guardrails PreToolUse hook & 4 new prompt skills ──────────────────────

@pytest.mark.parametrize("agent", ["claude", "qwen", "qoder", "opencode", "codex", "grok"])
def test_configure_hook_git_guardrails_all_agents(tmp_path: Path, agent: str):
    home = tmp_path / "home"
    home.mkdir()

    r1 = _run(
        ["python3", str(HELPER_PY), "configure-hook", "--agent", agent, "--scope", "user",
         "--hooks", "git-guardrails"],
        home,
    )
    assert r1.returncode == 0, r1.stderr

    r2 = _run(
        ["python3", str(HELPER_PY), "configure-hook", "--agent", agent, "--scope", "user",
         "--hooks", "git-guardrails"],
        home,
    )
    assert r2.returncode == 0, r2.stderr
    assert all(x["status"] in ("unchanged", "skipped") for x in json.loads(r2.stdout)["results"])

    if agent == "opencode":
        assert json.loads(r1.stdout)["results"][0]["status"] == "skipped"
        return
    if agent == "codex":
        script = home / ".codex" / "hooks" / "block-dangerous-git.py"
        hooks = json.loads((home / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    elif agent == "grok":
        script = home / ".grok" / "hooks" / "block-dangerous-git.py"
        hooks = json.loads((home / ".grok" / "hooks" / "ping-skills.json").read_text(encoding="utf-8"))
    else:
        script = home / f".{agent}" / "hooks" / "block-dangerous-git.py"
        hooks = json.loads((home / f".{agent}" / "settings.json").read_text(encoding="utf-8"))

    assert script.is_file() and os.access(script, os.X_OK)
    assert len(hooks["hooks"]["PreToolUse"]) == 1
    assert "block-dangerous-git.py" in hooks["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    expected_matcher = {"claude": "Bash|PowerShell", "qwen": "run_shell_command",
                        "qoder": "^Bash$", "codex": "^Bash$", "grok": "Bash"}[agent]
    assert hooks["hooks"]["PreToolUse"][0]["matcher"] == expected_matcher


def test_git_guardrails_script_blocks_dangerous_and_allows_safe_commands(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    r = _run(
        ["python3", str(HELPER_PY), "configure-hook", "--agent", "claude", "--scope", "user",
         "--hooks", "git-guardrails"],
        home,
    )
    assert r.returncode == 0, r.stderr
    script = home / ".claude" / "hooks" / "block-dangerous-git.py"

    def run_hook(cmd: str):
        return subprocess.run(
            ["python3", str(script)],
            input=json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}}),
            capture_output=True, text=True, timeout=15,
        )

    blocked = [
        "git push origin main",
        "git push --force",
        "git -C /tmp/repo reset --hard HEAD~1",
        "npm test && git clean -fdx",
        "echo ok\ngit push",
        "git branch -D feature/x",
        "git branch -d -f feature/x",
        "git checkout .",
        "git checkout -- .",
        "git restore .",
        "git restore --staged --worktree .",
        "echo $(git push)",
        "cd /tmp/repo && sudo -u deploy git push",
        "GIT_DIR=/tmp/x git push",
        "git --no-pager push",
        "bash -c 'git reset --hard'",
        'git commit -m "unbalanced && git push',       # 引号没配对：shlex 解析不了，退回正则兜底
    ]
    for cmd in blocked:
        res = run_hook(cmd)
        assert res.returncode == 2, f"应拦截但放行了: {cmd!r}"
        assert "git-guardrails" in res.stderr

    allowed = [
        "git status",
        "git diff HEAD",
        'git commit -m "never run git push or git reset --hard"',
        "git checkout -b feat/new",
        "git checkout main",
        "git checkout -- src/app.py",
        "git checkout ./src",
        "git restore src/app.py",
        "git restore --staged .",
        "git clean -n",
        "git branch -d merged-branch",
        "git reset --soft HEAD~1",
        'echo "git reset --hard"',
        "gh pr merge --auto",
    ]
    for cmd in allowed:
        res = run_hook(cmd)
        assert res.returncode == 0, f"误拦截了安全命令 {cmd!r}: {res.stderr}"

    # Grok Build CLI 发送 camelCase 的 toolInput 字段
    grok_res = subprocess.run(
        ["python3", str(script)],
        input=json.dumps({"toolName": "Bash", "toolInput": {"command": "git push origin main"}}),
        capture_output=True, text=True, timeout=15,
    )
    assert grok_res.returncode == 2 and "git-guardrails" in grok_res.stderr


def test_install_sh_installs_new_prompt_skills_and_zero_banned_word(tmp_path: Path):
    new_skills = ["ask-ping", "improve-codebase-architecture", "retro", "pr"]
    proj = tmp_path / "proj"
    proj.mkdir()
    r = _run(
        ["bash", str(INSTALL_SH), "claude,codex", ",".join(new_skills), str(proj)],
        tmp_path,
        extra_env={"INSTALL_OVERWRITE": "yes"},
    )
    assert r.returncode == 0, r.stderr
    for s in new_skills:
        assert (proj / ".claude" / "skills" / s / "SKILL.md").is_file()
        assert (proj / ".agents" / "skills" / s / "SKILL.md").is_file()
    assert (proj / ".claude" / "skills" / "improve-codebase-architecture" / "references" / "codebase-design.md").is_file()
    assert (proj / ".claude" / "skills" / "retro" / "references" / "writing-for-agents.md").is_file()

    # 提示词禁用词自查：新增技能正文与参考文档一律零出现
    banned = chr(0x5047) + chr(0x8BBE)
    for s in new_skills:
        for md in (REPO_ROOT / "skills" / s).rglob("*.md"):
            assert banned not in md.read_text(encoding="utf-8"), f"{md} 含禁用词"


