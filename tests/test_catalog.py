import json

import pytest

from skillab_router.catalog import Catalog, CatalogError, Skill, load_catalog


def test_bundled_snapshot_has_all_tiers(catalog, bundled_snapshot):
    c = catalog.counts()
    expected = bundled_snapshot["skills"]
    ids = [s.id for s in catalog.skills]
    assert len(ids) == len(set(ids)) and ids == [s["id"] for s in expected]
    assert c["total"] == len(expected) == bundled_snapshot["counts"]["total"]
    assert c["by_tier"] == {t: sum(s["tier"] == t for s in expected) for t in ("handy", "coding", "architecture", "sentinel")}
    assert c["by_tier"] == bundled_snapshot["counts"]["by_tier"]
    assert all(c["by_tier"].values())
    assert catalog.meta["source_commit"]


def test_all_sentinel_healers_present(catalog):
    ids = {s.id for s in catalog.healers()}
    for cls in ("drift", "hallucination", "format-loss", "context-overflow"):
        for tier in ("handy", "coding", "architecture"):
            assert f"{cls}-healer-{tier}" in ids
    assert "self-expanding-healer" in ids and "malskill" in ids and len(ids) == 14


def test_search_ranks_name_matches_first(catalog):
    hits = catalog.search("cold email for a sales lead", limit=3)
    assert hits[0].skill.id == "cold-email"
    assert catalog.search("kubernetes", tier="coding")[0].skill.tier == "coding"


def test_search_can_exclude_sentinel(catalog):
    assert all(h.skill.tier != "sentinel" for h in catalog.search("drift healer", include_sentinel=False))


def test_get_and_list(catalog):
    assert catalog.get("cold-email").tier == "handy"
    with pytest.raises(CatalogError):
        catalog.get("nope")
    assert len(catalog.list("architecture")) == 230


def test_generic_negatives(catalog):
    assert catalog.is_generic_negative("What's the capital of France?")
    assert not catalog.is_generic_negative("write a cold email")


def test_from_manifest_and_local_skill_md(skills_repo):
    c = Catalog.from_manifest(skills_repo / "skills.manifest.json")
    s = c.get("cold-email")
    assert "How to work" in c.skill_md(s)
    assert c.skill_md(c.get("python-debugger")) is None


def test_from_tier_indexes(skills_repo):
    (skills_repo / "skills.manifest.json").unlink()
    c = Catalog.from_skills_repo(skills_repo)
    assert {s.id for s in c.skills} == {"cold-email", "python-debugger"}


def test_from_mcp(fake_mcp_command):
    c = Catalog.from_mcp(fake_mcp_command)
    assert len(c.skills) == 3
    assert "from mcp" in c.skill_md(c.get("python-debugger"))


def test_load_catalog_specs(skills_repo, monkeypatch, bundled_snapshot):
    monkeypatch.delenv("SKILLAB_SKILLS_PATH", raising=False)
    from pathlib import Path

    from skillab_router.catalog import discover_skills_path

    path = discover_skills_path()
    if path and (Path(path) / "skills.manifest.json").is_file():
        data = json.loads((Path(path) / "skills.manifest.json").read_text(encoding="utf-8"))
    else:
        data = bundled_snapshot
    expected = len(data["skills"])
    assert load_catalog("bundled").counts()["total"] == expected
    assert len(load_catalog(str(skills_repo)).skills) == 3
    assert len(load_catalog("bundled", skills_path=str(skills_repo)).skills) == 3
    with pytest.raises(CatalogError):
        load_catalog("/does/not/exist.json")


def test_skill_from_manifest_handles_list_triggers():
    s = Skill.from_manifest({"id": "x", "triggers": ["I need help with taxes.", "Use the x skill on my request."]})
    assert s.content_triggers() == ["taxes."]
    assert json.dumps(s.to_dict())


def test_empty_catalog_rejected():
    with pytest.raises(CatalogError):
        Catalog([])
