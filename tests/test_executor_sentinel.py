import pytest

from skillab_router.catalog import Catalog
from skillab_router.executor import Attempt, PreparedCall, SkillExecutor, body_of, extract_json, render_template
from skillab_router.providers import FakeProvider
from skillab_router.sentinel import ProposalQueue, Sentinel, compress, healer_id_for


def test_render_template():
    out = render_template("R: {{request}} C: {{ context }} K: {{constraints}} X: {{missing}}", {"request": "a", "constraints": ["b", "c"]})
    assert out == "R: a C: (none) K: b; c X: (none)"


@pytest.mark.parametrize("text,ok", [
    ('{"a": 1}', True), ('Sure:\n\x60\x60\x60json\n{"a": 1}\n\x60\x60\x60', True), ("no json", False), ("", False), ('{"a": ', False), ("[1]", False),
])
def test_extract_json(text, ok):
    data, err = extract_json(text)
    assert (data is not None) == ok and (err == "") == ok


def test_body_of_strips_frontmatter():
    assert body_of("---\nname: x\n---\n# Body") == "# Body"


def test_prepare_uses_skill_md(skills_repo):
    c = Catalog.from_manifest(skills_repo / "skills.manifest.json")
    ex = SkillExecutor(c, FakeProvider())
    call = ex.prepare(c.get("cold-email"), "email a CTO", context="they use Rust", constraints=["under 80 words"])
    assert "Find the prospect's pain point" in call.system and "Request: email a CTO" in call.user
    assert "Make it shorter." in call.system
    att = ex.execute(call)
    assert att.output["response"].count("pain point") == 1


def test_prepare_without_skill_md_uses_description(catalog):
    call = SkillExecutor(catalog, FakeProvider()).prepare(catalog.get("cold-email"), "hello")
    assert "Full SKILL.md not loaded" in call.system


def test_direct_call(catalog):
    call = SkillExecutor(catalog, FakeProvider()).prepare(None, "what is 2+2")
    assert call.skill_id is None and call.system.startswith("TASK: direct")


@pytest.mark.parametrize("cls,tier,expected", [
    ("drift", "coding", "drift-healer-coding"), ("format_loss", "architecture", "format-loss-healer-architecture"),
    ("context_overflow", None, "context-overflow-healer-handy"), ("hallucination", "sentinel", "hallucination-healer-handy"),
    ("unclassified", "coding", "self-expanding-healer"),
])
def test_healer_ids(catalog, cls, tier, expected):
    assert healer_id_for(cls, tier) == expected
    assert expected in catalog.by_id


def _call(request="write unit tests for the payment module"):
    return PreparedCall("x", "system text", "Request: " + request, request)


def test_detectors(catalog):
    s = Sentinel(catalog)
    skill = catalog.get("pytest-patterns") if "pytest-patterns" in catalog.by_id else catalog.list("coding")[0]
    good = {"summary": "Unit tests for the payment module.", "response": "Write unit tests for payment module", "next_options": ["x"]}
    assert s.check(Attempt(raw="{}", output=good), _call(), skill) == []
    assert s.check(Attempt(error="boom"), _call(), skill)[0].cls == "unclassified"
    assert s.check(Attempt(raw="x", finish_reason="length"), _call(), skill)[0].cls == "context_overflow"
    assert s.check(Attempt(raw="plain", parse_error="no JSON object found"), _call(), skill)[0].cls == "format_loss"
    assert s.check(Attempt(raw="{}", output={"summary": "x"}), _call(), skill)[0].cls == "format_loss"
    drift = {**good, "summary": "Tomatoes.", "response": "Grow tomatoes on a balcony."}
    assert [d.cls for d in s.check(Attempt(raw="{}", output=drift), _call(), skill)] == ["drift"]
    hall = {**good, "response": good["response"] + " see https://made.up/x and 87% and $3M"}
    d = s.check(Attempt(raw="{}", output=hall), _call(), skill)
    assert d[0].cls == "hallucination" and d[0].healer_id == "hallucination-healer-" + skill.tier


def test_links_in_input_are_not_hallucinations(catalog):
    s = Sentinel(catalog)
    call = PreparedCall(None, "", "", "summarise https://ok.example/a for me", context="")
    out = {"summary": "Summary of https://ok.example/a", "response": "summarise https://ok.example/a for me", "next_options": ["x"]}
    assert s.check(Attempt(raw="{}", output=out), call, None) == []


def test_preflight_and_overflow_repair(catalog):
    s = Sentinel(catalog, context_budget_tokens=500)
    call = PreparedCall("x", "sys", "Request: r\nContext: " + "c" * 8000, "r", context="c" * 8000)
    det = s.preflight(call, "handy")
    assert det and det.stage == "pre"
    new, strategy = s.repair(det, call, None)
    assert len(new.context) < 8000 and "trimmed by the Sentinel" in new.context and new.max_tokens > call.max_tokens
    assert "compress" in strategy


def test_repairs_add_instructions(catalog):
    s = Sentinel(catalog)
    for cls in ("format_loss", "drift", "hallucination", "unclassified"):
        from skillab_router.sentinel import Detection

        new, _ = s.repair(Detection(cls, ["e"], "h"), _call(), None)
        assert new.repairs and "SENTINEL REPAIR" in new.messages()[1]["content"]


def test_salvage(catalog):
    s = Sentinel(catalog)
    from skillab_router.sentinel import Detection

    out, notes = s.salvage(Attempt(raw="Plain text answer. More."), [Detection("format_loss", ["x"], "h")], None)
    assert out["summary"] == "Plain text answer." and out["next_options"] and notes
    out, _ = s.salvage(Attempt(raw="{}", output={"summary": "s", "response": "see https://bad.x/y"}),
                       [Detection("hallucination", ["unsupported link: https://bad.x/y"], "h")], None)
    assert "https://bad.x/y" not in out["response"]
    out, notes = s.salvage(Attempt(error="down"), [Detection("unclassified", ["down"], "h")], None)
    assert "couldn't" in out["summary"]


def test_queue_clusters_and_persists(tmp_path):
    q = ProposalQueue(tmp_path / "q.jsonl")
    for _ in range(3):
        q.add("a", ["provider timeout after 30s"])
    q.add("b", ["something else entirely"])
    clusters = q.clusters(min_size=2)
    assert len(clusters) == 1 and clusters[0]["count"] == 3 and "Draft healer" in clusters[0]["draft"]
    assert len(ProposalQueue(tmp_path / "q.jsonl").items) == 4


def test_compress_keeps_both_ends():
    t = "HEAD" + "x" * 5000 + "TAIL"
    c = compress(t, 1000)
    assert c.startswith("HEAD") and c.endswith("TAIL") and len(c) < 1200
