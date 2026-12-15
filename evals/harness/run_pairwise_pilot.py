#!/usr/bin/env python3
"""WordPress candidate PAIRWISE pilot — single entrypoint.

Wires the whole redesigned pipeline:
  generate (ISOLATED) -> validity gate -> blind two-judge pairwise -> reliability
  (3-way AC1/kappa/PABAK) + preference signal (win-rate/CI/tie-rate) gates.

Replaces the saturated absolute-scoring pilot. Internal-only: a cleared result
licenses continued internal measurement, never a superiority claim
(wordpress-skills/CLAUDE.md:34).

The orchestration core `orchestrate(...)` takes injectable `generate_fn`/`judge_fn`
so it is fully unit-tested with stubs (tests/test_pairwise_pilot.py). `main()`
wires the real isolated generation (isolation.py) and two local `claude -p` judges;
it requires a logged-in CLI and is run by the operator after the smoke test passes.
Design frozen in evals/suites/wordpress-skill-candidate-eval/pairwise-prereg.md.
"""
from __future__ import annotations

import argparse
import json
import tempfile
from datetime import datetime
from pathlib import Path

import upstream_candidate as upstream
from validity_gate import classify_output
from pairwise_judge import (
    make_pairings, build_judge_prompt, parse_preference, to_preference,
    aggregate_preferences, reliability_between_judges, benjamini_hochberg,
    judge_pair_via_cli, judge_pair_via_codex,
)
from compute_kappa import agreement_report_multi  # noqa: F401  (used via reliability_between_judges)

ROOT = Path(__file__).resolve().parent.parent.parent
SUITE = "wordpress-skill-candidate-eval"
SUITE_DIR = ROOT / "evals" / "suites" / SUITE
RESULTS_DIR = ROOT / "evals" / "results" / SUITE

PILOT_FIXTURES = ("security-boundary-risk", "block-development-risk",
                  "content-model-ambiguous", "performance-ops-clean")
CONDITIONS = ("baseline-zero-shot", "baseline-few-shot",
              "raw_upstream_candidate", "zivtech_prototype")
KNOWN_STRONG = "zivtech_prototype"
KNOWN_WEAK = "baseline-zero-shot"
ALL_CONTRASTS = [(a, b) for i, a in enumerate(CONDITIONS) for b in CONDITIONS[i + 1:]]

ZIVTECH_AGENTS = {
    "security-boundary-risk": "wordpress-security-critic",
    "block-development-risk": "wordpress-block-planner",
    "content-model-ambiguous": "wordpress-content-model-planner",
    "performance-ops-clean": "wordpress-performance-critic",
}
UPSTREAM_SKILLS = upstream.UPSTREAM_SKILLS
DEFAULT_UPSTREAM_PROJECT = Path("/tmp/wp-agent-skills-pilot-project")
AC1_FLOOR = 0.70


def wordpress_agent_dir():  # pragma: no cover
    monorepo_dir = ROOT / "wordpress-skills" / ".claude" / "agents"
    if monorepo_dir.exists():
        return monorepo_dir
    return ROOT / ".claude" / "agents"


# --------------------------------------------------------------------------- #
# PURE orchestration core (injectable; unit-tested)
# --------------------------------------------------------------------------- #

def _noop_progress(phase, i, n, label):  # pragma: no cover
    pass


def orchestrate(*, fixtures, conditions, contrasts, known_strong, known_weak, runs,
                judges, generate_fn, judge_fn, fixture_text_fn,
                criteria_fn=None, classify_fn=classify_output, seed="pilot",
                progress_fn=None, prepare_judges=None):
    """Run the pipeline. `generate_fn(fixture, condition, run)->text`,
    `judge_fn(judge_model, prompt)->raw`. Optional `progress_fn(phase, i, n, label)`
    is called per generation and per judge call. Returns the internal-only summary."""
    progress = progress_fn or _noop_progress
    outputs, validity, review_queue = {}, {}, []
    empty_or_error = []
    total_gen = runs * len(fixtures) * len(conditions)
    gi = 0
    for run_index in range(1, runs + 1):
        for fixture in fixtures:
            for cond in conditions:
                gi += 1
                progress("generate", gi, total_gen, f"{fixture}/{cond} run{run_index}")
                text = generate_fn(fixture, cond, run_index)
                # An auth failure from `claude -p` is a SHORT stderr-like message
                # ("Not logged in" / "Please run /login"); a real candidate output is
                # long. Gate the phrase match on length so a legitimate long answer
                # that merely discusses being "not logged in" (e.g. a wp_ajax_nopriv_
                # security review) does not trip the fail-fast. Empty always trips.
                low = (text or "").lower()
                short = len((text or "").strip()) < 500
                if (not text or not text.strip()
                        or (short and ("not logged in" in low
                                       or "please run /login" in low))):
                    empty_or_error.append(f"run{run_index}/{fixture}/{cond}")
                v = classify_fn(text)
                outputs[(run_index, fixture, cond)] = text
                validity[(run_index, fixture, cond)] = v
                if v.label != "valid":
                    review_queue.append({"run": run_index, "fixture": fixture,
                                         "condition": cond, "class": v.cls, "reason": v.reason})

    # Fail fast on a systemic generation failure (e.g. CLI auth broken under
    # isolation) rather than crashing later in reliability with an opaque error.
    valid_total = sum(1 for v in validity.values() if v.label == "valid")
    if empty_or_error:
        raise RuntimeError(
            f"{len(empty_or_error)}/{total_gen} generations were empty or an auth error "
            f"(e.g. 'Not logged in') — generation likely failed under isolation. "
            f"Check CLI auth / credential seeding. First few: {empty_or_error[:5]}")
    if valid_total == 0:
        raise RuntimeError(
            f"0/{total_gen} generations passed the validity gate (all quarantined to "
            f"review). No pairwise comparison is possible. See review_queue.")

    # Build ALL pairings first so the judge total is known for progress reporting.
    plan = []  # (pairing, prompt)
    dropped = []
    for run_index in range(1, runs + 1):
        for fixture in fixtures:
            cond_outputs = {c: outputs[(run_index, fixture, c)] for c in conditions}
            labels = {c: validity[(run_index, fixture, c)].label for c in conditions}
            pairings, drop = make_pairings(f"{fixture}#r{run_index}", cond_outputs,
                                           labels, contrasts, seed)
            dropped.extend(drop)
            ftext = fixture_text_fn(fixture)
            crit = criteria_fn(fixture) if criteria_fn else ""
            for p in pairings:
                plan.append((p, build_judge_prompt(ftext, p.text_a, p.text_b, crit)))

    if prepare_judges:
        prepare_judges((prompt for _, prompt in plan), outputs)
    prefs = {j: [] for j in judges}
    total_judge = len(plan) * len(judges)
    ji = 0
    for p, prompt in plan:
        for j in judges:
            ji += 1
            progress("judge", ji, total_judge, f"{p.fixture_id} {p.cond_a}|{p.cond_b} [{j}]")
            winner, reasoning, ok = parse_preference(judge_fn(j, prompt))
            pref = to_preference(p, winner, reasoning, j)
            pref.parse_ok = ok  # attribute tag for parse-failure accounting
            prefs[j].append(pref)

    primary = judges[0]
    preference = aggregate_preferences(prefs[primary], known_strong, known_weak)
    have_pairs = len(prefs[primary]) > 0
    reliability = (reliability_between_judges(prefs[judges[0]], prefs[judges[1]])
                   if (len(judges) >= 2 and have_pairs) else None)
    if not have_pairs:
        raise RuntimeError(
            "0 pairwise comparisons survived the half-invalid drop rule — every "
            "condition pair had a quarantined side. Inspect review_queue / dropped_pairs.")

    # per-contrast descriptive preference (no single contrast is a GO; multiplicity)
    per_contrast, pvals = [], []
    for cx, cy in contrasts:
        agg = aggregate_preferences(prefs[primary], cx, cy)
        per_contrast.append(agg)
        pvals.append(agg["binomial_p"])
    bh = benjamini_hochberg(pvals) if pvals else []
    for agg, passed in zip(per_contrast, bh):
        agg["bh_significant"] = bool(passed)

    parse_failures = sum(1 for j in judges for p in prefs[j] if not getattr(p, "parse_ok", True))

    reliability_passes = bool(reliability and reliability["ci_lower_clears_floor"])
    summary = {
        "suite": SUITE,
        "internal_only": True,
        "firewall": "A cleared result licenses continued internal measurement only, "
                    "not a superiority claim (wordpress-skills/CLAUDE.md:34).",
        "runs": runs, "fixtures": list(fixtures), "conditions": list(conditions),
        "judges": list(judges),
        "review_queue": review_queue,
        "review_queue_count": len(review_queue),
        "dropped_pairs": [{"contrast": list(c), "reason": r} for c, r in dropped],
        "preference_primary_judge": preference,
        "per_contrast_preference": per_contrast,
        "reliability": reliability,
        "ac1_floor": AC1_FLOOR,
        "reliability_passes": reliability_passes,
        "judge_parse_failures": parse_failures,
        "both_gates_clear": bool(preference.get("preference_passes") and reliability_passes),
        "human_anchor_next": reliability_passes,  # Decision A: only if AC1 clears
        "twentyseven_fixture_unblock": bool(preference.get("preference_passes") and reliability_passes),
    }
    return summary


# --------------------------------------------------------------------------- #
# Real wiring (operator-run; needs logged-in `claude` CLI)
# --------------------------------------------------------------------------- #

def fixture_text(fixture_id):  # pragma: no cover
    return (SUITE_DIR / "fixtures" / f"{fixture_id}.md").read_text(encoding="utf-8")


def rubric_criteria_block(fixture_id):  # pragma: no cover
    """Format the fixture's rubric (weighted criteria + domain signals) into the
    shared block both judges grade against. Wiring this is the judging-v2 upgrade
    that lifts inter-judge agreement off vague 'which is better' calls."""
    import yaml
    r = yaml.safe_load((SUITE_DIR / "rubrics" / f"{fixture_id}.rubric.yaml").read_text(encoding="utf-8")) or {}
    lines = ["Weighted criteria (higher weight = more decisive):"]
    for c in r.get("criteria", []):
        lines.append(f"- [weight {c.get('weight', 1)}] {c['id']}: {c['description']}")
    ds = r.get("domain_signals", {}) or {}
    if ds.get("must_detect"):
        lines.append("\nRequired issues a strong response MUST catch (decisive):")
        lines += [f"- {x}" for x in ds["must_detect"]]
    if ds.get("expected_wordpress_apis"):
        lines.append("\nWordPress-native APIs a strong response tends to use:")
        lines += [f"- {x}" for x in ds["expected_wordpress_apis"]]
    if ds.get("must_not_penalize_or_do"):
        lines.append("\nPitfalls — a response doing these is weaker; penalizing these is itself wrong:")
        lines += [f"- {x}" for x in ds["must_not_penalize_or_do"]]
    return "\n".join(lines)


def build_condition_prompt(condition, fixture_id, ftext, upstream_project):  # pragma: no cover
    """Returns (prompt, agent_prompt_text). agent_prompt_text is injected as content
    (never via --agent), so no repo .claude discovery — the confirmed v1 vector."""
    if condition.startswith("baseline-"):
        base = (SUITE_DIR / "baselines" / f"{condition}.md").read_text(encoding="utf-8")
        return f"{base.strip()}\n\n---\n\nUse this fixture:\n\n{ftext.strip()}", None
    if condition == "raw_upstream_candidate":
        _, _, skill_md = upstream.reviewed_prompt(upstream_project, fixture_id)
        return f"## Fixture\n\n{ftext.strip()}", skill_md
    if condition == "zivtech_prototype":
        agent = ZIVTECH_AGENTS[fixture_id]
        agent_md = (wordpress_agent_dir() / f"{agent}.md").read_text(encoding="utf-8")
        return ftext, agent_md
    raise ValueError(condition)


def generation_plan(fixture, condition, run, project, model, baseline_model, baseline_effort):
    """Shared with answer-key so transfers require the same effective generation inputs."""
    source = (SUITE_DIR / "fixtures" / f"{fixture}.md").read_bytes()
    baseline = condition.startswith("baseline-")
    if baseline:
        path = SUITE_DIR / "baselines" / f"{condition}.md"
    elif condition == "raw_upstream_candidate":
        path, _, _ = upstream.reviewed_prompt(project, fixture)
    else:
        path = wordpress_agent_dir() / f"{ZIVTECH_AGENTS[fixture]}.md"
    prompt_bytes = path.read_bytes()
    prompt, agent = build_condition_prompt(condition, fixture, fixture_text(fixture), project)
    inputs = upstream.generation_inputs(
        SUITE, fixture, condition, run, fixture_bytes=source, prompt_bytes=prompt_bytes,
        prompt=prompt, agent=agent, provider="codex" if baseline else "claude",
        model=baseline_model if baseline else model, effort=baseline_effort if baseline else None,
    )
    return inputs, prompt, agent


def generate(inputs, prompt, agent, timeout_sec):
    import invoke
    from isolation import run_isolated_generation

    if inputs["provider"] == "codex":
        return run_codex_baseline_generation(
            prompt, model=inputs["model"], effort=inputs["effort"], timeout_sec=timeout_sec)
    with tempfile.TemporaryDirectory(prefix="wp-iso-") as base:
        out, _, rc, _ = run_isolated_generation(
            prompt, model=inputs["model"], base=Path(base),
            agent_prompt_text=agent, timeout_sec=timeout_sec)
    if not invoke.generation_ok(rc, out):
        raise RuntimeError(f"Generation failed for {inputs['fixture_id']}")
    return out


def build_generation_models_summary(args, provenance_counts, verified_models):
    """Only report the lanes actually observed and verified during this run."""
    return {
        "generation_source": "verified-checkpoint" if args.gen_from else "generated-or-current-run-cache",
        "reused_from": args.gen_from,
        "by_condition": verified_models,
        "provenance_counts": provenance_counts,
    }


def run_codex_baseline_generation(prompt, *, model, effort, timeout_sec):  # pragma: no cover
    """Run a prompt-only ChatGPT-level baseline through the shared Codex lane."""
    import invoke
    rc, out, _, _dt = invoke._run_codex(
        prompt,
        timeout_sec=timeout_sec,
        max_retries=2,
        model=model,
        effort=effort,
    )
    if not invoke.generation_ok(rc, out):
        raise RuntimeError("Codex baseline generation failed")
    return out


def main():  # pragma: no cover
    import sys
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--runs", type=int, default=3)
    p.add_argument("--generation-model", default="claude-sonnet-4-6",
                   help="Claude model for skill/upstream candidate lanes. Baseline lanes use --baseline-model.")
    p.add_argument("--baseline-model", default="gpt-5.5",
                   help="Codex/ChatGPT-level model for baseline-zero-shot and baseline-few-shot lanes.")
    p.add_argument("--baseline-effort", default="medium",
                   help="Codex reasoning effort for baseline lanes.")
    p.add_argument("--judge-1", default="claude-opus-4-6")
    p.add_argument("--judge-2", default="claude-opus-4-6",
                   help="Second judge model. If equal to judge-1 this is repeated "
                        "blinded passes (single-judge self-agreement) per pre-reg §2.")
    p.add_argument("--upstream-project", type=Path, default=DEFAULT_UPSTREAM_PROJECT)
    p.add_argument("--run-id", default=f"pairwise-pilot-{datetime.now():%Y%m%d-%H%M%S}")
    p.add_argument("--timeout-sec", type=int, default=900)
    p.add_argument("--resume", action="store_true",
                   help="Reuse the --run-id checkpoint dir; skip already-completed "
                        "generations and judge calls.")
    p.add_argument("--fast", action="store_true",
                   help="Quick directional read: runs=1 and only the known-strong vs "
                        "known-weak contrast (~24 calls instead of ~190).")
    p.add_argument("--gen-from",
                   help="Reuse generations from another run-id's checkpoint (read-only) "
                        "while writing a fresh run. Use for a judging-only re-run (e.g. "
                        "the sharpened-rubric certification attempt) without regenerating.")
    args = p.parse_args()
    upstream.validate_judges(args.judge_1, args.judge_2)

    runs = 1 if args.fast else args.runs
    contrasts = [(KNOWN_WEAK, KNOWN_STRONG)] if args.fast else ALL_CONTRASTS

    out_dir = RESULTS_DIR / args.run_id
    ckpt = out_dir / "checkpoint"
    gen_from = (RESULTS_DIR / args.gen_from / "checkpoint" / "gen") if args.gen_from else None
    upstream.prepare_run(out_dir, args.resume, runner="pairwise", run_id=args.run_id,
                         runs=runs, fast=args.fast, fixtures=PILOT_FIXTURES, conditions=CONDITIONS,
                         gen_from=args.gen_from,
                         source_dir=RESULTS_DIR / args.gen_from if args.gen_from is not None else None)
    complete = (out_dir / "pairwise-summary.json").exists()
    (ckpt / "gen").mkdir(parents=True, exist_ok=True)

    def progress(phase, i, n, label):
        print(f"[{phase} {i}/{n}] {label}", flush=True)

    verified_models = {}
    provenance_counts = {
        "current_run_cache": 0,
        "reused_from_source": 0,
        "generated_codex_baseline": 0,
        "generated_claude_candidate": 0,
    }

    plans = {}
    # Finish checking the entire matrix before copying any files or issuing calls.
    units = ((f, c, r) for r in range(1, runs + 1) for f in PILOT_FIXTURES for c in CONDITIONS)
    for fixture, condition, run in units:
        inputs, prompt, agent = generation_plan(
            fixture, condition, run, args.upstream_project,
            args.generation_model, args.baseline_model, args.baseline_effort)
        path = ckpt / "gen" / f"r{run}__{fixture}__{condition}.txt"
        if complete or (ckpt / "judge").exists() or upstream.has_checkpoint(path, inputs):
            cached = upstream.verified(path, inputs)
            origin = "current_run_cache"
        elif gen_from:
            cached = upstream.verified(gen_from / path.name, inputs)
            origin = "reused_from_source"
        else:
            cached = None
            origin = "generated_codex_baseline" if inputs["provider"] == "codex" else "generated_claude_candidate"
        plans[fixture, condition, run] = path, inputs, prompt, agent, cached, origin

    def generate_fn(fixture_id, condition, run_index):
        path, inputs, prompt, agent, cached, origin = plans[fixture_id, condition, run_index]
        out = cached if cached is not None else generate(inputs, prompt, agent, args.timeout_sec)
        if origin != "current_run_cache":
            upstream.record(path, inputs, out)
        provenance_counts[origin] += 1
        verified_models[condition] = {k: inputs[k] for k in ("provider", "model", "effort")}
        return out

    judges = [args.judge_1] if args.judge_1 == args.judge_2 else [args.judge_1, args.judge_2]
    repeated_pass = len(judges) == 1
    if repeated_pass:  # repeated-pass mode: same model twice, labelled distinctly
        judges = [f"{args.judge_1}#pass1", f"{args.judge_1}#pass2"]

    def call(model, prompt):
        judge_call = judge_pair_via_cli if model.startswith("claude") else judge_pair_via_codex
        return judge_call(model, prompt, timeout_sec=args.timeout_sec)

    fixture_texts = {f: fixture_text(f) for f in PILOT_FIXTURES}
    criteria = {f: rubric_criteria_block(f) for f in PILOT_FIXTURES}
    judge_fn = upstream.JudgeCache(
        ckpt / "judge", dict(zip(judges, [args.judge_1, args.judge_2])), call,
        complete=complete, method="v2-rubric-anchored", seed=args.run_id, contrasts=contrasts,
        rubrics={f: upstream.digest((SUITE_DIR / "rubrics" / f"{f}.rubric.yaml").read_bytes())
                 for f in PILOT_FIXTURES},
    )

    summary = orchestrate(
        fixtures=PILOT_FIXTURES, conditions=CONDITIONS, contrasts=contrasts,
        known_strong=KNOWN_STRONG, known_weak=KNOWN_WEAK, runs=runs,
        judges=judges, generate_fn=generate_fn, judge_fn=judge_fn,
        fixture_text_fn=fixture_texts.__getitem__, criteria_fn=criteria.__getitem__,
        seed=args.run_id, progress_fn=progress, prepare_judges=judge_fn.prepare)
    summary["mode"] = "fast" if args.fast else "full"
    summary["judging"] = "v2-rubric-anchored"
    summary["run_id"] = args.run_id
    summary["upstream_commit"] = upstream.UPSTREAM_SHA
    summary["generation_models"] = build_generation_models_summary(args, provenance_counts, verified_models)
    if args.gen_from:
        summary["generations_reused_from"] = args.gen_from

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "pairwise-summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: summary[k] for k in
                      ("both_gates_clear", "reliability_passes", "review_queue_count",
                       "twentyseven_fixture_unblock")}, indent=2))
    print(f"\nWrote {out_dir/'pairwise-summary.json'}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
