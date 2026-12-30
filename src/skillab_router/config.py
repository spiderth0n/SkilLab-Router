"""Router configuration, read from arguments or SKILLAB_ROUTER_* environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def default_state_dir() -> Path:
    env = os.environ.get("SKILLAB_ROUTER_HOME")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".skillab-router"


@dataclass
class RouterConfig:
    """Everything the router needs. All fields have offline-safe defaults.

    provider        "<name>[:<model>]" for any registered provider: fake (offline, the default), openai, xai, gemini,
                    emergent, ved, anthropic, ollama, cloudflare, or "openai:<model>@<base_url>" for OpenAI-compatible servers.
    classifier      "keyword" (deterministic, default) or "llm" (provider reranks the keyword shortlist).
    catalog         "bundled" (snapshot shipped in the wheel), a path to skills.manifest.json, a SkilLab-SKILLS
                    checkout, an https URL to a manifest, or "mcp:<command>" for the SkilLab-SKILLS MCP server.
    skills_path     Optional local SkilLab-SKILLS checkout used to read full SKILL.md instructions.
    engine          "auto" (LangGraph if installed, else the built-in engine), "builtin" or "langgraph".
    """

    provider: str | None = None  # None: SKILLAB_ROUTER_PROVIDER, then the user config file, then "fake"
    classifier: str = "keyword"
    catalog: str = "bundled"
    skills_path: str | None = None
    fetch_remote_skill_md: bool = False
    engine: str = "builtin"
    state_dir: Path = field(default_factory=default_state_dir)
    persist_sessions: bool = False
    min_score: float = 5.0
    ambiguity_margin: float = 0.04
    max_heal_attempts: int = 2
    context_budget_tokens: int = 6000
    speech_max_words: int = 40
    sentinel: bool = True
    allow_sentinel_routing: bool = True
    malskill: bool = True  # MalSkill pre-execution check; SKILLAB_ROUTER_MALSKILL=0 or --no-malskill turns it off
    operator: str | None = None  # recorded when the operator picks Fix it in chat (SKILLAB_OPERATOR)
    chain_skimmer_pdelay: bool = False  # run Skimmer then P-Delay before skill execution (SKILLAB_CHAIN_SKIMMER_PDELAY=1)
    language_engine: bool | None = None  # work in the user's own language with SkilLab-Lingo; None: SKILLAB_LANGUAGE_ENGINE and its config file
    chain_polyglot: bool = False  # run Polyglot, then Skimmer, then P-Delay (SKILLAB_CHAIN_POLYGLOT_SKIMMER_PDELAY=1)

    @classmethod
    def from_env(cls, **overrides) -> RouterConfig:
        env = os.environ
        cfg = cls()
        mapping = {
            "provider": "SKILLAB_ROUTER_PROVIDER",
            "classifier": "SKILLAB_ROUTER_CLASSIFIER",
            "catalog": "SKILLAB_ROUTER_CATALOG",
            "skills_path": "SKILLAB_SKILLS_PATH",
            "engine": "SKILLAB_ROUTER_ENGINE",
        }
        for attr, key in mapping.items():
            if env.get(key):
                setattr(cfg, attr, env[key])
        if env.get("SKILLAB_ROUTER_HOME"):
            cfg.state_dir = Path(env["SKILLAB_ROUTER_HOME"]).expanduser()
        if env.get("SKILLAB_ROUTER_PERSIST", "").lower() in ("1", "true", "yes"):
            cfg.persist_sessions = True
        if env.get("SKILLAB_ROUTER_MALSKILL", "").lower() in ("0", "false", "no", "off"):
            cfg.malskill = False
        if env.get("SKILLAB_CHAIN_SKIMMER_PDELAY", "").lower() in ("1", "true", "yes", "on"):
            cfg.chain_skimmer_pdelay = True
        if env.get("SKILLAB_CHAIN_POLYGLOT_SKIMMER_PDELAY", "").lower() in ("1", "true", "yes", "on"):
            cfg.chain_polyglot = True
        if env.get("SKILLAB_OPERATOR"):
            cfg.operator = env["SKILLAB_OPERATOR"]
        if env.get("SKILLAB_ROUTER_FETCH_SKILL_MD", "").lower() in ("1", "true", "yes"):
            cfg.fetch_remote_skill_md = True
        for k, v in overrides.items():
            if v is not None:
                setattr(cfg, k, v)
        return cfg
