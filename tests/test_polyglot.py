"""Polyglot: detection, the standardized prompt, the round trip through the router and the chain, all with a fake model."""
from __future__ import annotations

import json

import pytest

from skillab_router import Router, RouterConfig
from skillab_router import polyglot as pg
from skillab_router.providers import FakeProvider
from skillab_router.providers.base import Completion

ES = "Hola, ¿podrías escribir un correo en frío para un nuevo cliente potencial? ¡Gracias!"
EN = "Hello, could you please write a cold email to a new sales lead? Thanks!"
STD = "write a cold email to a new sales lead?"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    for k in ("SKILLAB_POLYGLOT", "SKILLAB_CHAIN_POLYGLOT_SKIMMER_PDELAY", "SKILLAB_CHAIN_SKIMMER_PDELAY", "SKILLAB_SKIMMER", "SKILLAB_PDELAY"):
        monkeypatch.delenv(k, raising=False)
    for k in ("POLYGLOT", "SKIMMER", "PDELAY"):
        monkeypatch.setenv(f"SKILLAB_{k}_CONFIG", str(tmp_path / f"{k.lower()}.json"))


class Translator(FakeProvider):
    """The fake model, plus fixed translations: a table into English, and a marked Spanish copy on the way back."""

    offline = False

    def __init__(self, table=None, broken=None):
        super().__init__()
        self.table = table or {ES: EN}
        self.broken = broken
        self.translations = []

    def complete(self, messages, max_tokens=1200, json_mode=False):
        system, user = messages[0]["content"], messages[-1]["content"]
        if not system.startswith("TASK: translate"):
            return super().complete(messages, max_tokens, json_mode)
        text = user.split("<text>\n", 1)[1].removesuffix("\n</text>")
        self.translations.append((system, text))
        if self.broken == "error":
            raise RuntimeError("model down")
        if self.broken == "empty":
            return Completion("")
        if self.broken == "length":
            return Completion("cortado", finish_reason="length")
        if "to English" in system:
            return Completion(self.table.get(text, "Unknown request text"))
        return Completion("\n".join(f"{ln} [es]" if ln.strip() else ln for ln in text.split("\n")))


def make(provider=None, **cfg):
    r = Router(RouterConfig(**cfg), provider=provider or Translator())
    r.waits = []
    r.sleeper = r.waits.append
    return r


@pytest.mark.parametrize("text, code", [
    ("Write a cold email to a new sales lead", "en"), ("Translate 'नमस्ते' to English", "en"), ("What does こんにちは mean in English?", "en"),
    ("कृपया मुझे एक ईमेल लिखने में मदद करें", "hi"), ("मेरे React app का authentication flow debug करो", "hi"), ("मला नवीन ग्राहकासाठी ईमेल लिहा", "mr"),
    ("¿Puedes revisar mi función de Python?", "es"), ("Peux-tu corriger mon code Python ?", "fr"), ("Kannst du meinen Code überprüfen?", "de"),
    ("Você pode revisar meu código?", "pt"), ("Puoi controllare il mio codice?", "it"), ("用 Python 写一个函数", "zh"), ("会議の要約", "ja"),
    ("새 고객에게 이메일을 써 주세요", "ko"), ("اكتب بريدًا إلكترونيًا لعميل جديد", "ar"), ("یک ایمیل برای مشتری جدید بنویس", "fa"),
    ("نئے گاہک کے لیے ای میل لکھیں", "ur"), ("Напиши письмо новому клиенту", "ru"), ("Напиши лист новому клієнту", "uk"),
    ("নতুন গ্রাহকের জন্য একটি ইমেল লিখুন", "bn"), ("புதிய வாடிக்கையாளருக்கு மின்னஞ்சல் எழுதுங்கள்", "ta"), ("కొత్త కస్టమర్‌కు ఇమెయిల్ రాయండి", "te"),
    ("2", None),
])
def test_detect(text, code):
    assert pg.detect(text)["code"] == code


def test_dropped_terms_are_added_back():
    r = pg.prepare("मेरे React ऐप का `login()` ५ बार जाँचें https://a.example/x", lambda *a: "check my app login")
    assert r["standardized"] == "check my app login (keep exactly: `login()`, https://a.example/x, 5, React)"


def test_unusable_translations_are_rejected():
    assert pg.translation_ok("Improve the email", "Mejora el correo", "es")
    assert not pg.translation_ok("Improve the email", "Mejora la电子邮件", "es")  # stray letters from a third script
    assert not pg.translation_ok("请写一封邮件", "Dear customer, we are sorry for the delay. " * 5, "en")  # answered, not translated
    assert pg.tidy("Here is the English translation of the text: write an email") == "write an email"


def test_code_blocks_are_not_translated():
    text = "Run this:\n\n```python\nprint('hi')\n```\n\nThen check the result."
    seen = []

    def tr(t, a, b):
        seen.append(t)
        return "Ejecuta: " + t

    out, ok = pg.translate_back(text, "es", tr)
    assert ok and "```python\nprint('hi')\n```" in out and not any("print" in s for s in seen)


def test_off_by_default():
    r = make()
    res = r.route(EN)
    assert res.polyglot is None and "polyglot" not in res.to_dict() and not r.provider.translations


def test_round_trip_through_the_router():
    r = make()
    res = r.route(ES, clarify=False, polyglot=True)
    p = res.polyglot
    assert res.skill["id"] == "cold-email" and res.request == ES
    assert p["language"] == {"code": "es", "name": "Spanish"} and p["standardized"] == STD and p["translated_reply"]
    assert res.display.startswith(f"Esto es lo que voy a usar: {STD}\n\n**{res.skill['name']}**")
    assert res.speech.endswith("[es]") and all(o.endswith("[es]") for o in res.next_options)
    assert "[es]" not in res.output["response"]  # the internal result stays in English
    skill_call = next(c for c in r.provider.calls if "SKILL.md" in c[0]["content"])
    assert STD in skill_call[-1]["content"] and "Hola" not in skill_call[-1]["content"]


def test_env_switch_and_per_request_off(monkeypatch):
    monkeypatch.setenv("SKILLAB_POLYGLOT", "on")
    r = make()
    assert r.route(ES, clarify=False).polyglot
    assert r.route(ES, clarify=False, polyglot=False).polyglot is None


def test_english_needs_no_translation():
    r = make()
    res = r.route(EN, clarify=False, polyglot=True)
    assert res.display.startswith(f"This is what I'm going to use: {STD}") and not r.provider.translations


@pytest.mark.parametrize("how", ["option", "env"])
def test_chain_order(monkeypatch, how):
    if how == "env":
        monkeypatch.setenv("SKILLAB_CHAIN_POLYGLOT_SKIMMER_PDELAY", "1")
    r = make()
    res = r.route(ES, clarify=False, **({"polyglot_chain": True} if how == "option" else {}))
    assert res.polyglot["order"] == ["polyglot", "skimmer", "p_delay"] and res.polyglot["chain"]
    assert res.pacing["skimmer"]["original"] == STD and r.waits == [0.4]


def test_polyglot_alone_does_not_pace():
    r = make()
    res = r.route(ES, clarify=False, polyglot=True)
    assert res.pacing is None and res.polyglot["order"] == ["polyglot"] and not res.polyglot["chain"] and not r.waits


@pytest.mark.parametrize("broken", ["error", "empty", "length"])
def test_a_failed_translation_keeps_the_users_text(broken):
    r = make(Translator(broken=broken))
    res = r.route(ES, clarify=False, polyglot=True)
    assert res.polyglot["standardized"] == ES and "display" in res.polyglot["untranslated"]
    assert not res.polyglot["confirmation"] and any("original text" in n for n in res.notes)


def test_offline_model_says_it_cannot_translate():
    res = make(FakeProvider()).route(ES, clarify=False, polyglot=True)
    assert "offline fake model cannot translate" in " ".join(res.notes) and res.polyglot["untranslated"]


def test_pending_question_and_translated_option():
    r = make(Translator({ES: EN, "el segundo por favor": "the second one please"}))
    orig = r.classifier.classify

    def ambiguous(request, **kw):
        i = orig(request, **kw)
        i.ambiguous = True
        return i

    r.classifier.classify = ambiguous
    res = r.route(ES, session_id="s", polyglot=True)
    assert res.status == "needs_input" and res.polyglot
    second = res.interrupt["choices"][1]["id"]
    done = r.resume("s", "el segundo por favor")  # the per-request choice also covers the answer
    assert done.skill["id"] == second and done.polyglot["language"]["code"] == "es"
    r.classifier.classify = orig
    opt = done.next_options[0]
    follow = r.route(opt, session_id="s", clarify=False, polyglot=True)
    assert follow.polyglot["standardized"] == opt.removesuffix(" [es]") and follow.polyglot["language"]["code"] == "es"


def test_language_choice():
    assert make().route(ES, clarify=False, language="Spanish").polyglot["detection"]["method"] == "given"
    with pytest.raises(ValueError, match="unknown language"):
        make().route(ES, language="klingon")


def test_ved_replies_in_the_users_language(monkeypatch):
    from skillab_router.ved import VedAdapter

    monkeypatch.setenv("SKILLAB_POLYGLOT", "on")
    rep = VedAdapter(make()).handle("Hey Ved, " + ES)
    assert rep.speak.endswith("[es]") and rep.skill["id"] == "cold-email"


def test_api_cli_mcp(monkeypatch):
    from fastapi.testclient import TestClient
    from typer.testing import CliRunner

    from skillab_router import cli
    from skillab_router.api import create_app
    from skillab_router.mcp_server import TOOLS, Server

    c = TestClient(create_app(make()))
    assert c.post("/v1/polyglot", json={"text": ES}).json()["standardized"] == STD
    assert c.post("/v1/polyglot", json={"text": ES, "detect_only": True}).json()["language"]["code"] == "es"
    assert c.post("/v1/polyglot", json={"text": ES, "language": "klingon"}).status_code == 400
    assert c.get("/v1/polyglot/config").json()["enabled"] is False
    assert c.post("/v1/route", json={"request": ES, "clarify": False, "polyglot": True}).json()["polyglot"]["language"]["code"] == "es"
    srv = Server(make())
    assert {"polyglot"} <= {t["name"] for t in TOOLS} and srv.call("polyglot", {"text": ES})["standardized"] == STD
    assert srv.call("route_request", {"request": ES, "clarify": False, "polyglot_chain": True})["polyglot"]["chain"]
    monkeypatch.setattr(cli, "router", lambda: make())
    run = CliRunner().invoke
    assert json.loads(run(cli.app, ["polyglot", "--detect", ES]).stdout)["code"] == "es"
    assert json.loads(run(cli.app, ["route", "--polyglot-chain", "--no-clarify", "--json", ES]).stdout)["polyglot"]["chain"]
    assert run(cli.app, ["route", "--language", "klingon", "hi"]).exit_code == 2
