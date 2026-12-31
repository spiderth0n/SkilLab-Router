from __future__ import annotations

import gzip
import json
import os
import sys
import textwrap
from pathlib import Path

import pytest

from skillab_router import Router, RouterConfig
from skillab_router.catalog import Catalog

ROOT = Path(__file__).resolve().parents[1]

MINI_SKILLS = [
    {"id": "cold-email", "name": "Cold Email", "tier": "handy", "category": "sales", "path": "skills/handy/sales/cold-email",
     "description": "Writes cold outreach emails to new sales leads.", "license": "MIT",
     "triggers": {"positive": ["I need help with a cold email to a prospect."], "negative": ["What's the capital of France?"]},
     "next_options": ["Make it shorter.", "Write a follow-up email."], "speech": {"friendly": True},
     "entry_prompt": {"template": "You are working as: Cold Email (SkilLab handy/sales).\n\nRequest: {{request}}\nContext: {{context}}\n"},
     "input_schema": {"required": ["request"], "properties": {"request": {}, "context": {}}},
     "output_schema": {"required": ["summary", "response", "next_options"]}},
    {"id": "drift-healer-handy", "name": "Drift Healer (Handy)", "tier": "sentinel", "category": "drift",
     "path": "skills/sentinel/drift/drift-healer-handy", "description": "Diagnoses drift failures in handy skills.",
     "license": "MIT", "triggers": {"positive": [], "negative": []}},
    {"id": "python-debugger", "name": "Python Debugger", "tier": "coding", "category": "python", "path": "skills/coding/python/python-debugger",
     "description": "Finds and fixes bugs in Python code.", "license": "MIT",
     "triggers": {"positive": ["Fix the bug in my Python function."], "negative": []}},
]

SKILL_MD = textwrap.dedent("""\
    ---
    name: cold-email
    description: Writes cold outreach emails.
    ---

    # Cold Email

    ## How to work

    1. Find the prospect's pain point.
    2. Write a three-line email.
    3. End with one clear ask.

    ## Example output
    """)

FAKE_MCP = textwrap.dedent('''\
    import json, sys
    SKILLS = json.loads(open(sys.argv[1], encoding="utf-8").read())["skills"]
    for line in sys.stdin:
        msg = json.loads(line)
        mid, method = msg.get("id"), msg.get("method")
        if mid is None:
            continue
        if method == "initialize":
            res = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake"}}
        elif method == "tools/call":
            p = msg["params"]; a = p.get("arguments") or {}
            if p["name"] == "list_skills":
                data = {"skills": [{"id": s["id"], "tier": s["tier"], "category": s["category"], "name": s["name"]} for s in SKILLS]}
            else:
                s = next(s for s in SKILLS if s["id"] == a["id"])
                data = {"skill": s, "skill_md": "# " + s["name"] + "\\n\\nfrom mcp"}
            res = {"content": [{"type": "text", "text": json.dumps(data)}]}
        else:
            res = {}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\\n"); sys.stdout.flush()
    ''')


PROVIDER_ENV = ("SKILLAB_ROUTER_PROVIDER", "OPENAI_API_KEY", "OPENAI_BASE_URL", "ANTHROPIC_API_KEY", "XAI_API_KEY", "FRIDAY_API_KEY",
                "FRIDAY_URL", "VED_API_KEY", "VED_URL", "VED_BASE_URL", "FRIDAY_BASE_URL", "OLLAMA_HOST", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_AI_MODE",
                "XAI_BASE_URL", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_MODE", "GEMINI_BASE_URL", "EMERGENT_LLM_KEY", "EMERGENT_BASE_URL")


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch, request):
    """Never read the developer's real keys or config in unit tests; the fake provider is the default."""
    if request.node.get_closest_marker("integration"):
        yield
        return
    for var in PROVIDER_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SKILLAB_ROUTER_CONFIG", str(tmp_path / "user-config" / "config.toml"))
    monkeypatch.setenv("SKILLAB_ROUTER_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("SKILLAB_AUDIT_LOG_DIR", str(tmp_path / "audit"))  # local audit log stays in the test folder
    monkeypatch.setenv("SKILLAB_ROUTER_PROVIDER", "fake")
    from skillab_router.providers import CredentialStore

    CredentialStore.clear_session()
    yield
    CredentialStore.clear_session()


@pytest.fixture(scope="session")
def bundled_snapshot() -> dict:
    """The bundled snapshot as raw data, independent of the Catalog loader."""
    return json.loads(gzip.decompress((ROOT / "src/skillab_router/data/catalog.json.gz").read_bytes()))


@pytest.fixture()
def default_catalog_total(bundled_snapshot) -> int:
    """Total of the catalog the default loader uses: a local SKILLS checkout if there is one, else the bundled snapshot."""
    from skillab_router.catalog import discover_skills_path

    path = os.environ.get("SKILLAB_SKILLS_PATH") or discover_skills_path()
    if path and (Path(path) / "skills.manifest.json").is_file():
        data = json.loads((Path(path) / "skills.manifest.json").read_text(encoding="utf-8"))
    else:
        data = bundled_snapshot
    return len(data["skills"])


@pytest.fixture(scope="session")
def catalog() -> Catalog:
    return Catalog.bundled()


@pytest.fixture()
def router(catalog) -> Router:
    return Router(RouterConfig(), catalog=catalog)


@pytest.fixture()
def skills_repo(tmp_path) -> Path:
    root = tmp_path / "SkilLab-SKILLS"
    (root / "skills" / "handy" / "sales" / "cold-email").mkdir(parents=True)
    (root / "skills" / "handy" / "sales" / "cold-email" / "SKILL.md").write_text(SKILL_MD, encoding="utf-8")
    (root / "skills.manifest.json").write_text(json.dumps({"name": "mini", "skills": MINI_SKILLS}), encoding="utf-8")
    for tier in ("handy", "coding"):
        (root / "skills" / tier).mkdir(parents=True, exist_ok=True)
        rows = [{**s, "triggers": s["triggers"]["positive"]} for s in MINI_SKILLS if s["tier"] == tier]
        (root / "skills" / tier / "index.json").write_text(json.dumps({"tier": tier, "skills": rows}), encoding="utf-8")
    return root


@pytest.fixture()
def fake_mcp_command(skills_repo, tmp_path) -> list[str]:
    script = tmp_path / "fake_mcp.py"
    script.write_text(FAKE_MCP, encoding="utf-8")
    return [sys.executable, str(script), str(skills_repo / "skills.manifest.json")]


# Style-twin review state lives in a temp dir during tests, never in ~/.skillab.
def pytest_configure(config):
    import os
    import tempfile

    if not os.environ.get("SKILLAB_STYLETWIN_STATE"):
        os.environ["SKILLAB_STYLETWIN_STATE"] = os.path.join(tempfile.mkdtemp(prefix="skillab-styletwin-test-"), "review.json")
