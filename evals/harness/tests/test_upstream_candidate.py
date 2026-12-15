"""No network, third-party text, or model calls."""
import hashlib

import pytest

import run_pairwise_pilot as pairwise
import run_wordpress_candidate_pilot as pilot
import upstream_candidate as upstream


@pytest.fixture
def staged(tmp_path, monkeypatch):
    fixture = "performance-ops-clean"
    skill = upstream.UPSTREAM_SKILLS[fixture]
    path = tmp_path / ".claude" / "skills" / skill / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"example\n")
    monkeypatch.setitem(upstream.FIXTURE_SHA256, fixture, hashlib.sha256(path.read_bytes()).hexdigest())
    return fixture, path


def test_all_fixtures_have_pinned_prompt_bytes():
    assert set(upstream.UPSTREAM_SKILLS) == set(pairwise.PILOT_FIXTURES) == set(pilot.PILOT_FIXTURES)
    assert set(upstream.UPSTREAM_SKILLS) == set(upstream.FIXTURE_SHA256)
    assert len(bytes.fromhex(upstream.UPSTREAM_SHA)) == 20
    for digest in upstream.FIXTURE_SHA256.values():
        assert len(bytes.fromhex(digest)) == 32


def test_both_pilots_verify_the_actual_bytes(tmp_path, staged):
    fixture, path = staged
    def single():
        return pilot.upstream_prompt("question", fixture, tmp_path)[-1]

    def paired():
        return pairwise.build_condition_prompt("raw_upstream_candidate", fixture, "question", tmp_path)[1]

    assert single() == paired() == "example\n"
    path.write_bytes(b"example\r\n")
    for read in (single, paired):
        with pytest.raises(ValueError, match="SHA-256"):
            read()
    path.unlink()
    with pytest.raises(FileNotFoundError):
        single()


def test_upstream_resume_rejects_old_pin_without_rewriting(tmp_path, staged):
    fixture, path = staged
    task = pilot.PilotTask(1, fixture, "raw_upstream_candidate", [])
    args = pilot.build_parser().parse_args(["--resume", "--run-id", "test"])
    args.upstream_project = tmp_path
    output, _, metadata, _ = pilot.output_paths(tmp_path, task)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("old response")
    pilot.write_json(metadata, {"upstream_commit": "old"})
    before = metadata.read_bytes()
    with pytest.raises(ValueError, match="upstream"):
        pilot.run_generation(task, tmp_path, args, "stub")
    assert metadata.read_bytes() == before


def test_pairwise_requires_upstream_checkpoint_identity(tmp_path, staged):
    fixture, _ = staged
    cache = tmp_path / "candidate.txt"
    cache.write_text("old")
    with pytest.raises(ValueError, match="upstream"):
        upstream.read_checkpoint(cache, fixture)
    upstream.write_checkpoint(cache, fixture, "new")
    assert upstream.read_checkpoint(cache, fixture) == "new"
    for changed in (fixture, "security-boundary-risk"):
        if changed == fixture:
            cache.write_text("different output")
        with pytest.raises(ValueError, match="upstream"):
            upstream.read_checkpoint(cache, changed)
        cache.write_text("new")


def test_upstream_fresh_generation_then_resume_uses_same_bytes(tmp_path, staged, monkeypatch):
    fixture, path = staged
    calls = []

    def generate(prompt, **kwargs):
        calls.append(kwargs["agent_prompt_text"])
        path.write_bytes(b"changed after read")
        return "response", "", 0, {"scratch_cwd": "scratch", "empty_mcp_config": "empty"}

    monkeypatch.setattr(pilot, "run_isolated_generation", generate)
    args = pilot.build_parser().parse_args(["--resume", "--run-id", "test"])
    args.upstream_project = tmp_path
    task = pilot.PilotTask(1, fixture, "raw_upstream_candidate", [])
    paths = pilot.run_generation(task, tmp_path, args, "stub")
    path.write_bytes(b"example\n")
    assert pilot.run_generation(task, tmp_path, args, "stub") == paths
    assert calls == ["example\n"]
    paths[0].write_text("edited")
    with pytest.raises(ValueError, match="upstream"):
        pilot.run_generation(task, tmp_path, args, "stub")


def test_pairwise_fresh_then_copied_checkpoint(tmp_path, staged, monkeypatch):
    import sys
    import isolation

    fixture, _ = staged
    calls = []

    def generate(prompt, **kwargs):
        calls.append(kwargs["agent_prompt_text"])
        return "response", "", 0, {}

    def orchestrate(**kwargs):
        assert kwargs["generate_fn"](fixture, "raw_upstream_candidate", 1) == "response"
        return dict(both_gates_clear=False, reliability_passes=False, review_queue_count=0,
                    twentyseven_fixture_unblock=False)

    monkeypatch.setattr(isolation, "run_isolated_generation", generate)
    monkeypatch.setattr(pairwise, "orchestrate", orchestrate)
    monkeypatch.setattr(pairwise, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(pairwise, "PILOT_FIXTURES", (fixture,))
    monkeypatch.setattr(pairwise, "CONDITIONS", ("raw_upstream_candidate",))
    for argv in (["--run-id", "a"], ["--run-id", "a", "--resume"], ["--run-id", "b", "--gen-from", "a"]):
        monkeypatch.setattr(sys, "argv", ["pilot", "--upstream-project", str(tmp_path), "--runs", "1", *argv])
        assert pairwise.main() == 0
    assert calls == ["example\n"]


def test_blank_upstream_response_cannot_resume(tmp_path, staged, monkeypatch):
    fixture, _ = staged
    calls = []

    def generate(prompt, **kwargs):
        calls.append(prompt)
        return "  \n", "", 0, {}

    monkeypatch.setattr(pilot, "run_isolated_generation", generate)
    args = pilot.build_parser().parse_args(["--resume", "--run-id", "test"])
    args.upstream_project = tmp_path
    task = pilot.PilotTask(1, fixture, "raw_upstream_candidate", [])
    with pytest.raises(RuntimeError, match="Generation failed"):
        pilot.run_generation(task, tmp_path, args, "stub")
    with pytest.raises(ValueError, match="upstream"):
        pilot.run_generation(task, tmp_path, args, "stub")
    assert len(calls) == 1


def test_resume_identity_upstream_model_change(tmp_path, staged, monkeypatch):
    fixture, _ = staged
    calls = []

    def generate(prompt, **kwargs):
        calls.append(prompt)
        return "response", "", 0, {}

    monkeypatch.setattr(pilot, "run_isolated_generation", generate)
    task = pilot.PilotTask(1, fixture, "raw_upstream_candidate", [])
    args = pilot.build_parser().parse_args(["--run-id", "test", "--resume"])
    args.upstream_project = tmp_path
    output, _, metadata = pilot.run_generation(task, tmp_path, args, "stub")
    before = output.read_bytes(), metadata.read_bytes()
    args.generation_model = "different"
    with pytest.raises(ValueError, match="upstream"):
        pilot.run_generation(task, tmp_path, args, "stub")
    assert len(calls) == 1
    assert (output.read_bytes(), metadata.read_bytes()) == before
