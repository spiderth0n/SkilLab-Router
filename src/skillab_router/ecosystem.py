"""Optional bridges to SkilLab-hub (linter) and SkilLab-test (case format).

    pip install "skillab-router[ecosystem]"

Both are imported lazily, so the router works without them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def hub_available() -> bool:
    try:
        import skillab_hub  # noqa: F401
    except ImportError:
        return False
    return True


def lint_skill_folder(path: str | Path) -> dict[str, Any]:
    """Lint a SKILL.md folder with SkilLab-hub before trusting it in routing."""
    from skillab_hub.lint import lint_path

    skill, issues = lint_path(Path(path))
    rows = [{"level": getattr(i, "level", "issue"), "message": getattr(i, "message", str(i))} for i in issues]
    return {"path": str(path), "name": getattr(skill, "name", None), "ok": not any(r["level"] == "error" for r in rows), "issues": rows}


def routing_cases(router: Any, prompts: list[str]) -> list[dict[str, Any]]:
    """Turn router decisions into SkilLab-test style trigger cases (prompt + expected uses_skill)."""
    cases = []
    for i, p in enumerate(prompts, 1):
        intent = router.classify(p)
        cases.append({"id": f"route-{i:03d}", "prompt": p,
                      "expect": {"uses_skill": intent.skill_id} if intent.skill_id else {"uses_skill": False}})
    return cases


def write_cases_yaml(cases: list[dict[str, Any]], path: str | Path) -> Path:
    import yaml

    p = Path(path)
    p.write_text(yaml.safe_dump({"cases": cases}, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return p
