"""Scenario C must use the same reviewed plugin as the generated runtime."""
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

import prepare_wp_env_probe as probe
import runtime_image_provision as provision
import wp_plugin_check_runtime


def test_probe_uses_reviewed_archive(tmp_path, monkeypatch):
    archive = tmp_path / "test.zip"
    with ZipFile(archive, "w") as output:
        output.writestr("plugin-check/cli.php", b"reviewed")
        output.writestr("plugin-check/plugin.php", b"main")
    pin = dict(provision.inventory()["plugin_check"], url=archive.as_uri(),
               sha256=hashlib.sha256(archive.read_bytes()).hexdigest())
    monkeypatch.setattr(provision, "inventory", lambda: {"plugin_check": pin})
    project = tmp_path / "project"
    pin["sha256"] = "0" * 64
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        probe.prepare(project)
    assert not (project / ".wp-env.json").exists()
    assert not (project / "plugin-check").exists()
    pin["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    probe.prepare(project)
    assert json.loads((project / ".wp-env.json").read_text()) == {
        "core": "WordPress/WordPress#7.0.3", "plugins": ["./plugin-check"], "testsEnvironment": False,
    }
    assert (project / "plugin-check/cli.php").read_bytes() == b"reviewed"
    with pytest.raises(FileExistsError):
        probe.prepare(project)


@pytest.mark.parametrize("entry", ["scripts/ci-local.sh", ".github/workflows/validate.yml"])
def test_ci_prepares_probe_before_start(entry):
    text = (Path(__file__).resolve().parents[3] / entry).read_text()
    assert "evals/harness/prepare_wp_env_probe.py" in text
    assert "downloads.wordpress.org/plugin/plugin-check" not in text
    assert "WP_META_SKILLS_REQUIRE_PINNED_PLUGIN_CHECK=1" in text


def test_generated_check_keeps_plugin_controlled_exclusions_disabled():
    assert "--use-pcpignore" not in " ".join(wp_plugin_check_runtime.build_command([], "example"))


def test_probe_rejects_incomplete_archive(tmp_path, monkeypatch):
    def download(item, path, **kwargs):
        with ZipFile(path, "w") as archive:
            archive.writestr("plugin-check/plugin.php", b"main")

    monkeypatch.setattr(provision, "download_pinned", download)
    project = tmp_path / "missing-cli"
    with pytest.raises(ValueError, match="cli.php"):
        probe.prepare(project)
    assert not (project / ".wp-env.json").exists()


def test_optional_adapter_is_pinned_and_staged_only_when_requested(tmp_path, monkeypatch):
    pin = provision.inventory()["mcp_adapter"]
    assert pin["url"] == "https://github.com/WordPress/mcp-adapter/releases/download/v0.7.3/mcp-adapter.zip"
    assert pin["version"] == "0.7.3"
    assert pin["sha256"] == "425fe58a58a4ab938d8135556c8baf272f11cd2622b49b3ddfed43cdebff942d"

    def download(item, path, **kwargs):
        assert item == pin
        with ZipFile(path, "w") as archive:
            archive.writestr("mcp-adapter/mcp-adapter.php", b"adapter")

    monkeypatch.setattr(provision, "download_pinned", download)
    config = tmp_path / ".wp-env.json"
    config.write_text('{"plugins":["./fixture"]}')
    probe.stage_fixture_plugins(tmp_path, plugin_check=False, mcp_adapter=False)
    assert not (tmp_path / "mcp-adapter").exists()
    probe.stage_fixture_plugins(tmp_path, plugin_check=False, mcp_adapter=True)
    assert json.loads(config.read_text()) == {
        "plugins": ["./fixture"], "mappings": {"wp-content/plugins/mcp-adapter": "./mcp-adapter"},
    }
    assert (tmp_path / "mcp-adapter/mcp-adapter.php").read_bytes() == b"adapter"
