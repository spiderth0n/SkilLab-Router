import pytest

from skillab_router.classify import KeywordClassifier, LLMClassifier, detect_meta, tier_cues
from skillab_router.providers import FakeProvider, ProviderError


@pytest.mark.parametrize("text,skill", [
    ("Write a cold email to a new sales lead", "cold-email"),
    ("Draft a privacy policy for my mobile app", "privacy-policy-drafter"),
    ("create an incident postmortem", "postmortem"),
    ("write a SQL query to find duplicate customers", "sql-database-assistant"),
    ("help me plan a budget for next month", "budget-planner"),
    ("explain kubernetes deployment yaml", "kubernetes-specialist"),
    ("my coding skill keeps drifting", "drift-healer-coding"),
])
def test_keyword_routes(catalog, text, skill):
    it = KeywordClassifier(catalog).classify(text)
    assert it.kind == "skill" and it.skill_id == skill


@pytest.mark.parametrize("text,tier", [
    ("design a scalable microservice architecture on AWS", "architecture"),
    ("review my REST API pull request", "coding"),
    ("create a marketing campaign for a product launch", "handy"),
])
def test_tiers(catalog, text, tier):
    assert KeywordClassifier(catalog).classify(text).tier == tier


@pytest.mark.parametrize("text,action", [
    ("what can you do", "help"), ("help", "help"), ("list coding skills", "list"), ("show me the healers", "list"),
    ("say that again", "repeat"), ("cancel", "cancel"), ("never mind", "cancel"), ("hi there", "greeting"),
    ("make it shorter", "followup"), ("now make it more formal", "followup"),
])
def test_meta(text, action):
    assert detect_meta(text) == action


def test_none_for_off_catalog(catalog):
    k = KeywordClassifier(catalog)
    for text in ("what is the capital of France", "tell me a joke about penguins", "translate this to spanish"):
        assert k.classify(text).kind == "none"


def test_sentinel_needs_a_cue(catalog):
    k = KeywordClassifier(catalog)
    assert all(h.skill.tier != "sentinel" for h in k.classify("format the output as a table").candidates)
    assert tier_cues("the skill output has format loss in test results")["sentinel"] >= 2


def test_ambiguity_flag(catalog):
    it = KeywordClassifier(catalog, ambiguity_margin=0.5).classify("write unit tests for my react component")
    assert it.ambiguous and len(it.candidates) >= 2
    assert not KeywordClassifier(catalog, ambiguity_margin=0.0).classify("write unit tests for my react component").ambiguous


def test_empty_request_is_help(catalog):
    assert KeywordClassifier(catalog).classify("  ").action == "help"


def test_intent_to_dict(catalog):
    d = KeywordClassifier(catalog).classify("cold email to a lead").to_dict()
    assert d["skill_id"] == "cold-email" and d["candidates"][0]["score"] > 0


def test_llm_classifier_reranks_with_fake(catalog):
    k = KeywordClassifier(catalog)

    class Picky(FakeProvider):
        def complete(self, messages, max_tokens=1200, json_mode=False):
            c = super().complete(messages, max_tokens, json_mode)
            ids = [ln.split("id: ")[1].split(" |")[0] for ln in messages[1]["content"].splitlines() if ln.startswith("- id:")]
            c.text = f'{{"skill_id": "{ids[1]}", "confidence": 0.95}}'
            return c

    base = k.classify("write unit tests for my react component")
    it = LLMClassifier(k, Picky()).classify("write unit tests for my react component")
    assert it.classifier == "llm" and it.skill_id == base.candidates[1].skill.id


def test_llm_classifier_falls_back(catalog):
    class Broken(FakeProvider):
        def complete(self, *a, **k):
            raise ProviderError("down")

    it = LLMClassifier(KeywordClassifier(catalog), Broken()).classify("write unit tests for my react component")
    assert it.classifier == "keyword" and "failed" in it.reason


@pytest.mark.parametrize("text", [
    "Design a multi-tenant SaaS with event sourcing",
    "Design a REST API with event sourcing",
    "Design a scalable microservices architecture with high availability",
    "Write an ADR comparing CQRS and CRUD for our system",
    "Create a solution architecture for a high-availability payment system",
    "Plan the data architecture for our analytics platform",
])
def test_architecture_requests_pick_architecture_tier(catalog, text):
    it = KeywordClassifier(catalog).classify(text)
    assert it.kind == "skill" and it.candidates[0].skill.tier == "architecture", it.to_dict()
    assert not it.ambiguous, it.to_dict()


@pytest.mark.parametrize("text,skill", [
    ("Review this Python PR for bugs", "pr-review-expert"),
    ("Write a cold email to a new sales lead", "cold-email"),
    ("Plan my meals for the week", "meal-planning"),
    ("A skill keeps failing, heal it", "self-expanding-healer"),
    ("Design a REST API for a todo app", "api-design-reviewer"),
    ("Write a Python function to parse event sourcing logs", "snowflake-development"),
])
def test_non_architecture_requests_keep_their_picks(catalog, text, skill):
    it = KeywordClassifier(catalog).classify(text)
    assert it.kind == "skill" and it.skill_id == skill, it.to_dict()


@pytest.mark.parametrize("text,skill", [
    ("Make this function async", "python-engineering"),
    ("Make it more Pythonic", "python-engineering"),
    ("Add type hints to this Python function", "python-engineering"),
    ("Refactor this Python function to be async and add type hints", "python-engineering"),
    ("Refactor this Python module to use dependency injection", "python-engineering"),
    ("Review this pull request: it adds a retry loop to the payment client", "pr-review-expert"),
    ("Review this pull request", "pr-review-expert"),
    ("Write an email marketing campaign for Black Friday", "email-sequence"),
    ("Check data quality in our warehouse tables before loading", "data-quality-auditor"),
    ("Add data quality checks to our Airflow pipeline", "data-quality-auditor"),
])
def test_business_eval_routing_misses(catalog, text, skill):
    it = KeywordClassifier(catalog).classify(text, allow_meta=False)
    assert it.kind == "skill" and it.skill_id == skill, it.to_dict()
    assert not it.ambiguous, it.to_dict()


@pytest.mark.parametrize("text,skill", [
    ("Refactor this JavaScript function to be async", "javascript-pro"),
    ("Write a pull request description for my diff", "pull-request-writer"),
    ("review my REST API pull request", "api-design-reviewer"),
    ("Check the email deliverability of our marketing campaign", "email-deliverability-engineer"),
    ("Design the data architecture for data quality", "data-architecture"),
    ("Refactor this Django view", "django-engineering"),
    ("Write a FastAPI endpoint with dependency injection", "fastapi-developer"),
])
def test_intent_preferences_leave_neighbours_alone(catalog, text, skill):
    it = KeywordClassifier(catalog).classify(text, allow_meta=False)
    assert it.kind == "skill" and it.skill_id == skill, it.to_dict()


@pytest.mark.parametrize("text,skill", [
    ("Write a Python function to parse a CSV file.", "python-engineering"),
    ("write a python script to read a csv file", "python-engineering"),
    ("Write a Python script", "python-engineering"),
    ("debug my python script", "diagnosing-bugs"),
    ("debug this python code", "diagnosing-bugs"),
    ("why does my python script crash", "diagnosing-bugs"),
    ("Create a Dockerfile for a Node.js app.", "docker-expert"),
    ("write a dockerfile for my app", "docker-expert"),
    ("dockerize my node app", "docker-expert"),
])
def test_general_python_debug_and_docker_intents(catalog, text, skill):
    it = KeywordClassifier(catalog).classify(text, allow_meta=False)
    assert it.kind == "skill" and it.skill_id == skill, it.to_dict()


@pytest.mark.parametrize("text,skill", [
    ("Write a Python function to parse event sourcing logs", "snowflake-development"),
    ("debug my MCP server", "mcp-developer"),
    ("Review this Python PR for bugs", "pr-review-expert"),
    ("containerize a python app with docker", "python-containerization"),
    ("Refactor this Django view", "django-engineering"),
])
def test_general_intents_leave_neighbours_alone(catalog, text, skill):
    it = KeywordClassifier(catalog).classify(text, allow_meta=False)
    assert it.kind == "skill" and it.skill_id == skill, it.to_dict()


def test_ambiguous_debugging_shortlist_is_kept(catalog):
    # Already led by a debugging skill and ambiguous: the user is still asked to choose.
    it = KeywordClassifier(catalog).classify("fix this python bug in my function", allow_meta=False)
    assert it.skill_id == "systematic-debugging" and it.ambiguous, it.to_dict()


@pytest.mark.parametrize("text,skill", [
    ("parse a CSV file", "python-engineering"),
    ("parse csv data", "python-engineering"),
    ("read a csv with python", "python-engineering"),
    ("read a CSV file", "python-engineering"),
    ("load a csv", "python-engineering"),
    ("write a script to parse csv", "python-engineering"),
    ("convert csv to json", "python-engineering"),
    ("csv parser", "python-engineering"),
])
def test_csv_parsing_routes_to_python_engineering(catalog, text, skill):
    # Skills that only mention CSV as an input (org-chart-fetch) must not win a plain CSV-parsing request.
    it = KeywordClassifier(catalog).classify(text, allow_meta=False)
    assert it.kind == "skill" and it.skill_id == skill, it.to_dict()


@pytest.mark.parametrize("text,skill", [
    ("build an org chart from a csv file", "org-chart-fetch"),
    ("read csv and make an org chart", "org-chart-fetch"),
    ("export the audit log as csv", "audit-log"),
    ("parse a csv file with pandas", "pandas-scikit-learn"),
])
def test_csv_parsing_leaves_csv_consuming_tasks_alone(catalog, text, skill):
    it = KeywordClassifier(catalog).classify(text, allow_meta=False)
    assert it.kind == "skill" and it.skill_id == skill, it.to_dict()
