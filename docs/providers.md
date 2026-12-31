# Model providers

The router talks to models through one interface, `skillab_router.providers.ModelProvider`:

~~~python
class ModelProvider(ABC):
    name: str                    # "openai" -> spec "openai:<model>"
    aliases: tuple[str, ...]     # ("gpt", "chatgpt", ...)
    default_model: str
    settings: tuple[Setting, ...]    # what it needs, which env vars hold it, which are secret
    capabilities: Capabilities       # streaming, json_mode, offline, requires_key, local, max_context

    def complete(self, messages, max_tokens=1200, json_mode=False) -> Completion: ...   # required
    def stream(self, messages, max_tokens=1200) -> Iterator[str]: ...                   # optional (default: one chunk)
    def chat(...)  # alias of complete
~~~

## Built-in adapters (one file each in `src/skillab_router/providers/`)

| File | Spec | Settings (env var) | Streaming |
|---|---|---|---|
| `fake.py` | `fake`, `fake:drift`, `fake:format_loss!` | none. `fake:hallucination`, `fake:overflow`, `fake:error` and `fake:empty` also inject one failure; add `!` to repeat a failure | yes |
| `openai.py` | `openai:<model>`, `openai:<model>@<base_url>` | api_key (OPENAI_API_KEY), base_url (OPENAI_BASE_URL) | SSE |
| `xai.py` | `xai:<model>` / `grok:<model>` | api_key (XAI_API_KEY), base_url (XAI_BASE_URL, default https://api.x.ai/v1) | SSE |
| `gemini.py` | `gemini:<model>` | api_key (GEMINI_API_KEY or GOOGLE_API_KEY), mode (GEMINI_MODE: native or openai), base_url (GEMINI_BASE_URL) | SSE (`streamGenerateContent?alt=sse`) |
| `emergent.py` | `emergent:<model>` | api_key (EMERGENT_LLM_KEY, must start `sk-emergent-`), base_url (EMERGENT_BASE_URL) | SSE |
| `openai.py` | `ved:<model>` (alias `friday`) | api_key (VED_API_KEY or FRIDAY_API_KEY), base_url (VED_URL or FRIDAY_URL) | SSE |
| `anthropic.py` | `anthropic:<model>` | api_key (ANTHROPIC_API_KEY) | SSE |
| `ollama.py` | `ollama:<model>` | host (OLLAMA_HOST) | NDJSON |
| `cloudflare.py` | `cloudflare:@cf/meta/llama-3.1-8b-instruct` | account_id (CLOUDFLARE_ACCOUNT_ID), api_token (CLOUDFLARE_API_TOKEN), mode (CLOUDFLARE_AI_MODE: native or openai) | SSE |

Default models are placeholders you can change (`<provider>:<model>`, or `model` in the config table). The Grok and Gemini defaults below are models listed in each vendor's docs on 2026-12-16.

Cloudflare Workers AI uses `POST {base}/accounts/{account_id}/ai/run/{model}` by default (reply `result.response`). With
`mode = "openai"` it uses the OpenAI-compatible `/accounts/{account_id}/ai/v1/chat/completions` instead.

**OpenAI-compatible servers:** `OPENAI_BASE_URL` points to any compatible server; no key is needed for a local one.

**Grok (xAI)** reuses the OpenAI request and response shapes (`openai_shape.py`) against `https://api.x.ai/v1/chat/completions`.
Its default model, `grok-4.7`, was the model docs.x.ai listed on 2026-12-16. Change it with `xai:<model>`.

**Gemini** native mode calls `POST {base}/models/{model}:generateContent` and sends the key in the `x-goog-api-key` header, never
in the URL. System messages become `systemInstruction`, assistant turns get the role `model` and user turns the role `user`. JSON mode sets
`responseMimeType`, and safety blocks become a clear error. `mode = "openai"` uses Google's OpenAI-compatible endpoint, `{base}/openai/chat/completions`. The default
model, `gemini-3.5-flash-lite`, is a small model listed on ai.google.dev on 2026-12-16.

**Emergent Universal LLM Key** sends requests to Emergent's OpenAI-compatible (LiteLLM) proxy at `{EMERGENT_BASE_URL}/chat/completions`. The
proxy routes them by model name across the Claude, GPT and Gemini families. A key that doesn't start with `sk-emergent-` is rejected, and the error
shows it masked. Two points from Emergent's docs: the exact base URL is shown in *Account Settings → Universal API Key*, and using
the key outside Emergent apps needs a paid (Standard or Pro) plan. The default `https://integrations.emergentagent.com/llm` is the one
Emergent's `emergentintegrations` package uses. This path is untested against the live proxy.

## Choosing a provider

An explicit choice (`--provider` on the CLI or `RouterConfig(provider=...)`, unless it is `auto`) wins first.
Next comes `SKILLAB_ROUTER_PROVIDER` (environment, then session, then `.env`) or `[default] provider` in the user config file (unless it is `auto`).
With no explicit or configured provider, V2 auto-selects a real model, in this order:

1. Local Ollama, if reachable with an installed model. It prefers small models such as `qwen2.5:1.5b`.
2. The first configured real provider, checking OpenAI, Anthropic, xAI, Gemini, Emergent, Cloudflare and Ved in that order.
3. The offline `fake` model, with a conversational warning and next options, across CLI, Python, MCP and HTTP.

Use `fake` explicitly (`RouterConfig(provider="fake")` in Python, or `SKILLAB_ROUTER_PROVIDER=fake`) to work offline.

## Keys stay local

Each setting is looked up in this order:

1. explicit arguments
2. environment variables
3. values set for the current session with `providers set`
4. `.env` in the current directory (or `SKILLAB_ROUTER_ENV_FILE`), which is gitignored
5. the OS keyring, if `pip install "skillab-router[keyring]"` (service `skillab-router`, entry `<provider>.<setting>`)
6. the user config file, outside the repo, created with mode 600:
   - Linux: `~/.config/skillab-router/config.toml` (or `$XDG_CONFIG_HOME`)
   - macOS: `~/Library/Application Support/skillab-router/config.toml`
   - Windows: `%APPDATA%\skillab-router\config.toml`
   - anywhere: `SKILLAB_ROUTER_CONFIG=/path/config.toml`

By default, **`providers set` keeps the value in memory for the current session only** and writes nothing to disk.
A separate CLI command starts a new process, so for later commands set the provider's environment variable for that terminal session,
or opt in to saving: `--persist` saves to the user config file, and `--keyring` saves secrets to the OS keyring.
`--default` also selects that provider; this choice is session-only unless you add `--persist` or `--keyring`.

~~~bash
skillab-router providers set anthropic api_key            # hidden prompt; current session only
skillab-router providers set anthropic api_key --persist   # save to the user config file
skillab-router providers set openai api_key --keyring     # or the OS keyring
skillab-router providers set cloudflare account_id --value <id> --default
skillab-router providers list                              # every provider, masked values and where each comes from
skillab-router providers test anthropic:claude-sonnet-4-5  # one tiny real call
skillab-router providers remove anthropic                  # forget stored values (env and .env untouched)
~~~

Keys are never logged. Provider errors and `repr()` mask them (`sk-…abcd`). `tools/secret_scan.py` runs in CI and in the tests
and fails on anything that looks like a real credential. Examples with placeholders only are in
`examples/providers/*.toml` and `.env.example`.

## Add a provider in one file

Copy `src/skillab_router/providers/_template.py` to `providers/<name>.py`, then edit the class:

~~~python
from .base import Capabilities, Completion, ModelProvider, Setting, register_provider

@register_provider
class MistralProvider(ModelProvider):
    name = "mistral"
    default_model = "mistral-small-latest"
    description = "Mistral's chat API."
    settings = (Setting("api_key", ("MISTRAL_API_KEY",), secret=True, required=True),
                Setting("base_url", ("MISTRAL_BASE_URL",), default="https://api.mistral.ai/v1"))
    capabilities = Capabilities(streaming=False, json_mode=True)

    def complete(self, messages, max_tokens=1200, json_mode=False) -> Completion:
        data = self.post_json(f"{self.config['base_url']}/chat/completions",
                              {"Authorization": f"Bearer {self.config['api_key']}"},
                              {"model": self.model, "messages": messages, "max_tokens": max_tokens})
        return Completion(text=data["choices"][0]["message"]["content"], model=self.model)
~~~

That's all. Every module in the package (except files starting with `_`) is imported on startup, so `mistral:<model>`
works in the library, the CLI, the API and the MCP server, and `providers set mistral api_key` sets its key (session-only unless saved explicitly).
`self.post_json` and `self.stream_lines` use httpx and mask secrets in errors. Tests can pass
`transport=httpx.MockTransport(...)`, as `tests/test_providers.py` does.

A separate package can register providers without touching this repo through an entry point:

~~~toml
[project.entry-points."skillab_router.providers"]
mistral = "my_package.mistral:MistralProvider"
~~~

## Testing

- **Default CI:** every adapter's request and response shape, streaming, errors and masking are tested offline with
  `httpx.MockTransport`. The router itself runs on the fake provider. **No real provider is called in default CI.**
- **Live tests:** `tests/integration/test_live_providers.py`, marked `integration` plus `openai`, `anthropic`, `ollama` or
  `cloudflare`. They're excluded by default (`addopts = -m 'not integration'`) and each one skips itself unless its credentials,
  or a running Ollama, are present. Run them with `pytest -m integration` or `make integration`, or from the manual
  **Live providers (opt-in)** workflow, which runs only the keyless Ollama tests without secrets and isn't a required check.
