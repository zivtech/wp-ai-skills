# WordPress Candidate Discrimination Pilot Runbook

Prompt pins refreshed 2026-12-15. Historical results remain tied to their original inputs.

This runbook describes how to execute the WordPress candidate discrimination pilot without treating unrun scaffolding as evidence.

## Completion Gate

The pilot is complete only when all of these artifacts exist:

- Four pilot fixtures: `security-boundary-risk`, `block-development-risk`, `content-model-ambiguous`, and `performance-ops-clean`.
- Four conditions: `baseline-zero-shot`, `baseline-few-shot`, `raw_upstream_candidate`, and `zivtech_prototype`.
- Three runs per condition, producing 48 output artifacts.
- Metadata per output: model/version, prompt path, fixture ID, run index, condition order, judge model, and scoring config.
- Weighted score JSON per output using this suite's `criteria` plus `domain_signals` rubric path.
- Separation summary: known-weak vs known-strong delta is `>= 0.2`, or the suite switches to blind pairwise judging.
- Judge agreement report, or an explicit `internal-only, uncalibrated single-judge` label.

## Preflight

```bash
cd /path/to/wp-ai-skills

python3 scripts/validate-eval-suite-integrity.py \
  --strict-suites wordpress-skill-candidate-eval \
  --allow-known-gaps

python3 scripts/validate-wordpress-exact-api-contract.py

codex --version
codex exec --model gpt-5.5 --sandbox read-only --ignore-user-config --skip-git-repo-check --ephemeral --ignore-rules --color never "Return only OK"
```

## Stage the four official comparison prompts

Run this from the repo root before either pilot. Only the four prompt files
enter the evaluation. The scripts mentioned in the prompts are never needed.
Use a new private directory and a new run ID for every revision.

```bash
set -eu
ROOT="$(mktemp -d)"
PROJECT="$ROOT/project"
REV=e6d9f2b65f9d18c991c697423268418bf73cd498
git clone --no-checkout --filter=blob:none https://github.com/WordPress/agent-skills.git "$ROOT/source"
for skill in wp-plugin-development wp-block-development wp-rest-api wp-performance; do
  mkdir -p "$PROJECT/.claude/skills/$skill"
  git -C "$ROOT/source" show "$REV:skills/$skill/SKILL.md" > "$PROJECT/.claude/skills/$skill/SKILL.md"
done
PYTHONPATH=evals/harness python3 - "$PROJECT" "$REV" <<'CHECK'
from pathlib import Path
import sys
import upstream_candidate as u
if sys.argv[2] != u.UPSTREAM_SHA:
    raise SystemExit("Revision differs from reviewed pin")
for fixture in u.UPSTREAM_SKILLS:
    print(u.reviewed_prompt(Path(sys.argv[1]), fixture)[1])
CHECK
```

Expect four skill names. Stop on a missing file or hash mismatch. Both
runners verify the bytes at injection. Absolute resume checks the recorded
commit and prompt and output hashes. Pairwise reuse requires a matching
`.upstream.json` file beside each upstream response. Keep old runs as
historical evidence and never add receipts to them by hand. These checks do
not authenticate a model or validate every judge, fixture or rubric input.
The following commands call model providers and require a separate run budget.

## Absolute Pilot Runner

This runner generates all four conditions, writes per-output
metadata and scores, and creates top-level `manifest.json`, `summary.json`,
`scorecard.md`, and `internal-only-decision.md` files. Baseline generation now
uses isolated local Codex/ChatGPT by default; Zivtech and upstream candidate
lanes use explicit isolated Claude prompt surfaces, and scoring still uses a
single local Claude judge. Treat fresh runs as internal-only unless a separate
multi-judge or human agreement gate is added.

```bash
python3 evals/harness/run_wordpress_candidate_pilot.py --upstream-project "$PROJECT" --upstream-repo "$ROOT/source" \
  --run-id wordpress-candidate-pilot-YYYYMMDD-HHMMSS \
  --runs 3 \
  --resume
```

## Baseline Output Generation

`evals/harness/invoke.py` can generate the baseline lanes.

```bash
RUN_ID="wordpress-candidate-pilot-$(date +%Y%m%d-%H%M%S)"
SUITE="wordpress-skill-candidate-eval"

for RUN in 1 2 3; do
  for FIXTURE in security-boundary-risk block-development-risk content-model-ambiguous performance-ops-clean; do
    for CONDITION in baseline-zero-shot baseline-few-shot; do
      python3 evals/harness/invoke.py \
        --run-id "$RUN_ID/r$RUN" \
        --suite "$SUITE" \
        --fixture "$FIXTURE" \
        --condition "$CONDITION" \
        --mode critic \
        --timeout-sec 600 \
        --max-retries 2
    done
  done
done
```

Current baseline policy for invoke-compatible WordPress runs: condition names
beginning `baseline-*` use isolated local Codex CLI with
`baseline_provider: codex`, `baseline_model_policy:
newest-chatgpt-level-at-run-time`, currently `baseline_model: gpt-5.5`, and
`baseline_effort: medium`. `run_wordpress_candidate_pilot.py`,
`run_pairwise_pilot.py`, and
`answer_key_score.py --generate` now follow the same split for `baseline-*`
generation while keeping skill/upstream lanes on isolated Claude prompts.
Historical Claude/Sonnet candidate artifacts remain historical evidence only.

## Zivtech Prototype Output Generation

Use the suite runners for Zivtech prototype generation. Do not call
`claude -p --agent` manually for candidate evidence: that path was the confirmed
contamination vector because it lets Claude discover repo/user `.claude` config.

The current runners read the relevant agent prompt file, inject that prompt as
message content, then run Claude from a scratch cwd with scratch HOME/XDG and an
empty strict MCP config:

```bash
python3 evals/harness/run_wordpress_candidate_pilot.py --upstream-project "$PROJECT" --upstream-repo "$ROOT/source" \
  --run-id wordpress-candidate-pilot-YYYYMMDD-HHMMSS \
  --runs 3

python3 evals/harness/run_pairwise_pilot.py --upstream-project "$PROJECT" \
  --run-id pairwise-candidate-target-YYYYMMDD-HHMMSS \
  --runs 3
```

Record `agent_injection: content`, `runtime: local_claude_cli_isolated`, prompt
path, model, and isolation posture in metadata for absolute candidate-pilot
runs. For pairwise runs, use the checkpoint provenance counts in
`pairwise-summary.json` to distinguish current-run cache, reused generations,
Codex baselines, and isolated Claude candidate generation.

## Scoring With Local Claude CLI

Use `evals/harness/score_with_claude_cli.py` to preserve the repaired weighted-rubric extraction from `llm_judge.py` while avoiding direct SDK calls.

```bash
python3 evals/harness/score_with_claude_cli.py \
  --output "$OUT/security-boundary-risk.md" \
  --rubric "$ROOT/evals/suites/$SUITE/rubrics/security-boundary-risk.rubric.yaml" \
  --fixture-id security-boundary-risk \
  --condition zivtech_prototype \
  --model claude-opus-4-6 \
  --json-out "$OUT/security-boundary-risk.score.json"
```

For WordPress V1 evidence runs, do not fall back to `ANTHROPIC_API_KEY` or direct SDK judging. If local Opus is unavailable, stop and record the blocker.

## Current Verdict

The candidate-discrimination arc is closed as **directional-internal only**:

- Absolute scoring (`wordpress-candidate-pilot-20260616-live`) failed discrimination and exposed contaminated `zivtech_prototype` generation.
- Blind pairwise plus rubric-anchored judging (`pairwise-pilot-20260617-061925`, `pairwise-cert-1`, `pairwise-cert-2-xfamily`) did not certify reliable separation from a strong few-shot prompt.
- Answer-key diagnostics localized the remaining measurable gap to exact WordPress API naming, not detection recall or false-positive control.

Do not run the 27-fixture benchmark for a frontier-model review-quality superiority claim. Reopen only for a changed measurement target, such as cheaper-model lift, output-contract conformance, variance reduction, or executor/oracle-backed code generation. Current improvement rationale is recorded in `docs/skill-improvement-research-2026-06-20.md`.
