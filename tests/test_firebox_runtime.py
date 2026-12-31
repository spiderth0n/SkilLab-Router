"""runtime: firebox (SkilLab-Firebox) behind the provider layer. No KVM needed: fake backends only."""

import builtins

import pytest

from skillab_router import runtimes
from skillab_router.catalog import Skill
from skillab_router.config import RouterConfig
from skillab_router.firebox_runtime import FireboxRouterRuntime
from skillab_router.providers import ProviderError
from skillab_router.router import Router


class FbError(RuntimeError):
    pass


class FbBlocked(FbError):
    pass


class FakeFirebox:
    """Stands in for skillab_firebox.FireboxRuntime: one 'VM' per call, MalSkill verdict, always destroyed."""

    def __init__(self, block=False, fail=False):
        self.block, self.fail, self.calls = block, fail, []

    def complete(self, provider, messages, max_tokens=1200, json_mode=False):
        self.calls.append(messages)
        if self.block:
            raise FbBlocked("MalSkill (in the VM) judged this skill malicious: prompt injection")
        if self.fail:
            raise FbError("sandbox could not be created")
        comp = provider.complete(messages, max_tokens=max_tokens, json_mode=json_mode)
        comp.usage = {**(comp.usage or {}), "sandbox": {"runtime": "firebox", "sandbox_id": f"vm{len(self.calls)}",
                                                        "malskill": {"verdict": "safe"}, "destroyed": True}}
        return comp


@pytest.fixture
def use_firebox():
    def install(inner):
        runtimes.register_runtime("firebox", lambda: FireboxRouterRuntime(inner, (FbError,), FbBlocked))
        return inner
    yield install
    runtimes.register_runtime("firebox", runtimes._firebox)


def make_router():
    return Router(RouterConfig(provider="fake", persist_sessions=False))


def test_default_is_unchanged_and_firebox_not_touched(use_firebox):
    fb = use_firebox(FakeFirebox())
    res = make_router().route("Create an incident postmortem", clarify=False)
    assert res.status in ("ok", "healed") and res.sandbox is None and fb.calls == []


def test_request_runtime_firebox_runs_in_firebox(use_firebox):
    fb = use_firebox(FakeFirebox())
    res = make_router().route("Create an incident postmortem", clarify=False, runtime="firebox")
    assert res.status in ("ok", "healed")
    assert res.sandbox["runtime"] == "firebox" and res.sandbox["destroyed"] is True
    assert len(fb.calls) >= 1


def test_skill_opts_in_with_runtime_firebox():
    assert Skill.from_manifest({"id": "x", "tier": "handy", "runtime": "firebox"}).runtime == "firebox"


def test_opted_in_skill_uses_firebox(use_firebox):
    fb = use_firebox(FakeFirebox())
    r = make_router()
    skill = r.catalog.list()[0]
    skill.runtime = "firebox"
    try:
        res = r.route("do the thing", skill=skill.id, clarify=False)
    finally:
        skill.runtime = ""
    assert res.sandbox and res.sandbox["runtime"] == "firebox" and fb.calls


def test_firebox_and_firecracker_are_independent(use_firebox):
    fb = use_firebox(FakeFirebox())
    fc = runtimes.FakeRuntime()
    runtimes.register_runtime("firecracker", lambda: fc)
    try:
        make_router().route("Create an incident postmortem", clarify=False, runtime="firebox")
        assert fb.calls and fc.runs == []
        n = len(fb.calls)
        make_router().route("Create an incident postmortem", clarify=False, runtime="firecracker")
        assert fc.runs and len(fb.calls) == n
    finally:
        runtimes.register_runtime("firecracker", runtimes._firecracker)


def test_malskill_block_becomes_provider_error():
    rt = FireboxRouterRuntime(FakeFirebox(block=True), (FbError,), FbBlocked)

    class P:
        def complete(self, *a, **k):
            raise AssertionError("model must not be called for a blocked skill")
    with pytest.raises(ProviderError, match="blocked, not run"):
        rt.complete(P(), [{"role": "system", "content": "x"}])


def test_firebox_errors_become_provider_error():
    rt = FireboxRouterRuntime(FakeFirebox(fail=True), (FbError,), FbBlocked)
    with pytest.raises(ProviderError, match="firebox: sandbox could not be created"):
        rt.complete(object(), [])


def test_missing_firebox_package_is_a_clear_error(monkeypatch):
    real_import = builtins.__import__

    def no_fb(name, *a, **kw):
        if name.startswith("skillab_firebox"):
            raise ImportError(name)
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", no_fb)
    runtimes._INSTANCES.pop("firebox", None)
    with pytest.raises(ProviderError, match=r"skillab-router\[firebox\]"):
        runtimes.get_runtime("firebox")
    runtimes._INSTANCES.pop("firebox", None)


def test_real_skillab_firebox_with_fake_pyro_backend():
    """When SkilLab-Firebox is installed, exercise its real runtime end to end against its fake pyro backend."""
    pytest.importorskip("skillab_firebox")
    from skillab_firebox import FireboxConfig
    from skillab_firebox.testing import FakePyro

    from skillab_router.firebox_runtime import make_firebox_runtime

    fake = FakePyro()
    cfg = FireboxConfig(pyro_url="http://pyro.invalid", pyro_api_key="pk_host", proxy_bind="127.0.0.1",
                        proxy_guest_host="127.0.0.1", malskill="stub")
    rt = make_firebox_runtime(config=cfg, client_factory=lambda: fake)
    runtimes.register_runtime("firebox", lambda: rt)
    try:
        res = make_router().route("Create an incident postmortem", clarify=False, runtime="firebox")
    finally:
        runtimes.register_runtime("firebox", runtimes._firebox)
        rt.inner.proxy and rt.inner.proxy.stop()
    assert res.status in ("ok", "healed")
    assert res.sandbox["runtime"] == "firebox" and res.sandbox["destroyed"] is True
    assert res.sandbox["malskill"]["scanner"] == "firebox-stub" and fake.live == {}


def test_firebox_lockdown_refusal_fails_closed(use_firebox):
    """When Firebox refuses to boot due to missing egress lockdown, Router fails closed (never falls back unsandboxed)."""
    class LockdownDeniedFirebox:
        def complete(self, provider, messages, max_tokens=1200, json_mode=False):
            raise FbError("egress lockdown is not active on this host: cannot read the host firewall")

    use_firebox(LockdownDeniedFirebox())
    res = make_router().route("Create an incident postmortem", clarify=False, runtime="firebox")
    assert res.status == "degraded"
    assert res.sandbox is None
