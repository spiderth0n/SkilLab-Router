"""The Language Engine in the Router: native requests are routed, trimmed and answered without English in between."""
from __future__ import annotations

import json
import sys

import pytest

from skillab_router import Router, RouterConfig
from skillab_router.providers import FakeProvider
from skillab_router.providers.base import Completion

HI = "कृपया मेरे ग्राहक के लिए इनवॉइस बनाओ। धन्यवाद!"
HI_TRIMMED = "मेरे ग्राहक के लिए इनवॉइस बनाओ।"
ASKS = {"hi": HI, "ta": "வணக்கம், இந்தக் கூட்டத்தின் சுருக்கம் எழுது. நன்றி!", "bn": "নমস্কার, এই বৈঠকের সারাংশ লেখো। ধন্যবাদ!", "es": "Hola, resume esta reunión. ¡Gracias!",
        "ar": "مرحبا، اكتب ملخص هذا الاجتماع. شكرا!", "hi-Latn": "Hi, is meeting ka saransh likho please. Thanks!"}
lingo = pytest.importorskip("skillab_lingo")
UNSUPPORTED = ("hi-Latn",)           # recognized, but routed by Polyglot until it passes the Quality Gate


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    for k in ("SKILLAB_LANGUAGE_ENGINE", "SKILLAB_POLYGLOT", "SKILLAB_CHAIN_POLYGLOT_SKIMMER_PDELAY", "SKILLAB_CHAIN_SKIMMER_PDELAY", "SKILLAB_SKIMMER", "SKILLAB_PDELAY"):
        monkeypatch.delenv(k, raising=False)
    for k in ("LANGUAGE_ENGINE", "POLYGLOT", "SKIMMER", "PDELAY"):
        monkeypatch.setenv(f"SKILLAB_{k}_CONFIG", str(tmp_path / f"{k.lower()}.json"))


class Native(FakeProvider):
    """A model that answers in Hindi, and marks what it is asked to translate."""

    offline = False

    def __init__(self):
        super().__init__()
        self.translations, self.skill_calls = [], []

    def complete(self, messages, max_tokens=1200, json_mode=False):
        system, user = messages[0]["content"], messages[-1]["content"]
        if system.startswith("TASK: translate"):
            text = user.split("<text>\n", 1)[1].removesuffix("\n</text>")
            self.translations.append((system, text))
            return Completion("\n".join(f"{ln.split('.')[0]}. यह विकल्प चुनें {i}" if ln[:1].isdigit() else "यह संदेश है" for i, ln in enumerate(text.split("\n"))))
        self.skill_calls.append((system, user))
        fields = json.loads(super().complete(messages, max_tokens, json_mode).text)     # whatever else the skill has to return
        return Completion(json.dumps({**fields, "summary": "आपका काम तैयार है।", "response": "यह रहा आपके ग्राहक का इनवॉइस।", "assumptions": [], "next_options": ["इसे छोटा करें", "तारीख बदलें"]}, ensure_ascii=False))


def make(provider=None, **cfg):
    r = Router(RouterConfig(**cfg), provider=provider or Native())
    r.waits = []
    r.sleeper = r.waits.append
    return r


def test_off_by_default():
    res = make().route(HI, clarify=False)
    assert res.language_engine is None and "language_engine" not in res.to_dict()


@pytest.mark.parametrize("code", ASKS)
def test_every_language_reaches_a_skill_without_translation(code):
    if code in UNSUPPORTED:
        pytest.skip("recognized but unsupported: Polyglot handles it, see below")
    r = make()
    res = r.route(ASKS[code], clarify=False, language_engine=True)
    assert res.language_engine["language"]["code"] == code and res.polyglot is None
    assert res.skill["id"] == {"hi": "invoice-drafting"}.get(code, "board-meeting-summary")
    assert not any("to English" in s for s, _ in r.provider.translations)


def test_the_model_gets_the_users_words_and_no_lookup_words():
    r = make()
    res = r.route(HI, clarify=False, language_engine=True)
    system, user = r.provider.skill_calls[0]
    assert HI_TRIMMED in user and "कृपया" not in user and "customer" not in user.split("Request:", 1)[-1].split("\n")[0]
    assert "The user writes in Hindi" in system
    assert res.request == HI and res.display.startswith("यह प्रॉम्प्ट इस्तेमाल किया जाएगा: " + HI_TRIMMED)
    info = res.language_engine
    assert info["trimmed"] == HI_TRIMMED and info["keywords"] and all(k in HI for k in info["keywords"])
    assert {f for row in info["lookup"] for f in row["find"]} >= {"invoice", "customer"}


def test_only_english_leftovers_are_translated():
    r = make()
    res = r.route(HI, clarify=False, language_engine=True)
    assert "यह रहा आपके ग्राहक का इनवॉइस" in res.display and "इसे छोटा करें" in res.next_options
    sent = "\n".join(t for _, t in r.provider.translations)
    assert "इनवॉइस" not in sent and "इसे छोटा करें" not in sent
    picked = next(o for o in res.next_options if o.startswith("यह विकल्प"))
    again = r.route(picked, session_id=res.session_id, clarify=False, language_engine=True)
    assert again.language_engine["language"]["code"] == "hi"


def test_polyglot_is_the_fallback():
    r = make()
    res = r.route("请给我的客户写一封邮件", clarify=False, language_engine=True)
    assert res.language_engine is None and res.polyglot["language"]["code"] == "zh"
    res = r.route(HI, clarify=False, polyglot=True)
    assert res.polyglot and res.language_engine is None      # asked for by name


def test_without_lingo_polyglot_does_it(monkeypatch):
    monkeypatch.setitem(sys.modules, "skillab_lingo", None)
    res = make().route(HI, clarify=False, language_engine=True)
    assert res.language_engine is None and res.polyglot["language"]["code"] == "hi"


def test_english_is_left_alone():
    a, b = make().route("Draft an invoice for my client", clarify=False), make().route("Draft an invoice for my client", clarify=False, language_engine=True)
    assert a.skill["id"] == b.skill["id"] and a.display == b.display and b.language_engine is None and b.polyglot is None


@pytest.mark.parametrize("how", ["env", "config", "request"])
def test_three_switches(monkeypatch, how):
    if how == "env":
        monkeypatch.setenv("SKILLAB_LANGUAGE_ENGINE", "on")
    r = make(**({"language_engine": True} if how == "config" else {}))
    assert r.route(HI, clarify=False, language_engine=True if how == "request" else None).language_engine
    assert r.route(HI, clarify=False, language_engine=False).language_engine is None


@pytest.mark.parametrize("code", ASKS)
def test_chain_with_skimmer_and_pdelay(code):
    if code in UNSUPPORTED:
        pytest.skip("recognized but unsupported: Polyglot handles it, see below")
    r = make()
    res = r.route(ASKS[code], clarify=False, language_engine=True, chain=True)
    assert res.language_engine["order"] == ["language_engine", "skimmer", "p_delay"] and r.waits
    sk = res.pacing["skimmer"]
    assert sk["skimmed"] == res.language_engine["trimmed"] and sk["keywords"] == res.language_engine["keywords"]


def test_a_pending_question_is_answered_in_the_same_language():
    r = make()
    orig = r.classifier.classify

    def ambiguous(request, **kw):
        i = orig(request, **kw)
        i.ambiguous = True
        return i

    r.classifier.classify = ambiguous
    res = r.route(HI, session_id="s", language_engine=True)
    assert res.status == "needs_input"
    second = res.interrupt["choices"][1]["id"]
    done = r.resume("s", "मुझे दूसरा चाहिए")
    assert done.skill["id"] == second and done.language_engine["language"]["code"] == "hi"


def test_ved_hears_its_own_language(monkeypatch):
    from skillab_router.ved import VedAdapter

    monkeypatch.setenv("SKILLAB_LANGUAGE_ENGINE", "on")
    rep = VedAdapter(make()).handle(HI)
    assert rep.speak.startswith("आपका काम तैयार है") and rep.skill["id"] == "invoice-drafting"


def test_api_cli_mcp(monkeypatch):
    from fastapi.testclient import TestClient
    from typer.testing import CliRunner

    from skillab_router import cli
    from skillab_router.api import create_app
    from skillab_router.mcp_server import TOOLS

    api = TestClient(create_app(make()))
    out = api.post("/v1/route", json={"request": HI, "clarify": False, "language_engine": True}).json()
    assert out["language_engine"]["trimmed"] == HI_TRIMMED
    monkeypatch.setenv("SKILLAB_ROUTER_PROVIDER", "fake")
    got = CliRunner().invoke(cli.app, ["route", HI, "--language-engine", "--language", "Hindi", "--no-clarify", "--json"])
    assert got.exit_code == 0 and json.loads(got.stdout)["language_engine"]["language"]["code"] == "hi"
    assert "language_engine" in next(t for t in TOOLS if t["name"] == "route_request")["inputSchema"]["properties"]


def test_hallucination_fix_understands_a_native_no():
    from skillab_router import hallucination_fix as hf
    from skillab_router import languaging

    languaging.engine()
    rep = hf.fix({"answers": ["मैं कैलकुलेटर नहीं चलाता।"], "seed": {"personal_keywords": ["कैलकुलेटर"]}})
    assert rep["verdict"] == "quarantined"
    assert hf.fix({"answers": ["मैं कैलकुलेटर चलाता हूँ।"], "seed": {"personal_keywords": ["कैलकुलेटर"]}})["verdict"] == "clean"


def test_tamil_takes_the_chain_by_default_and_can_be_told_not_to():
    ta = "வணக்கம், இந்தக் கூட்டத்தின் சுருக்கம் எழுது. நன்றி!"
    res = make().route(ta, clarify=False, language_engine=True)
    assert res.language_engine["language"]["code"] == "ta" and res.pacing["order"] == ["skimmer", "p_delay"]
    assert make().route(ta, clarify=False, language_engine=True, chain=False).pacing is None
    assert make().route(HI, clarify=False, language_engine=True).pacing is None


@pytest.mark.parametrize("code", UNSUPPORTED)
def test_bengali_and_hinglish_are_recognized_but_go_to_polyglot(code):
    assert lingo.detect(ASKS[code])["code"] == code
    res = make().route(ASKS[code], clarify=False, language_engine=True)
    assert res.polyglot and res.polyglot["order"] == ["polyglot"]
    assert res.language_engine["supported"] is False and res.language_engine["fallback"] == "polyglot"
    assert res.display.startswith(res.language_engine["note"]) and "Polyglot" in res.display
