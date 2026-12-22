"""MalSkill in the router: quarantine enforcement and the pre-execution check.

* Quarantine is always respected: skills that SkilLab-MalSkill's Fix it quarantined are dropped from the catalog, so they
  are never routed or run. Registries: <skills root>/_quarantine/quarantine.json plus SKILLAB_QUARANTINE.
* Pre-execution check (on by default; RouterConfig.malskill=False, SKILLAB_ROUTER_MALSKILL=0 or --no-malskill turn it off):
  every skill is scanned before it runs. A malicious verdict stops the run; the reply gives the reason and a Fix it option
  for the operator. Fix it itself only happens when the operator picks it.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .catalog import Catalog, Skill

INSTALL = 'pip install "skillab-malskill @ https://github.com/spiderth0n/SkilLab-MalSkill/archive/refs/heads/main.zip"'


def _ms():
    try:
        import skillab_malskill
    except ImportError:
        return None
    return skillab_malskill


def registries(catalog: Catalog) -> list[Path]:
    out = [Path(x) for x in os.environ.get("SKILLAB_QUARANTINE", "").split(os.pathsep) if x.strip()]
    if catalog.skills_root:
        p = Path(catalog.skills_root) / "_quarantine" / "quarantine.json"
        if p.is_file():
            out.append(p)
    return out


def apply_quarantine(catalog: Catalog) -> list[str]:
    """Drop quarantined skills from the catalog. Returns the dropped ids."""
    ms = _ms()
    regs = registries(catalog)
    if ms is None or not regs:
        return []
    fingerprints = any(e.get("original_body_sha256") for r in regs for e in ms.quarantine.load_registry(r)["entries"])
    dropped = []
    for s in list(catalog.skills):
        md = catalog.skill_md(s) if fingerprints and catalog.skills_root else None
        path = Path(catalog.skills_root) / s.path if catalog.skills_root and s.path else None
        if ms.check_quarantine(s.id, skill_md=md, path=path, registries=regs):
            dropped.append(s.id)
    if dropped:
        catalog.skills = [s for s in catalog.skills if s.id not in dropped]
        catalog.by_id = {s.id: s for s in catalog.skills}
        catalog._build_index()
    return dropped


class MalSkillGate:
    def __init__(self, catalog: Catalog, enabled: bool = True):
        self.catalog, self.enabled = catalog, enabled
        self._cache: dict[str, dict[str, Any] | None] = {}
        self.verdicts: dict[str, dict[str, Any]] = {}  # last verdict per skill, for the local audit log

    def folder(self, skill: Skill) -> Path | None:
        if self.catalog.skills_root and skill.path:
            p = Path(self.catalog.skills_root) / skill.path
            if (p / "SKILL.md").is_file():
                return p
        return None

    def report(self, skill: Skill) -> dict[str, Any]:
        """Full MalSkill report for a skill: its folder when local, else its SKILL.md text or manifest fields."""
        ms = _ms()
        if ms is None:
            return {"verdict": "unavailable", "score": 0, "reason": "MalSkill is not installed. " + INSTALL, "diff": ""}
        folder = self.folder(skill)
        if folder is not None:
            rep = ms.scan(folder)
        else:
            md = self.catalog.skill_md(skill) or f"---\nname: {skill.id}\ndescription: {skill.description}\n---\n\n{skill.template}\n"
            rep = ms.scan_text(md, skill.id)
        d = rep.to_dict()
        d["path"] = str(folder) if folder else skill.path
        self.verdicts[skill.id] = {"verdict": d.get("verdict"), "score": d.get("score"), "reason": d.get("reason")}
        return d

    def check(self, skill: Skill | None) -> dict[str, Any] | None:
        """None if the skill may run; otherwise why it is blocked."""
        if not self.enabled or skill is None:
            return None
        if skill.id in self._cache:
            return self._cache[skill.id]
        rep = self.report(skill)
        block = None
        if rep["verdict"] == "unavailable":
            block = {"kind": "unavailable", "skill_id": skill.id, "reason": rep["reason"]}
        elif rep["verdict"] == "malicious":
            block = {"kind": "malicious", "skill_id": skill.id, "skill_name": skill.name, "verdict": rep["verdict"],
                     "score": rep["score"], "reason": rep["reason"], "diff": rep["diff"], "path": rep["path"],
                     "fixable": self.folder(skill) is not None}
        self._cache[skill.id] = block
        return block

    def fix(self, skill_id: str, operator: str, name: str = "original") -> dict[str, Any]:
        """Fix it, on the operator's request: quarantine the original and keep MalSkill's clean replacement."""
        ms = _ms()
        if ms is None:
            raise RuntimeError("MalSkill is not installed. " + INSTALL)
        skill = self.catalog.get(skill_id)
        folder = self.folder(skill)
        if folder is None:
            raise RuntimeError(f"Fix it needs a local SkilLab-SKILLS checkout (--skills-path) that contains {skill_id}.")
        rec = ms.fix_skill(folder, operator, name=name, library=self.catalog.skills_root)
        self._cache.clear()
        self.catalog._md_cache.pop(skill_id, None)
        if rec["replacement_id"] != skill_id:
            apply_quarantine(self.catalog)
        try:  # local audit log (audit-log Sentinel); never fails the operator's action
            from . import auditlog

            auditlog.record("quarantine", source="router", skill=skill_id, outcome="quarantined",
                            details={"operator": operator, "replacement_id": rec.get("replacement_id"),
                                     "quarantine_path": rec.get("quarantine_path") or rec.get("quarantined_to")})
        except Exception:  # noqa: BLE001
            pass
        return rec
