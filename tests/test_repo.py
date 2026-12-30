import gzip
import importlib.util
import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_required_files_exist():
    for f in ("README.md", "LICENSE", "EULA.md", "NOTICE", "Dockerfile", "compose.yaml", "Makefile", ".gitignore",
              "replin.manifest.json", "docs/ved.md", "docs/friday.md", "docs/architecture.md", ".github/workflows/ci.yml", ".github/workflows/pages.yml",
              ".github/workflows/live-providers.yml", "docs/providers.md", ".env.example", "src/skillab_router/providers/_template.py",
              ".github/workflows/live-providers.yml", "docs/providers.md", ".env.example", "src/skillab_router/providers/_template.py"):
        assert (ROOT / f).is_file(), f


def test_readme_sections_and_credits():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for needle in ("## Quick start", "## Architecture", "## Ved", "## Sentinel", "## Providers", "## MCP", "## HTTP API",
                   "## Docker", "## Limits", "langchain-ai/langgraph", "wess/vive", "Zie619/n8n-workflows",
                   "Anil-matcha/Open-Generative-AI", "Ch1nyzzz/vibe-workflow-mcp", "replin convert", "untested in CI"):
        assert needle in text, needle


def test_ci_matrix():
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    for needle in ("ubuntu-latest", "macos-latest", "windows-latest", '"3.11"', '"3.12"', '"3.13"', "ruff", "pytest"):
        assert needle in ci


def test_replin_manifest_lists_mcp_tools():
    from skillab_router.mcp_server import TOOLS

    m = json.loads((ROOT / "replin.manifest.json").read_text(encoding="utf-8"))
    assert {t["name"] for t in m["tools"]} == {t["name"] for t in TOOLS}


def test_snapshot_is_compact_and_valid():
    p = ROOT / "src/skillab_router/data/catalog.json.gz"
    data = json.loads(gzip.decompress(p.read_bytes()))
    assert len(data["skills"]) == data["counts"]["total"] and p.stat().st_size < 400_000


def test_local_secrets_are_gitignored_and_examples_use_placeholders():
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in ignore and ".env.*" in ignore and "!.env.example" in ignore
    for p in list((ROOT / "examples" / "providers").glob("*.toml")) + [ROOT / ".env.example"]:
        text = p.read_text(encoding="utf-8")
        assert "your-" in text or "needs no key" in text, p
    assert {p.stem for p in (ROOT / "examples" / "providers").glob("*.toml")} == {"openai", "anthropic", "ollama", "cloudflare", "xai", "gemini", "emergent"}


def test_bundled_snapshot_matches_skills_checkout(bundled_snapshot):
    env = os.environ.get("SKILLAB_SKILLS_PATH")
    places = [Path(env)] if env else [ROOT.parent / f for f in ("skills", "SKILLS", "SkilLab-SKILLS")]
    found = [p / "skills.manifest.json" for p in places if (p / "skills.manifest.json").is_file()]
    if not found:
        pytest.skip("no SkilLab-SKILLS checkout (set SKILLAB_SKILLS_PATH)")
    manifest = json.loads(found[0].read_text(encoding="utf-8"))
    spec = importlib.util.spec_from_file_location("build_snapshot", ROOT / "tools/build_snapshot.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert bundled_snapshot["skills"] == [module.compact(s) for s in manifest["skills"]], "rebuild with tools/build_snapshot.py"
    assert bundled_snapshot["counts"] == manifest["counts"], "rebuild with tools/build_snapshot.py"


def test_replin_description_matches_bundled_snapshot(bundled_snapshot):
    m = json.loads((ROOT / "replin.manifest.json").read_text(encoding="utf-8"))
    assert f"{len(bundled_snapshot['skills']):,} SkilLab skills" in m["description"]
