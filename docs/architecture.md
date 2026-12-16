# Architecture

SkilLab-Router is SPEEK's nervous system. In the SPEEK map, Friday is the mouth, SkilLab-SKILLS is the hands, this router
connects them, and an orchestrator (not built yet) will own long-running sessions.

## The graph

~~~mermaid
graph TD
  intake --> classify
  classify -- meta --> meta
  classify -- clarify --> clarify
  classify -- prepare --> prepare
  meta -- prepare --> prepare
  meta -- respond --> respond
  clarify -- prepare --> prepare
  clarify -- respond --> respond
  prepare --> execute
  execute --> check
  check -- heal --> heal
  check -- respond --> respond
  heal --> execute
  respond --> END
~~~

`skillab-router graph` prints this from the running code.

| Node | What it does | State it writes |
|---|---|---|
| intake | Loads the session (last skill, last answer, the last 3 turns) and resets per-turn fields | `history`, `last_skill`, `last_response` |
| classify | An explicit `skill` wins. Otherwise the classifier returns meta, skill (with a shortlist and an ambiguity flag) or none | `intent`, `skill_id` |
| meta | Help, list, repeat, cancel and greeting answer directly. A follow-up reuses the last skill with the previous answer as context | `output` or `skill_id`, `context` |
| clarify | Human-in-the-loop. It interrupts with the top three skills, and on resume reads "first", "2", "yes", a name, or "never mind" | `skill_id` |
| prepare | Renders the skill's entry template, puts SKILL.md and the output contract in the system prompt, and runs the Sentinel's context-overflow preflight | `call` |
| execute | Calls the provider and parses JSON | `attempt`, `attempts` |
| check | Runs the Sentinel detectors | `detections` |
| heal | Picks the healer for (class, tier), builds the repaired call and records a proposal | `call`, `heals` |
| respond | Builds the `RouteResult`: speech, display, next options, the skill card and the sentinel report | `result` |

Every node is a plain function `state -> partial update`, so both engines share them:

- **builtin** (`graph.py`) is a small StateGraph with conditional edges, a step limit, `MemoryCheckpointer` or `FileCheckpointer`
  (one JSON file per session, so a pending question survives a restart), and `GraphInterrupt` for interrupt and resume.
- **langgraph** (`lg_backend.py`) is `langgraph.graph.StateGraph` with `InMemorySaver`, where clarify calls
  `langgraph.types.interrupt()` and resume sends `Command(resume=answer)`.

## Classification

The keyword classifier is deterministic and offline:

1. Meta patterns (help, list, repeat, cancel, greeting, follow-up).
2. Off-catalog detection: requests close to the negative triggers that many skills share (small talk, trivia) give `none`.
3. BM25-style scoring over each skill's name (weight 3), category (1.5), content triggers (1.5) and description (1), plus 6
   points when the request names the skill.
4. Tier cues: coding, architecture and sentinel vocabulary multiplies scores for skills in that tier by up to 1.6. Sentinel
   skills are considered only when a sentinel cue is present.
5. Below `min_score` (5.0) the router gives a direct answer. Within `ambiguity_margin` (4%) of the runner-up, it asks.

With `classifier="llm"`, the provider picks from the keyword shortlist of five. Any error keeps the keyword choice.

## Sentinel

See the README's Sentinel section. Detections are ordered: unclassified (errors, empty), context overflow, format loss, then
drift and hallucination. The first detection is healed. Retries stop after `max_heal_attempts`, and the result is then
salvaged and marked `degraded`.

## Providers

See [providers.md](providers.md): one `ModelProvider` interface, one file per adapter, auto-registration and local-only
credentials.

## Interfaces

The library (`Router`), CLI (Typer), HTTP API (FastAPI, `/docs`), MCP (stdio, plus `POST /mcp`) and PWA all wrap the same
`Router` instance, so behaviour is identical everywhere.
