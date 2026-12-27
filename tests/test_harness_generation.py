"""Static checks for the generated Claude Code and Codex harness artifacts.

These checks are deliberately narrow. They confirm the generated files exist,
parse, and reflect the canonical `.opencode/` authoring surface. They do NOT
prove the artifacts work end-to-end in Claude Code or Codex; only OpenCode is
verified end-to-end. The generator is the source of truth for the exact bytes.
"""

import importlib.util
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from ody_mcp.profiles import tools_for_profile

ROOT = Path(__file__).resolve().parent.parent
GENERATOR = ROOT / "scripts" / "render_harnesses.py"


def _load_generator():
    spec = importlib.util.spec_from_file_location("render_harnesses", GENERATOR)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _agent_sources() -> list[Path]:
    return sorted((ROOT / ".opencode" / "agents").glob("*.md"))


def _command_sources() -> list[Path]:
    return sorted((ROOT / ".opencode" / "commands" / "ody").glob("*.md"))


def _agent_stems() -> set[str]:
    return {path.stem for path in _agent_sources()}


def _command_stems() -> set[str]:
    return {path.stem for path in _command_sources()}


def _canonical_skill_dirs() -> list[Path]:
    skills = ROOT / ".opencode" / "skills"
    return sorted(
        entry
        for entry in skills.iterdir()
        if entry.is_dir() and (entry / "SKILL.md").is_file()
    )


def _frontmatter(text: str) -> str:
    assert text.startswith("---\n"), "generated markdown must start with frontmatter"
    end = text.find("\n---\n", 4)
    assert end != -1, "generated markdown must close frontmatter"
    return text[4:end]


def _frontmatter_lists(text: str) -> tuple[list[str], list[str]]:
    tools: list[str] = []
    skills: list[str] = []
    section: str | None = None
    for line in _frontmatter(text).splitlines():
        stripped = line.strip()
        if stripped == "tools:":
            section = "tools"
            continue
        if stripped == "skills:":
            section = "skills"
            continue
        if line.startswith("  - ") and section is not None:
            value = line[4:]
            if section == "tools":
                tools.append(value)
            else:
                skills.append(value)
    return tools, skills


def _body_after_marker(text: str, marker: str) -> str:
    marker_line = marker + "\n"
    assert marker_line in text, "generated marker missing"
    return text.split(marker_line, 1)[1]


def test_check_mode_is_clean():
    result = subprocess.run(
        [sys.executable, "scripts/render_harnesses.py", "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_default_mode_is_check_and_clean():
    result = subprocess.run(
        [sys.executable, "scripts/render_harnesses.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_render_is_deterministic():
    generator = _load_generator()
    assert generator.render() == generator.render()


def test_agent_counts_and_stems():
    claude = sorted((ROOT / ".claude" / "agents").glob("*.md"))
    codex = sorted((ROOT / ".codex" / "agents").glob("*.toml"))
    assert len(claude) == 3
    assert len(codex) == 3
    assert {path.stem for path in claude} == _agent_stems()
    assert {path.stem for path in codex} == _agent_stems()


def test_command_counts_and_names():
    claude = sorted((ROOT / ".claude" / "commands").glob("ody-*.md"))
    codex = sorted((ROOT / ".agents" / "skills").glob("ody-*/SKILL.md"))
    assert len(claude) == 16
    assert len(codex) == 16
    assert {path.stem.removeprefix("ody-") for path in claude} == _command_stems()
    assert {
        path.parent.name.removeprefix("ody-") for path in codex
    } == _command_stems()


def test_skill_directories_and_manifests():
    generator = _load_generator()
    canonical = {entry.name for entry in _canonical_skill_dirs()}
    assert len(canonical) == 14

    claude_dirs = {
        path.name for path in (ROOT / ".claude" / "skills").iterdir() if path.is_dir()
    }
    assert claude_dirs == canonical

    expected_agents = canonical | {f"ody-{command}" for command in _command_stems()}
    agents_dirs = {
        path.name for path in (ROOT / ".agents" / "skills").iterdir() if path.is_dir()
    }
    assert agents_dirs == expected_agents
    assert len(agents_dirs) == 30

    expected = generator.render()
    for root in (".claude/skills", ".agents/skills"):
        manifest_path = ROOT / root / ".ody-manifest.json"
        assert manifest_path.is_file(), f"{root} manifest missing"
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert data["generatedBy"] == "scripts/render_harnesses.py"
        assert data["skills"] == sorted(canonical)
        prefix = root + "/"
        expected_files = sorted(
            rel[len(prefix):]
            for rel in expected
            if rel.startswith(prefix) and not rel.endswith("/.ody-manifest.json")
        )
        assert data["files"] == expected_files


def test_read_tools_match_reader_profile():
    generator = _load_generator()
    assert len(generator.READ_MCP_TOOLS) == 27
    assert len(set(generator.READ_MCP_TOOLS)) == 27
    assert set(generator.READ_MCP_TOOLS) == set(tools_for_profile("reader"))


def test_every_reader_tool_registered_in_opencode_baseline():
    generator = _load_generator()
    baseline = (ROOT / ".opencode" / "opencode.jsonc").read_text(encoding="utf-8")
    for tool in generator.READ_MCP_TOOLS:
        assert f"ody_{tool}" in baseline, f"{tool} missing from opencode baseline"


def test_settings_deny_every_decision_command():
    generator = _load_generator()
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    deny = settings["permissions"]["deny"]

    expected: list[str] = []
    for command in generator.DECISION_COMMANDS:
        expected.append(f"Bash(ody-mcp {command}:*)")
        expected.append(f"Bash(uv run ody-mcp {command}:*)")
        expected.append(f"Bash(python -m ody_mcp {command}:*)")
    assert deny == expected
    assert len(deny) == 18


def test_opencode_policy_denies_every_decision_command_both_forms():
    generator = _load_generator()
    baseline = (ROOT / ".opencode" / "opencode.jsonc").read_text(encoding="utf-8")
    for command in generator.DECISION_COMMANDS:
        assert f"shell:*ody-mcp {command} *" in baseline, f"{command} missing ody-mcp deny"
        assert f"shell:* -m ody_mcp {command} *" in baseline, (
            f"{command} missing python -m deny"
        )


def test_mcp_configs_register_ody_server():
    mcp = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))
    assert "ody" in mcp["mcpServers"]
    with (ROOT / ".codex" / "config.toml").open("rb") as handle:
        config = tomllib.load(handle)
    assert "ody" in config["mcp_servers"]


def test_claude_agent_frontmatter():
    for path in sorted((ROOT / ".claude" / "agents").glob("*.md")):
        text = path.read_text(encoding="utf-8")
        fields = {}
        for line in _frontmatter(text).splitlines():
            if ":" in line:
                key, _, value = line.partition(":")
                fields[key.strip()] = value.strip()
        assert fields["name"] == path.stem
        assert fields["description"]
        tools, _ = _frontmatter_lists(text)
        for required in ("Read", "Grep", "Glob", "Skill"):
            assert required in tools


def test_claude_agent_capabilities_match_map():
    generator = _load_generator()
    reader = set(generator.READ_MCP_TOOLS)
    for name, capabilities in generator.AGENT_CAPABILITIES.items():
        path = ROOT / ".claude" / "agents" / f"{name}.md"
        tools, skills = _frontmatter_lists(path.read_text(encoding="utf-8"))

        assert ("Edit" in tools) is capabilities["edit"]
        assert ("Write" in tools) is capabilities["edit"]
        assert ("Bash" in tools) is capabilities["shell"]
        web_tools = {"WebFetch", "WebSearch"}
        assert web_tools.issubset(tools) == capabilities["web"]
        assert len(web_tools & set(tools)) == (2 if capabilities["web"] else 0)

        agent_tokens = [
            tool for tool in tools if tool == "Agent" or tool.startswith("Agent(")
        ]
        expected_agents = ["Agent"] if capabilities["subagents"] else []
        assert agent_tokens == expected_agents
        assert all(not tool.startswith("Agent(") for tool in tools)

        mcp_names = [
            tool.removeprefix("mcp__ody__")
            for tool in tools
            if tool.startswith("mcp__ody__")
        ]
        expected_mcp = sorted(reader | set(capabilities["mcp_extra"]))
        assert mcp_names == expected_mcp

        assert skills == capabilities["skills"]


def test_agent_body_parity_with_canonical_sources():
    generator = _load_generator()
    for path in _agent_sources():
        _, body = generator._read_agent(path)
        claude = (ROOT / ".claude" / "agents" / f"{path.stem}.md").read_text(
            encoding="utf-8"
        )
        assert _body_after_marker(claude, generator.GENERATED_MD) == body
        with (ROOT / ".codex" / "agents" / f"{path.stem}.toml").open("rb") as handle:
            codex = tomllib.load(handle)
        assert codex["developer_instructions"] == body


def test_command_body_parity_with_canonical_sources():
    generator = _load_generator()
    for path in _command_sources():
        _, body = generator._read_command(path)
        claude_path = ROOT / ".claude" / "commands" / f"ody-{path.stem}.md"
        claude = claude_path.read_text(encoding="utf-8")
        assert _body_after_marker(claude, generator.GENERATED_MD) == body

        skill_path = ROOT / ".agents" / "skills" / f"ody-{path.stem}" / "SKILL.md"
        skill = skill_path.read_text(encoding="utf-8")
        replaced = body.replace("$ARGUMENTS", generator.ARGUMENT_PLACEHOLDER)
        assert _body_after_marker(skill, generator.GENERATED_MD) == replaced


def test_codex_agent_toml_structure():
    generator = _load_generator()
    for path in sorted((ROOT / ".codex" / "agents").glob("*.toml")):
        with path.open("rb") as handle:
            data = tomllib.load(handle)
        capabilities = generator.AGENT_CAPABILITIES[path.stem]
        assert data["name"] == path.stem
        assert data["description"]
        assert data["developer_instructions"]
        assert "model" not in data
        features = data.get("features", {})
        if capabilities["shell"]:
            assert "shell_tool" not in features
        else:
            assert features.get("shell_tool") is False


def test_codex_command_skills_replace_arguments():
    generator = _load_generator()
    skills = sorted((ROOT / ".agents" / "skills").glob("ody-*/SKILL.md"))
    assert len(skills) == 16
    for path in skills:
        body = _body_after_marker(
            path.read_text(encoding="utf-8"), generator.GENERATED_MD
        )
        assert "$ARGUMENTS" not in body
        assert generator.ARGUMENT_PLACEHOLDER in body


def test_generated_markdown_markers_and_newlines():
    generator = _load_generator()
    files = [
        *sorted((ROOT / ".claude" / "agents").glob("*.md")),
        *sorted((ROOT / ".claude" / "commands").glob("ody-*.md")),
    ]
    for path in files:
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        assert text.startswith("---\n"), f"{path} must start with frontmatter"
        assert b"\r" not in raw, f"{path} must use LF newlines"
        assert text.endswith("\n") and not text.endswith("\n\n")
        frontmatter_end = text.find("\n---\n")
        marker_index = text.find(generator.GENERATED_MD)
        assert frontmatter_end != -1 and marker_index > frontmatter_end
        assert generator.GENERATED_MD + "\n" in text


def test_codex_toml_starts_with_marker():
    generator = _load_generator()
    files = sorted((ROOT / ".codex" / "agents").glob("*.toml"))
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert text.startswith(generator.GENERATED_TOML + "\n")


def test_plain_json_files_are_pure_json():
    for name in (".claude/settings.json", ".mcp.json"):
        text = (ROOT / name).read_text(encoding="utf-8")
        json.loads(text)
        assert "Generated by scripts/render_harnesses.py" not in text


def test_manifest_stale_entries_helper():
    generator = _load_generator()
    manifest = {
        "files": ["a/SKILL.md", "old/thing.md"],
        "skills": ["a", "gone"],
    }
    expected = {".claude/skills/a/SKILL.md"}
    stale = generator.manifest_stale_entries(
        manifest, ".claude/skills", expected, {"a"}
    )
    assert stale == [".claude/skills/gone", ".claude/skills/old/thing.md"]
    assert ".claude/skills/a/SKILL.md" not in stale

    assert generator.manifest_stale_entries(
        None, ".claude/skills", expected, {"a"}
    ) == []


def _isolated_generator(monkeypatch, tmp_path, skills=None):
    """Load the generator against a temporary root with no canonical skills."""
    generator = _load_generator()
    monkeypatch.setattr(generator, "ROOT", tmp_path)
    if skills is None:
        monkeypatch.setattr(generator, "_iter_skill_dirs", lambda: [])
    else:
        monkeypatch.setattr(generator, "_iter_skill_dirs", lambda: skills)
    return generator


def _write_manifest(root: Path, files, skills, generated_by="scripts/render_harnesses.py"):
    manifest = {"generatedBy": generated_by, "skills": skills, "files": files}
    (root / ".ody-manifest.json").write_text(
        json.dumps(manifest) + "\n", encoding="utf-8"
    )
    return manifest


def test_manifest_errors_rejects_unsafe_inputs(tmp_path, monkeypatch):
    generator = _isolated_generator(monkeypatch, tmp_path)
    root = ".claude/skills"

    assert generator.manifest_errors([], root)
    assert generator.manifest_errors(
        {"generatedBy": "wrong", "skills": [], "files": []}, root
    )
    assert generator.manifest_errors(
        {"generatedBy": "scripts/render_harnesses.py", "skills": "x", "files": []},
        root,
    )
    assert generator.manifest_errors(
        {"generatedBy": "scripts/render_harnesses.py", "skills": [], "files": "x"},
        root,
    )

    for entry in ("/absolute/path", "../escape", "", 5, ".", "a/../b"):
        errors = generator.manifest_errors(
            {"generatedBy": "scripts/render_harnesses.py", "skills": [], "files": [entry]},
            root,
        )
        assert errors, f"expected error for {entry!r}"

    for entry in ("verification/SKILL.md", ".ody-manifest.json", "\x00", "..", "."):
        errors = generator.manifest_errors(
            {"generatedBy": "scripts/render_harnesses.py", "skills": [entry], "files": []},
            root,
        )
        assert errors, f"expected skills error for {entry!r}"

    assert generator.manifest_errors(
        {
            "generatedBy": "scripts/render_harnesses.py",
            "skills": ["verification"],
            "files": ["verification/SKILL.md"],
        },
        root,
    ) == []

    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / root / "link"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)
    symlink_errors = generator.manifest_errors(
        {"generatedBy": "scripts/render_harnesses.py", "skills": [], "files": ["link/evil.txt"]},
        root,
    )
    assert symlink_errors


def test_manifest_stale_entries_ignores_unsafe_inputs(tmp_path, monkeypatch):
    generator = _isolated_generator(monkeypatch, tmp_path)
    manifest = {
        "generatedBy": "scripts/render_harnesses.py",
        "skills": [
            "..",
            "ok",
            5,
            "/absolute",
            "verification/SKILL.md",
            ".ody-manifest.json",
            "\x00",
        ],
        "files": ["../../escape", "/absolute", 5, "", "\x00", "ok/file.md"],
    }
    stale = generator.manifest_stale_entries(manifest, ".claude/skills", set(), set())
    assert stale == [".claude/skills/ok", ".claude/skills/ok/file.md"]


def test_run_check_reports_manifest_errors(tmp_path, monkeypatch, capsys):
    generator = _isolated_generator(monkeypatch, tmp_path)
    root = tmp_path / ".claude" / "skills"
    root.mkdir(parents=True)
    _write_manifest(root, files=["../../escape"], skills=[])

    assert generator.run_check({}) == 1
    output = capsys.readouterr().out
    assert ".ody-manifest.json" in output
    assert "unsafe or invalid" in output


def test_run_write_removes_recorded_stale_and_prunes(tmp_path, monkeypatch):
    generator = _isolated_generator(monkeypatch, tmp_path)
    root = tmp_path / ".claude" / "skills"
    (root / "old").mkdir(parents=True)
    (root / "old" / "SKILL.md").write_text("old\n", encoding="utf-8")
    _write_manifest(root, files=["old/SKILL.md"], skills=["old"])

    assert generator.run_write({}) == 0
    assert not (root / "old" / "SKILL.md").exists()
    assert not (root / "old").exists()


def test_run_write_preserves_unrecorded_handwritten_file(tmp_path, monkeypatch):
    generator = _isolated_generator(monkeypatch, tmp_path)
    root = tmp_path / ".claude" / "skills"
    (root / "old").mkdir(parents=True)
    (root / "old" / "SKILL.md").write_text("old\n", encoding="utf-8")
    (root / "old" / "notes.md").write_text("keep\n", encoding="utf-8")
    _write_manifest(root, files=["old/SKILL.md"], skills=["old"])

    assert generator.run_write({}) == 0
    assert not (root / "old" / "SKILL.md").exists()
    assert (root / "old" / "notes.md").exists()


def test_run_write_refuses_unsafe_manifest_without_deleting(tmp_path, monkeypatch, capsys):
    generator = _isolated_generator(monkeypatch, tmp_path)
    root = tmp_path / ".claude" / "skills"
    root.mkdir(parents=True)
    outside = tmp_path.parent / f"{tmp_path.name}-outside.txt"
    outside.write_text("keep\n", encoding="utf-8")
    _write_manifest(root, files=["../.." + f"/../{outside.name}"], skills=[])

    expected = {".claude/skills/should-not-write.md": b"new\n"}
    assert generator.run_write(expected) == 1
    assert outside.exists()
    assert not (root / "should-not-write.md").exists()
    assert "Refusing to write" in capsys.readouterr().err


def test_run_write_refuses_malformed_manifest_without_deleting(tmp_path, monkeypatch):
    generator = _isolated_generator(monkeypatch, tmp_path)
    root = tmp_path / ".claude" / "skills"
    (root / "victim").mkdir(parents=True)
    (root / "victim" / "SKILL.md").write_text("keep\n", encoding="utf-8")
    _write_manifest(
        root, files=["victim/SKILL.md"], skills=["victim"], generated_by="wrong"
    )

    assert generator.run_write({}) == 1
    assert (root / "victim" / "SKILL.md").exists()


def test_run_write_prunes_stale_sibling_but_keeps_empty_canonical_dir(
    tmp_path, monkeypatch
):
    generator = _isolated_generator(monkeypatch, tmp_path, skills=[Path("current")])
    root = tmp_path / ".claude" / "skills"
    (root / "current" / "empty").mkdir(parents=True)
    (root / "current" / "SKILL.md").write_text("old\n", encoding="utf-8")
    (root / "current" / "old").mkdir(parents=True)
    (root / "current" / "old" / "SKILL.md").write_text("stale\n", encoding="utf-8")
    _write_manifest(
        root,
        files=["current/SKILL.md", "current/old/SKILL.md"],
        skills=["current"],
    )

    expected = {".claude/skills/current/SKILL.md": b"new\n"}
    assert generator.run_write(expected) == 0
    assert not (root / "current" / "old").exists()
    assert (root / "current" / "empty").is_dir()
    assert (root / "current" / "SKILL.md").read_bytes() == b"new\n"


def test_run_write_refuses_nested_skills_entry_and_keeps_expected_file(
    tmp_path, monkeypatch
):
    generator = _isolated_generator(monkeypatch, tmp_path)
    root = tmp_path / ".claude" / "skills"
    (root / "verification").mkdir(parents=True)
    expected_file = root / "verification" / "SKILL.md"
    expected_file.write_text("keep\n", encoding="utf-8")
    _write_manifest(root, files=[], skills=["verification/SKILL.md"])

    expected = {".claude/skills/verification/SKILL.md": b"keep\n"}
    assert generator.run_write(expected) == 1
    assert expected_file.exists()
    assert expected_file.read_text(encoding="utf-8") == "keep\n"
    assert (root / ".ody-manifest.json").exists()


def test_run_write_first_run_preserves_unrecorded_files(tmp_path, monkeypatch):
    generator = _isolated_generator(monkeypatch, tmp_path)
    root = tmp_path / ".claude" / "skills"
    (root / "hand").mkdir(parents=True)
    (root / "hand" / "SKILL.md").write_text("hand\n", encoding="utf-8")

    expected = {".claude/skills/generated/SKILL.md": b"generated\n"}
    assert generator.run_write(expected) == 0
    assert (root / "hand" / "SKILL.md").exists()
    assert (root / "generated" / "SKILL.md").exists()


def test_claude_md_imports_parent_agents_file():
    claude_md = (ROOT / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
    assert "@../AGENTS.md" in claude_md
    assert (ROOT / ".claude" / "../AGENTS.md").is_file()
    assert (ROOT / ".claude" / ".." / "AGENTS.md").resolve() == (
        ROOT / "AGENTS.md"
    ).resolve()


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _parse_permissions(text: str) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for line in _frontmatter(text).splitlines():
        stripped = line.strip()
        if stripped.startswith("- action:"):
            if current is not None:
                entries.append(current)
            current = {"action": stripped.split(":", 1)[1].strip()}
        elif current is not None and stripped.startswith("resource:"):
            current["resource"] = _unquote(stripped.split(":", 1)[1].strip())
        elif current is not None and stripped.startswith("effect:"):
            current["effect"] = stripped.split(":", 1)[1].strip()
    if current is not None:
        entries.append(current)
    return entries


def _final_effects(entries: list[dict[str, str]]) -> dict[tuple[str, str], str | None]:
    effects: dict[tuple[str, str], str | None] = {}
    for entry in entries:
        effects[(entry["action"], entry.get("resource", "*"))] = entry.get("effect")
    return effects


def _final_allows(entries: list[dict[str, str]], action: str) -> bool:
    return any(
        effect in ("allow", "ask")
        for (entry_action, _resource), effect in _final_effects(entries).items()
        if entry_action == action
    )


def test_agent_capability_map_matches_canonical_permissions():
    generator = _load_generator()
    reader = set(generator.READ_MCP_TOOLS)
    for path in _agent_sources():
        entries = _parse_permissions(path.read_text(encoding="utf-8"))
        capabilities = generator.AGENT_CAPABILITIES[path.stem]

        assert capabilities["edit"] == _final_allows(entries, "edit")
        assert capabilities["shell"] == _final_allows(entries, "shell")
        assert capabilities["web"] == (
            _final_allows(entries, "webfetch")
            and _final_allows(entries, "websearch")
        )

        subagents = [
            entry["resource"]
            for entry in entries
            if entry["action"] == "subagent"
            and entry.get("effect") == "allow"
            and entry.get("resource") != "*"
        ]
        skills = [
            entry["resource"]
            for entry in entries
            if entry["action"] == "skill"
            and entry.get("effect") == "allow"
            and entry.get("resource") != "*"
        ]
        assert subagents == capabilities["subagents"]
        assert skills == capabilities["skills"]

        extra = [
            entry["action"].removeprefix("ody_")
            for entry in entries
            if entry["action"].startswith("ody_") and entry.get("effect") == "allow"
        ]
        extra = [name for name in extra if name not in reader]
        assert extra == capabilities["mcp_extra"]


def test_final_effect_later_entry_overrides_earlier():
    allow_then_deny = [
        {"action": "edit", "resource": "*", "effect": "allow"},
        {"action": "edit", "resource": "*", "effect": "deny"},
    ]
    assert _final_allows(allow_then_deny, "edit") is False

    deny_then_allow = list(reversed(allow_then_deny))
    assert _final_allows(deny_then_allow, "edit") is True


def test_mcp_server_arguments_exact():
    expected = [
        "serve",
        "--project",
        ".",
        "--state",
        ".ody/state/engineering.sqlite3",
        "--profile",
        "workflow",
    ]
    mcp = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))
    ody = mcp["mcpServers"]["ody"]
    assert ody["command"] == "ody-mcp"
    assert ody["args"] == expected

    with (ROOT / ".codex" / "config.toml").open("rb") as handle:
        config = tomllib.load(handle)
    codex_ody = config["mcp_servers"]["ody"]
    assert codex_ody["command"] == "ody-mcp"
    assert codex_ody["args"] == expected


def test_run_check_reports_missing_expected_file(tmp_path, monkeypatch, capsys):
    generator = _isolated_generator(monkeypatch, tmp_path)
    assert generator.run_check({".claude/agents/missing.md": b"x\n"}) == 1
    assert "missing:" in capsys.readouterr().out


def test_run_check_reports_stale_expected_file(tmp_path, monkeypatch, capsys):
    generator = _isolated_generator(monkeypatch, tmp_path)
    path = tmp_path / ".claude" / "agents" / "exists.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"old\n")

    assert generator.run_check({".claude/agents/exists.md": b"new\n"}) == 1
    assert "stale:" in capsys.readouterr().out


def test_skill_name_collision_is_rejected(tmp_path, monkeypatch):
    generator = _load_generator()
    monkeypatch.setattr(generator, "ROOT", tmp_path)
    collision = tmp_path / ".opencode" / "skills" / "ody-bad"
    collision.mkdir(parents=True)
    (collision / "SKILL.md").write_text("bad\n", encoding="utf-8")

    with pytest.raises(generator.SkillNameCollisionError) as excinfo:
        generator.render()
    assert "ody-" in str(excinfo.value)


def test_run_write_preserves_empty_handwritten_ody_dir(tmp_path, monkeypatch):
    generator = _isolated_generator(monkeypatch, tmp_path)
    hand = tmp_path / ".agents" / "skills" / "ody-hand"
    hand.mkdir(parents=True)

    assert generator.run_write({}) == 0
    assert hand.is_dir()


def test_run_write_prunes_empty_parent_after_marked_skill_removal(
    tmp_path, monkeypatch
):
    generator = _isolated_generator(monkeypatch, tmp_path)
    stale = tmp_path / ".agents" / "skills" / "ody-old"
    stale.mkdir(parents=True)
    (stale / "SKILL.md").write_text(
        f"{generator.GENERATED_MD}\nbody\n", encoding="utf-8"
    )

    assert generator.run_write({}) == 0
    assert not stale.exists()


def test_local_mcp_config_check_requires_ody_and_write_adds_it(
    tmp_path, monkeypatch
):
    generator = _isolated_generator(monkeypatch, tmp_path)
    path = tmp_path / ".mcp.json"
    path.write_text(
        json.dumps({"mcpServers": {"personal": {"command": "personal"}}}),
        encoding="utf-8",
    )
    expected = {".mcp.json": generator._json_text(generator.MCP_SERVER).encode()}

    assert generator.run_check(expected) == 1
    assert generator.run_write(expected) == 0
    config = json.loads(path.read_text(encoding="utf-8"))
    assert config["mcpServers"]["personal"] == {"command": "personal"}
    assert config["mcpServers"]["ody"]["command"] == "ody-mcp"
    assert generator.run_check(expected) == 0


def test_local_codex_config_write_appends_ody_and_preserves_enabled_false(
    tmp_path, monkeypatch
):
    generator = _isolated_generator(monkeypatch, tmp_path)
    path = tmp_path / ".codex" / "config.toml"
    path.parent.mkdir(parents=True)
    path.write_text("[agents]\nenabled = false\n", encoding="utf-8")
    expected = {".codex/config.toml": generator.CODEX_CONFIG.encode()}

    assert generator.run_check(expected) == 1
    assert generator.run_write(expected) == 0
    text = path.read_text(encoding="utf-8")
    assert "enabled = false" in text
    assert "[mcp_servers.ody]" in text
    assert not text.startswith(generator.GENERATED_TOML)
    assert generator.run_check(expected) == 0


def test_local_claude_settings_check_requires_deny_and_write_merges(
    tmp_path, monkeypatch
):
    generator = _isolated_generator(monkeypatch, tmp_path)
    path = tmp_path / ".claude" / "settings.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"theme": "dark"}', encoding="utf-8")
    expected = {
        ".claude/settings.json": generator._settings_json().encode("utf-8")
    }

    assert generator.run_check(expected) == 1
    assert generator.run_write(expected) == 0
    config = json.loads(path.read_text(encoding="utf-8"))
    assert config["theme"] == "dark"
    assert config["permissions"]["deny"] == json.loads(expected[".claude/settings.json"])[
        "permissions"
    ]["deny"]
    assert generator.run_check(expected) == 0


def test_local_mcp_config_with_custom_state_path_passes_check(
    tmp_path, monkeypatch
):
    generator = _isolated_generator(monkeypatch, tmp_path)
    path = tmp_path / ".mcp.json"
    path.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "ody": {
                        "command": "ody-mcp",
                        "args": ["serve", "--state", "custom.sqlite3"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    expected = {".mcp.json": generator._json_text(generator.MCP_SERVER).encode()}

    assert generator.run_check(expected) == 0


def test_local_mcp_config_rejects_ody_without_command(tmp_path, monkeypatch):
    generator = _isolated_generator(monkeypatch, tmp_path)
    path = tmp_path / ".mcp.json"
    original = json.dumps({"mcpServers": {"ody": {"args": ["serve"]}}})
    path.write_text(original, encoding="utf-8")
    expected = {".mcp.json": generator._json_text(generator.MCP_SERVER).encode()}

    assert generator.run_check(expected) == 1
    assert generator.run_write(expected) == 1
    assert path.read_text(encoding="utf-8") == original


def test_local_mcp_config_rejects_non_string_args(tmp_path, monkeypatch):
    generator = _isolated_generator(monkeypatch, tmp_path)
    path = tmp_path / ".mcp.json"
    path.write_text(
        json.dumps(
            {"mcpServers": {"ody": {"command": "ody-mcp", "args": ["serve", 5]}}}
        ),
        encoding="utf-8",
    )
    expected = {".mcp.json": generator._json_text(generator.MCP_SERVER).encode()}

    assert generator.run_check(expected) == 1


def test_local_codex_config_rejects_ody_without_command(tmp_path, monkeypatch):
    generator = _isolated_generator(monkeypatch, tmp_path)
    path = tmp_path / ".codex" / "config.toml"
    path.parent.mkdir(parents=True)
    path.write_text('[mcp_servers.ody]\nargs = ["serve"]\n', encoding="utf-8")
    expected = {".codex/config.toml": generator.CODEX_CONFIG.encode()}

    assert generator.run_check(expected) == 1


def test_local_codex_config_rejects_non_string_args(tmp_path, monkeypatch):
    generator = _isolated_generator(monkeypatch, tmp_path)
    path = tmp_path / ".codex" / "config.toml"
    path.parent.mkdir(parents=True)
    path.write_text(
        '[mcp_servers.ody]\ncommand = "ody-mcp"\nargs = ["serve", 5]\n',
        encoding="utf-8",
    )
    expected = {".codex/config.toml": generator.CODEX_CONFIG.encode()}

    assert generator.run_check(expected) == 1


def test_local_codex_config_custom_command_and_args_passes_check(
    tmp_path, monkeypatch
):
    generator = _isolated_generator(monkeypatch, tmp_path)
    path = tmp_path / ".codex" / "config.toml"
    path.parent.mkdir(parents=True)
    path.write_text(
        '[mcp_servers.ody]\ncommand = "custom-mcp"\n'
        'args = ["serve", "--state", "custom.sqlite3"]\n',
        encoding="utf-8",
    )
    expected = {".codex/config.toml": generator.CODEX_CONFIG.encode()}

    assert generator.run_check(expected) == 0


def test_regeneration_preserves_local_config_and_restores_owner_denials(tmp_path, monkeypatch):
    generator = _isolated_generator(monkeypatch, tmp_path)
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".claude").mkdir()
    codex = (
        b'[mcp_servers.ody]\ncommand = "ody-mcp"\n'
        b'args = ["--state", "custom.sqlite3"]\n'
    )
    mcp = (
        b'{"mcpServers":{"ody":{"command":"ody-mcp",'
        b'"args":["custom.sqlite3"]},"personal":{}}}\n'
    )
    (tmp_path / ".codex/config.toml").write_bytes(codex)
    (tmp_path / ".mcp.json").write_bytes(mcp)
    settings = tmp_path / ".claude/settings.json"
    settings.write_text('{"theme":"dark","permissions":{"deny":["custom"]}}')
    expected = {
        ".codex/config.toml": b"",
        ".mcp.json": b"{}",
        ".claude/settings.json": b'{"permissions":{"deny":["owner-only"]}}',
    }
    assert generator.run_check(expected) == 1
    assert generator.run_write(expected) == 0
    assert generator.run_check(expected) == 0
    assert (tmp_path / ".codex/config.toml").read_bytes() == codex
    assert (tmp_path / ".mcp.json").read_bytes() == mcp
    assert json.loads(settings.read_bytes()) == {
        "theme": "dark",
        "permissions": {"deny": ["custom", "owner-only"]},
    }
