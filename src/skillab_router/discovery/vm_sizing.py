"""Stage 3 (Virtualize): Deterministic, explainable VM sizing per skill combination.

Given a skill combination (skills, languages, sandbox requirements, resource hints, concurrency),
computes the number and size of Firebox/Firecracker microVMs, isolation groups, and resource limits.
"""

from __future__ import annotations

import math
from typing import Any

_BASE_VCPU = {"untrusted_sandbox": 1, "networked_isolated": 1, "core_trusted": 2, "language_runtime": 1}
_BASE_MEM_MB = {"untrusted_sandbox": 512, "networked_isolated": 512, "core_trusted": 1024, "language_runtime": 768}
_BASE_DISK_MB = {"untrusted_sandbox": 1024, "networked_isolated": 1024, "core_trusted": 2048, "language_runtime": 1536}


def size_vms(
    skills: list[str | dict[str, Any]],
    *,
    languages: list[str] | None = None,
    sandbox_requirements: dict[str, str] | None = None,
    resource_hints: dict[str, dict[str, int]] | None = None,
    concurrency: int = 1,
) -> dict[str, Any]:
    """Deterministically compute Firebox/Firecracker microVM groups for a skill combination."""
    if not skills:
        raise ValueError("skills list must be non-empty.")
    conc = max(1, int(concurrency))
    langs = sorted({str(l).strip().lower() for l in (languages or ["en"]) if str(l).strip()}) or ["en"]
    reqs = {k: str(v).lower() for k, v in (sandbox_requirements or {}).items()}
    hints = resource_hints or {}

    untrusted: list[str] = []
    networked: list[str] = []
    trusted: list[str] = []

    for item in skills:
        if isinstance(item, dict):
            sid = str(item.get("id") or item.get("name") or "").strip()
            req = reqs.get(sid) or str(item.get("sandbox") or "").lower()
            needs_net = bool(item.get("networked", False)) or req == "networked"
            is_untrusted = bool(item.get("untrusted", False)) or req in ("untrusted", "strict", "firebox")
        else:
            sid = str(item).strip()
            req = reqs.get(sid, "")
            needs_net = req == "networked"
            is_untrusted = req in ("untrusted", "strict", "firebox")

        if not sid:
            continue
        if is_untrusted:
            untrusted.append(sid)
        elif needs_net:
            networked.append(sid)
        else:
            trusted.append(sid)

    groups: list[dict[str, Any]] = []

    def _add_group(
        name: str,
        members: list[str],
        runtime: str,
        egress: str,
        vm_count: int,
        rationale: str,
    ) -> None:
        extra_vcpu = max((int(hints.get(m, {}).get("vcpu", 0)) for m in members), default=0)
        extra_mem = max((int(hints.get(m, {}).get("memory_mb", 0)) for m in members), default=0)
        extra_disk = max((int(hints.get(m, {}).get("disk_mb", 0)) for m in members), default=0)
        vcpu = max(_BASE_VCPU[name], extra_vcpu)
        mem = max(_BASE_MEM_MB[name], extra_mem) + max(0, len(members) - 4) * 128
        disk = max(_BASE_DISK_MB[name], extra_disk)
        groups.append({
            "group": name,
            "runtime": runtime,
            "egress_policy": egress,
            "vm_count": vm_count,
            "per_vm": {"vcpu": vcpu, "memory_mb": mem, "disk_mb": disk},
            "skills": sorted(members),
            "rationale": rationale,
        })

    if untrusted:
        _add_group(
            "untrusted_sandbox",
            untrusted,
            runtime="firebox",
            egress="deny_all_except_host_secret_proxy",
            vm_count=len(untrusted) * conc,
            rationale="Untrusted/strict skills run in dedicated ephemeral Firebox microVMs with egress lockdown.",
        )

    if networked:
        _add_group(
            "networked_isolated",
            networked,
            runtime="firebox",
            egress="allowlist_proxy_only",
            vm_count=max(1, math.ceil(len(networked) / 2)) * conc,
            rationale="Networked skills are isolated in separate Firebox microVMs with allowlisted proxy egress.",
        )

    if trusted:
        _add_group(
            "core_trusted",
            trusted,
            runtime="firecracker",
            egress="deny_all",
            vm_count=max(1, math.ceil(len(trusted) / 6)) * conc,
            rationale="Vetted core and sentinel skills share warm Firecracker microVM pool(s) (up to 6 skills/VM).",
        )

    non_en = [l for l in langs if l != "en"]
    if non_en:
        _add_group(
            "language_runtime",
            [f"lingo:{l}" for l in non_en],
            runtime="firecracker",
            egress="deny_all",
            vm_count=max(1, math.ceil(len(non_en) / 3)),
            rationale=f"Dedicated offline Lingo/Polyglot worker VM(s) for non-English packs: {', '.join(non_en)}.",
        )

    total_vms = sum(g["vm_count"] for g in groups)
    total_vcpu = sum(g["vm_count"] * g["per_vm"]["vcpu"] for g in groups)
    total_mem_mb = sum(g["vm_count"] * g["per_vm"]["memory_mb"] for g in groups)
    total_disk_mb = sum(g["vm_count"] * g["per_vm"]["disk_mb"] for g in groups)

    return {
        "concurrency": conc,
        "languages": langs,
        "isolation_groups": groups,
        "totals": {
            "vm_count": total_vms,
            "vcpu": total_vcpu,
            "memory_mb": total_mem_mb,
            "disk_mb": total_disk_mb,
        },
        "summary": (
            f"Sized {total_vms} microVM(s) across {len(groups)} isolation group(s) "
            f"({total_vcpu} vCPU, {total_mem_mb} MB RAM, {total_disk_mb} MB disk) for concurrency={conc}."
        ),
        "next_options": [
            "Generate a paid quote for this combination and VM layout (quote_combination).",
            "Verify chained QG=100 before building the delivery-machine handover bundle.",
        ],
    }
