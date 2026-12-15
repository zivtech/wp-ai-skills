"""Reviewed WordPress/agent-skills prompts and verified pilot checkpoints."""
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
    """Check the legacy pin only. Pilot runners require verified() for reuse."""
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


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(value) -> str:
    return digest(json.dumps(value, sort_keys=True, allow_nan=False).encode())


def codex_prompt(prompt: str) -> str:
    # Keep in sync with invoke._run_codex's isolated prompt.
    return (
        "You are running a prompt-only baseline. Do not use tools, shell commands, "
        "file inspection, memory, project rules, or repository context. Use only "
        "the task text below and return the requested answer.\n\n"
        f"{prompt}"
    )


def generation_inputs(suite: str, fixture: str, condition: str, run: int, *,
                      fixture_bytes: bytes, prompt_bytes: bytes, prompt: str,
                      agent: str | None, provider: str, model: str, effort: str | None) -> dict:
    """Snapshot the sources and the assembled transport inputs before generation."""
    from isolation import inject_agent_prompt

    if effort is not None and not effort.strip():
        raise ValueError("Generation effort cannot be blank.")
    if not model or not model.strip() or not provider:
        raise ValueError("An explicit generation provider and model are required.")
    request = codex_prompt(prompt) if provider == "codex" else inject_agent_prompt(agent, prompt)
    raw = condition == "raw_upstream_candidate"
    if raw and digest(prompt_bytes) != FIXTURE_SHA256[fixture]:
        raise ValueError(f"Unexpected upstream SHA-256 for {fixture}")
    return {
        "generation_version": 1, "suite": suite, "fixture_id": fixture,
        "fixture_sha256": digest(fixture_bytes), "condition": condition, "run_index": run,
        "prompt_sha256": digest(prompt_bytes), "request_sha256": digest(request.encode()),
        "provider": provider, "model": model, "effort": effort,
        "upstream_commit": UPSTREAM_SHA if raw else None,
        "upstream_skill": UPSTREAM_SKILLS[fixture] if raw else None,
    }


def receipt_path(path: Path, inputs: dict) -> Path:
    suffix = ".upstream.json" if inputs.get("upstream_skill") else ".receipt.json"
    return path.with_suffix(suffix)


def has_checkpoint(path: Path, inputs: dict) -> bool:
    return path.exists() or receipt_path(path, inputs).exists()


def evidence(inputs: dict, data: bytes) -> dict:
    code = "generation_exit_code" if "generation_version" in inputs else "judge_exit_code"
    return {**inputs, "output_sha256": digest(data), code: 0}


def verified(path: Path, inputs: dict, *, metadata: Path | None = None) -> str:
    """Read only a complete pair. Absolute metadata may contain extra diagnostics."""
    receipt = metadata or receipt_path(path, inputs)
    kind = "upstream " if inputs.get("upstream_skill") else ""
    if path.is_file() and receipt.is_file():
        data = path.read_bytes()
        expected = evidence(inputs, data)
        saved = json.loads(receipt.read_bytes())
        if isinstance(saved, dict) and metadata is not None and expected.keys() <= saved.keys():
            saved = {k: saved[k] for k in expected}
        text = data.decode()
        if text.strip() and fingerprint(saved) == fingerprint(expected):
            return text
    raise ValueError(f"Unverified {kind}checkpoint {path}. Use a fresh run ID.")


def record(path: Path, inputs: dict, text: str) -> None:
    if not text.strip():
        raise RuntimeError(f"Empty response for {path}")
    data = text.encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    # A crash between writes leaves a partial pair that verified() refuses.
    with path.open("xb") as output:
        output.write(data)
    with receipt_path(path, inputs).open("x", encoding="utf-8") as receipt:
        json.dump(evidence(inputs, data), receipt, indent=2)
        receipt.write("\n")


def validate_judges(*models: str | None) -> None:
    if any(model is not None and not model.strip() for model in models):
        raise ValueError("Judge model cannot be blank.")


def prepare_run(directory: Path, resume: bool, *, source_dir: Path | None = None, **settings) -> None:
    """Keep unrelated, historical and differently configured runs immutable."""
    if any(isinstance(value, str) and not value.strip() for value in settings.values()):
        raise ValueError("Run identifiers and options cannot be blank.")
    if source_dir is not None:
        source, target = source_dir.resolve(), directory.resolve()
        if target.is_relative_to(source) or source.is_relative_to(target):
            raise ValueError("Rescoring requires a separate source and destination.")
    marker = directory / "run-inputs.json"
    settings["version"] = 1
    if directory.exists() and any(directory.iterdir()):
        if not resume:
            raise ValueError(f"{directory} is nonempty. Use --resume or a fresh run ID.")
        if not marker.is_file() or fingerprint(json.loads(marker.read_bytes())) != fingerprint(settings):
            raise ValueError(f"Unverified run {directory}. Use a fresh run ID.")
        return
    directory.mkdir(parents=True, exist_ok=True)
    with marker.open("x", encoding="utf-8") as handle:
        json.dump(settings, handle, indent=2)
        handle.write("\n")


class JudgeCache:
    """Verify the entire judgment plan before dispatching any missing calls."""

    def __init__(self, directory: Path, models: dict, call, *, complete: bool, **settings):
        self.complete = complete
        self.directory = directory
        self.models = models
        self.call = call
        self.settings = settings
        self.entries = {}

    def prepare(self, prompts, outputs):
        context = fingerprint({
            "models": list(self.models.items()), "settings": self.settings,
            "outputs": sorted((list(key), digest(text.encode())) for key, text in outputs.items()),
        })
        expected = set()
        for prompt in prompts:
            for label, model in self.models.items():
                key = (label, digest(prompt.encode()))
                path = self.directory / f"{fingerprint(key)}.txt"
                claude = model.startswith("claude")
                inputs = {
                    "judgment_version": 1, "context_sha256": context,
                    "judge_label": label, "judge_model": model,
                    "provider": "claude" if claude else "codex",
                    "effort": None if claude else "medium", "judge_prompt_sha256": key[1],
                }
                self.entries[key] = path, inputs
                expected.update((path, receipt_path(path, inputs)))
                if self.complete or has_checkpoint(path, inputs):
                    verified(path, inputs)
        if self.directory.exists() and set(self.directory.iterdir()) - expected:
            raise ValueError(f"Unexpected judge checkpoints in {self.directory}. Use a fresh run ID.")

    def __call__(self, label, prompt):
        import invoke

        path, inputs = self.entries[label, digest(prompt.encode())]
        if self.complete or has_checkpoint(path, inputs):
            return verified(path, inputs)
        raw = self.call(self.models[label], prompt)
        if invoke.fatal_stdout_signature(raw):
            raise RuntimeError(f"Judge CLI failed for {label}")
        record(path, inputs, raw)
        return raw
