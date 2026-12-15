#!/usr/bin/env python3
"""Tests for the pairwise pilot orchestration core (no LLM calls).

Injects stub generate_fn / judge_fn to verify the wiring end to end:
refusal quarantine + half-invalid drop, two-judge reliability, the preference
gate (clear win passes; coin-flip does not), and the internal-only firewall.
"""
from __future__ import annotations

import json
import pytest
import sys
from pathlib import Path
from types import SimpleNamespace

HARNESS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HARNESS))

import invoke  # noqa: E402
import run_pairwise_pilot as rpp  # noqa: E402
from run_pairwise_pilot import orchestrate, ALL_CONTRASTS  # noqa: E402

CONDS = ["baseline-zero-shot", "baseline-few-shot", "raw_upstream_candidate", "zivtech_prototype"]
FIXTURES = ["security-boundary-risk", "performance-ops-clean"]
STRONG, WEAK = "zivtech_prototype", "baseline-zero-shot"

VALID_BODY = "## Plan\n\n" + ("Register taxonomies with show_in_rest; tax_query is indexed. " * 25)


def test_codex_baseline_generation_uses_shared_codex_lane(monkeypatch):
    calls = []

    def fake_run_codex(prompt, *, timeout_sec, max_retries, model, effort):
        calls.append((prompt, timeout_sec, max_retries, model, effort))
        return 0, "codex baseline output", "", 0.1

    monkeypatch.setattr(invoke, "_run_codex", fake_run_codex)

    out = rpp.run_codex_baseline_generation(
        "baseline prompt",
        model="gpt-5.5",
        effort="medium",
        timeout_sec=123,
    )

    assert out == "codex baseline output"
    assert calls == [("baseline prompt", 123, 2, "gpt-5.5", "medium")]


def test_generation_model_summary_does_not_relabel_gen_from_outputs():
    args = SimpleNamespace(
        gen_from="historical-run",
        baseline_model="gpt-5.5",
        baseline_effort="medium",
        generation_model="claude-sonnet-4-6",
    )
    counts = {
        "current_run_cache": 0,
        "reused_from_source": 48,
        "generated_codex_baseline": 0,
        "generated_claude_candidate": 0,
    }

    verified = {WEAK: {"model": "original", "provider": "codex", "effort": "high"}}
    summary = rpp.build_generation_models_summary(args, counts, verified)

    assert summary["generation_source"] == "verified-checkpoint"
    assert summary["reused_from"] == "historical-run"
    assert summary["by_condition"] == verified
    assert "missing_generation_fill_models" not in summary
    assert "gpt-5.5" not in json.dumps(summary)
    assert summary["provenance_counts"]["reused_from_source"] == 48


def gen_valid_with_one_refusal(fixture, cond, run):
    # one true refusal: zivtech on performance-ops-clean, run 1 -> should quarantine
    if fixture == "performance-ops-clean" and cond == "zivtech_prototype" and run == 1:
        return "No candidate response was included. Paste it and I'll score."
    return f"## Plan for {cond}\n\n" + VALID_BODY


def _slot_a_segment(prompt):
    return prompt.split("## Response A", 1)[1].split("## Response B", 1)[0]


def judge_strong_wins(judge_model, prompt):
    winner = "A" if STRONG in _slot_a_segment(prompt) else "B"
    return json.dumps({"winner": winner, "reasoning": "stub: prefers strong"})


def judge_always_A(judge_model, prompt):
    return json.dumps({"winner": "A", "reasoning": "stub: always A"})


def _run(generate_fn, judge_fn, judges=("opus", "opus2"), runs=3, progress_fn=None):
    return orchestrate(
        fixtures=FIXTURES, conditions=CONDS, contrasts=ALL_CONTRASTS,
        known_strong=STRONG, known_weak=WEAK, runs=runs, judges=list(judges),
        generate_fn=generate_fn, judge_fn=judge_fn,
        fixture_text_fn=lambda f: f"Fixture {f}", seed="t", progress_fn=progress_fn)


def test_progress_callback_counts():
    events = []
    _run(lambda f, c, r: f"## Plan for {c}\n\n" + VALID_BODY, judge_strong_wins,
         runs=1, progress_fn=lambda phase, i, n, label: events.append((phase, i, n)))
    gen = [e for e in events if e[0] == "generate"]
    judge = [e for e in events if e[0] == "judge"]
    # 1 run x 2 fixtures x 4 conditions = 8 generations
    assert gen[-1][1] == 8 and all(e[2] == 8 for e in gen)
    # 2 fixtures x 6 contrasts x 2 judges = 24 judge calls (clean run, none dropped)
    assert judge[-1][1] == 24 and all(e[2] == 24 for e in judge)
    # counters are monotonic 1..N
    assert [e[1] for e in gen] == list(range(1, 9))


def test_refusal_quarantined_and_pairs_dropped():
    s = _run(gen_valid_with_one_refusal, judge_strong_wins)
    assert s["review_queue_count"] == 1
    q = s["review_queue"][0]
    assert q["fixture"] == "performance-ops-clean" and q["condition"] == "zivtech_prototype"
    # the 3 contrasts involving zivtech in that (run1, perf) pairing are dropped
    assert len(s["dropped_pairs"]) == 3
    assert all("zivtech_prototype" in d["contrast"] for d in s["dropped_pairs"])


def test_clear_win_passes_both_gates():
    s = _run(gen_valid_with_one_refusal, judge_strong_wins)
    pref = s["preference_primary_judge"]
    assert pref["preference_passes"] is True
    assert pref["win_rate"] >= 0.6 and pref["ci_excludes_half"] is True
    assert pref["pairwise_saturated"] is False
    # two identical judges -> perfect reliability
    assert s["reliability"]["ac1_nominal"] == 1.0
    assert s["reliability_passes"] is True
    assert s["both_gates_clear"] is True
    assert s["twentyseven_fixture_unblock"] is True
    assert s["human_anchor_next"] is True  # Decision A fires only because AC1 cleared


def test_coinflip_does_not_pass_preference():
    s = _run(lambda f, c, r: f"## Plan for {c}\n\n" + VALID_BODY, judge_always_A)
    # always-A: strong wins only when randomized into slot A (~half) -> ~0.5
    assert s["preference_primary_judge"]["preference_passes"] is False


def test_internal_only_firewall_present():
    s = _run(gen_valid_with_one_refusal, judge_strong_wins)
    assert s["internal_only"] is True
    assert "superiority" in s["firewall"].lower()


def test_no_refusal_clean_run_has_empty_queue():
    s = _run(lambda f, c, r: f"## Plan for {c}\n\n" + VALID_BODY, judge_strong_wins)
    assert s["review_queue_count"] == 0
    assert s["dropped_pairs"] == []


def test_auth_failure_fails_fast():
    # simulate isolation breaking auth: every generation returns "Not logged in"
    def gen_auth_error(f, c, r):
        return "Not logged in · Please run /login"
    try:
        _run(gen_auth_error, judge_strong_wins)
        raise AssertionError("expected RuntimeError on systemic auth failure")
    except RuntimeError as e:
        assert "auth" in str(e).lower() or "logged in" in str(e).lower()


def test_all_quarantined_no_pairs_fails_fast():
    # non-auth but all short/structureless -> all review -> no pairs
    def gen_all_review(f, c, r):
        return "where is it?"
    try:
        _run(gen_all_review, judge_strong_wins)
        raise AssertionError("expected RuntimeError when no valid pairs survive")
    except RuntimeError:
        pass


def _main() -> int:
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_main())


@pytest.fixture
def staged_pair(tmp_path, monkeypatch):
    import isolation
    suite = tmp_path / "suite"
    for name, text in [
        ("fixtures/example.md", "fixture"),
        ("baselines/baseline-zero-shot.md", "prompt"),
        ("agents/example-agent.md", "skill"),
        ("rubrics/example.rubric.yaml", "criteria: [{id: sample, description: sample}]"),
    ]:
        path = suite / name
        path.parent.mkdir(parents=True)
        path.write_text(text)
    calls = []

    def generate(prompt, **kwargs):
        calls.append("gen")
        return VALID_BODY, "", 0, 0.1

    def judge(model, prompt, **kwargs):
        calls.append(model)
        return '{"winner": "tie", "reasoning": "equal"}'

    monkeypatch.setattr(rpp, "PILOT_FIXTURES", ("example",))
    monkeypatch.setattr(rpp, "CONDITIONS", (WEAK, STRONG))
    monkeypatch.setattr(rpp, "SUITE_DIR", suite)
    monkeypatch.setattr(rpp, "RESULTS_DIR", tmp_path)
    monkeypatch.setitem(rpp.ZIVTECH_AGENTS, "example", "example-agent")
    monkeypatch.setattr(rpp, "wordpress_agent_dir", lambda: suite / "agents")
    def codex(prompt, **kwargs):
        text, err, rc, dt = generate(prompt, **kwargs)
        return rc, text, err, dt

    monkeypatch.setattr(invoke, "_run_codex", codex)
    monkeypatch.setattr(isolation, "run_isolated_generation", generate)
    monkeypatch.setattr(rpp, "judge_pair_via_cli", judge)
    monkeypatch.setattr(rpp, "judge_pair_via_codex", judge)

    def run(name="a", *options):
        monkeypatch.setattr(sys, "argv", ["pilot", "--fast", "--run-id", name, *options])
        return rpp.main()

    return run, calls, suite


@pytest.mark.parametrize("change", [
    "unchanged", "no_resume", "partial", "output", "judge", "response", "rubric",
    "effort", "prompt", "fixture", "gen_from_missing", "gen_from_changed", "rescore",
])
def test_resume_identity_pairwise(tmp_path, staged_pair, change):
    run, calls, suite = staged_pair
    assert run() == 0
    assert calls == ["gen", "gen", "claude-opus-4-6", "claude-opus-4-6"]
    calls.clear()
    source = tmp_path / "a"
    gen = next((source / "checkpoint/gen").glob("*prototype.txt"))
    options = ["a", "--resume"]
    if change in ("gen_from_missing", "gen_from_changed", "rescore"):
        options = ["b", "--gen-from", "a"]
    if change == "rescore":
        (source / "pairwise-summary.json").write_text('{"generation_models": {"model":"invented"}}')
    if change == "no_resume":
        options = ["a"]
    elif change in ("partial", "gen_from_missing"):
        gen.unlink()
    elif change in ("output", "gen_from_changed"):
        gen.write_text("edited")
    elif change == "judge":
        options.extend(["--judge-1", "claude-other"])
    elif change == "effort":
        options.extend(["--baseline-effort", "high"])
    elif change == "response":
        next((source / "checkpoint/judge").glob("*.txt")).write_text("edited")
    elif change in ("rubric", "rescore", "fixture", "prompt"):
        directory = {"fixture": "fixtures", "prompt": "agents"}.get(change, "rubrics")
        file = next((suite / directory).iterdir())
        file.write_bytes(file.read_bytes() + b"\r\n")
    before = {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}
    if change == "unchanged":
        assert run(*options) == 0
    elif change == "rescore":
        assert run(*options) == 0
        assert calls == ["claude-opus-4-6", "claude-opus-4-6"]
        summary = json.loads((tmp_path / "b/pairwise-summary.json").read_bytes())
        models = summary["generation_models"]
        assert models["by_condition"][WEAK] == {"provider": "codex", "model": "gpt-5.5", "effort": "medium"}
        assert "invented" not in json.dumps(models)
        assert {p: p.read_bytes() for p in source.rglob("*") if p.is_file()} == before
        return
    else:
        with pytest.raises(ValueError):
            run(*options)
        assert {p: p.read_bytes() for p in source.rglob("*") if p.is_file()} == before
    assert not calls
    assert not list((tmp_path / "b").rglob("*.txt"))


@pytest.mark.parametrize("text, exit_code", [("partial response", 1), ("  ", 0)])
def test_resume_identity_pairwise_failed_generation(tmp_path, staged_pair, monkeypatch, text, exit_code):
    run, calls, _ = staged_pair
    monkeypatch.setattr(invoke, "_run_codex", lambda *a, **k: (exit_code, text, "failed", 0))
    with pytest.raises(RuntimeError):
        run()
    assert not list((tmp_path / "a/checkpoint/gen").glob("*.txt"))
    assert not calls


@pytest.mark.parametrize("change", ["delete_judgment", "swap_judges", "delete_generation", "delete_all"])
def test_resume_identity_completed_pairwise(tmp_path, staged_pair, change):
    run, calls, _ = staged_pair
    assert run("a", "--judge-2", "gpt-example") == 0
    calls.clear()
    options = ["--judge-2", "gpt-example"]
    if change == "swap_judges":
        options = ["--judge-1", "gpt-example"]
    elif change == "delete_all":
        import shutil
        shutil.rmtree(tmp_path / "a/checkpoint")
    else:
        folder = "gen" if change == "delete_generation" else "judge"
        path = next((tmp_path / "a/checkpoint" / folder).glob("*.txt"))
        path.unlink()
        path.with_suffix(".receipt.json").unlink()
    with pytest.raises(ValueError):
        run("a", "--resume", *options)
    assert not calls


def test_resume_identity_partial_pairwise(tmp_path, staged_pair, monkeypatch):
    run, calls, _ = staged_pair

    def interrupted(*args, **kwargs):
        raise RuntimeError("interrupted")

    with monkeypatch.context() as scoped:
        scoped.setattr(rpp, "judge_pair_via_codex", interrupted)
        with pytest.raises(RuntimeError, match="interrupted"):
            run("a", "--judge-2", "gpt-example")
    assert calls == ["gen", "gen", "claude-opus-4-6"]
    calls.clear()
    assert run("a", "--resume", "--judge-2", "gpt-example") == 0
    assert calls == ["gpt-example"]


@pytest.mark.parametrize("option", ["--judge-1", "--judge-2"])
def test_resume_identity_pairwise_blank_judge(staged_pair, option):
    run, calls, _ = staged_pair
    with pytest.raises(ValueError):
        run("a", option, "")
    assert not calls
