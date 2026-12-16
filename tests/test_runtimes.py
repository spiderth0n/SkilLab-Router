"""Optional sandboxed runtimes (SkilLab-Firecracker) behind the provider layer, tested with a fake backend (no KVM)."""

import pytest

from skillab_router import runtimes
from skillab_router.catalog import Skill
from skillab_router.config import RouterConfig
from skillab_router.providers import ProviderError
from skillab_router.router import Router


@pytest.fixture
def fake_rt():
    rt = runtimes.FakeRuntime()
    runtimes.register_runtime("firecracker", lambda: rt)
    yield rt
    runtimes.register_runtime("firecracker", runtimes._firecracker)


def make_router():
    return Router(RouterConfig(provider="fake", persist_sessions=False))


def test_default_runs_in_process(fake_rt):
    res = make_router().route("Create an incident postmortem", clarify=False)
    assert res.status in ("ok", "healed")
    assert res.sandbox is None
    assert fake_rt.runs == []


def test_request_flag_runs_in_sandbox(fake_rt):
    res = make_router().route("Create an incident postmortem", clarify=False, runtime="firecracker")
    assert res.status in ("ok", "healed")
    assert res.sandbox and res.sandbox["runtime"] == "fake"
    assert len(fake_rt.runs) >= 1


def test_local_runtime_flag_is_unchanged(fake_rt):
    res = make_router().route("Create an incident postmortem", clarify=False, runtime="local")
    assert res.sandbox is None and fake_rt.runs == []


@pytest.mark.parametrize("entry", [{"runtime": "firecracker"}, {"sandbox": True}])
def test_skill_opts_in_from_manifest(entry):
    s = Skill.from_manifest({"id": "x", "tier": "handy", **entry})
    assert s.runtime == "firecracker"
    assert Skill.from_manifest({"id": "y"}).runtime == ""


def test_opted_in_skill_runs_in_sandbox(fake_rt):
    r = make_router()
    skill = r.catalog.list()[0]
    skill.runtime = "firecracker"
    try:
        res = r.route("do the thing", skill=skill.id, clarify=False)
    finally:
        skill.runtime = ""
    assert res.sandbox and fake_rt.runs


def test_missing_firecracker_package_is_a_clear_error(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def no_fc(name, *a, **kw):
        if name.startswith("skillab_firecracker"):
            raise ImportError(name)
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", no_fc)
    runtimes._INSTANCES.pop("firecracker", None)
    with pytest.raises(ProviderError, match="skillab-router\\[firecracker\\]"):
        runtimes.get_runtime("firecracker")


def test_unknown_runtime_is_rejected():
    with pytest.raises(ProviderError, match="unknown runtime"):
        runtimes.provider_for(object(), "qemu")


def test_failed_sandbox_run_is_a_failed_attempt(fake_rt):
    class Broken:
        name = "broken"

        def complete(self, *a, **kw):
            raise ProviderError("firecracker sandbox run abc failed: timed out")

    runtimes.register_runtime("firecracker", Broken)
    res = make_router().route("Create an incident postmortem", clarify=False, runtime="firecracker")
    assert res.status not in ("ok",)
