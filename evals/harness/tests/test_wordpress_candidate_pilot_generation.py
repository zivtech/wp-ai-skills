"""Tests for WordPress candidate pilot generation transport routing."""

from __future__ import annotations

import json
import pytest
import sys
from pathlib import Path
from types import SimpleNamespace

HARNESS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HARNESS))

import run_wordpress_candidate_pilot as pilot  # noqa: E402


def _args(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        run_id="candidate-test",
        resume=False,
        generation_model="claude-sonnet-4-6",
        baseline_provider="codex",
        baseline_model="gpt-5.5",
        baseline_effort="medium",
        judge_model="claude-opus-4-6",
        timeout_sec=123,
        baseline_cwd=tmp_path / "baseline-empty",
        upstream_project=pilot.DEFAULT_UPSTREAM_PROJECT,
        upstream_repo=pilot.DEFAULT_UPSTREAM_REPO,
    )


def test_baseline_generation_uses_codex_metadata(tmp_path, monkeypatch):
    calls = []

    def fake_codex(prompt, *, model, effort, timeout_sec):
        calls.append((model, effort, timeout_sec, "Use this fixture:" in prompt))
        return "codex baseline output", "", 0, 0.2, ["codex", "exec", "--model", model]

    monkeypatch.setattr(pilot, "run_codex_baseline", fake_codex)
    monkeypatch.setattr(
        pilot,
        "run_isolated_generation",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Claude should not generate baseline lanes")),
    )

    task = pilot.PilotTask(
        run_index=1,
        fixture_id="security-boundary-risk",
        condition="baseline-zero-shot",
        condition_order=["baseline-zero-shot"],
    )
    output_path, _score_path, metadata_path = pilot.run_generation(
        task,
        tmp_path / "run",
        _args(tmp_path),
        "claude-version-unused",
    )

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))

    assert output_path.read_text(encoding="utf-8") == "codex baseline output"
    assert calls == [("gpt-5.5", "medium", 123, True)]
    assert metadata["provider"] == "codex"
    assert metadata["runtime"] == "local_codex_cli"
    assert metadata["model"] == "gpt-5.5"
    assert metadata["model_policy"] == "newest-chatgpt-level-at-run-time"
    assert metadata["baseline_model"] == "gpt-5.5"


def test_zivtech_generation_stays_on_claude_agent_lane(tmp_path, monkeypatch):
    calls = []

    def fake_isolated(prompt, *, model, base, agent_prompt_text, timeout_sec):
        posture = {
            "scratch_cwd": str(Path(base) / "work"),
            "empty_mcp_config": str(Path(base) / "xdg" / "empty.mcp.json"),
            "agent_injection": "content",
        }
        calls.append((model, "wordpress-security-critic" in agent_prompt_text, timeout_sec, base))
        return "claude skill output", "", 0, posture

    monkeypatch.setattr(
        pilot,
        "run_codex_baseline",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Codex should not generate skill lanes")),
    )
    monkeypatch.setattr(pilot, "run_isolated_generation", fake_isolated)

    task = pilot.PilotTask(
        run_index=1,
        fixture_id="security-boundary-risk",
        condition="zivtech_prototype",
        condition_order=["zivtech_prototype"],
    )
    output_path, _score_path, metadata_path = pilot.run_generation(
        task,
        tmp_path / "run",
        _args(tmp_path),
        "claude-version",
    )

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))

    assert output_path.read_text(encoding="utf-8") == "claude skill output"
    assert calls[0][0] == "claude-sonnet-4-6"
    assert calls[0][1] is True
    assert metadata["provider"] == "claude"
    assert metadata["runtime"] == "local_claude_cli_isolated"
    assert metadata["model"] == "claude-sonnet-4-6"
    assert metadata["model_policy"] is None
    assert metadata["agent"] == "wordpress-security-critic"
    assert metadata["agent_injection"] == "content"
    assert metadata["isolation_posture"]["agent_injection"] == "content"


@pytest.fixture
def staged_absolute(tmp_path, monkeypatch):
    import score_with_claude_cli as judge

    suite = tmp_path / "suite"
    task = pilot.PilotTask(1, "example", "baseline-zero-shot", ["baseline-zero-shot"])
    for name, text in [
        ("fixtures/example.md", "fixture"),
        ("baselines/baseline-zero-shot.md", "prompt"),
        ("rubrics/example.rubric.yaml", "criteria: [{id: sample, description: sample}]"),
    ]:
        path = suite / name
        path.parent.mkdir(parents=True)
        path.write_text(text)
    calls = []

    def generate(prompt, **kwargs):
        calls.append("generation")
        return "answer", "", 0, 1, ["stub"]

    def score(prompt, **kwargs):
        calls.append("judge")
        return '{"scores": []}'

    monkeypatch.setattr(pilot, "SUITE_DIR", suite)
    monkeypatch.setattr(pilot, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(pilot, "run_codex_baseline", generate)
    monkeypatch.setattr(judge, "call_claude", score)
    return task, _args(tmp_path), calls, suite


@pytest.mark.parametrize("change", [
    "unchanged", "fixture", "prompt", "baseline_model", "baseline_effort", "output",
    "blank", "metadata", "partial", "provider", "generation_exit_code", "rubric",
    "judge_model", "judge_prompt", "score", "no_resume",
])
def test_resume_identity_absolute(tmp_path, staged_absolute, change, monkeypatch):
    import score_with_claude_cli as judge

    task, args, calls, suite = staged_absolute
    run = tmp_path / args.run_id
    initial = pilot.run_task(task, run, args, "stub")
    args.resume = change != "no_resume"
    output, score, metadata, _ = pilot.output_paths(run, task)
    if change in ("fixture", "prompt", "rubric"):
        file = next((suite / {"fixture": "fixtures", "prompt": "baselines", "rubric": "rubrics"}[change]).iterdir())
        file.write_bytes(file.read_bytes() + b"\r\n")
    elif change in ("baseline_model", "baseline_effort", "judge_model"):
        setattr(args, change, "other")
    elif change in ("output", "blank"):
        output.write_text(" " if change == "blank" else "edited")
    elif change in ("metadata", "partial"):
        (metadata if change == "metadata" else output).unlink()
    elif change in ("provider", "generation_exit_code"):
        pilot.write_json(metadata, {**json.loads(metadata.read_text()), change: 1})
    elif change == "judge_prompt":
        monkeypatch.setattr(judge, "JUDGE_PROMPT", judge.JUDGE_PROMPT + "\n")
    elif change == "score":
        pilot.write_json(score, {**initial, "composite_score": 1})
    before = {p: p.read_bytes() for p in run.rglob("*") if p.is_file()}
    if change == "unchanged":
        assert pilot.run_task(task, run, args, "stub") == initial
    else:
        with pytest.raises(ValueError):
            pilot.run_task(task, run, args, "stub")
    assert calls == ["generation", "judge"]
    assert {p: p.read_bytes() for p in run.rglob("*") if p.is_file()} == before


def test_resume_identity_rescore(staged_absolute, tmp_path):
    task, args, calls, suite = staged_absolute
    source = tmp_path / args.run_id
    pilot.run_task(task, source, args, "stub")
    before = {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}
    args.gen_from = args.run_id
    args.run_id = "rescore"
    args.judge_model = "claude-other"
    with (suite / "rubrics/example.rubric.yaml").open("a") as f:
        f.write("\n# changed")
    assert pilot.run_task(task, tmp_path / "rescore", args, "stub")["model_used"] == "claude-other"
    assert calls == ["generation", "judge", "judge"]
    assert {p: p.read_bytes() for p in source.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("text, code", [("API Error: failed", 0), ("partial response", 1)])
def test_resume_identity_absolute_failure(tmp_path, staged_absolute, monkeypatch, text, code):
    task, args, calls, _ = staged_absolute
    args.resume = True
    run = tmp_path / args.run_id
    monkeypatch.setattr(pilot, "run_codex_baseline", lambda *a, **k: (text, "", code, 0, ["stub"]))
    with pytest.raises(RuntimeError, match="Generation failed"):
        pilot.run_task(task, run, args, "stub")
    with pytest.raises(ValueError):
        pilot.run_task(task, run, args, "stub")
    assert not calls


@pytest.mark.parametrize("change", ["condition_order", "source_path", "judge", "rubric"])
def test_resume_identity_pending_score(tmp_path, staged_absolute, change):
    task, args, calls, suite = staged_absolute
    run = tmp_path / args.run_id
    output, _, metadata = pilot.run_generation(task, run, args, "stub")
    args.resume = True
    dest = run
    if change in ("condition_order", "source_path"):
        data = json.loads(metadata.read_bytes())
        del data["condition_order" if change == "condition_order" else "output_path"]
        pilot.write_json(metadata, data)
        if change == "source_path":
            args.gen_from = args.run_id
            args.run_id = "new"
            dest = tmp_path / "new"
    elif change == "judge":
        args.judge_model = "other"
    else:
        with (suite / "rubrics/example.rubric.yaml").open("a") as f:
            f.write("\n# new rubric")
    before = output.read_bytes(), metadata.read_bytes()
    with pytest.raises(ValueError):
        pilot.run_task(task, dest, args, "stub")
    assert calls == ["generation"]
    assert (output.read_bytes(), metadata.read_bytes()) == before


def test_resume_identity_absolute_blank_judge(tmp_path, staged_absolute):
    task, args, calls, _ = staged_absolute
    args.judge_model = " "
    with pytest.raises(ValueError):
        pilot.run_task(task, tmp_path / args.run_id, args, "stub")
    assert not calls


def test_resume_identity_absolute_missing_rubric(staged_absolute, monkeypatch):
    task, _, calls, suite = staged_absolute
    (suite / "rubrics/example.rubric.yaml").unlink()
    monkeypatch.setattr(sys, "argv", ["pilot", "--run-id", "example", "--runs", "1"])
    monkeypatch.setattr(pilot, "PILOT_FIXTURES", (task.fixture_id,))
    monkeypatch.setattr(pilot, "CONDITIONS", (task.condition,))
    monkeypatch.setattr(pilot.upstream, "reviewed_prompt", lambda *_: None)
    monkeypatch.setattr(pilot, "claude_version", lambda: "stub")
    with pytest.raises(FileNotFoundError):
        pilot.main()
    assert not calls
