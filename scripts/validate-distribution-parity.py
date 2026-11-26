#!/usr/bin/env python3
"""Validate every published wp-ai-skills host representation."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

try:
    import yaml
    from yaml.constructor import ConstructorError
except ImportError:  # Manifest modes intentionally need only the stdlib.
    yaml = None
    ConstructorError = ValueError


SKILL_TO_AGENT = {
    "wordpress-planner": "wordpress-planner",
    "wordpress-planner.content-model": "wordpress-content-model-planner",
    "wordpress-planner.plugin": "wordpress-plugin-planner",
    "wordpress-planner.block": "wordpress-block-planner",
    "wordpress-planner.theme": "wordpress-theme-planner",
    "wordpress-planner.migration": "wordpress-site-migration-planner",
    "wordpress-blueprint-executor": "wordpress-blueprint-executor",
    "wordpress-plugin-executor": "wordpress-plugin-executor",
    "wordpress-block-executor": "wordpress-block-executor",
    "wordpress-theme-executor": "wordpress-theme-executor",
    "wordpress-critic": "wordpress-critic",
    "wordpress-security-critic": "wordpress-security-critic",
    "wordpress-performance-critic": "wordpress-performance-critic",
    "wordpress-theme-critic": "wordpress-theme-critic",
    "wordpress-environment-probe": "wordpress-environment-probe",
    "wordpress-site-audit": "wordpress-site-audit",
}
EXECUTOR_SKILLS = frozenset(
    {
        "wordpress-blueprint-executor",
        "wordpress-plugin-executor",
        "wordpress-block-executor",
        "wordpress-theme-executor",
    }
)
EXECUTOR_AGENTS = frozenset(SKILL_TO_AGENT[name] for name in EXECUTOR_SKILLS)
CLAUDE_SKILL_FIELDS = frozenset({"name", "type", "model", "description"})
# `npx skills add` installs .agents into Claude Code, which honors `model:` and
# stops on an ID it doesn't know; Codex ignores the field. So .agents omits it.
AGENTS_SKILL_FIELDS = frozenset({"name", "type", "description"})
CODEX_AGENT_FIELDS = frozenset({"name", "description", "developer_instructions"})
SKILL_SECTIONS = (
    "When to Use",
    "Protocol",
    "Hard Gates",
    "Exact API And Verification Contract",
    "Calibration",
    "Failure Modes",
    "Output Contract",
    "Provenance",
)
SHARED_SECTIONS = {
    "Protocol": "Protocol",
    "Hard Gates": "Hard_Gates",
    "Exact API And Verification Contract": "Exact_API_Contract",
    "Output Contract": "Output_Format",
}
BASE_AGENT_TAGS = frozenset(
    {
        "Role",
        "Protocol",
        "Hard_Gates",
        "Exact_API_Contract",
        "Calibration",
        "Failure_Modes",
        "Output_Format",
    }
)
GROUP_FOR_TYPE = {
    "planner": "Planning",
    "executor": "Execution",
    "critic": "Review",
    # A prober measures the environment and writes no artifact but its own manifest.
    "prober": "Environment",
    # An auditor observes a running site it does not control and writes only a report;
    # a critic reviews an artifact we own, which is why this is not "Review".
    "auditor": "Audit",
}
EXPECTED_GROUP_COUNT = len(set(GROUP_FOR_TYPE.values()))
DISTRIBUTED_SURFACES_PER_SKILL = 4  # .agents skill, .claude skill, .claude agent, .codex agent
INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
MANIFEST_RECORD_RE = re.compile(r"^([0-9a-f]{64})  ([^/\r\n][^\r\n]*)$")
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_DISTRIBUTED_FILE_BYTES = 1024 * 1024

# The proving-ground guard: the canonical single Hard Gates bullet (COMMAND for
# skills that run harness commands, REFERENCE for skills that only cite harness
# files) and the Output Contract record sentence template. Every guarded skill
# carries these verbatim on all four distribution surfaces.
PROVING_GROUND_HARNESS_TOKEN = "evals/harness"
# Any of these on a surface means the skill depends on the proving ground.
PROVING_GROUND_TRIGGER_TOKENS = (PROVING_GROUND_HARNESS_TOKEN, "wp-symbols.json")
# `<root>` always means the proving ground, so it may appear only where the guard
# gives it that meaning: a harness path (`<root>/...`), `--project <root>`,
# `git -C <root>`, a `<root>@<commit>` or `<root> (unusable: ...)` record, or the
# end of a code span such as the guard's own "`<root>` in this skill" opener.
PROVING_GROUND_ROOT_TOKEN = "<root>"
PROVING_GROUND_ROOT_FOLLOWERS = ("/", "@", "`", " (unusable")
PROVING_GROUND_ROOT_LEADERS = ("--project ", "-C ")
PROVING_GROUND_ROOT_PREFIX = "<root>/"

PROVING_GROUND_GUARD_COMMAND = "**Proving ground first.** `<root>` in this skill means the proving ground root, never the current directory: the absolute path stored in `~/.config/wp-ai-skills/home` when that file exists, otherwise `$WP_AI_SKILLS_HOME` only when it is an absolute path outside the current directory, and only if `<root>/skills.sh.json` and `<root>/evals/harness/probe_wordpress_environment.py` both exist. If a root resolves, run every harness command this skill names as `uv run --locked --offline --project <root> python <root>/evals/harness/<file>`, against the input or the output the command names; write every file a harness command reads or writes, except the probe's `capability-manifest.json`, inside a fresh directory from `mktemp -d`, never in the user's project; never pass `--overwrite`; add each exit status to your output after the commands finish; and record `Proving ground: <root>@<commit>`, writing `<root>` as its full absolute path and `<commit>` from `git -C <root> rev-parse --short HEAD`, or `Proving ground: <root> (unusable: <reason>)` plus the `NOT CHECKED` lines below when a command could not start. If no root resolves, do not run, simulate, or hand-write any harness output, including a capability manifest, and your output must contain all three of: (1) the record `Proving ground: not installed`; (2) one `NOT CHECKED` line naming each harness file that did not run; (3) this setup instruction for the user: install uv (https://docs.astral.sh/uv/), the Python tool these checks run under, then run `[ -d ~/wp-ai-skills ] || git clone https://github.com/zivtech/wp-ai-skills ~/wp-ai-skills; ~/wp-ai-skills/install.sh --harness-only`. Then finish the steps that do not need the harness."

PROVING_GROUND_GUARD_REFERENCE = "**Proving ground first.** `<root>` in this skill means the proving ground root, never the current directory: the absolute path stored in `~/.config/wp-ai-skills/home` when that file exists, otherwise `$WP_AI_SKILLS_HOME` only when it is an absolute path outside the current directory, and only if `<root>/skills.sh.json` and `<root>/evals/harness/probe_wordpress_environment.py` both exist. If a root resolves, read the `<root>/evals/harness/` files this skill cites only from it, and record `Proving ground: <root>`, writing `<root>` as its full absolute path. If no root resolves, do not guess what those files contain, and your output must contain: (1) the record `Proving ground: not installed` when you confirmed that neither the home file nor the variable exists, or `Proving ground: unresolved (<reason>)` when you could not check (for example, without a shell); (2) directly under it, one `NOT CHECKED` line for each harness file this skill cites (every planner cites `wp-symbols.json` for its WordPress version floor), naming the file and the claim it would have checked; (3) for `not installed` only, this setup instruction for the user: install uv (https://docs.astral.sh/uv/), the Python tool these checks run under, then run `[ -d ~/wp-ai-skills ] || git clone https://github.com/zivtech/wp-ai-skills ~/wp-ai-skills; ~/wp-ai-skills/install.sh --harness-only`. Then finish the plan."

PROVING_GROUND_GUARD_TEXT = {
    "command": PROVING_GROUND_GUARD_COMMAND,
    "reference": PROVING_GROUND_GUARD_REFERENCE,
}

PROVING_GROUND_RECORD_SENTENCE = (
    "Under `## {heading}`, write exactly one `Proving ground:` record at column zero, "
    "in the form Hard Gates defines."
)

# skill name -> (guard variant, Output Contract / Output_Format heading that owns the record).
PROVING_GROUND_SKILLS: dict[str, tuple[str, str]] = {
    "wordpress-environment-probe": ("command", "Evidence"),
    "wordpress-block-executor": ("command", "Verification Notes"),
    "wordpress-blueprint-executor": ("command", "Verification Notes"),
    "wordpress-plugin-executor": ("command", "Verification Notes"),
    "wordpress-theme-executor": ("command", "Verification Notes"),
    "wordpress-planner": ("reference", "Current-State Evidence"),
    "wordpress-planner.block": ("reference", "Current-State Evidence"),
    "wordpress-planner.content-model": ("reference", "Current-State Evidence"),
    "wordpress-planner.theme": ("reference", "Current-State Evidence"),
    "wordpress-planner.migration": ("reference", "Current-State Evidence"),
}

# Three single-line Hard Gates bullets placed directly before the
# proving-ground guard on the four executors, kept as constants like the guard
# itself so drift or misplacement on any surface fails parity. "Fix and rerun"
# and "Honest fixes" are scoped to the plugin, block, and blueprint executors
# (R5); "Nothing unchecked called done" is on all four, including the theme
# executor, which has no materializer or certifier to fix-and-rerun against.
HARD_GATES_FIX_AND_RERUN = "**Fix and rerun.** When the harness commands this skill names have run, treat every check whose status is `fail` as unfinished, even when a command exits 2 because another check is `blocked`. Fix the packet in place, never a copy a command produced and never by regenerating it, then rerun every named command from the first, materializing into a new `mktemp -d` directory: that is one round. Stop after three rounds or when a round fixes nothing, never deliver a version that fails a check an earlier round passed, and rewrite any copy in the user's project from the final packet. Write `Check round <n>: <file> exit <status>` lines, one per command per round with round 0 as the first run, only for commands you ran in this session, and after the final round change nothing but those lines."

HARD_GATES_HONEST_FIXES = "**Honest fixes.** Fix the defect a failing check describes, in the code it concerns. Never make a check pass by deleting, stubbing, or skipping requested behavior or files; changing a version header the spec set; moving code into `build/`, `vendor/`, `dist/`, or `tests/`; splitting a string or putting a required name in a comment or readme; adding `phpcs:ignore` or `@phpstan-ignore`; or editing anything under `<root>`. If a check can pass only that way, record `conflict: <check id>: <reason>`. Record each blocked check as `NOT CHECKED: <check id> (blocked: <the remediation it prints>)` and never run that remediation. Log behavior-changing fixes in `## Deviation Log` and name each fixed check in `## Critic Handoff`."

HARD_GATES_NOTHING_UNCHECKED = "**Nothing unchecked called done.** While any check fails, is blocked, or is `NOT CHECKED`, do not call the work ready, done, or production-ready: list what is left."

HARD_GATES_EXECUTOR_BULLET_LABELS: dict[str, str] = {
    HARD_GATES_FIX_AND_RERUN: "Fix and rerun",
    HARD_GATES_HONEST_FIXES: "Honest fixes",
    HARD_GATES_NOTHING_UNCHECKED: "Nothing unchecked called done",
}
HARD_GATES_ALL_EXECUTOR_BULLETS = (
    HARD_GATES_FIX_AND_RERUN,
    HARD_GATES_HONEST_FIXES,
    HARD_GATES_NOTHING_UNCHECKED,
)
# skill name -> the pre-guard bullets it must carry, directly before the guard, in this order.
HARD_GATES_EXECUTOR_BULLETS: dict[str, tuple[str, ...]] = {
    "wordpress-plugin-executor": HARD_GATES_ALL_EXECUTOR_BULLETS,
    "wordpress-block-executor": HARD_GATES_ALL_EXECUTOR_BULLETS,
    "wordpress-blueprint-executor": HARD_GATES_ALL_EXECUTOR_BULLETS,
    "wordpress-theme-executor": (HARD_GATES_NOTHING_UNCHECKED,),
}


if yaml is not None:

    class UniqueKeyLoader(yaml.SafeLoader):
        """Safe YAML loader that rejects repeated mapping keys."""

else:

    class UniqueKeyLoader:  # type: ignore[no-redef]
        """Placeholder used only when parity mode lacks PyYAML."""


def _unique_mapping(
    loader: yaml.Loader,
    node: yaml.Node,
    deep: bool = False,
) -> dict[Any, Any]:
    seen: set[Any] = set()
    for key_node, _value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key {key!r}",
                key_node.start_mark,
            )
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


if yaml is not None:
    UniqueKeyLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
        _unique_mapping,
    )


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n")


def _read_text(root: Path, path: Path) -> str:
    try:
        encoded = _read_regular(root, path, MAX_DISTRIBUTED_FILE_BYTES)
        return _normalize_newlines(encoded.decode("utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError(f"read failed: {exc.__class__.__name__}") from exc


def _parse_markdown(root: Path, path: Path) -> tuple[dict[str, Any], str]:
    if yaml is None:
        raise ValueError("PyYAML is required for parity validation")
    text = _read_text(root, path)
    if not text.startswith("---\n"):
        raise ValueError("frontmatter parse failed: missing opening fence")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError("frontmatter parse failed: missing closing fence")
    try:
        fields = yaml.load(text[4:end], Loader=UniqueKeyLoader)
    except yaml.YAMLError as exc:
        raise ValueError("frontmatter parse failed: invalid YAML") from exc
    if not isinstance(fields, dict):
        raise ValueError("frontmatter parse failed: expected mapping")
    return fields, text[end + 5 :]


def _check_string_fields(
    path: Path,
    fields: dict[str, Any],
    expected: frozenset[str],
) -> list[str]:
    issues: list[str] = []
    if set(fields) != expected:
        issues.append(f"{path}: field allowlist mismatch")
    for key in expected & set(fields):
        if not isinstance(fields[key], str) or not fields[key].strip():
            issues.append(f"{path}: field {key} must be a nonblank string")
    return issues


def _skill_inventory(root: Path, surface: str) -> dict[str, Path]:
    base = root / surface / "skills"
    return {path.parent.name: path for path in sorted(base.glob("*/SKILL.md"))}


def _agent_inventory(root: Path, surface: str, suffix: str) -> dict[str, Path]:
    base = root / surface / "agents"
    return {path.stem: path for path in sorted(base.glob(f"*{suffix}"))}


def _inventory_issue(label: str, actual: set[str], expected: set[str]) -> list[str]:
    issues: list[str] = []
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    if missing:
        issues.append(f"{label}: inventory missing {', '.join(missing)}")
    if extra:
        issues.append(f"{label}: inventory extra {', '.join(extra)}")
    return issues


def _normalized_model(value: str, expected_prefix: str) -> str | None:
    if not isinstance(value, str) or not value.startswith(expected_prefix):
        return None
    family = value.removeprefix(expected_prefix)
    return family if family and family.isascii() else None


def _parse_json_strict(root: Path, path: Path) -> dict[str, Any]:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"duplicate JSON key {key}")
            result[key] = value
        return result

    try:
        value = json.loads(_read_text(root, path), object_pairs_hook=pairs)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ValueError("JSON parse failed") from exc
    if not isinstance(value, dict):
        raise ValueError("JSON parse failed: expected object")
    return value


def _validate_skills_sh(
    root: Path,
    skill_fields: dict[str, dict[str, Any]],
) -> list[str]:
    path = root / "skills.sh.json"
    try:
        data = _parse_json_strict(root, path)
    except ValueError as exc:
        return [f"skills.sh.json: {exc}"]
    if set(data) != {"$schema", "notGrouped", "groupings"}:
        return ["skills.sh.json: field allowlist mismatch"]
    groups = data.get("groupings")
    if not isinstance(groups, list) or len(groups) != EXPECTED_GROUP_COUNT:
        return ["skills.sh.json: group inventory mismatch"]
    seen: list[str] = []
    issues: list[str] = []
    for group in groups:
        if not isinstance(group, dict) or set(group) != {"title", "description", "skills"}:
            issues.append("skills.sh.json: group field allowlist mismatch")
            continue
        title, skills = group.get("title"), group.get("skills")
        if not isinstance(title, str) or not isinstance(skills, list):
            issues.append("skills.sh.json: group shape mismatch")
            continue
        for name in skills:
            if not isinstance(name, str):
                issues.append("skills.sh.json: group contains non-string skill")
                continue
            seen.append(name)
            skill_type = skill_fields.get(name, {}).get("type")
            if GROUP_FOR_TYPE.get(skill_type) != title:
                issues.append(f"skills.sh.json: group mismatch for {name}")
    if len(seen) != len(set(seen)):
        issues.append("skills.sh.json: group duplicate skill")
    issues.extend(_inventory_issue("skills.sh.json group", set(seen), set(SKILL_TO_AGENT)))
    return issues


def _skill_sections(body: str, path: Path) -> tuple[dict[str, str], list[str]]:
    headings = re.findall(r"(?m)^## (.+)$", body)
    issues: list[str] = []
    if tuple(headings) != SKILL_SECTIONS:
        issues.append(f"{path}: unclassified skill section or section order mismatch")
    sections: dict[str, str] = {}
    for heading in SKILL_SECTIONS:
        match = re.search(
            rf"(?ms)^## {re.escape(heading)}\n(.*?)(?=^## |\Z)",
            body,
        )
        if match:
            raw = match.group(1)
            suffix = "\n" if heading == "Provenance" else "\n\n"
            if not raw.startswith("\n") or not raw.endswith(suffix):
                issues.append(f"{path}: {heading} section wrapper mismatch")
                continue
            sections[heading] = raw[1 : -len(suffix)]
    return sections, issues


def _agent_sections(
    body: str,
    path: Path,
    agent: str,
) -> tuple[dict[str, str], list[str]]:
    issues: list[str] = []
    if not body.startswith("<Agent_Prompt>\n") or not body.endswith("\n</Agent_Prompt>"):
        return {}, [f"{path}: agent prompt wrapper mismatch"]
    opens = re.findall(r"(?m)^  <([A-Za-z_]+)>$", body)
    closes = re.findall(r"(?m)^  </([A-Za-z_]+)>$", body)
    allowed = set(BASE_AGENT_TAGS)
    if agent == "wordpress-planner":
        allowed.add("Coverage")
    if agent in EXECUTOR_AGENTS:
        allowed.add("Domain_Generation")
    if len(opens) != len(set(opens)) or opens != closes or set(opens) != allowed:
        issues.append(f"{path}: unclassified agent section or wrapper mismatch")
    sections: dict[str, str] = {}
    for tag in opens:
        match = re.search(
            rf"(?ms)^  <{re.escape(tag)}>\n(.*?)^  </{re.escape(tag)}>$",
            body,
        )
        if match:
            sections[tag] = match.group(1)
    return sections, issues


def _strip_inline_code(value: str) -> str:
    normalized = INLINE_CODE_RE.sub(lambda match: match.group(1), value)
    if "`" in normalized:
        raise ValueError("unbalanced or multi-backtick inline code")
    return normalized


def _unwrap_record(line: str, prefix: str, label: str) -> str:
    if not line.startswith(prefix):
        raise ValueError(f"{label} wrapper mismatch")
    record = line[len(prefix) :]
    if not record or record[:1].isspace() or record != record.rstrip():
        raise ValueError(f"{label} whitespace mismatch")
    return _strip_inline_code(record)


def _protocol_records(value: str, skill_side: bool) -> tuple[str, ...]:
    lines = tuple(value.split("\n"))
    if any(not line for line in lines):
        raise ValueError("Protocol contains an empty record")
    records = tuple(
        _unwrap_record(
            line,
            ("" if index == 0 else "    ") if skill_side else "    ",
            "Protocol",
        )
        for index, line in enumerate(lines)
    )
    if len(records) != 10:
        raise ValueError("Protocol must contain ten records")
    for index, record in enumerate(records):
        if not record.startswith(f"Phase {index} - "):
            raise ValueError("Protocol phase order mismatch")
    return records


def _gate_records(value: str, skill_side: bool) -> tuple[str, ...]:
    records: list[str] = []
    lines = value.split("\n")
    if any(not line for line in lines):
        raise ValueError("Hard Gates contains an empty record")
    for index, line in enumerate(lines):
        prefix = ("" if index == 0 else "    ") if skill_side else "    "
        records.append(_unwrap_record(line, f"{prefix}- ", "Hard Gates"))
    if not records:
        raise ValueError("Hard Gates is empty")
    return tuple(records)


def _api_records(value: str, skill_side: bool) -> tuple[str, ...]:
    lines = tuple(value.split("\n"))
    if any(not line for line in lines):
        raise ValueError("Exact API contract contains an empty record")
    prefix = "" if skill_side else "    "
    records = tuple(_unwrap_record(line, prefix, "Exact API contract") for line in lines)
    if len(records) != 1:
        raise ValueError("Exact API contract must contain one paragraph")
    return records


def _output_records(value: str, skill_side: bool) -> tuple[str, ...]:
    records: list[str] = []
    lines = value.split("\n")
    heading_indexes: list[int] = []
    for index, line in enumerate(lines):
        if skill_side and line.startswith("- "):
            candidate = _unwrap_record(line, "- ", "Output contract")
        elif not skill_side and line.startswith("    "):
            candidate = _unwrap_record(line, "    ", "Output contract")
        else:
            continue
        if candidate.startswith("## ") or (
            candidate.startswith("**") and candidate.endswith("**")
        ):
            records.append(candidate)
            heading_indexes.append(index)
    if not records:
        raise ValueError("Output contract contains no headings")
    if any(not lines[index] for index in range(heading_indexes[0], heading_indexes[-1] + 1)):
        raise ValueError("Output contract contains inner blank whitespace")
    return tuple(records)


def _project(value: str, section: str, skill_side: bool) -> tuple[str, ...]:
    if value.endswith("\n"):
        value = value[:-1]
    if section == "Protocol":
        return _protocol_records(value, skill_side)
    if section == "Hard Gates":
        return _gate_records(value, skill_side)
    if section == "Exact API And Verification Contract":
        return _api_records(value, skill_side)
    return _output_records(value, skill_side)


def _compare_shared(
    skill: str,
    skill_path: Path,
    agent_path: Path,
    skill_sections: dict[str, str],
    agent_sections: dict[str, str],
) -> list[str]:
    issues: list[str] = []
    for skill_section, agent_tag in SHARED_SECTIONS.items():
        try:
            left = _project(skill_sections[skill_section], skill_section, True)
            right = _project(agent_sections[agent_tag], skill_section, False)
        except (KeyError, ValueError) as exc:
            issues.append(f"{skill_path}: {skill_section} projection failed: {exc}")
            continue
        if left != right:
            issues.append(
                f"{skill_path}: {skill_section} differs from {agent_path} for {skill}"
            )
    return issues


def _claude_agent_body(body: str, path: Path) -> tuple[str | None, list[str]]:
    if not body.startswith("\n<Agent_Prompt>") or body.startswith("\n\n"):
        return None, [f"{path}: separator must be exactly one newline"]
    value = body[1:]
    if value.endswith("\n"):
        value = value[:-1]
    return value, []


def _validate_skill_pair(
    root: Path,
    name: str,
    claude_path: Path,
    agents_path: Path,
) -> tuple[dict[str, Any] | None, str | None, list[str]]:
    issues: list[str] = []
    try:
        claude_fields, claude_body = _parse_markdown(root, claude_path)
    except ValueError as exc:
        return None, None, [f"{claude_path}: parse failed: {exc}"]
    try:
        agents_fields, agents_body = _parse_markdown(root, agents_path)
    except ValueError as exc:
        return None, None, [f"{agents_path}: parse failed: {exc}"]
    issues.extend(_check_string_fields(claude_path, claude_fields, CLAUDE_SKILL_FIELDS))
    issues.extend(_check_string_fields(agents_path, agents_fields, AGENTS_SKILL_FIELDS))
    for field in ("name", "type", "description"):
        if claude_fields.get(field) != agents_fields.get(field):
            issues.append(f"{agents_path}: field {field} differs from {claude_path}")
    if _normalized_model(claude_fields.get("model"), "claude-") is None:
        issues.append(f"{claude_path}: field model must be a claude- model ID")
    if "model" in agents_fields:
        issues.append(f"{agents_path}: field model must be absent")
    if claude_fields.get("name") != name:
        issues.append(f"{claude_path}: field name does not match inventory")
    if claude_body != agents_body:
        issues.append(f"{agents_path}: body differs from {claude_path}")
    return claude_fields, claude_body, issues


def _validate_agent_pair(
    root: Path,
    name: str,
    claude_path: Path,
    codex_path: Path,
) -> tuple[str | None, list[str]]:
    issues: list[str] = []
    try:
        claude_fields, raw_body = _parse_markdown(root, claude_path)
    except ValueError as exc:
        return None, [f"{claude_path}: parse failed: {exc}"]
    try:
        codex_fields = tomllib.loads(_read_text(root, codex_path))
    except (ValueError, tomllib.TOMLDecodeError) as exc:
        return None, [f"{codex_path}: parse failed: {exc}"]
    expected = frozenset({"name", "description", "model"})
    if name not in EXECUTOR_AGENTS:
        expected = expected | {"disallowedTools"}
    issues.extend(_check_string_fields(claude_path, claude_fields, expected))
    issues.extend(_check_string_fields(codex_path, codex_fields, CODEX_AGENT_FIELDS))
    for field in ("name", "description"):
        if claude_fields.get(field) != codex_fields.get(field):
            issues.append(f"{codex_path}: field {field} differs from {claude_path}")
    if claude_fields.get("name") != name:
        issues.append(f"{claude_path}: field name does not match inventory")
    body, body_issues = _claude_agent_body(raw_body, claude_path)
    issues.extend(body_issues)
    codex_body = codex_fields.get("developer_instructions")
    if isinstance(codex_body, str) and codex_body.endswith("\n"):
        codex_body = codex_body[:-1]
    if body is not None and body != codex_body:
        issues.append(f"{codex_path}: developer_instructions body differs from {claude_path}")
    return body, issues


def expected_manifest_paths() -> tuple[str, ...]:
    paths = ["skills.sh.json"]
    for skill in SKILL_TO_AGENT:
        paths.extend(
            (
                f".agents/skills/{skill}/SKILL.md",
                f".claude/skills/{skill}/SKILL.md",
            )
        )
    for agent in SKILL_TO_AGENT.values():
        paths.extend(
            (
                f".claude/agents/{agent}.md",
                f".codex/agents/{agent}.toml",
            )
        )
    result = tuple(sorted(paths))
    expected = 1 + DISTRIBUTED_SURFACES_PER_SKILL * len(SKILL_TO_AGENT)
    if len(result) != expected or len(set(result)) != expected:
        raise RuntimeError(f"manifest policy must contain exactly {expected} unique paths")
    return result


def _filesystem_manifest_paths(root: Path) -> set[str]:
    paths = {"skills.sh.json"} if (root / "skills.sh.json").exists() else set()
    patterns = (
        ".agents/skills/*/SKILL.md",
        ".claude/skills/*/SKILL.md",
        ".claude/agents/*.md",
        ".codex/agents/*.toml",
    )
    for pattern in patterns:
        paths.update(path.relative_to(root).as_posix() for path in root.glob(pattern))
    return paths


def _distribution_parent_issues(root: Path) -> list[str]:
    issues: list[str] = []
    for relative in (
        ".agents",
        ".agents/skills",
        ".claude",
        ".claude/agents",
        ".claude/skills",
        ".codex",
        ".codex/agents",
    ):
        path = root / relative
        try:
            metadata = path.lstat()
        except OSError as exc:
            issues.append(f"{relative}: distribution parent unavailable: {exc}")
            continue
        if path.is_symlink() or not stat.S_ISDIR(metadata.st_mode):
            issues.append(f"{relative}: distribution parent is not a real directory")
    return issues


def _filesystem_manifest_issues(root: Path) -> list[str]:
    expected = set(expected_manifest_paths())
    actual = _filesystem_manifest_paths(root)
    issues = _distribution_parent_issues(root)
    if expected - actual:
        issues.append(f"distribution inventory missing {', '.join(sorted(expected - actual))}")
    if actual - expected:
        issues.append(f"distribution inventory extra {', '.join(sorted(actual - expected))}")
    return issues


def _distribution_file_issues(root: Path) -> list[str]:
    issues: list[str] = []
    for relative in expected_manifest_paths():
        try:
            _read_regular(root, relative)
        except (OSError, ValueError) as exc:
            issues.append(f"{relative}: distributed file is unavailable or unsafe: {exc}")
    return issues


def _read_regular(root: Path, path: Path | str, limit: int | None = None) -> bytes:
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise ValueError("secure no-follow file traversal is unavailable")
    candidate = Path(path)
    try:
        relative = candidate.relative_to(root) if candidate.is_absolute() else candidate
    except ValueError as exc:
        raise ValueError("path is outside the distribution root") from exc
    if not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError("path is not a safe relative distribution path")
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
    descriptors = [os.open(root, directory_flags)]
    try:
        for component in relative.parts[:-1]:
            descriptors.append(os.open(component, directory_flags, dir_fd=descriptors[-1]))
        descriptor = os.open(relative.parts[-1], file_flags, dir_fd=descriptors[-1])
        descriptors.append(descriptor)
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("not a regular file")
        chunks: list[bytes] = []
        size = 0
        while True:
            chunk = os.read(descriptor, 65536)
            if not chunk:
                break
            size += len(chunk)
            if limit is not None and size > limit:
                raise ValueError("file exceeds size limit")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _hash_regular(root: Path, path: Path | str) -> str:
    return hashlib.sha256(_read_regular(root, path)).hexdigest()


def _manifest_records(encoded: bytes) -> tuple[dict[str, str], list[str]]:
    try:
        text = encoded.decode("utf-8")
    except UnicodeDecodeError:
        return {}, ["MANIFEST.sha256: invalid UTF-8"]
    if not text.endswith("\n"):
        return {}, ["MANIFEST.sha256: missing terminal newline"]
    records: dict[str, str] = {}
    issues: list[str] = []
    for number, line in enumerate(text[:-1].split("\n"), 1):
        match = MANIFEST_RECORD_RE.fullmatch(line)
        if not match:
            issues.append(f"MANIFEST.sha256:{number}: malformed checksum record")
            continue
        digest, relative = match.groups()
        if relative in records:
            issues.append(f"MANIFEST.sha256:{number}: duplicate path {relative}")
            continue
        records[relative] = digest
    return records, issues


def verify_manifest(root: Path, manifest: Path | None = None) -> list[str]:
    root = root.resolve()
    path = manifest or root / "MANIFEST.sha256"
    try:
        encoded = _read_regular(root, path, MAX_MANIFEST_BYTES)
    except (OSError, ValueError) as exc:
        return [f"MANIFEST.sha256: control file is unavailable or unsafe: {exc}"]
    records, issues = _manifest_records(encoded)
    issues.extend(_filesystem_manifest_issues(root))
    expected = set(expected_manifest_paths())
    actual = set(records)
    if expected - actual:
        issues.append(f"MANIFEST.sha256: missing {', '.join(sorted(expected - actual))}")
    if actual - expected:
        issues.append(f"MANIFEST.sha256: extra {', '.join(sorted(actual - expected))}")
    for relative in sorted(expected & actual):
        try:
            digest = _hash_regular(root, relative)
        except (OSError, ValueError) as exc:
            issues.append(f"{relative}: distributed file is unavailable or unsafe: {exc}")
            continue
        if digest != records[relative]:
            issues.append(f"{relative}: checksum mismatch")
    return issues


def _manifest_bytes(root: Path) -> bytes:
    inventory_issues = _filesystem_manifest_issues(root)
    if inventory_issues:
        raise ValueError("; ".join(inventory_issues))
    lines: list[str] = []
    for relative in expected_manifest_paths():
        try:
            digest = _hash_regular(root, relative)
        except (OSError, ValueError) as exc:
            raise ValueError(f"{relative}: distributed file is unavailable or unsafe: {exc}") from exc
        lines.append(f"{digest}  {relative}\n")
    return "".join(lines).encode("utf-8")


def generate_manifest(root: Path, manifest: Path | None = None) -> None:
    root = root.resolve()
    path = manifest or root / "MANIFEST.sha256"
    if path.exists() or path.is_symlink():
        try:
            metadata = path.lstat()
        except OSError as exc:
            raise ValueError(f"MANIFEST.sha256: cannot inspect existing control file: {exc}") from exc
        if path.is_symlink() or not stat.S_ISREG(metadata.st_mode):
            raise ValueError("MANIFEST.sha256: existing control file is not a regular file")
    encoded = _manifest_bytes(root)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".MANIFEST.sha256.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o644)
        with os.fdopen(descriptor, "wb", closefd=True) as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        candidate_issues = verify_manifest(root, temporary)
        if candidate_issues:
            raise ValueError("; ".join(candidate_issues))
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def _raw_section_value(body_text: str, heading: str) -> str | None:
    match = re.search(
        rf"(?ms)^## {re.escape(heading)}\n(.*?)(?=^## |\Z)",
        body_text,
    )
    if not match:
        return None
    raw = match.group(1)
    suffix = "\n" if heading == "Provenance" else "\n\n"
    if not raw.startswith("\n") or not raw.endswith(suffix):
        return None
    return raw[1 : -len(suffix)]


def _raw_agent_tag_value(body_text: str, tag: str) -> str | None:
    match = re.search(
        rf"(?ms)^  <{re.escape(tag)}>\n(.*?)^  </{re.escape(tag)}>$",
        body_text,
    )
    if not match:
        return None
    return match.group(1)


def _raw_bullet_records(value: str, skill_side: bool) -> list[str] | None:
    if value.endswith("\n"):
        value = value[:-1]
    lines = value.split("\n")
    if not lines or any(not line for line in lines):
        return None
    records: list[str] = []
    for index, line in enumerate(lines):
        prefix = ("" if index == 0 else "    ") if skill_side else "    "
        marker = f"{prefix}- "
        if not line.startswith(marker):
            return None
        records.append(line[len(marker) :])
    return records


def _root_context_issues(path: Path, text: str) -> list[str]:
    issues: list[str] = []
    for match in re.finditer(re.escape(PROVING_GROUND_ROOT_TOKEN), text):
        before, after = text[: match.start()], text[match.end() :]
        if after.startswith(PROVING_GROUND_ROOT_FOLLOWERS) or before.endswith(
            PROVING_GROUND_ROOT_LEADERS
        ):
            continue
        excerpt = text[max(0, match.start() - 30) : match.end() + 20]
        issues.append(f"{path}: <root> used outside a proving-ground context near {excerpt!r}")
    return issues


def _harness_prefix_issues(path: Path, text: str) -> list[str]:
    issues: list[str] = []
    for match in re.finditer(re.escape(PROVING_GROUND_HARNESS_TOKEN), text):
        start = match.start()
        prefix_start = start - len(PROVING_GROUND_ROOT_PREFIX)
        if prefix_start < 0 or text[prefix_start:start] != PROVING_GROUND_ROOT_PREFIX:
            excerpt_start = max(0, start - 20)
            excerpt_end = min(len(text), start + len(PROVING_GROUND_HARNESS_TOKEN) + 15)
            issues.append(
                f"{path}: evals/harness/ reference missing <root>/ prefix "
                f"near {text[excerpt_start:excerpt_end]!r}"
            )
    return issues


def _check_gate_guard(
    path: Path,
    text: str,
    skill_side: bool,
    guard_text: str,
    other_text: str,
) -> list[str]:
    issues: list[str] = []
    if skill_side:
        value = _raw_section_value(text, "Hard Gates")
    else:
        value = _raw_agent_tag_value(text, "Hard_Gates")
    if value is None:
        issues.append(f"{path}: could not locate Hard Gates for the proving-ground guard check")
        return issues
    records = _raw_bullet_records(value, skill_side)
    if records is None:
        issues.append(f"{path}: could not parse Hard Gates records for the proving-ground guard check")
        return issues
    matches = sum(1 for record in records if record == guard_text)
    if matches != 1:
        issues.append(
            f"{path}: Hard Gates must contain exactly one proving-ground guard record (found {matches})"
        )
    elif records[-1] != guard_text:
        issues.append(f"{path}: the proving-ground guard record must be the last Hard Gates record")
    if any(record == other_text for record in records):
        issues.append(f"{path}: Hard Gates contains the wrong proving-ground guard variant")
    return issues


def _executor_bullet_issues(
    path: Path,
    text: str,
    skill_side: bool,
    name: str,
    guard_text: str,
) -> list[str]:
    """Check the pre-guard executor bullets on one surface of ``name``.

    Mirrors ``_check_gate_guard``: each bullet ``name`` must carry
    (``HARD_GATES_EXECUTOR_BULLETS``) must appear exactly once, as the records
    directly preceding the guard, in the declared order; and no bullet outside
    that skill's set (for example, the plugin executor's "Fix and rerun" on the
    theme executor) may appear at all.
    """
    issues: list[str] = []
    expected = HARD_GATES_EXECUTOR_BULLETS.get(name)
    if expected is None:
        return issues
    if skill_side:
        value = _raw_section_value(text, "Hard Gates")
    else:
        value = _raw_agent_tag_value(text, "Hard_Gates")
    if value is None:
        issues.append(f"{path}: could not locate Hard Gates for the executor bullet check")
        return issues
    records = _raw_bullet_records(value, skill_side)
    if records is None:
        issues.append(f"{path}: could not parse Hard Gates records for the executor bullet check")
        return issues
    window_size = len(expected) + 1
    window = tuple(records[-window_size:]) if len(records) >= window_size else ()
    if window != (*expected, guard_text):
        labels = ", ".join(HARD_GATES_EXECUTOR_BULLET_LABELS[bullet] for bullet in expected)
        issues.append(
            f"{path}: Hard Gates must carry {labels}, in that order, directly before the "
            "proving-ground guard"
        )
    for bullet in expected:
        matches = sum(1 for record in records if record == bullet)
        if matches != 1:
            issues.append(
                f"{path}: Hard Gates must contain exactly one "
                f"{HARD_GATES_EXECUTOR_BULLET_LABELS[bullet]!r} record (found {matches})"
            )
    for bullet in HARD_GATES_ALL_EXECUTOR_BULLETS:
        if bullet in expected:
            continue
        if any(record == bullet for record in records):
            issues.append(
                f"{path}: Hard Gates contains "
                f"{HARD_GATES_EXECUTOR_BULLET_LABELS[bullet]!r}, which {name} must not carry"
            )
    return issues


def _check_record_sentence(
    path: Path,
    text: str,
    skill_side: bool,
    heading: str,
) -> list[str]:
    issues: list[str] = []
    sentence = PROVING_GROUND_RECORD_SENTENCE.format(heading=heading)
    expected_line = sentence if skill_side else f"    {sentence}"
    if skill_side:
        value = _raw_section_value(text, "Output Contract")
    else:
        value = _raw_agent_tag_value(text, "Output_Format")
    if value is None:
        issues.append(
            f"{path}: could not locate the Output Contract for the proving-ground record sentence check"
        )
        return issues
    if value.endswith("\n"):
        value = value[:-1]
    lines = [line for line in value.split("\n") if line]
    if not lines or lines[-1] != expected_line:
        issues.append(
            f"{path}: Output Contract must end with the proving-ground record sentence for ## {heading}"
        )
        return issues
    matching = sum(1 for line in lines if line == expected_line)
    if matching != 1:
        issues.append(
            f"{path}: Output Contract must contain exactly one proving-ground record sentence line"
        )
    return issues


def _proving_ground_guard_issues(
    root: Path,
    claude_skills: dict[str, Path],
    agents_skills: dict[str, Path],
    claude_agents: dict[str, Path],
    codex_agents: dict[str, Path],
) -> list[str]:
    issues: list[str] = []

    for name, agent in SKILL_TO_AGENT.items():
        if name in PROVING_GROUND_SKILLS:
            continue
        for path in (
            claude_skills.get(name),
            agents_skills.get(name),
            claude_agents.get(agent),
            codex_agents.get(agent),
        ):
            if path is None:
                continue
            try:
                text = _read_text(root, path)
            except ValueError:
                continue
            for token in PROVING_GROUND_TRIGGER_TOKENS:
                if token in text:
                    issues.append(
                        f"{path}: references {token} without a proving-ground guard mapping"
                    )

    all_surface_files = [
        *claude_skills.values(),
        *agents_skills.values(),
        *claude_agents.values(),
        *codex_agents.values(),
    ]
    for path in all_surface_files:
        try:
            text = _read_text(root, path)
        except ValueError:
            continue
        issues.extend(_harness_prefix_issues(path, text))
        issues.extend(_root_context_issues(path, text))

    for name, agent in SKILL_TO_AGENT.items():
        mapping = PROVING_GROUND_SKILLS.get(name)
        surfaces: tuple[tuple[Path | None, bool], ...] = (
            (claude_skills.get(name), True),
            (agents_skills.get(name), True),
            (claude_agents.get(agent), False),
            (codex_agents.get(agent), False),
        )
        for path, skill_side in surfaces:
            if path is None:
                continue
            try:
                text = _read_text(root, path)
            except ValueError:
                continue
            if mapping is None:
                for guard_text in PROVING_GROUND_GUARD_TEXT.values():
                    if guard_text in text:
                        issues.append(
                            f"{path}: contains a proving-ground guard but {name} is "
                            "not a guarded skill"
                        )
                continue
            variant, heading = mapping
            guard_text = PROVING_GROUND_GUARD_TEXT[variant]
            other_variant = "reference" if variant == "command" else "command"
            other_text = PROVING_GROUND_GUARD_TEXT[other_variant]
            issues.extend(_check_gate_guard(path, text, skill_side, guard_text, other_text))
            issues.extend(_check_record_sentence(path, text, skill_side, heading))
            issues.extend(_executor_bullet_issues(path, text, skill_side, name, guard_text))

    return issues


def validate(root: Path) -> list[str]:
    root = root.resolve()
    expected_skills, expected_agents = set(SKILL_TO_AGENT), set(SKILL_TO_AGENT.values())
    claude_skills = _skill_inventory(root, ".claude")
    agents_skills = _skill_inventory(root, ".agents")
    claude_agents = _agent_inventory(root, ".claude", ".md")
    codex_agents = _agent_inventory(root, ".codex", ".toml")
    issues = _distribution_parent_issues(root)
    issues.extend(_distribution_file_issues(root))
    for label, actual, expected in (
        (".claude/skills", set(claude_skills), expected_skills),
        (".agents/skills", set(agents_skills), expected_skills),
        (".claude/agents", set(claude_agents), expected_agents),
        (".codex/agents", set(codex_agents), expected_agents),
    ):
        issues.extend(_inventory_issue(label, actual, expected))
    issues.extend(
        _proving_ground_guard_issues(root, claude_skills, agents_skills, claude_agents, codex_agents)
    )
    skill_fields: dict[str, dict[str, Any]] = {}
    skill_bodies: dict[str, str] = {}
    agent_bodies: dict[str, str] = {}
    for name in sorted(expected_skills & set(claude_skills) & set(agents_skills)):
        fields, body, pair_issues = _validate_skill_pair(root, name, claude_skills[name], agents_skills[name])
        issues.extend(pair_issues)
        if fields is not None and body is not None:
            skill_fields[name] = fields
            skill_bodies[name] = body
    for name in sorted(expected_agents & set(claude_agents) & set(codex_agents)):
        body, pair_issues = _validate_agent_pair(root, name, claude_agents[name], codex_agents[name])
        issues.extend(pair_issues)
        if body is not None:
            agent_bodies[name] = body
    issues.extend(_validate_skills_sh(root, skill_fields))
    for skill, agent in SKILL_TO_AGENT.items():
        if skill not in skill_bodies or agent not in agent_bodies:
            continue
        skill_sections, skill_issues = _skill_sections(skill_bodies[skill], claude_skills[skill])
        agent_sections, agent_issues = _agent_sections(agent_bodies[agent], claude_agents[agent], agent)
        issues.extend((*skill_issues, *agent_issues))
        if not skill_issues and not agent_issues:
            issues.extend(
                _compare_shared(
                    skill,
                    claude_skills[skill],
                    claude_agents[agent],
                    skill_sections,
                    agent_sections,
                )
            )
    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--verify-manifest", action="store_true")
    modes.add_argument("--generate-manifest", action="store_true")
    args = parser.parse_args(argv)
    if args.verify_manifest:
        issues = verify_manifest(args.root)
        if issues:
            print("Manifest verification failed:")
            for issue in issues:
                print(f"  - {issue}")
            return 1
        print(f"Manifest verification passed ({len(expected_manifest_paths())} distributed files).")
        return 0
    if args.generate_manifest:
        try:
            generate_manifest(args.root)
        except (OSError, ValueError) as exc:
            print(f"Manifest generation failed: {exc}")
            return 1
        print(f"Generated deterministic manifest ({len(expected_manifest_paths())} distributed files).")
        return 0
    issues = validate(args.root)
    if issues:
        print("Distribution parity validation failed:")
        for issue in issues:
            print(f"  - {issue}")
        return 1
    count = len(SKILL_TO_AGENT)
    print(f"Distribution parity passed: {count} skill pairs, {count} agent pairs, {count} skills.sh entries.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
