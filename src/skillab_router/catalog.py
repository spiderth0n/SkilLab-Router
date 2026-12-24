"""The skill catalog: SkilLab-SKILLS skills.manifest.json, per-tier indexes or its MCP server.

The catalog-and-route pattern follows Zie619/n8n-workflows (MIT): one machine-readable index of every item,
ranked search over names, descriptions and triggers, and a router that picks from the ranked list.
"""

from __future__ import annotations

import gzip
import json
import math
import os
import re
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from .textutil import tokens

TIERS = ("handy", "coding", "architecture", "sentinel")
NON_HEALER_SENTINELS = frozenset({"audit-log", "skimmer", "hallucination-guard", "hallucination-fix",
                                  "rate-limit-guardian", "pii-scrubber", "drift-detector", "cost-sentinel"})  # original sentinel skills that do not heal
RAW_BASE = "https://raw.githubusercontent.com/spiderth0n/SkilLab-SKILLS/main/"
DEFAULT_NEXT = [
    "Refine the result (shorter, more detailed, different tone or format).",
    "Try a different skill for this request.",
    "Ask a follow-up question.",
]
_TEMPLATE_TRIGGERS = [
    re.compile(r"^i need help with\s+", re.I),
    re.compile(r"^can you do an? .* for me\??$", re.I),
    re.compile(r"^use the [\w-]+ skill on my request\.?$", re.I),
    re.compile(r"^act as my .* and take a look at this\.?$", re.I),
]


class CatalogError(RuntimeError):
    """The catalog could not be loaded or a skill was not found."""


@dataclass
class Skill:
    id: str
    name: str
    tier: str
    category: str
    description: str
    path: str = ""
    license: str = ""
    origin: str = ""
    source: dict[str, Any] = field(default_factory=dict)
    triggers: list[str] = field(default_factory=list)
    negative_triggers: list[str] = field(default_factory=list)
    next_options: list[str] = field(default_factory=list)
    speech_friendly: bool = True
    speech_hints: list[str] = field(default_factory=list)
    template: str = ""
    input_fields: list[str] = field(default_factory=list)
    required_inputs: list[str] = field(default_factory=list)
    output_required: list[str] = field(default_factory=list)
    failure_modes: list[str] = field(default_factory=list)
    version: str = ""
    runtime: str = ""  # opt-in sandbox: "firecracker" (skill.yaml "runtime: firecracker" or "sandbox: true")

    @classmethod
    def from_manifest(cls, d: dict[str, Any]) -> Skill:
        trig = d.get("triggers") or {}
        if isinstance(trig, list):
            pos, neg = trig, []
        else:
            pos, neg = trig.get("positive") or [], trig.get("negative") or []
        speech = d.get("speech") or {}
        entry = d.get("entry_prompt") or {}
        ins = d.get("input_schema") or {}
        outs = d.get("output_schema") or {}
        return cls(
            id=d["id"],
            name=d.get("name") or d["id"],
            tier=d.get("tier") or "handy",
            category=d.get("category") or "",
            description=d.get("description") or "",
            path=d.get("path") or "",
            license=d.get("license") or "",
            origin=d.get("origin") or "",
            source={k: v for k, v in (d.get("source") or {}).items() if k in ("repo", "url", "license", "author")},
            triggers=list(pos),
            negative_triggers=list(neg),
            next_options=list(d.get("next_options") or []),
            speech_friendly=bool(speech.get("friendly", d.get("speech_friendly", True))),
            speech_hints=list(speech.get("hints") or []),
            template=entry.get("template") or "",
            input_fields=list((ins.get("properties") or {}).keys()),
            required_inputs=list(ins.get("required") or []),
            output_required=list(outs.get("required") or []),
            failure_modes=[f.get("id", "") if isinstance(f, dict) else str(f) for f in d.get("failure_modes") or []],
            version=str(d.get("version") or ""),
            runtime=str(d.get("runtime") or ("firecracker" if d.get("sandbox") is True else "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    def brief(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "tier": self.tier, "category": self.category,
                "description": self.description, "license": self.license, "path": self.path}

    def content_triggers(self) -> list[str]:
        out = []
        for t in self.triggers:
            if any(p.match(t) for p in _TEMPLATE_TRIGGERS[1:]):
                continue
            out.append(_TEMPLATE_TRIGGERS[0].sub("", t))
        return out


@dataclass
class Hit:
    skill: Skill
    score: float
    matched: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {**self.skill.brief(), "score": round(self.score, 3), "matched": self.matched}


class Catalog:
    """An in-memory, ranked index of skills."""

    FIELD_WEIGHTS = {"name": 3.0, "category": 1.5, "triggers": 1.5, "description": 1.0}

    def __init__(self, skills: list[Skill], meta: dict[str, Any] | None = None, skills_root: str | Path | None = None,
                 reader: Any = None, fetch_remote: bool = False):
        if not skills:
            raise CatalogError("the catalog is empty")
        self.skills = skills
        self.by_id = {s.id: s for s in skills}
        self.meta = meta or {}
        self.skills_root = Path(skills_root) if skills_root else None
        self.reader = reader
        self.fetch_remote = fetch_remote
        self._md_cache: dict[str, str | None] = {}
        self._build_index()

    # ------------------------------------------------------------------ loading

    @classmethod
    def from_manifest_data(cls, data: dict[str, Any], **kw) -> Catalog:
        skills = [Skill.from_manifest(d) for d in data.get("skills", [])]
        meta = {k: data.get(k) for k in ("name", "repo", "manifest_version", "counts", "source_commit", "generated_from") if k in data}
        return cls(skills, meta, **kw)

    @classmethod
    def from_manifest(cls, path: str | Path, **kw) -> Catalog:
        p = Path(path)
        if p.is_dir():
            return cls.from_skills_repo(p, **kw)
        opener = gzip.open if p.suffix == ".gz" else open
        with opener(p, "rt", encoding="utf-8") as fh:
            data = json.load(fh)
        kw.setdefault("skills_root", p.parent if (p.parent / "skills").is_dir() else None)
        return cls.from_manifest_data(data, **kw)

    @classmethod
    def from_url(cls, url: str, timeout: float = 30.0, **kw) -> Catalog:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - user-configured URL
            data = json.loads(resp.read().decode("utf-8"))
        return cls.from_manifest_data(data, **kw)

    @classmethod
    def from_skills_repo(cls, root: str | Path, **kw) -> Catalog:
        """A SkilLab-SKILLS checkout: skills.manifest.json, or the per-tier skills/<tier>/index.json files."""
        root = Path(root)
        kw.setdefault("skills_root", root)
        manifest = root / "skills.manifest.json"
        if manifest.is_file():
            data = json.loads(manifest.read_text(encoding="utf-8"))
            return cls.from_manifest_data(data, **kw)
        return cls.from_tier_indexes(root, **kw)

    @classmethod
    def from_tier_indexes(cls, root: str | Path, **kw) -> Catalog:
        root = Path(root)
        kw.setdefault("skills_root", root)
        skills: list[Skill] = []
        for tier_index in sorted((root / "skills").glob("*/index.json")) + sorted((root / "skills").glob("sentinel/*/index.json")):
            data = json.loads(tier_index.read_text(encoding="utf-8"))
            tier = data.get("tier") or tier_index.parent.name
            if tier not in TIERS:
                tier = "sentinel"
            for d in data.get("skills", []):
                skills.append(Skill.from_manifest({**d, "tier": d.get("tier") or tier}))
        seen: dict[str, Skill] = {}
        for s in skills:
            seen.setdefault(s.id, s)
        return cls(list(seen.values()), {"generated_from": "tier indexes"}, **kw)

    @classmethod
    def from_mcp(cls, command: list[str], cwd: str | None = None, **kw) -> Catalog:
        """Load from the SkilLab-SKILLS MCP server (list_skills, then get_skill for each id)."""
        from .mcp_client import StdioMCPClient

        client = StdioMCPClient(command, cwd=cwd)
        try:
            listing = client.call_json("list_skills", {})
            skills = []
            for row in listing.get("skills", []):
                full = client.call_json("get_skill", {"id": row["id"]})
                skills.append(Skill.from_manifest(full.get("skill") or row))
        finally:
            client.close()
        reader = MCPSkillReader(command, cwd=cwd)
        kw.setdefault("reader", reader)
        return cls(skills, {"generated_from": "mcp:" + " ".join(command)}, **kw)

    @classmethod
    def bundled(cls, **kw) -> Catalog:
        ref = resources.files("skillab_router").joinpath("data/catalog.json.gz")
        with ref.open("rb") as fh:
            data = json.loads(gzip.decompress(fh.read()).decode("utf-8"))
        return cls.from_manifest_data(data, **kw)

    # ------------------------------------------------------------------ index and search

    def _build_index(self) -> None:
        self._fields: dict[str, dict[str, Counter]] = {}
        df: Counter = Counter()
        lengths = []
        for s in self.skills:
            f = {
                "name": Counter(tokens(s.id.replace("-", " ") + " " + s.name)),
                "category": Counter(tokens(s.category.replace("-", " "))),
                "triggers": Counter(tokens(" ".join(s.content_triggers()))),
                "description": Counter(tokens(s.description)),
            }
            self._fields[s.id] = f
            vocab = set().union(*[set(c) for c in f.values()])
            df.update(vocab)
            lengths.append(sum(sum(c.values()) * self.FIELD_WEIGHTS[k] for k, c in f.items()))
        n = len(self.skills)
        self._idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}
        self._avg_len = sum(lengths) / max(1, len(lengths))
        self._len = {s.id: lengths[i] for i, s in enumerate(self.skills)}
        self._names = {s.id: (s.id.replace("-", " ").lower(), s.name.lower()) for s in self.skills}
        neg = Counter(t for s in self.skills for t in set(s.negative_triggers))
        self._generic_neg = [set(tokens(t)) for t, c in neg.items() if c >= max(3, n // 4)]

    def is_generic_negative(self, text: str) -> bool:
        """True when the request is close to a negative trigger shared by many skills (for example small talk)."""
        q = set(tokens(text))
        if not q:
            return False
        for g in self._generic_neg:
            if g and len(q & g) / len(q | g) >= 0.5:
                return True
        return False

    def score(self, skill: Skill, query_tokens: list[str], query_text: str = "") -> tuple[float, list[str]]:
        f = self._fields[skill.id]
        k1, b = 1.2, 0.5
        norm = 1 - b + b * self._len[skill.id] / self._avg_len
        total, matched = 0.0, []
        for t in dict.fromkeys(query_tokens):
            tf = sum(f[k][t] * w for k, w in self.FIELD_WEIGHTS.items())
            if tf <= 0:
                continue
            idf = self._idf.get(t, 0.0)
            total += idf * (tf * (k1 + 1)) / (tf + k1 * norm)
            matched.append(t)
        q = " " + re.sub(r"[^a-z0-9+#]+", " ", query_text.lower()) + " "
        for name in self._names[skill.id]:
            if len(name) > 3 and " " + name + " " in q:
                total += 6.0
                matched.append("name:" + name)
                break
        return total, matched

    def search(self, query: str, limit: int = 5, tier: str | None = None, category: str | None = None,
               include_sentinel: bool = True) -> list[Hit]:
        qt = tokens(query)
        hits = []
        for s in self.skills:
            if tier and s.tier != tier:
                continue
            if category and s.category != category:
                continue
            if not include_sentinel and s.tier == "sentinel" and not tier:
                continue
            sc, matched = self.score(s, qt, query)
            if sc > 0:
                hits.append(Hit(s, sc, matched))
        hits.sort(key=lambda h: (-h.score, h.skill.id))
        return hits[:limit]

    def get(self, skill_id: str) -> Skill:
        try:
            return self.by_id[skill_id]
        except KeyError:
            raise CatalogError(f"no skill with id {skill_id!r}") from None

    def list(self, tier: str | None = None, category: str | None = None) -> list[Skill]:
        return [s for s in self.skills if (not tier or s.tier == tier) and (not category or s.category == category)]

    def counts(self) -> dict[str, Any]:
        by_tier = Counter(s.tier for s in self.skills)
        return {"total": len(self.skills), "by_tier": {t: by_tier.get(t, 0) for t in TIERS}}

    def healers(self) -> list[Skill]:
        # Imported skills that tier_cues() sorts into the sentinel tier (e.g. visual effects) are not healers,
        # and neither are audit-log (the logging Sentinel), skimmer (prompt skimming), hallucination-guard (claim checks), hallucination-fix
        # (content about a person) or the four watching Sentinels in watching.py.
        return [s for s in self.skills if s.tier == "sentinel" and s.id not in NON_HEALER_SENTINELS
                and (s.origin == "original" or "healer" in s.id)]

    # ------------------------------------------------------------------ SKILL.md

    def skill_md(self, skill: Skill) -> str | None:
        """Full SKILL.md text: local checkout, then the MCP server, then (if enabled) GitHub raw. None offline."""
        if skill.id in self._md_cache:
            return self._md_cache[skill.id]
        text = None
        if self.skills_root and skill.path:
            p = self.skills_root / skill.path / "SKILL.md"
            if p.is_file():
                text = p.read_text(encoding="utf-8")
        if text is None and self.reader is not None:
            try:
                text = self.reader.skill_md(skill.id)
            except Exception:  # noqa: BLE001 - a broken reader must not break routing
                text = None
        if text is None and self.fetch_remote and skill.path:
            try:
                with urllib.request.urlopen(RAW_BASE + skill.path + "/SKILL.md", timeout=15) as resp:  # noqa: S310
                    text = resp.read().decode("utf-8")
            except Exception:  # noqa: BLE001
                text = None
        self._md_cache[skill.id] = text
        return text


class MCPSkillReader:
    """Reads SKILL.md through the SkilLab-SKILLS MCP server's get_skill tool."""

    def __init__(self, command: list[str], cwd: str | None = None):
        self.command, self.cwd = command, cwd

    def skill_md(self, skill_id: str) -> str | None:
        from .mcp_client import StdioMCPClient

        client = StdioMCPClient(self.command, cwd=self.cwd)
        try:
            return client.call_json("get_skill", {"id": skill_id}).get("skill_md")
        finally:
            client.close()


def discover_skills_path() -> str | None:
    """Find a SkilLab-SKILLS checkout without SKILLAB_SKILLS_PATH.

    Looks for skills/skills.manifest.json (the unified SkilLab repo layout) or
    ../skills (the router as a submodule), walking up from the working directory
    and from this package's own location.
    """
    starts = [Path.cwd(), Path(__file__).resolve().parent]
    for start in starts:
        for d in [start, *start.parents]:
            for cand in (d / "skills", d):
                if (cand / "skills.manifest.json").is_file():
                    return str(cand)
    return None


def load_catalog(spec: str = "bundled", skills_path: str | None = None, fetch_remote: bool = False) -> Catalog:
    """Load a catalog from a spec: bundled, a path, a URL or mcp:<command>."""
    import shlex

    spec = (spec or "bundled").strip()
    kw: dict[str, Any] = {"fetch_remote": fetch_remote}
    skills_path = skills_path or os.environ.get("SKILLAB_SKILLS_PATH") or discover_skills_path()
    if skills_path:
        kw["skills_root"] = skills_path
    if spec == "bundled":
        if skills_path and (Path(skills_path) / "skills.manifest.json").is_file():
            return Catalog.from_skills_repo(skills_path, **kw)
        return Catalog.bundled(**kw)
    if spec.startswith("mcp:"):
        return Catalog.from_mcp(shlex.split(spec[4:], posix=os.name != "nt"), cwd=skills_path, **kw)
    if spec.startswith(("http://", "https://")):
        return Catalog.from_url(spec, **kw)
    p = Path(spec).expanduser()
    if not p.exists():
        raise CatalogError(f"catalog not found: {spec}")
    return Catalog.from_manifest(p, **kw)
