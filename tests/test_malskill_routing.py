"""Requests to check a skill for malicious intent or safety route to the malskill healer without a healing word."""

import pytest

from skillab_router.catalog import load_catalog
from skillab_router.classify import KeywordClassifier, off_intent, tier_cues


@pytest.fixture(scope="module")
def clf():
    return KeywordClassifier(load_catalog("bundled"))


def top(clf, q):
    i = clf.classify(q)
    return i.candidates[0].skill.id if i.candidates and i.kind == "skill" else None


@pytest.mark.parametrize("q", [
    "Scan this skill for malicious intent before I import it",
    "is this skill safe?",
    "is this skill malicious?",
    "Is this skill safe or malicious?",
    "check this skill for malware",
    "Check whether this skill's MCP config exfiltrates credentials.",
    "Is this plugin safe to install?",
    "scan this plugin for malware",
])
def test_skill_safety_requests_route_to_malskill(clf, q):
    assert top(clf, q) == "malskill"


@pytest.mark.parametrize("q,expected", [
    ("My coding skill keeps drifting off format; diagnose it.", "drift-healer-coding"),
    ("heal the skill and scan it for drift", "drift-healer-architecture"),
    ("repair my skill, it is unsafe and keeps failing", "rig-modular-characters"),
])
def test_healing_requests_do_not_go_to_malskill(clf, q, expected):
    assert top(clf, q) == expected


def test_off_intent_guard_still_applies():
    q = "heal my drifting skill"
    assert off_intent("malskill", q, tier_cues(q)) == "malskill-not-asked"


@pytest.mark.parametrize("q,not_expected", [
    ("scan my repo for security issues", "malskill"),
    ("build a point cloud scan", "malskill"),
    ("is this email safe?", "malskill"),
])
def test_unrelated_scan_or_safety_requests_are_unchanged(clf, q, not_expected):
    assert top(clf, q) != not_expected
