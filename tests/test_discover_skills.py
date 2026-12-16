import json

from skillab_router import catalog


def test_discovers_sibling_skills_folder(tmp_path, monkeypatch):
    root = tmp_path / "SkilLab"
    (root / "skills").mkdir(parents=True)
    (root / "skills" / "skills.manifest.json").write_text(json.dumps({"skills": []}))
    (root / "router").mkdir()
    monkeypatch.chdir(root / "router")
    monkeypatch.delenv("SKILLAB_SKILLS_PATH", raising=False)
    assert catalog.discover_skills_path() == str(root / "skills")


def test_env_var_still_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILLAB_SKILLS_PATH", str(tmp_path))
    called = []
    monkeypatch.setattr(catalog, "discover_skills_path", lambda: called.append(1))
    try:
        catalog.load_catalog("bundled")
    except Exception:
        pass
    assert not called
