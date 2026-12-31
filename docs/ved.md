# Connecting Ved

[Ved](https://github.com/spiderth0n/SkilLab-Ved) is a self-hosted voice assistant, a modified Open Ultron built on OpenJarvis.
This guide uses only Ved's existing extension points. Nothing in Ved's code changes.

## The extension points

| Ved feature | Where it lives in Ved | How the router uses it |
|---|---|---|
| External MCP servers | `[tools.mcp]` in `~/.openjarvis/config.toml`, loaded by `ultron/system/builder.py` (`_discover_external_mcp`) with stdio (`command`/`args`) or Streamable HTTP (`url`/`token`) transports; `include_tools`/`exclude_tools` filters | **Main path.** Ved's agent gets the router's tools, `ved_ask` above all |
| OpenAI-compatible server | `POST /v1/chat/completions` on port 8000, Bearer `VED_API_KEY` (or `FRIDAY_API_KEY`) | Provider `ved:<model>` (alias `friday:<model>`) runs skills on Ved's local model |
| Text-to-speech | `POST /v1/speech/synthesize {"text", "voice_id"}` returns WAV | `VedClient().synthesize(result.speech)` |

## Option A: stdio (Ved and the router on one machine)

~~~bash
pip install "skillab-router @ git+https://github.com/spiderth0n/SkilLab-Router@SkilLab-Router-V2"   # in the same environment as Ved
skillab-router ved-config >> ~/.openjarvis/config.toml                       # or paste it under an existing [tools.mcp]
./ved down && ./ved up
~~~

If `[tools.mcp]` already exists in the file, merge the `servers` list by hand instead of appending a second table.

## Option B: HTTP (Docker, or another machine)

~~~bash
SKILLAB_ROUTER_TOKEN=$(python -c "import secrets; print(secrets.token_urlsafe(32))") docker compose up -d
skillab-router ved-config --mode http --url http://host.docker.internal:8788/mcp --token "$SKILLAB_ROUTER_TOKEN"
~~~

Or use a server file next to config.toml (Ved supports `servers = "mcp-servers.json"`). See
`examples/ved/mcp-servers.json`.

## What Ved's agent sees

`ved_ask {"text": "Hey Ved, write a cold email to a new sales lead"}` returns:

~~~text
SAY: I used Cold Email on your request: ... You can say: refine the result or apply the same approach to the next item.
SESSION: friday
STATUS: ok
SKILL: cold-email (handy/sales)
OPTIONS: 1. Refine the result ... | 2. Apply the same approach ... | 3. ...
DETAILS:
**Cold Email** (handy/sales)
...
~~~

- The wake word ("Ved", "Hey Ved"; the old "Friday", "Hey Friday" is still stripped too) is stripped.
- When `session_id` is omitted, the session is `friday` (override it with `SKILLAB_ROUTER_VED_SESSION`; the old `SKILLAB_ROUTER_FRIDAY_SESSION` still works), so "make it shorter"
  and "the second one" work across turns.
- If the router asked a question and the next utterance looks like an answer, it resumes. A new full request starts fresh.
- `SAY:` is already speech-ready: under about 55 words, no Markdown or URLs, lists capped at three.

Tip for small local models: add a line to Ved's system prompt (`[agent] system_prompt`), such as "For tasks like writing,
coding, planning or architecture, call the ved_ask tool and read its SAY line aloud."

## Plain HTTP

`POST /v1/ved` with `{"text": "Hey Ved, ..."}` returns `speak`, `display`, `suggestions` and `needs_input`.

## Example stdio configuration

`skillab-router ved-config` prints a `[tools.mcp]` block that starts `skillab-router-mcp`. An example:

```toml
[tools.mcp]
enabled = true
servers = '[{"name": "skillab-router", "command": "skillab-router-mcp", "args": [], "include_tools": ["ved_ask", "route_request", "resume_session", "search_skills", "sentinel_check", "list_healers"]}]'
```

## Verified

The router's MCP server was exercised with Ved's own `ultron.mcp.client.MCPClient`, using both its `StdioTransport` and
`StreamableHTTPTransport`, from a local clone: initialize, list 13 tools (an earlier version; V2 has 32), call `ved_ask`. A live voice session through a
running Ved was not tested.
