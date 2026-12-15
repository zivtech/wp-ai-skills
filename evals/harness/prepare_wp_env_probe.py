"""Stage verified plugin archives for the wp-env probe and built-in fixtures."""
from __future__ import annotations

import argparse
import json
import tempfile
import zipfile
from pathlib import Path

import runtime_image_provision as provision

REQUIRED_FILES = {
    "plugin-check": ("plugin.php", "cli.php"),
    "mcp-adapter": ("mcp-adapter.php",),
}


def _stage(project: Path, slug: str) -> None:
    required = REQUIRED_FILES[slug]
    item = provision.inventory()[slug.replace("-", "_")]
    with tempfile.TemporaryDirectory(dir=project) as scratch:
        archive = Path(scratch) / "plugin.zip"
        provision.download_pinned(item, archive, maximum=32 * 1024 * 1024)
        # Unpack only after digest verification, separate from the fixture.
        with zipfile.ZipFile(archive) as plugin:
            plugin.extractall(scratch)
        source = Path(scratch) / slug
        for name in required:
            if not (source / name).is_file():
                raise ValueError(f"{slug} archive missing {name}")
        source.rename(project / slug)


def stage_fixture_plugins(project: Path, *, plugin_check: bool, mcp_adapter: bool) -> None:
    if not (plugin_check or mcp_adapter):
        return
    path = project / ".wp-env.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    # Map without auto-activation. The fixture must activate first.
    for slug, enabled in (("plugin-check", plugin_check), ("mcp-adapter", mcp_adapter)):
        if enabled:
            _stage(project, slug)
            config.setdefault("mappings", {})[f"wp-content/plugins/{slug}"] = f"./{slug}"
    path.write_text(json.dumps(config, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def prepare(project: Path) -> None:
    # Keep probe core paired with golden-wp-env-docker.json. The Docker
    # image used for generated artifacts has an independent core pin.
    config = {
        "core": "WordPress/WordPress#7.0.3",
        "plugins": ["./plugin-check"],
        "testsEnvironment": False,
    }
    project.mkdir(parents=True)
    try:
        _stage(project, "plugin-check")
    except Exception:
        # Only remove an empty directory created by this call.
        if not any(project.iterdir()):
            project.rmdir()
        raise
    (project / ".wp-env.json").write_text(json.dumps(config) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    prepare(parser.parse_args().project)
