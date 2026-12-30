# SkilLab-Router

I built SkilLab-Router as SPEEK's nervous system. I made it take a request (typed, or spoken to the [Ved](https://github.com/spiderth0n/SkilLab-Ved) voice
assistant), works out what the user wants, picks the right skill from the 1,384 in
[SkilLab-SKILLS](https://github.com/spiderth0n/SkilLab-SKILLS), passes the context in, runs it, checks the result with the
Sentinel healers, and answers with a speech-ready line plus suggested next options.

[![CI](https://github.com/spiderth0n/SkilLab-Router/actions/workflows/ci.yml/badge.svg)](https://github.com/spiderth0n/SkilLab-Router/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%E2%80%933.13-blue)](pyproject.toml)
[![Docs](https://img.shields.io/badge/docs-GitHub%20Pages-0f172a)](https://spiderth0n.github.io/SkilLab-Router/)

~~~text
Ved (voice) ──► SkilLab-Router ──► classify ──► select skill ──► pass context ──► execute ──► Sentinel check
     ▲                                                                                              │
     └──────────── speech line + details + next options ◄──── heal and retry if needed ◄──────────┘
~~~

I made it work for any agent on any platform. I shipped it as a **Python library**, a **CLI**, an **HTTP API** (FastAPI with OpenAPI), an
**MCP server** (stdio and HTTP) and a small **PWA**, and made it run on Linux, macOS and Windows. I kept every test offline with no API
keys.

Part of the [SkilLab project](https://github.com/users/spiderth0n/projects/2), alongside
[SkilLab-SKILLS](https://github.com/spiderth0n/SkilLab-SKILLS) (the catalog), [SkilLab-hub](https://github.com/spiderth0n/SkilLab-hub)
(converter and linter) and [SkilLab-test](https://github.com/spiderth0n/SkilLab-test) (eval harness).

## Contents

- [Quick start](#quick-start)
- [Conversational results](#conversational-results)
- [Architecture](#architecture)
- [Ved](#ved)
- [Style-twin dashboard step](docs/style-twin.md) (skeleton, on SkilLab-Router-V1)
- [Sentinel: failure recovery](#sentinel-failure-recovery)
- [MalSkill: pre-execution check and quarantine](#malskill-pre-execution-check-and-quarantine)
- [Local audit log (audit-log Sentinel)](#local-audit-log-audit-log-sentinel)
- [Providers](#providers)
- [Catalog sources](#catalog-sources)
- [CLI](#cli)
- [HTTP API](#http-api)
- [MCP](#mcp)
- [Desktop and mobile](#desktop-and-mobile)
- [Docker](#docker)
- [Package it with Replin](#package-it-with-replin)
- [Testing](#testing)
- [Nightly real-provider tests](#nightly-real-provider-tests)
- [Quality gates](#quality-gates)
- [Limits](#limits)
- [Design references and credits](#design-references-and-credits)
- [P-Delay (Professional Delay)](#p-delay-professional-delay)
- [Skimmer](#skimmer)
- [Combining Skimmer and P-Delay](#combining-skimmer-and-p-delay)
- [Hallucination Guard](#hallucination-guard)
- [Hallucination Fix](#hallucination-fix)
- [Rate-limit Guardian](#rate-limit-guardian)
- [PII Scrubber](#pii-scrubber)
- [Drift Detector](#drift-detector)
- [Cost Sentinel](#cost-sentinel)
- [Balance](#balance)
- [Polyglot](#polyglot)
- [Language Engine](#language-engine)
- [Encrypted backup and restore](#encrypted-backup-and-restore)
- [Licence](#licence)

## Quick start

~~~bash
pip install "skillab-router @ git+https://github.com/spiderth0n/SkilLab-Router"
skillab-router route "Write a cold email to a new sales lead"
skillab-router chat            # a conversation; type a number to pick a suggested option
skillab-router demo            # offline tour: routing, a follow-up and a Sentinel heal
skillab-router serve           # HTTP API + PWA on http://127.0.0.1:8788 (OpenAPI at /docs)
~~~

From source:

~~~bash
git clone https://github.com/spiderth0n/SkilLab-Router && cd SkilLab-Router
make install        # venv + editable install with dev extras
make test           # ruff + pytest, all offline
make demo
~~~

As a library:

~~~python
from skillab_router import Router, RouterConfig

router = Router(RouterConfig(provider="fake"))          # offline by default; try "ollama:llama3.1" or "openai:gpt-4o-mini"
res = router.route("Write a cold email to a new sales lead")
print(res.skill["id"])         # cold-email
print(res.speech)              # one short line for text-to-speech, plus "You can say: ..."
print(res.next_options)        # suggested next steps
res = router.route("make it shorter", session_id=res.session_id)   # follow-ups reuse the skill and the last answer
~~~

I made the router use the **offline fake model** by default. It returns deterministic placeholder output in the right shape, so you
can see routing, healing and the interfaces working. For real answers, set a provider (see [Providers](#providers)) and point
the router at a SkilLab-SKILLS checkout so it can read each skill's full SKILL.md:

~~~bash
git clone https://github.com/spiderth0n/SkilLab-SKILLS
export SKILLAB_SKILLS_PATH=$PWD/SkilLab-SKILLS
export SKILLAB_ROUTER_PROVIDER=ollama:llama3.1
skillab-router route "Draft a privacy policy for my mobile app"
~~~

## Conversational results

I made every call return a `RouteResult` with:

| Field | What it holds |
|---|---|
| `status` | `ok`, `healed`, `degraded`, `needs_input`, `meta`, `no_skill` or `cancelled` |
| `speech` | A short, plain line for Ved's TTS (no Markdown or URLs, lists capped at three items) and "You can say: ..." |
| `display` | The full Markdown answer |
| `next_options` | 2–4 suggested next steps: the skill's own, the model's, and router options such as "Use X instead" |
| `skill`, `candidates` | The chosen skill (with licence and source) and the runners-up |
| `intent` | Kind, tier, confidence, the reason it was chosen and which classifier decided |
| `sentinel` | Detections, heals (with the healer used) and anything left unresolved |
| `interrupt` | The question and choices when the router needs the user to decide |
| `trace` | The graph nodes that ran, with timings |

I also made the router understand conversational turns: "what can you do", "list coding skills", "say that again", "cancel",
and follow-ups such as "make it shorter" or "more formal", which reuse the last skill with the previous answer as context.

## Architecture

~~~text
                 ┌────────────────────────────────────────────────────────────────────────┐
 request ──►  intake ──► classify ──skill──► prepare ──► execute ──► check ──ok──► respond ──► RouteResult
                 │          │  ▲                ▲            ▲          │
  session memory─┘          │  │                │            └── heal ◄─┘ failure (bounded retries)
                            │  └─ clarify ──────┘   human-in-the-loop interrupt when two skills tie
                            ├─meta──► meta ──follow-up──► prepare
                            └─none──► prepare (direct answer, no skill)
~~~

| Module | Role |
|---|---|
| `catalog.py` | Loads skills.manifest.json, the per-tier indexes or the SkilLab-SKILLS MCP server; BM25-style ranked search over names, categories, triggers and descriptions |
| `classify.py` | Deterministic keyword classifier (tier cues, meta intents, off-catalog detection) and an optional LLM reranker over the shortlist |
| `executor.py` | Renders the skill's entry template, puts SKILL.md in the system prompt, adds the output contract, calls the provider, parses JSON |
| `sentinel.py` | Detects the four failure classes, picks the matching healer, repairs and retries, queues unclassified failures |
| `graph.py` | Built-in graph-plus-state engine: nodes, conditional edges, checkpoints (memory or file) and interrupts |
| `lg_backend.py` | The same nodes on LangGraph (`engine="langgraph"`, optional extra) |
| `session.py` | Conversation continuity: turns, last skill, last answer; memory or JSON files |
| `speech.py` | Markdown to speech-ready text |
| `providers/` | `ModelProvider` interface, one adapter file per provider (fake, openai, xai, gemini, emergent, anthropic, ollama, cloudflare), auto-registry, local credential store |
| `ved.py` | Ved adapter (formerly `friday.py`; the old module name still imports), config snippets for Ved's MCP loader, and a client for Ved's TTS |
| `api.py`, `mcp_server.py`, `cli.py` | The HTTP API, MCP server and CLI over the same Router |
| `harness.py` | Replays scripted conversations (YAML or JSON) and checks every turn |

More detail: [docs/architecture.md](docs/architecture.md). Print the live graph with `skillab-router graph` (Mermaid).

**Engines.** `engine="builtin"` (default) needs no dependencies. `engine="langgraph"` runs the identical nodes on
LangGraph's StateGraph with its checkpointer and `interrupt()`. Install it with `pip install "skillab-router[langgraph]"`.
`engine="auto"` picks LangGraph when it's installed. CI tests both engines on every OS and Python version.

## Ved

Ved loads external MCP servers from the `[tools.mcp]` section of its `config.toml` (`~/.openjarvis/config.toml`) and turns every
tool into an agent tool. That is the supported extension point, so **Ved's code doesn't change**. The full guide is in
[docs/ved.md](docs/ved.md).

1. Install the router where Ved runs: `pip install "skillab-router @ git+https://github.com/spiderth0n/SkilLab-Router"`.
2. Print the config block and paste it into Ved's config.toml:

   ~~~bash
   skillab-router ved-config                 # stdio: Ved starts the router itself
   skillab-router ved-config --mode http     # HTTP: point Ved at a running router (Docker, another machine)
   ~~~

   ~~~toml
   [tools.mcp]
   enabled = true
   servers = '[{"name": "skillab-router", "command": "skillab-router-mcp", "args": [], "include_tools": ["ved_ask", "route_request", "resume_session", "search_skills", "sentinel_check", "list_healers"]}]'
   ~~~

3. Restart Ved (`./ved down && ./ved up`). Its agent now has a `ved_ask` tool (the old name `friday_ask` still works). The tool returns
   `SAY:` (read this aloud), `OPTIONS:` and `DETAILS:`, strips the wake word, and keeps a default `friday` session so follow-ups
   and "first / second" answers to its questions carry over.

Other ways to connect:

- **Ved as the model.** `SKILLAB_ROUTER_PROVIDER=ved:qwen3.5:2b` with `VED_URL=http://localhost:8000/v1` and
  `VED_API_KEY` (the key `./ved up` writes to Ved's `.env`). The router then runs skills on Ved's local model through its
  OpenAI-compatible endpoint.
- **Ved's voice.** `VedClient().synthesize(result.speech)` returns WAV audio from Ved's `/v1/speech/synthesize`.
- **Plain HTTP.** `POST /v1/ved {"text": "Hey Ved, ..."}` returns `speak`, `display`, `suggestions` and `needs_input`.

The MCP path was checked against Ved's own MCP client code (`ultron.mcp.client` with its stdio and Streamable HTTP
transports) from a local clone. A full voice session through a running Ved has not been tested.

## Sentinel: failure recovery

I made the router check the result after each execution for the four failure classes that the
[Sentinel tier](https://github.com/spiderth0n/SkilLab-SKILLS/blob/SkilLab-SKILLS-V1/docs/sentinel.md) heals:

| Class | Detected when | Runtime repair | Healer |
|---|---|---|---|
| Context overflow | The prompt is over the token budget before running, or generation stopped on length | Compress the context (keep head and tail), raise the output budget, ask for brevity | `context-overflow-healer-<tier>` |
| Format loss | The reply isn't the JSON shape, required keys are missing, `next_options` is empty, or the summary is too long to speak | Re-prompt with a strict contract and JSON mode | `format-loss-healer-<tier>` |
| Drift | The reply covers under a third of the request's key words | Restate the request and constraints, then re-run | `drift-healer-<tier>` |
| Hallucination | Links, or two or more figures, appear that aren't in the request, context or skill | Re-run grounded in the input only; as a last resort, strip unverified links | `hallucination-healer-<tier>` |
| Anything else | Provider errors, empty replies | Retry once, and log the failure in the self-expanding healer's queue | `self-expanding-healer` |

`<tier>` is the tier of the skill that failed (handy, coding or architecture). Retries are bounded
(`max_heal_attempts`, default 2). If the result still fails, it comes back as `degraded` with notes and an option to ask the healer
for a fix. Each heal records a **proposal** for a permanent skill patch, for human review. Following the healers' own rules,
nothing is ever applied automatically. Unclassified failures are clustered by signature, and `skillab-router queue` or
`GET /v1/sentinel/queue` shows draft healers waiting for review.

You can also use the Sentinel on its own:

- `sentinel_check` / `POST /v1/sentinel/check` checks any output, for example one Ved's own model produced.
- `heal_skill` / `skillab-router heal <skill> "evidence"` runs the matching healer skill to get a diagnosis and a patch proposal.

## MalSkill: pre-execution check and quarantine

I made the router scan each skill with [MalSkill](https://github.com/spiderth0n/SkilLab-MalSkill) (installed with the
router). A `malicious` verdict stops the run: the reply (status `blocked`) gives the reason and offers **Fix it**,
**Show the MalSkill report** and **Start something new**. Fix it is the library operator's own action. It builds a clean
replacement, rescans it, quarantines the original (kept, not deleted) and writes an audit entry with the operator, the time,
the reason and both hashes. After a fix, **Run my request again** re-runs the request with the clean skill.

- Turn the check off with `--no-malskill` or `SKILLAB_ROUTER_MALSKILL=0`. `SKILLAB_OPERATOR` names the operator recorded by Fix it.
- Skills that MalSkill quarantined (`<skills root>/_quarantine/quarantine.json`, or registries in `SKILLAB_QUARANTINE`) are
  dropped from the catalog, so they are never routed or run. This applies even when the check is off.
- API: `GET /v1/malskill/{skill_id}` returns the MalSkill report; `POST /v1/malskill/fix` with
  `{"skill_id": ..., "operator": ..., "confirm": true}` runs Fix it.

## Local audit log (audit-log Sentinel)

I made the router write to the local audit log of the **audit-log** Sentinel skill (SkilLab-SKILLS `skills/sentinel/security/audit-log`).
It is a logging Sentinel, not a healer, so there are still 14 Sentinel healers. For each request it records the routing
decision, the MalSkill verdict, the skill execution, every heal attempt and its outcome, and any operator Fix it quarantine.

- **Local only.** Logs stay on this machine in the per-user data folder (`~/.local/share/skillab/audit`,
  `~/Library/Application Support/skillab/audit` on macOS, `%LOCALAPPDATA%\skillab\audit` on Windows), or in
  `SKILLAB_AUDIT_LOG_DIR`. No network, no telemetry.
- **On by default** because it is local and cheap (one locked append per event); a log problem never changes a reply.
  Turn it off with `SKILLAB_AUDIT_LOG=off`.
- Secrets (tokens, keys, passwords) are redacted before writing, and [PII Scrubber](#pii-scrubber) replaces personal data.
- Each skill execution also holds the model and the token counts the provider reported, or nothing where it reported none.
- Files rotate by size, with age and total-size retention.
- Each entry is hash-chained, so `verify` shows edited, removed or reordered entries.
- Read it with `skillab-router audit-log [query|verify|status|export] [--event E --skill S --format json|csv --out FILE]`,
  `GET /v1/audit-log` (filters as query parameters, `format=csv`), `GET /v1/audit-log/verify`, `GET /v1/audit-log/status`,
  or the MCP tools `audit_log_query` and `audit_log_verify`. Requests about the audit log route to the audit-log skill.

## Providers

Models plug in through one interface, `ModelProvider`, which covers `complete()`/`chat()`, optional `stream()` and
`capabilities`. Each provider is **one adapter file** in `src/skillab_router/providers/` and is auto-registered.
Full guide: [docs/providers.md](docs/providers.md).

| Spec | Adapter | Settings (env var) |
|---|---|---|
| `fake` (default) | `fake.py` | none. `fake:drift`, `fake:format_loss`, `fake:hallucination`, `fake:overflow`, `fake:error` and `fake:empty` inject one failure to exercise the Sentinel (add `!` to repeat it) |
| `openai:<model>`, `openai:<model>@<base_url>` | `openai.py` | `OPENAI_API_KEY`, `OPENAI_BASE_URL` (any OpenAI-compatible server; no key needed locally) |
| `xai:<model>` (alias `grok`) | `xai.py` | `XAI_API_KEY`, `XAI_BASE_URL` (OpenAI-compatible `https://api.x.ai/v1`) |
| `gemini:<model>` (alias `google`) | `gemini.py` | `GEMINI_API_KEY` (or `GOOGLE_API_KEY`), `GEMINI_MODE=native` (`models/{model}:generateContent`, `x-goog-api-key` header, system prompt as `systemInstruction`, roles user/model) or `openai` (`/v1beta/openai/`) |
| `emergent:<model>` | `emergent.py` | `EMERGENT_LLM_KEY` (`sk-emergent-…`, checked), `EMERGENT_BASE_URL` (default `https://integrations.emergentagent.com/llm`). An Emergent Universal LLM Key, sent through Emergent's OpenAI-compatible LiteLLM proxy, which routes Claude, GPT and Gemini models by name |
| `ved:<model>` (alias `friday`) | `openai.py` preset | `VED_URL` (or `FRIDAY_URL`), `VED_API_KEY` (or `FRIDAY_API_KEY`) |
| `anthropic:<model>` | `anthropic.py` | `ANTHROPIC_API_KEY` |
| `ollama:<model>` | `ollama.py` | `OLLAMA_HOST` (no key) |
| `cloudflare:<model>` | `cloudflare.py` | `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN`, plus `CLOUDFLARE_AI_MODE=native` (`/accounts/{id}/ai/run/{model}`) or `openai` (`/ai/v1/chat/completions`) |

Default models are placeholders you can change (`<provider>:<model>`, or `model` in the config table). The Grok and Gemini
defaults are models listed in each vendor's docs on 2026-12-16. **Emergent:** its docs say the exact proxy base URL appears
in *Account Settings → Universal API Key* (set `EMERGENT_BASE_URL` to it). They also say using the key outside Emergent
(this external proxy) needs a paid Standard or Pro plan. The default URL comes from Emergent's `emergentintegrations` package.

**Selecting one:** `--provider` or `RouterConfig(provider=...)`, then `SKILLAB_ROUTER_PROVIDER` (environment or `.env`), then
`[default] provider` in your user config, then `fake`.

**Keys stay local and out of the repo.** Settings are resolved from the environment, then a gitignored `.env`, then the OS
keyring (optional `[keyring]` extra), then a per-user config file (`~/.config/skillab-router/config.toml` on Linux, the
Application Support folder on macOS, `%APPDATA%` on Windows, written with mode 600). Keys are never logged and are masked in
errors and `repr()`. `tools/secret_scan.py` fails CI on anything that looks like a real credential.

~~~bash
skillab-router providers set anthropic api_key      # hidden prompt; --keyring for the OS keyring; --default to select it
skillab-router providers list                        # all providers, masked values, and where each one comes from
skillab-router providers test anthropic              # one tiny live call
skillab-router providers remove anthropic
~~~

Placeholder examples: [`examples/providers/`](examples/providers) (openai, anthropic, ollama, cloudflare, xai, gemini and emergent `.toml`) and
[`.env.example`](.env.example).

**Add a provider in one file.** Copy `providers/_template.py` to `providers/<name>.py`, then set `name`, `settings` and
`complete()`. `@register_provider` does the rest. Other packages can register through the `skillab_router.providers` entry-point
group.

**Classification** uses the deterministic keyword classifier by default. It scores the request against the manifest's names,
categories, triggers and descriptions, with no embeddings and no network. `--classifier llm` lets the provider pick from
the keyword shortlist, and keeps the keyword choice on any error.

**Honesty note:** real-provider calls are **untested in CI**. Default CI runs everything on the fake provider and checks each
adapter's request and response shape, streaming, error handling and key masking against `httpx.MockTransport`. Live tests
(`pytest -m integration`, with `openai`/`anthropic`/`ollama`/`cloudflare`/`xai`/`gemini`/`emergent` markers) skip themselves without credentials. They run
only from the manual **Live providers (opt-in)** workflow, which isn't a required check.

## Sandboxed execution (optional)

A skill call can run inside a throwaway Firecracker microVM with its own kernel, deny-by-default egress and host-side secret injection. It uses [SkilLab-Firecracker](https://github.com/spiderth0n/SkilLab-Firecracker) and needs Linux with `/dev/kvm`. The default is unchanged: calls run in-process.

- **Opt in per skill:** add `runtime: firecracker` (or `sandbox: true`) to the skill's `skill.yaml` or manifest entry.
- **Opt in per request:** `skillab-router route --sandbox "..."` (or `--runtime firecracker`), `"runtime": "firecracker"` in `POST /v1/route` or the `route_request` MCP tool, or `Router.route(..., runtime="firecracker")`.
- **Install:** `pip install "skillab-router[firecracker]"`. Without it, a sandboxed call fails with a clear error. It never silently runs unsandboxed.
- **Tests:** they use the in-process `fake` runtime (`skillab_router.runtimes`), so they need no KVM.

### Firebox runtime (optional, independent)

`runtime: firebox` runs a skill call through [SkilLab-Firebox](https://github.com/spiderth0n/SkilLab-Firebox), SkilLab's pyro-based VM sandbox module. It's a separate option from `firecracker`, and either can be installed without the other. Each call gets its own microVM through pyro's Python SDK. MalSkill scans the skill inside the guest, and a malicious verdict stops the call before the model is reached. The provider key stays on the host behind a secret proxy, and the VM is destroyed when the call ends, also on error.

- **Opt in:** `runtime: firebox` in `skill.yaml`, `skillab-router route --runtime firebox "..."`, or `"runtime": "firebox"` in the API or MCP call.
- **Install:** `pip install "skillab-router[firebox]"`, then point it at a pyro-server with `FIREBOX_PYRO_URL` and `FIREBOX_PYRO_API_KEY`. Without the package, a `firebox` call fails with a clear error and never runs unsandboxed.
- **Code:** the adapter is `skillab_router/firebox_runtime.py`, with tests in `tests/test_firebox_runtime.py`. They use a fake backend, so they need no KVM.

## Catalog sources

| `--catalog` / `SKILLAB_ROUTER_CATALOG` | Source |
|---|---|
| `bundled` (default) | A compact snapshot of skills.manifest.json shipped in the package (about 270 KB). I bundled it so routing works offline. If the router finds a local SkilLab-SKILLS checkout (from `SKILLAB_SKILLS_PATH` or a sibling `skills/` folder), it uses that checkout's manifest instead. Rebuild the snapshot with `python tools/build_snapshot.py ../SkilLab-SKILLS` |
| `/path/to/SkilLab-SKILLS` | A checkout: skills.manifest.json, or the per-tier `skills/<tier>/index.json` files if the manifest is missing |
| `/path/to/skills.manifest.json` | One manifest file |
| `https://.../skills.manifest.json` | A remote manifest |
| `mcp:python /path/to/SkilLab-SKILLS/tools/mcp_server.py` | The SkilLab-SKILLS MCP server (list_skills, then get_skill), which also serves SKILL.md |

SKILL.md text comes from `SKILLAB_SKILLS_PATH`, then the MCP server, then GitHub raw if `SKILLAB_ROUTER_FETCH_SKILL_MD=1`. Without
any of these, the router uses the skill's description.

## CLI

~~~text
skillab-router route "..." [--json] [--speech] [--skill ID] [--session S] [--no-clarify]
skillab-router resume SESSION "second"        answer a pending question
skillab-router chat                           interactive conversation
skillab-router classify "..."                 intent and shortlist, runs nothing
skillab-router skills [QUERY] [--tier T]      search or list the catalog
skillab-router show SKILL_ID
skillab-router healers | check REQUEST OUTPUT | heal SKILL "evidence" | queue
skillab-router ved "Hey Ved, ..."          one voice turn through the Ved adapter
skillab-router ved-config [--mode http]       the [tools.mcp] block for Ved
skillab-router serve [--host H --port P]      HTTP API + MCP over HTTP + PWA
skillab-router mcp [--once TOOL --args JSON]  MCP on stdio
skillab-router harness examples/scenarios/*.yaml
skillab-router graph | info | demo | version
skillab-router style-twin show|review|package|reset|load [--profile FILE]   style-twin dashboard step (docs/style-twin.md)
skillab-router balance ID... | --mix coding=4,handy=1   judge a mix of skills (Balance)
skillab-router rate-limit-guardian 1200 900 --quota 5000 | pii-scrubber "text"
skillab-router drift-detector qg-*.json --baseline FILE | cost-sentinel [--prices FILE]
Global: --provider, --catalog, --skills-path, --engine, --classifier, --persist
~~~

## HTTP API

`skillab-router serve` starts FastAPI on 127.0.0.1:8788, with interactive docs at `/docs` and the schema at `/openapi.json`.
Set `SKILLAB_ROUTER_KEY` to require `Authorization: Bearer <key>` on `/v1/*` and `/mcp`. I added this shared key so one
secret covers both the HTTP API and MCP over HTTP. The key is yours: I never generate or store it. It is read from
`SKILLAB_ROUTER_KEY`, then the older `SKILLAB_ROUTER_TOKEN` (still honoured), then `key = "..."` under `[server]` in the
Router config file (`~/.config/skillab-router/config.toml`, or `$SKILLAB_ROUTER_CONFIG`). The server compares it in
constant time. With no key, auth is off and the server logs a warning at startup, so set one before exposing it beyond
localhost. The stdio MCP server is a local pipe started by its client and has no header to check. `/healthz` stays open.

| Method | Path | Purpose |
|---|---|---|
| POST | `/v1/route` | Route and run a request |
| POST | `/v1/sessions/{id}/resume` | Answer a pending question |
| GET | `/v1/sessions/{id}` | Turns and any pending question |
| POST | `/v1/classify` | Intent and shortlist |
| GET | `/v1/skills?q=&tier=&category=`, `/v1/skills/{id}` | Catalog |
| GET | `/v1/healers`, `/v1/sentinel/queue` | Sentinel |
| POST | `/v1/sentinel/check`, `/v1/sentinel/heal` | Check an output; get a healer's proposal |
| POST | `/v1/speech`, `/v1/ved` | Speech text; one Ved turn |
| GET | `/v1/malskill/{skill_id}` | MalSkill report for a skill |
| POST | `/v1/malskill/fix` | Fix it (operator, `confirm: true`): quarantine the original, keep the clean replacement |
| GET | `/v1/audit-log`, `/v1/audit-log/verify`, `/v1/audit-log/status` | Query or export (JSON/CSV) the local audit log, verify its hash chain, show where it is |
| POST | `/v1/rate-limit-guardian`, `/v1/pii-scrubber`, `/v1/drift-detector`, `/v1/cost-sentinel` | The four watching Sentinels on data you send |
| POST | `/mcp` | MCP over HTTP (JSON-RPC, single or batch) |
| GET | `/healthz`, `/v1/info`, `/app/` | Health, info, PWA |

~~~bash
curl -s localhost:8788/v1/route -H 'content-type: application/json' -d '{"request": "Create an incident postmortem"}'
~~~

## MCP

`skillab-router-mcp` speaks newline-delimited JSON-RPC on stdio, and `POST /mcp` serves the same tools over HTTP. There are 28 tools:
`route_request`, `ved_ask`, `resume_session`, `classify_intent`, `search_skills`, `list_skills`, `get_skill`, `list_healers`, `sentinel_check`, `heal_skill`, `sentinel_queue`, `speak`, `router_info`, `audit_log_query`, `audit_log_verify`, `style_twin_dashboard`, `style_twin_review`, `style_twin_package`, `skimmer`, `polyglot`, `hallucination_guard`, `hallucination_fix`, `balance`, `rate_limit_guardian`, `pii_scrubber`, `drift_detector`, `cost_sentinel` and `p_delay`.

The three style-twin tools cover the style-twin dashboard step: `style_twin_dashboard` and `style_twin_review` accept an optional
`profile` argument (modulator output JSON) to load a profile first; `style_twin_package` takes `delay_ms`, `add_skills` and
`balance` (settings for that package) and only requests a local draft. See [docs/style-twin.md](docs/style-twin.md).

Claude Desktop (`claude_desktop_config.json`):

~~~json
{ "mcpServers": { "skillab-router": { "command": "skillab-router-mcp", "env": { "SKILLAB_ROUTER_PROVIDER": "fake" } } } }
~~~

The live MCP `tools/list` response is the authoritative list of tools. Export it with `skillab-router tools --json` or, in Python,
`from skillab_router.tool_export import export_tools`. [tools.manifest.json](tools.manifest.json) is a generated snapshot, including
HTTP and CLI parity. After changing a tool, run `skillab-router tools --write tools.manifest.json`; tests fail if the snapshot differs.
SkilLab-SKILLS generates a pointer index from this file.

## Desktop and mobile

- **PWA:** `skillab-router serve`, then open http://127.0.0.1:8788/. It's an installable app that works from 360 px phones to
  desktops, has a microphone button (Web Speech API, where the browser supports it) and a "Speak" toggle that reads the
  speech line aloud. It also keeps an offline shell. A static copy is at https://spiderth0n.github.io/SkilLab-Router/app/; point
  it at your router in ⚙.
- **MCP clients:** Claude Desktop, IDE agents and Ved, using stdio or HTTP.
- **Mobile plugins:** with [Replin](#package-it-with-replin).

## Docker

~~~bash
docker compose up -d                      # router on http://127.0.0.1:8788 (fake model)
docker compose --profile ollama up -d     # plus an Ollama server; set SKILLAB_ROUTER_PROVIDER=ollama:llama3.1 in .env
~~~

The image runs as a non-root user and binds 0.0.0.0 inside the container. Compose publishes the port on 127.0.0.1 only. If you
expose it further, set `SKILLAB_ROUTER_KEY`. To give the container full SKILL.md text, mount a SkilLab-SKILLS checkout at
`/skills` (see `compose.yaml`). For Ved in Docker, use the HTTP mode with
`url: http://host.docker.internal:8788/mcp`, or join both stacks to one network.

## Package it with Replin

[Replin](https://github.com/spiderth0n/Replin) turns the MCP server into plugins for Claude Desktop, generic MCP clients,
Android and iOS. The manifest is `replin.manifest.json`:

~~~bash
pip install git+https://github.com/spiderth0n/Replin
replin convert replin.manifest.json --target claude_desktop --out dist
replin convert replin.manifest.json --target generic_mcp    --out dist
replin convert replin.manifest.json --target android_shell  --out dist
replin convert replin.manifest.json --target ios_shell      --out dist
~~~

## Testing

~~~bash
make test                       # ruff + secret scan + pytest (offline, about 4 s)
make integration                # live provider tests; each skips without credentials
skillab-router harness examples/scenarios/*.yaml
pip install -e ".[ecosystem]"   # SkilLab-hub and SkilLab-test from GitHub, for tests/test_ecosystem.py
~~~

CI runs ruff and pytest on Ubuntu, macOS and Windows with Python 3.11, 3.12 and 3.13, with LangGraph installed so both engines
are covered. A separate job installs SkilLab-hub and SkilLab-test from GitHub, and another builds the Docker image and
smoke-tests it. An `ollama-smoke` job installs Ollama on the runner, pulls `qwen2.5:0.5b` (cached) and runs the Ollama
integration tests against it, so a pull request that breaks the Ollama adapter fails CI.

## Nightly real-provider tests

[`.github/workflows/nightly.yml`](.github/workflows/nightly.yml) runs every night at 20:30 UTC (02:00 IST), and on demand
from the Actions tab (`workflow_dispatch`). It uses only GitHub's built-in per-run `GITHUB_TOKEN`; the workflows read no other secrets.

| Job | Runs | Model | Secrets |
|---|---|---|---|
| `ollama` | always | `qwen2.5:0.5b` on Ollama v0.40.22, installed CPU-only on `ubuntu-latest`, binary and model cached | none |
| `report` | when a scheduled run fails | | the built-in `GITHUB_TOKEN` |

- **Ollama fails loudly.** The job sets `SKILLAB_REQUIRE_OLLAMA=1`, which turns "no Ollama server" from a skip into a failure,
  and then checks the JUnit report: if any Ollama test was skipped or fewer than four ran, the job fails. The tests cover
  the model list, `complete`, JSON mode, token usage, streaming and a full router run that must get a real answer.
- **Failures open an issue.** When a scheduled run fails, the `report` job opens an issue labelled `nightly-failure`, or adds a
  comment to the open one, with a link to the run. Close the issue once the nightly is green again.
- **Why it is not a "required check".** Branch protection can only require status checks that run on a pull request's commit.
  A scheduled workflow runs on `main` on a timer, so GitHub can't make it a required check. It stays effectively required by
  failing loudly (a red run and a notification to watchers) and by the tracking issue. The fast `ollama-smoke` job in
  `ci.yml` does run on every pull request, so it can be made required.
- **Run it locally:** `tools/ci/setup_ollama.sh qwen2.5:0.5b` (Linux x86-64), then
  `SKILLAB_REQUIRE_OLLAMA=1 OLLAMA_MODEL=qwen2.5:0.5b python -m pytest -m "integration and ollama" tests/integration`.
- The older manual workflow "Live providers (opt-in)" is still there for running a chosen set of providers by hand.

## Quality gates

These gates cover the whole [SkilLab project](https://github.com/users/spiderth0n/projects/2): SkilLab-Router,
SkilLab-SKILLS, SkilLab-test and SkilLab-hub. This section is the project-level reference; the other READMEs link here.

| Gate | Where it runs | Required on main in |
|---|---|---|
| Nightly real-provider tests | [`nightly.yml`](.github/workflows/nightly.yml), every night and on demand | (turned into a check by the next row) |
| `nightly-gate / status` | every PR and push, in all four repos | all four repos |
| `Ollama smoke (real tiny model)` | SkilLab-Router PRs and pushes | SkilLab-Router |
| `qg` (QG, Quality Gate) | SkilLab-SKILLS PRs and pushes | SkilLab-SKILLS |
| CI matrix (`test (...)` / `<os> / py<ver>`) | every PR and push | each repo |

**Why there is a `nightly-gate` check.** A scheduled workflow runs on `main` on a timer, not on a pull request's commit,
so GitHub can't make it a required status check. The reusable workflow
[`skillab-nightly-gate.yml`](.github/workflows/skillab-nightly-gate.yml) closes that gap. Each repo calls it from a
small `.github/workflows/nightly-gate.yml`. It looks up the latest completed `nightly.yml` run on SkilLab-Router's
`main`, using only the built-in `GITHUB_TOKEN` with `actions: read`, and fails when that run:
- did not succeed (**Failing**), or
- is 26 hours old or older (**Stale**).

**Override.** Add the `nightly-override` label to a pull request to pass the check for that PR, for example a PR that
fixes the nightly itself. The check reruns when labels change. To recover from a stale or failing nightly, fix it and
rerun it: `gh workflow run nightly.yml -R spiderth0n/SkilLab-Router`.

**Rulesets.** Each repo has a repository ruleset "SkilLab quality gates" on the default branch. It requires the checks
above and does not require reviews. Repository admins (the owner) are on the bypass list with "always", so direct pushes
to `main` keep working for the owner (GitHub records them as bypasses). Everyone else has to open a PR with green checks.

**Failures.** A failed scheduled nightly opens an issue labelled `nightly-failure` (or comments on the open one).

**Project board (manual sync, no stored token).** Project 2 has a single-select field "Quality gate" (Passing, Failing,
Stale) and two tracking items, "Nightly real-provider status" and "Golden-set gate status". GitHub Actions can't write to
a user project without a personal token, and the owner decided not to store one. So the board is synced from a machine
with the owner's `gh` login, which needs the `project` scope (`gh auth refresh -s project`):

~~~bash
python tools/project/sync_board.py --dry-run   # show what would change
python tools/project/sync_board.py             # apply; idempotent; prints a one-line summary
~~~

The script reads the latest `nightly.yml` run on SkilLab-Router's main and the latest `qg.yml` run on
SkilLab-SKILLS' main. It sets "Quality gate" on the two tracking items and adds every open `nightly-failure` issue from
the four repos to the project as Failing. If a token is approved later, a classic PAT with only the `project` scope
could run the same script from a scheduled workflow.

## Limits

- **Real models are lightly tested in CI.** Every default test uses the offline fake model, so the tests check routing, the graph,
  healing and the interfaces, not answer quality. The OpenAI, Anthropic, Ollama, Cloudflare, xAI, Gemini and Emergent adapters are tested against
  mocked HTTP shapes only in the default suite. Ollama runs against a real tiny model on every PR and every night; the hosted
  providers are not run in CI.
- **The keyword classifier is lexical.** It has no embeddings, so synonyms it has never seen (for example "workout" when the
  skills say "fitness") can miss. When nothing scores well, the router gives a direct answer and suggests skills. Use
  `--classifier llm` with a real model for better recall.
- **Sentinel detectors are heuristics.** Drift is word coverage, and hallucination is unsupported links and figures. They catch
  clear failures, but they can't verify facts, and long legitimate answers with many figures can trigger a false positive.
- **Healer proposals are text for a human.** At runtime, a "heal" is a targeted re-prompt. The healer skills' diagnosis and
  patch workflow runs only when you call `heal_skill` with a real model.
- **The bundled snapshot can lag.** It matches SkilLab-SKILLS at the commit stored in its metadata. Point `--catalog` at a
  checkout to get newer skills.
- **Sessions are in memory unless you pass `--persist`.** LangGraph checkpoints are in memory either way.
- **Ved.** The MCP integration was checked with Ved's client code, not in a live voice session. Ved's agent has to
  choose to call `ved_ask`; small local models may need a system-prompt hint.

## Design references and credits

SkilLab-Router is independent code. It borrows these ideas, credited here:

| Project | Licence | What it inspired |
|---|---|---|
| [langchain-ai/langgraph](https://github.com/langchain-ai/langgraph) | MIT | The graph-plus-state model: nodes returning partial updates, conditional edges, per-thread checkpoints and `interrupt()`/resume for human-in-the-loop. It's an optional dependency (`engine="langgraph"`), and `graph.py` reimplements the model without it |
| [wess/vive](https://github.com/wess/vive) | MIT | The harness pattern: a layer between clients and model providers that injects session context and routes tasks. Here that's the intake node's session memory and the scenario harness |
| [Zie619/n8n-workflows](https://github.com/Zie619/n8n-workflows) | MIT | Catalog and route: one machine-readable index of a large collection, with ranked search over names, descriptions and categories, used to pick an item |
| [Anil-matcha/Open-Generative-AI](https://github.com/Anil-matcha/Open-Generative-AI) | MIT | The MCP-driven tool interface: every core action is one MCP tool with a JSON schema, reachable by any MCP client |
| [Ch1nyzzz/vibe-workflow-mcp](https://github.com/Ch1nyzzz/vibe-workflow-mcp) | **No licence** | Session-state continuity across tool calls, as a **design reference only**. No code was copied |

Skills, healers and their texts come from [SkilLab-SKILLS](https://github.com/spiderth0n/SkilLab-SKILLS), which records each
skill's source and licence. The router shows them in every result. [Ved](https://github.com/spiderth0n/SkilLab-Ved) is
Apache-2.0, and this repo contains none of its code.

## P-Delay (Professional Delay)

P-Delay (`p-delay`, handy tier in SkilLab-SKILLS) adds a configurable pause before a skill runs. Three benefits:

1. **Perceived significance.** A reply that arrives after a short, considered pause tends to read as more deliberate.
2. **Pacing when busy.** When the system is busy, a short pause makes the gap before a reply read as natural.
3. **Throttle and backpressure.** The pause spreads out bursts of requests, which helps avoid quota or rate-limit exhaustion. The delay does not restore tokens; it only paces the rate of requests.

I kept P-Delay opt-in, so existing behaviour and timing stay the same until you turn it on. Code: `src/skillab_router/pdelay.py`.

| Setting | How |
| --- | --- |
| Turn on | `enabled: true` in the config file (`SKILLAB_PDELAY_CONFIG`, else `~/.skillab/p-delay.json`), `SKILLAB_PDELAY=on`, or per request |
| Tier defaults | handy 400 ms, coding 800 ms, architecture 1500 ms, sentinel 1500 ms; change with `tiers` in the config file or `SKILLAB_PDELAY_<TIER>_MS` |
| Per skill | `skills: {"<skill-id>": ms}` in the config file |
| Per request | CLI `route --delay-ms N`, HTTP `POST /v1/route` field `delay_ms`, MCP `route_request` argument `delay_ms`; `pdelay` turns it on or off for one request |
| Style-twin | a loaded style-twin profile's delay preference (`proficiency_vector.delay_ms`), or one derived from captured timing (median pause before complex answers) |
| Cap | `max_delay_ms` (default 10000) |
| Off switch | `SKILLAB_PDELAY=off` wins over every other source, except in the package step below |
| Packages | Required, and more than 0. In order: `delay_ms` in the package request (CLI `--delay-ms`), `SKILLAB_PDELAY_PACKAGE_MS`, `package_delay_ms` in the config file, then a delay stored in the style-twin profile. Tier defaults do not count, and `max_delay_ms` still caps the value |

Precedence: global off switch > per request > per skill > style-twin preference > tier default. The delay is applied just before the skill executes.

The delay is a required field in a style-twin package because the pause is what turns installable software into something you work with. Without one, the package step stops with an error.

Standalone: `skillab-router p-delay config`, `skillab-router p-delay resolve --tier coding`, `GET /v1/p-delay/config`, `POST /v1/p-delay/resolve`, MCP tool `p_delay`.

## Skimmer

Skimmer (`skimmer`, Sentinel tier in SkilLab-SKILLS; not a healer) skims the incoming prompt down to the keywords the user actually used. It removes only filler (greetings, pleasantries, polite openers and exact repeats of an earlier phrase), keeps every content keyword in the user's order and wording, adds no words and is deterministic. Quoted text, code, identifiers, numbers and non-English words are kept as written. When a loaded style-twin profile carries the user's personal keyword patterns (`personal_keywords` or `keyword_patterns`), words matching them are always kept. Code: `src/skillab_router/skimmer.py`.

I kept Skimmer opt-in: `SKILLAB_SKIMMER=on`, `enabled: true` in its config file (`SKILLAB_SKIMMER_CONFIG`, else `~/.skillab/skimmer.json`), or per request with CLI `route --skim`, HTTP field `skim` or MCP argument `skim`. Routing always uses the original request; the skimmed prompt is used for the skill call only.

Standalone: `skillab-router skimmer "your prompt" [--profile profile.json]`, `POST /v1/skimmer`, `GET /v1/skimmer/config`, MCP tool `skimmer`.

## Combining Skimmer and P-Delay

I kept the two independent: neither imports the other. The optional combine layer (`src/skillab_router/pacing.py`) can chain them: Skimmer first, then P-Delay, before the skill executes. Turn the chain on with `SKILLAB_CHAIN_SKIMMER_PDELAY=1`, or per request with CLI `route --chain`, HTTP field `chain` or MCP argument `chain`. When either acted, the route result includes a `pacing` object with the skimmed prompt, kept keywords, the delay, its source and the order.

## Hallucination Guard

Hallucination Guard (`hallucination-guard`, Sentinel tier in SkilLab-SKILLS; not a healer) checks a finished output before it is returned. It finds claims about skill names and ids, tiers, counts, MCP tools, commands, versions, links and known facts, and compares each one with the loaded catalog and this package's own tools, commands and version. Each claim is `verified` (a local source confirms it), `unverified` (no local source covers it) or in `conflict` (a local source contradicts it). Any conflict gives the verdict `flag`, otherwise `pass`; strict mode also flags unverified claims. Code: `src/skillab_router/hallucination_guard.py`, connected to the router by `src/skillab_router/guarding.py`.

I built it to use fixed rules, never go online and never change or block the output. When it runs, the route result includes a `hallucination_guard` report; a flag also adds a note and a short spoken warning. It recognises common ways of stating these claims, so a pass means that no conflict was found, not that every sentence is true.

| Setting | How |
| --- | --- |
| Turn on | `SKILLAB_HALLUCINATION_GUARD=on`, or `enabled: true` in the config file (`SKILLAB_HALLUCINATION_GUARD_CONFIG`, else `~/.skillab/hallucination-guard.json`) |
| Per request | CLI `route --guard` or `--no-guard`, HTTP `POST /v1/route` field `guard`, MCP `route_request` argument `guard`; wins over the setting above |
| Strict mode | `SKILLAB_HALLUCINATION_GUARD_STRICT=on` or `strict: true` |
| Known facts | `facts: {"upload limit": "10 MB"}` in the config file |
| Ignore | `ignore: ["my-draft-skill"]` in the config file |

Standalone: `skillab-router hallucination-guard "the output" [--strict] [--fail-on-flag]`, `POST /v1/hallucination-guard`, `GET /v1/hallucination-guard/config`, MCP tool `hallucination_guard`.

## Hallucination Fix

Hallucination Fix (`hallucination-fix`, Sentinel tier in SkilLab-SKILLS; not a healer) works on content about a person: the questions [SkilLab-RAID](https://github.com/spiderth0n/SkilLab-RAID) generates, and the seed profile it builds. It looks for each named thing in the person's own answers. An invented question is swapped for a neutral one, and an invented keyword or trait is quarantined with the reason. It never guesses a replacement. Code: `src/skillab_router/hallucination_fix.py`, the same file as the skill's script.

I made it a separate skill because Hallucination Guard only reports, and Guard compares with the catalog, which knows nothing about a person. It uses fixed word rules, so a paraphrase it can't match is treated as invented. I preferred that to letting a made-up habit into a profile.

Standalone: `skillab-router hallucination-fix record.json`, `POST /v1/hallucination-fix`, MCP tool `hallucination_fix`. The record holds the answers, plus questions, a seed profile, or both.

## Rate-limit Guardian

Rate-limit Guardian (`rate-limit-guardian`, Sentinel tier in SkilLab-SKILLS; not a healer) compares the tokens a session has used with its quota before each model call. From 80 percent on it slows down, up to 5 seconds a call, and P-Delay does the waiting. If the largest call so far would no longer fit, the call is not made and the reply says so.

It is off until you set a quota: `SKILLAB_SESSION_QUOTA=20000`, or `session_quota` in the config file. It counts only what the provider reports. A call without a count is listed as unmeasured, and I don't estimate it, so the real use can be higher than the report.

Standalone: `skillab-router rate-limit-guardian 1200 900 --quota 5000`, `POST /v1/rate-limit-guardian`, MCP tool `rate_limit_guardian` (with `session_id` it reads a live session).

## PII Scrubber

PII Scrubber (`pii-scrubber`, Sentinel tier) replaces emails, phone numbers, payment cards, ID numbers, public IP addresses, street addresses and names you list with placeholders such as `[EMAIL_1]`. The Router uses it in three places: what it writes to the audit log, the evidence in the Sentinel queue, and every prompt for a provider that isn't on this computer. The provider only sees the placeholders. The Router puts the real values back into the reply.

It is on by default. `SKILLAB_PII_SCRUBBER=off` turns it off. If the config file is broken, the log is still scrubbed. It goes by patterns, so it can't recognise a name nobody listed (`names` in the config file) or a phone number written in an unusual way. Keys and passwords stay with the audit log's own redaction.

Standalone: `skillab-router pii-scrubber "text" [--name "Ana Ruiz"]`, `POST /v1/pii-scrubber`, MCP tool `pii_scrubber`.

## Drift Detector

Drift Detector (`drift-detector`, Sentinel tier) compares QG scores from different weeks with the QG baseline. It uses the tolerance in the baseline file. One measured week is never enough for a verdict, and runs on another model are left out. When a skill drifts, it names the drift healer that can write a proposal. It doesn't run QG itself and nothing runs it on a schedule: you give it the result files.

Standalone: `skillab-router drift-detector qg-*.json --baseline evals/golden/baseline.json`, `POST /v1/drift-detector`, MCP tool `drift_detector`.

## Cost Sentinel

Cost Sentinel (`cost-sentinel`, Sentinel tier) adds up spend per skill and per request from the local audit log. It alerts when a request costs more than 3 times the median of the earlier ones for that skill, once there are 5. I put in no prices, because they change. Set them per million tokens in the config file. A model without a price stays unpriced, and then its tokens are compared instead.

To check every request as it finishes, set `SKILLAB_COST_SENTINEL=on`. An alert is a note in the reply and never stops it. It needs the audit log, so with that off it has nothing to compare.

Standalone: `skillab-router cost-sentinel [--prices FILE]`, `POST /v1/cost-sentinel`, MCP tool `cost_sentinel`.

The settings for all four go in `~/.skillab/watch.json`, or the file in `SKILLAB_WATCH_CONFIG`:

~~~json
{"session_quota": 20000, "warn": 0.8, "names": ["Ana Ruiz"], "cost": true, "prices": {"my-model": {"in": 1.0, "out": 2.0}}}
~~~

The prices are placeholders. The code that connects them is `src/skillab_router/watching.py`. Each check is the same file as the skill's script.

## Balance

Balance (`balance`, architecture tier in SkilLab-SKILLS) judges the mix of tiers in a set of skills: too much coding, nothing handy, and so on. It turns the style-twin proficiency vector into a target share per tier, compares the skills with it, and answers `balanced`, `flag`, `refuse` or `not_judged` (a single skill is not a mix), with a corrective mix and catalog skills that would fill the gap.

It runs in two places:

- **Before a skill runs (off by default).** The Router runs one skill per request, so the combination is that skill plus up to 5 others this session used recently. Balance only advises here: the reply gets a `balance` report and, when the mix is off, a note. The skill still runs.
- **When a style-twin package is requested (always on).** A `refuse` verdict stops the package, and `SKILLAB_BALANCE=off` does not change that. See [docs/style-twin.md](docs/style-twin.md#packaging).

**How far to trust it:** Balance only reads the proficiency vector, and the scoring behind that vector is still a placeholder. Its advice is only as good as that vector. Without a loaded profile it uses the tier weights alone, which gives targets of 29% each for handy, coding and architecture and 14% for sentinel.

| Setting | Default | Meaning |
| --- | --- | --- |
| `flag_skew` | 0.25 | Flag a tier more than 25 points away from its target |
| `refuse_skew` | 0.40 | Refuse a tier more than 40 points over its target, |
| `min_excess` | 2 | when it is also at least 2 skills over |
| `max_share` | 0.80 | Refuse any tier with more than 80% of the skills, whatever the vector says |
| `min_skills` | 2 | Fewer skills than this are not judged |
| `window` | 5 | How many recent session skills count with the next one |
| `floor` | 0.5 | Added to every tier's score, so a score of 0 does not remove a tier |
| `tier_weights` | sentinel 0.5, others 1 | Pull of each tier on the targets (config file or request only) |
| `dimensions` | see `balance --config` | Which vector scores feed which tier (config file or request only) |

Set them in the config file (`SKILLAB_BALANCE_CONFIG`, else `~/.skillab/balance.json`), with `SKILLAB_BALANCE_<SETTING>` such as `SKILLAB_BALANCE_MAX_SHARE=0.9`, or for one check or package. The request wins over the env var, and the env var over the file. A bad value is an error, never a silent default.

Turn it on with `SKILLAB_BALANCE=on`, `enabled: true` in the config file, or per request with CLI `route --balance`, HTTP field `balance` or MCP argument `balance`. Code: `src/skillab_router/balance.py` (the math) and `src/skillab_router/balancing.py` (where the Router uses it).

Standalone: `skillab-router balance ID...` or `--mix coding=4,handy=1` (`--set max_share=0.9`, `--fail-on-refuse`), `POST /v1/balance`, `GET /v1/balance/config`, MCP tool `balance`.

## Polyglot

Polyglot (`polyglot`, Handy tier in SkilLab-SKILLS) lets the user write in their own language while the router works on one standardized English prompt. It detects the language, translates the request to English with the router's configured model, trims it with Skimmer's keyword rules, routes and runs that prompt as usual, and translates the reply back. The reply opens with a short confirmation in the user's language that shows the prompt, for example `Esto es lo que voy a usar: review my Python function for errors`. Code: `src/skillab_router/polyglot.py`, connected to the router by `src/skillab_router/polyglotting.py`. Off by default.

| Setting | How |
| --- | --- |
| Turn on | `SKILLAB_POLYGLOT=on`, or `enabled: true` in the config file (`SKILLAB_POLYGLOT_CONFIG`, else `~/.skillab/polyglot.json`). Ved uses it too when it is on |
| Per request | CLI `route --polyglot` or `--no-polyglot`, HTTP `POST /v1/route` field `polyglot`, MCP `route_request` argument `polyglot`; wins over the setting above |
| Language | Detected. To set it: CLI `--language hi`, HTTP or MCP `language`, or `language: "hi"` in the config file |
| Hide the confirmation | `show_confirmation: false` in the config file |
| Chain | Polyglot, then Skimmer, then P-Delay: `SKILLAB_CHAIN_POLYGLOT_SKIMMER_PDELAY=1`, CLI `route --polyglot-chain`, HTTP or MCP `polyglot_chain` |

Detection uses fixed rules and no model: Unicode ranges for other scripts, common words and accents for Latin-script languages. It knows 31 languages, including English, Hindi, Spanish, French, German, Portuguese, Chinese, Japanese, Arabic, Russian, Bengali, Tamil and Telugu. A very short Latin-script message without common words counts as English, and so does Hindi typed in Latin letters, so set the language for those.

Translation needs a real model, and its quality depends on that model. In a quick test with the small `qwen2.5:1.5b`, Spanish, French, Chinese, Japanese and Russian worked both ways; German, Portuguese, Arabic and Hindi requests were understood but their replies had meaning errors (Hindi replies were unusable), and Bengali, Tamil and Telugu failed. Use a larger multilingual model for those. With the offline fake model, or when a translation is not usable, Polyglot uses the original text or keeps that part in English and says so in a note. Code blocks are never translated, and links, numbers and technical terms that a translation drops are added back to the prompt. The `context` field and the structured `output` field are not translated. When it runs, the route result includes a `polyglot` object with the language, both prompts, the confirmation, the order and any part that stayed in English.

Standalone: `skillab-router polyglot "your request" [--detect] [--language hi]`, `POST /v1/polyglot`, `GET /v1/polyglot/config`, MCP tool `polyglot`.

## Language Engine

The Language Engine keeps a request in the user's own language from start to finish, where Polyglot turns it into English and back. The router only has a hook for it (`src/skillab_router/languaging.py`). The engine is in [SkilLab-Lingo](https://github.com/spiderth0n/SkilLab-Lingo/tree/SkilLab-Lingo-V1), so install that first. Off by default.

It handles Hindi, Spanish, Tamil and Arabic (Tamil goes through Skimmer and P-Delay by default). Bengali and Hinglish are recognized but not supported yet, so Polyglot handles them, with a note. Any other language, or a router without Lingo, falls back to Polyglot.

| Setting | How |
| --- | --- |
| Turn on | `SKILLAB_LANGUAGE_ENGINE=on`, or `language_engine` in the router config |
| Per request | CLI `route --language-engine`, HTTP `POST /v1/route` and MCP `route_request` field `language_engine`; wins over the setting above |
| Chain | With `chain` on: Language Engine, then Skimmer, then P-Delay |

The catalogue is in English, so the router looks a skill up with English words that a word list gives for the native ones. Those words are only for the lookup. The model gets the user's trimmed words and is told to answer in that language. If the skill or the router itself adds English text, such as a skill's fixed options, only that part is translated, with Polyglot's code. The result has a `language_engine` object with the language, what was trimmed, the lookup words and anything that stayed in English.

How well the answer reads depends on the model.

## Encrypted backup and restore

I added `skillab-router backup` because the audit log and the style-twin state live only on this machine, and a lost disk
lost them. It packs the audit log folder and `~/.skillab/styletwin` into one archive sealed with AES-256-GCM, under a key
derived from your passphrase with scrypt. You supply the passphrase in `SKILLAB_BACKUP_PASSPHRASE`, or in a file named by
`SKILLAB_BACKUP_PASSPHRASE_FILE`. Nothing generates or stores it. It needs the optional `cryptography` package:
`pip install "skillab-router[backup]"`.

~~~bash
skillab-router backup create                 # writes ~/.skillab/backups/skillab-backup-<UTC time>.skb (folder 0700, file 0600)
skillab-router backup list
skillab-router backup restore ~/.skillab/backups/skillab-backup-<time>.skb [--overwrite]
skillab-router backup delete --all           # or name the archives to delete
~~~

`$SKILLAB_BACKUP_DIR` or `--out DIR` changes the backup folder. Restore refuses to replace existing files unless you pass
`--overwrite`. A wrong passphrase or a changed archive fails with an error and writes nothing.

Schedule it with cron, for example nightly at 03:00 (the passphrase file must be readable only by you):

~~~cron
0 3 * * *  SKILLAB_BACKUP_PASSPHRASE_FILE=$HOME/.config/skillab-router/backup-passphrase skillab-router backup create
~~~

**Revoke is not a full erase.** Revoking style-twin consent still deletes the local copies under `~/.skillab/styletwin`,
but it cannot reach archives written before the revoke. Those encrypted archives keep the old copies until you delete
them. To erase them too, run `skillab-router backup delete --all`, and delete any copies you moved elsewhere.

## Licence

The source code is [MIT](LICENSE). End users of built, packaged or hosted distributions (for example Replin plugins) are also
covered by the [EULA](EULA.md). Third-party notices are in [NOTICE](NOTICE).
