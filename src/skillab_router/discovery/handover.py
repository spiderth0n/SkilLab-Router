"""Stage 4 (Implement): Paid handover builder for a complete SkilLab delivery machine.

- Paid, never free: priced by proficiency gap size (skills, languages, VMs) using a configurable
  placeholder price table (clearly marked PLACEHOLDER pending Satya's pricing approval).
- Gated behind an offline-verified signed entitlement (HMAC-SHA256; verification key supplied at
  runtime by caller or SKILLAB_ENTITLEMENT_VERIFY_KEY env var — never stored in repo or bundle).
- Enforces QG=100 chained gate before producing a handover manifest or local/VPS deploy bundle.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .proficiency import combination_hash

PRICE_TABLE_STATUS = "PLACEHOLDER — configurable, pending Satya's pricing approval"

DEFAULT_PRICE_TABLE: dict[str, Any] = {
    "status": PRICE_TABLE_STATUS,
    "currency": "USD",
    "base_combination_fee": 199.0,
    "per_skill_fee": 25.0,
    "per_language_pack_fee": 40.0,
    "per_vm_fee": 35.0,
    "gap_multiplier_per_10_pts": 0.08,
    "minimum_price": 199.0,
}

ENTITLEMENT_ENV_VAR = "SKILLAB_ENTITLEMENT_VERIFY_KEY"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _canonical_entitlement_payload(entitlement: dict[str, Any]) -> bytes:
    body = {k: v for k, v in entitlement.items() if k != "signature"}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_entitlement(
    *,
    customer_id: str,
    combination_id: str,
    quoted_amount: float,
    currency: str = "USD",
    signing_key: str,
    expires_at: str | None = None,
    plan: str = "paid_delivery_machine",
) -> dict[str, Any]:
    """Create an offline-verifiable signed paid entitlement envelope (for issuance/tests)."""
    if not signing_key:
        raise ValueError("signing_key is required.")
    if quoted_amount <= 0:
        raise ValueError("Delivery machine entitlement must be paid (quoted_amount > 0); never free.")
    entitlement: dict[str, Any] = {
        "version": 1,
        "customer_id": customer_id,
        "combination_hash": combination_id,
        "plan": plan,
        "paid": True,
        "amount": round(float(quoted_amount), 2),
        "currency": currency,
        "issued_at": _utc_now_iso(),
        "expires_at": expires_at,
    }
    sig = hmac.new(signing_key.encode("utf-8"), _canonical_entitlement_payload(entitlement), hashlib.sha256).hexdigest()
    entitlement["signature"] = sig
    return entitlement


def verify_entitlement(
    entitlement: dict[str, Any] | None,
    *,
    verification_key: str | None = None,
    expected_customer_id: str | None = None,
    expected_combination_hash: str | None = None,
) -> dict[str, Any]:
    """Verify a signed paid entitlement offline without any network call or stored secret."""
    if not entitlement or not isinstance(entitlement, dict):
        return {"valid": False, "reason": "No paid entitlement provided. SkilLab delivery machines are paid, never free."}
    if not entitlement.get("paid") or float(entitlement.get("amount", 0)) <= 0:
        return {"valid": False, "reason": "Entitlement is not a valid paid license (amount must be > 0)."}

    key = verification_key or os.environ.get(ENTITLEMENT_ENV_VAR, "")
    if not key:
        return {
            "valid": False,
            "reason": f"No offline verification key supplied (pass verification_key or set {ENTITLEMENT_ENV_VAR}).",
        }

    sig = str(entitlement.get("signature") or "")
    expected_sig = hmac.new(key.encode("utf-8"), _canonical_entitlement_payload(entitlement), hashlib.sha256).hexdigest()
    if not sig or not hmac.compare_digest(sig, expected_sig):
        return {"valid": False, "reason": "Entitlement signature verification failed."}

    if expected_customer_id and entitlement.get("customer_id") != expected_customer_id:
        return {"valid": False, "reason": "Entitlement customer_id does not match."}
    if expected_combination_hash and entitlement.get("combination_hash") != expected_combination_hash:
        return {"valid": False, "reason": "Entitlement combination_hash does not match target combination."}

    exp = entitlement.get("expires_at")
    if exp:
        try:
            exp_dt = datetime.fromisoformat(str(exp).replace("Z", "+00:00"))
            if exp_dt < datetime.now(timezone.utc):
                return {"valid": False, "reason": f"Entitlement expired at {exp}."}
        except ValueError:
            return {"valid": False, "reason": f"Invalid expires_at timestamp {exp!r}."}

    return {
        "valid": True,
        "customer_id": entitlement.get("customer_id"),
        "combination_hash": entitlement.get("combination_hash"),
        "plan": entitlement.get("plan"),
        "amount": entitlement.get("amount"),
        "currency": entitlement.get("currency"),
    }


def quote_combination(
    *,
    skills: list[str],
    languages: list[str],
    vm_layout: dict[str, Any],
    gap_score: int,
    price_table: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Price a complete skill combination by proficiency gap size (paid, never free)."""
    if not skills:
        raise ValueError("skills must be non-empty.")
    pt = {**DEFAULT_PRICE_TABLE, **(price_table or {})}
    vm_count = int((vm_layout.get("totals") or {}).get("vm_count", 1))
    gap = max(0, min(100, int(gap_score)))
    non_en_langs = [l for l in languages if l.lower() != "en"]

    base_fee = float(pt["base_combination_fee"])
    skills_fee = len(skills) * float(pt["per_skill_fee"])
    langs_fee = len(non_en_langs) * float(pt["per_language_pack_fee"])
    vms_fee = vm_count * float(pt["per_vm_fee"])
    subtotal = base_fee + skills_fee + langs_fee + vms_fee
    gap_multiplier = 1.0 + (gap / 10.0) * float(pt["gap_multiplier_per_10_pts"])
    total = max(float(pt["minimum_price"]), round(subtotal * gap_multiplier, 2))
    if total <= 0:
        raise ValueError("Quoted price must be positive; delivery machines are never free.")

    combo_id = combination_hash(skills, languages)
    return {
        "price_table_status": pt.get("status", PRICE_TABLE_STATUS),
        "currency": pt["currency"],
        "combination_hash": combo_id,
        "gap_score": gap,
        "breakdown": {
            "base_combination_fee": round(base_fee, 2),
            "skills_fee": round(skills_fee, 2),
            "language_packs_fee": round(langs_fee, 2),
            "vm_layout_fee": round(vms_fee, 2),
            "gap_multiplier": round(gap_multiplier, 3),
        },
        "total_price": total,
        "free_tier": False,
        "summary": (
            f"Quote ({pt['currency']} {total:.2f}, PLACEHOLDER table) for complete combination {combo_id}: "
            f"{len(skills)} skills, {len(languages)} language(s), {vm_count} VM(s), gap={gap}/100."
        ),
        "next_options": [
            "Verify chained QG=100 for this combination.",
            "Provide a signed offline paid entitlement and call build_handover.",
        ],
    }


def build_handover(
    *,
    customer_id: str,
    skills: list[str],
    languages: list[str],
    vm_layout: dict[str, Any],
    gap_score: int,
    qg_chained_score: float,
    qg_alone_scores: dict[str, float] | None = None,
    entitlement: dict[str, Any] | None = None,
    verification_key: str | None = None,
    output_dir: str | Path | None = None,
    price_table: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a delivery-machine handover manifest and reproducible local/VPS bundle."""
    quote = quote_combination(
        skills=skills,
        languages=languages,
        vm_layout=vm_layout,
        gap_score=gap_score,
        price_table=price_table,
    )
    combo_id = quote["combination_hash"]

    ent_check = verify_entitlement(
        entitlement,
        verification_key=verification_key,
        expected_customer_id=customer_id,
        expected_combination_hash=combo_id,
    )
    if not ent_check["valid"]:
        return {
            "handed_over": False,
            "status": "entitlement_required",
            "reason": ent_check["reason"],
            "quote": quote,
            "summary": f"Handover refused: {ent_check['reason']}",
            "next_options": [
                f"Obtain a signed paid entitlement for combination {combo_id} ({quote['currency']} {quote['total_price']:.2f}).",
                "Re-run build_handover with the signed entitlement and offline verification key.",
            ],
        }

    failing_alone = {k: v for k, v in (qg_alone_scores or {}).items() if float(v) < 100.0}
    if float(qg_chained_score) < 100.0 or failing_alone:
        return {
            "handed_over": False,
            "status": "qg_gate_failed",
            "qg_chained_score": qg_chained_score,
            "failing_alone_scores": failing_alone,
            "reason": (
                f"Complete skill combination must pass QG chained at 100 before handover "
                f"(got chained={qg_chained_score}, failing_alone={failing_alone})."
            ),
            "summary": f"Handover refused: QG gate not at 100 (chained={qg_chained_score}).",
            "next_options": [
                "Iterate on failing skill combination until chained QG hits 100.",
                "Re-run build_handover once QG=100 is verified.",
            ],
        }

    manifest: dict[str, Any] = {
        "schema_version": "skillab-delivery-machine/v2",
        "generated_at": _utc_now_iso(),
        "customer_id": customer_id,
        "combination_hash": combo_id,
        "skills": list(skills),
        "languages": list(languages),
        "vm_layout": vm_layout,
        "quality_gate": {
            "chained_score": float(qg_chained_score),
            "alone_scores": qg_alone_scores or {},
            "verified_100": True,
        },
        "entitlement": {
            "verified_offline": True,
            "plan": ent_check["plan"],
            "amount": ent_check["amount"],
            "currency": ent_check["currency"],
        },
        "deploy_base": "deploy/vps/docker-compose.yml",
    }

    bundle_files: list[str] = []
    if output_dir is not None:
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "delivery_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
        totals = vm_layout.get("totals") or {}
        override_yml = (
            "# Generated by SkilLab V2 Handover Builder — combine with deploy/vps/docker-compose.yml\n"
            f"# Combination: {combo_id} | Skills: {len(skills)} | VMs: {totals.get('vm_count', 1)}\n"
            "services:\n"
            "  router:\n"
            "    environment:\n"
            f"      SKILLAB_COMBINATION_HASH: {combo_id}\n"
            f"      SKILLAB_LANGUAGES: {','.join(languages)}\n"
            f"      SKILLAB_VM_COUNT: '{totals.get('vm_count', 1)}'\n"
        )
        (out / "docker-compose.override.yml").write_text(override_yml, encoding="utf-8")
        env_tmpl = (
            "# Fill in at deploy time — never commit real secrets.\n"
            "VED_API_KEY=replace-at-deploy-time\n"
            "SKILLAB_ROUTER_API_KEY=replace-at-deploy-time\n"
            f"SKILLAB_COMBINATION_HASH={combo_id}\n"
        )
        (out / ".env.template").write_text(env_tmpl, encoding="utf-8")
        fence = "`" * 3
        readme = (
            f"# SkilLab Delivery Machine — {combo_id}\n\n"
            f"- Customer: {customer_id}\n"
            f"- Skills ({len(skills)}): {', '.join(skills)}\n"
            f"- Languages: {', '.join(languages)}\n"
            f"- MicroVMs: {totals.get('vm_count', 1)} ({totals.get('vcpu', 0)} vCPU, {totals.get('memory_mb', 0)} MB RAM)\n"
            f"- Quality Gate (chained): {qg_chained_score}/100\n\n"
            "## Local / VPS Provisioning\n\n"
            f"{fence}bash\n"
            "cp .env.template .env  # set runtime keys locally\n"
            "docker compose -f deploy/vps/docker-compose.yml -f docker-compose.override.yml up -d\n"
            f"{fence}\n"
        )
        (out / "README-HANDOVER.md").write_text(readme, encoding="utf-8")
        bundle_files = sorted(p.name for p in out.iterdir() if p.is_file())

    return {
        "handed_over": True,
        "status": "ready",
        "manifest": manifest,
        "output_dir": str(output_dir) if output_dir is not None else None,
        "bundle_files": bundle_files,
        "summary": (
            f"Delivery machine {combo_id} ready for {customer_id}: {len(skills)} skills, "
            f"{len(languages)} language(s), {(vm_layout.get('totals') or {}).get('vm_count', 1)} VM(s), QG=100."
        ),
        "next_options": [
            "Provision locally or on VPS using deploy/vps/docker-compose.yml + docker-compose.override.yml.",
            "Archive delivery_manifest.json for client handover records.",
        ],
    }
