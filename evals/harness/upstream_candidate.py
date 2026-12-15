"""Reviewed WordPress/agent-skills inputs shared by both comparison pilots."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

UPSTREAM_SHA = "e6d9f2b65f9d18c991c697423268418bf73cd498"
UPSTREAM_SKILLS = {
    "security-boundary-risk": "wp-plugin-development",
    "block-development-risk": "wp-block-development",
    "content-model-ambiguous": "wp-rest-api",
    "performance-ops-clean": "wp-performance",
}
# SHA-256 over skills/<name>/SKILL.md at UPSTREAM_SHA, before decoding.
FIXTURE_SHA256 = {
    "security-boundary-risk": "a9b8af653897ac150e52de1430ad0c51cefe19553ac932c48cfc54639270c5bc",
    "block-development-risk": "d0db3166a84e2efeaa56a697f2b9879be96893bb8dc24f45438f444503699b36",
    "content-model-ambiguous": "46c17297230f9f8f0f43f273277dad4d2fd4bee9849ae95cdcce8ae4cc04bb5b",
    "performance-ops-clean": "778eeed6d38c8584a04556cb4d6083369d83085a580dc2c7fac7c3de2409635d",
}


def reviewed_prompt(project: Path, fixture: str) -> tuple[Path, str, str]:
    skill = UPSTREAM_SKILLS[fixture]
    path = project / ".claude" / "skills" / skill / "SKILL.md"
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != FIXTURE_SHA256[fixture]:
        raise ValueError(f"Unexpected upstream SHA-256 for {skill} at {UPSTREAM_SHA}")
    return path, skill, data.decode("utf-8")


def identity(fixture: str, output: bytes) -> dict[str, str]:
    skill = UPSTREAM_SKILLS[fixture]
    return {
        "upstream_commit": UPSTREAM_SHA,
        "upstream_skill": skill,
        "prompt_sha256": FIXTURE_SHA256[fixture],
        "output_sha256": hashlib.sha256(output).hexdigest(),
    }


def read_checkpoint(cache: Path, fixture: str) -> str:
    receipt = cache.with_suffix(".upstream.json")
    data = cache.read_bytes()
    if not receipt.is_file() or json.loads(receipt.read_text(encoding="utf-8")) != identity(fixture, data):
        raise ValueError(f"Unverified upstream checkpoint {cache}. Use a fresh run ID.")
    return data.decode("utf-8")


def write_checkpoint(cache: Path, fixture: str, text: str) -> None:
    data = text.encode("utf-8")
    cache.write_bytes(data)
    cache.with_suffix(".upstream.json").write_text(
        json.dumps(identity(fixture, data), indent=2) + "\n", encoding="utf-8",
    )
