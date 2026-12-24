import gzip
import json
from pathlib import Path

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
    assert len(data["skills"]) == 1381 and p.stat().st_size < 400_000


def test_local_secrets_are_gitignored_and_examples_use_placeholders():
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in ignore and ".env.*" in ignore and "!.env.example" in ignore
    for p in list((ROOT / "examples" / "providers").glob("*.toml")) + [ROOT / ".env.example"]:
        text = p.read_text(encoding="utf-8")
        assert "your-" in text or "needs no key" in text, p
    assert {p.stem for p in (ROOT / "examples" / "providers").glob("*.toml")} == {"openai", "anthropic", "ollama", "cloudflare", "xai", "gemini", "emergent"}
