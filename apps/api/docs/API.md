# API reference

Every endpoint this service serves, with its payload and response schema.

- **Machine-readable**: [`docs/openapi.json`](./openapi.json) is a committed snapshot of the live
  spec — point a type generator at it. Regenerate with `python scripts/generate_openapi.py`.
  `app/tests/test_api_docs.py` fails if either that file or this one drifts from the app.
- **Interactive**: `/docs` (Swagger) and `/redoc` on a running instance.

Two products share one process:

| Prefix | Product | Auth |
|---|---|---|
| `/api/chatbot/*` | AI support bot — the surface channels integrate against | `X-API-Key` |
| `/api/chatbot/admin/*` | Dashboard/console API | `admin_session` cookie |
| `/api/website/*` | Binance/PayPal payment gateway | mixed, see below |
| `/api/health`, `/` | Liveness | none |
| `/debug/binance` | Outbound-connectivity probe | none |

---

## 1. Authentication

### `X-API-Key` — the channel API

Sent by server-side channel adapters (Discord bot, website backend, WhatsApp/Telegram/Slack
webhook handlers). Two sources, checked in order:

1. `API_KEYS` env var (comma-separated, shared by every caller).
2. Keys issued from the dashboard (`POST /api/chatbot/admin/api-keys`), one per platform,
   individually revocable.

```http
POST /api/chatbot/chat
X-API-Key: sk_live_...
```

Missing or unknown key → `401 {"detail": "Invalid or missing API key."}`.

> The key authenticates the *adapter*, not the end user. Channels handle their own user auth and
> pass identity through `user_id`. Never ship this key to a browser.

### `admin_session` cookie — the dashboard

`POST /api/admin/auth/login` with the admin password sets an HttpOnly signed cookie. Every
`/api/chatbot/admin/*` route requires it. Send credentialed requests (`fetch(..., {credentials:
"include"})`) and make sure the origin is in `CORS_ORIGINS`.

For a cross-origin dashboard set `ADMIN_COOKIE_SAMESITE=none` **and** `ADMIN_COOKIE_SECURE=true`
over HTTPS — a browser silently drops a `SameSite=None` cookie without `Secure`.
`GET /api/chatbot/admin/system/status` reports both values under `auth`, which is the fastest way
to diagnose "logs in, then 401s".

### `X-App-Secret` — legacy payment operator surface

`GET /api/website/vars/resources` accepts `PAYMENT_APP_SECRET` via the `X-App-Secret` header or a
`?app_secret=` query parameter. Prefer the header: query strings land in access logs, browser
history and `Referer`.

### Legacy path aliases

Every route is also served at its pre-split prefix (`/api/v1/*`, `/api/*`, `/api/admin/*`). Those
are hidden from the spec and exist only for callers that cannot be changed (Discord's registered
OAuth redirect, the payment provider's webhook URL). **New clients must use the canonical paths in
this document.**

---

## 2. Channel API — `/api/chatbot`

The surface a bot, widget or webhook handler integrates against. All routes require `X-API-Key`.

| Endpoint | Purpose | Payload schema | Response schema |
|---|---|---|---|
| `POST /api/chatbot/chat` | Run one conversational turn. The main entry point. | [`ChatRequest`](#chatrequest) | [`ChatResponse`](#chatresponse) |
| `POST /api/chatbot/chat/stream` | The same turn, delivered as server-sent events. | [`ChatRequest`](#chatrequest) | [SSE stream](#sse-event-stream) |
| `GET /api/chatbot/chat/history` | Read back the bot's live memory of a session. | Query: `session_id` (required, ≤200), `channel` (default `api`) | [`HistoryResponse`](#historyresponse) |
| `POST /api/chatbot/chat/reset` | Forget a session on every channel it has used. | `{"session_id": string}` | [`ResetResponse`](#resetresponse) |
| `POST /api/chatbot/kb/ingest` | Index a document into the knowledge base. | [`IngestRequest`](#ingestrequest) | `{"source": str, "chunks_indexed": int, "total_chunks": int}` |
| `POST /api/chatbot/kb/search` | Query the knowledge base directly, no model involved. | `{"query": str, "top_k": int? (1-20)}` | `{"query": str, "hits": [{"text": str, "source": str, "score": float}]}` |
| `GET /api/chatbot/status` | Readiness: active model, embedding backend, KB size, tool list. | — | `{"status", "environment", "primary_model", "fallback_configured", "embedding_backend", "kb_chunks", "tools"[]}` |

### `ChatRequest`

| Field | Type | Required | Notes |
|---|---|---|---|
| `session_id` | string (1–200) | ✅ | Stable per-conversation id you supply. Discord channel id, phone number, web session token. |
| `message` | string (1–8000) | ✅ | The customer's message. |
| `channel` | string | | Default `api`. Lowercased; must match `^[a-z0-9][a-z0-9_-]{0,31}$`. Namespaces memory — a mismatch in case is two separate conversations. |
| `user_id` | string \| null | | End-user identifier, for analytics attribution. |
| `metadata` | object \| null | | Free-form; stored with the conversation. |
| `client_message_id` | string \| null | | **Idempotency key.** See below. |

**Always send `client_message_id`** if your platform supplies a message id. Every messaging
platform redelivers a webhook it did not get a timely 200 for, and an LLM turn is slow enough for
that to be routine. With the key, a redelivery inside `IDEMPOTENCY_TTL_SECONDS` (default 300)
returns the original response — identical `message_id` — instead of generating and billing a second
answer. The key is scoped per `(channel, session_id)`, because platform message ids are only unique
within their own platform.

### `ChatResponse`

| Field | Type | Notes |
|---|---|---|
| `reply` | string | What to show the customer. |
| `session_id`, `channel` | string | Echoed back. |
| `message_id` | string | Unique per turn. A repeated value means an idempotent replay. |
| `created_at` | string | ISO-8601 UTC. |
| `tool_calls` | `[{"tool": str, "arguments": object}]` | Tools the model used this turn. |
| `iterations` | int | Tool-loop rounds. `0` means served from cache. |
| `sources` | `[{"source": str, "chunk_id": str\|null, "score": float, "text": str\|null}]` | Knowledge-base passages the answer is grounded in. Render as citations. |
| `usage` | `{"prompt_tokens": int, "completion_tokens": int, "total_tokens": int}` | Zeros when the provider omits usage. |
| `cached` | bool | Served from the semantic answer cache — no model call. |
| `degraded` | bool | **`reply` is a fallback, not a real answer.** |
| `error_code` | string \| null | `llm_unavailable`, `turn_timeout`, or null. |

> **Handle `degraded`.** Failures return **HTTP 200** with `degraded: true`, deliberately: channel
> adapters retry a 5xx, and a retry storm against an already-failing provider makes the outage
> worse. `degraded` is the only way to tell a real answer from an apology — use it to show a retry
> affordance rather than treating the text as an answer.

### SSE event stream

`POST /api/chatbot/chat/stream` returns `text/event-stream`. Each line is `data: <json>`.

| `type` | Fields | Client action |
|---|---|---|
| `delta` | `text` | Append to the reply being rendered. |
| `tool_call` | `tool`, `arguments` | Optional: show "looking that up…". |
| `reset` | — | **Discard everything rendered so far.** The model narrated before deciding to use a tool; that text was a false start. |
| `done` | `response` — a full `ChatResponse` | Replace the streamed text with `response.reply`, then render citations and usage. |
| `error` | `error_code` | Show a failure state. The stream ends. |

```js
const res = await fetch("/api/chatbot/chat/stream", {
  method: "POST",
  headers: { "Content-Type": "application/json", "X-API-Key": key },
  body: JSON.stringify({ session_id, message, channel: "web" }),
});
const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
let buffer = "", text = "";
for (;;) {
  const { value, done } = await reader.read();
  if (done) break;
  buffer += value;
  const lines = buffer.split("\n\n"); buffer = lines.pop();
  for (const line of lines) {
    if (!line.startsWith("data: ")) continue;
    const event = JSON.parse(line.slice(6));
    if (event.type === "delta") render((text += event.text));
    else if (event.type === "reset") render((text = ""));
    else if (event.type === "done") finish(event.response);
    else if (event.type === "error") fail(event.error_code);
  }
}
```

A client that ignores every `delta` and reads only `done.response` gets exactly what
`POST /api/chatbot/chat` returns — so streaming is a progressive-enhancement choice, not a fork in
your integration. Note the nesting: the body is under `response`, not spread across the event, so
`type` can never collide with a `ChatResponse` field.

### `HistoryResponse`

`{"session_id", "channel", "messages": [{"role", "content", "tool_name"}], "summary": str|null}`

This is the bot's **working memory** — what it will actually see next turn — not an audit log.
`summary` is present once older turns have been compacted out of the window; render it as
"earlier in this conversation" if you show anything at all. For the full transcript use the admin
conversations API.

### `ResetResponse`

`{"status": "reset", "session_id", "sessions_cleared": int, "conversations_closed": int}`

Clears memory on **every** channel that `session_id` has spoken on, and closes the matching
analytics threads.

### `IngestRequest`

`{"text": str, "source": str, "metadata": object|null, "append": bool}`

`source` identifies a *document*: re-ingesting the same `source` replaces it. `append: true` adds to
the end of an existing document instead, and 404s if there is nothing to append to.

---

## 3. Admin API — `/api/chatbot/admin`

Requires the `admin_session` cookie. Not rate limited.

### Bootstrap

| Endpoint | Purpose | Payload schema | Response schema |
|---|---|---|---|
| `GET /api/chatbot/admin/bootstrap` | Config + status + functions + keys + analytics in one request. | Query: `window` (`1h\|24h\|7d\|30d\|90d`, default `24h`) | `{"config", "system", "functions", "api_keys", "analytics", "errors": {section: str}}` |

**Use this on page load** instead of the five requests below. Each section is byte-identical to its
own endpoint. A section that fails is `null` with a message in `errors` rather than failing the
whole page — a console you cannot load is a console you cannot diagnose with.

### Auth

| Endpoint | Purpose | Payload schema | Response schema |
|---|---|---|---|
| `POST /api/admin/auth/login` | Log in; sets the session cookie. | `{"password": str}` | `204`, no body |
| `POST /api/admin/auth/logout` | Clear the cookie. | — | `204`, no body |
| `GET /api/admin/auth/me` | Session probe. Always 200. | — | `{"authenticated": bool, "issued_at": int\|null}` |
| `GET /api/admin/auth/check` | Guard probe. 401 when logged out. | — | `{"ok": true}` |

Route on `me`'s body, not on a status code — it returns 200 either way so an unauthenticated probe
is not an error in your network panel.

### Configuration

| Endpoint | Purpose | Payload schema | Response schema |
|---|---|---|---|
| `GET /api/chatbot/admin/config` | Active config plus everything the form needs. | — | See [config bundle](#config-bundle) |
| `PUT /api/chatbot/admin/config` | Apply a partial update as a new version. | `{"patch": object, "note": str?}` | `{"version": int, "config": RuntimeConfig}` |
| `GET /api/chatbot/admin/config/history` | Version list. | Query: `limit` (≤200) | `[{"version", "note", "created_at", "reverted_from", "payload": RuntimeConfig}]` |
| `GET /api/chatbot/admin/config/history/{version}` | One stored snapshot. | — | Same row shape; `404` if absent |
| `POST /api/chatbot/admin/config/revert` | Re-activate an old version as a new one. | `{"version": int, "note": str?}` | `{"version": int, "config": RuntimeConfig}` |
| `POST /api/chatbot/admin/config/test` | Run a real turn against an unsaved draft. | [`ConfigTestRequest`](#configtestrequest) | [`PlaygroundResponse`](#playgroundresponse) |

`patch` keys must be a subset of `editable_fields`; anything else is a `400`. Out-of-range values
are a `422` with per-field locations you can attach to form inputs.

#### Config bundle

`GET /api/chatbot/admin/config` returns:

| Key | Meaning |
|---|---|
| `version` | Active config version. |
| `config` | The live [`RuntimeConfig`](#runtimeconfig). |
| `defaults` | Env-derived baseline — diff against `config` to show "changed from default". |
| `editable_fields` | `string[]`. What `PUT /api/chatbot/admin/config` accepts. |
| `available_tools` | `string[]` of tool names (the domain of `enabled_tools`). |
| `default_system_prompt` | For a "reset to default" button. |
| `known_pricing` | `{model: {in, out}}` USD per 1M tokens. |
| `model_presets` | Seed list, grouped by provider. |
| `model_catalog` | `[{provider, entries: [{provider, base_url, model, note, key, pricing, key_configured}]}]` — render as optgroups. |
| `provider_keys` | `[{provider, env, configured, host, source}]`. Never key values. |
| `locked` | `{embedding_model, session_backend, fallback_key_configured}` — env-only, show read-only. |

Model pickers must use `model_catalog`, not `model_presets`: the catalog includes whatever is
*live*, even if it was set from the environment or deleted after being selected. Rendering presets
alone produces a picker that cannot round-trip the config it is displaying. Grey out entries whose
`key_configured` is false — they are selectable but not reachable.

#### `RuntimeConfig`

Everything here is editable and versioned.

| Field | Type | Default | Notes |
|---|---|---|---|
| `system_prompt` | string (1–32000) | built-in | |
| `llm_model`, `llm_base_url` | string | Groq | `base_url` must be a `groq.com` or `openrouter.ai` host. |
| `llm_fallback_model`, `llm_fallback_base_url` | string | OpenRouter | Empty disables failover. |
| `llm_temperature` | float 0–2 | `0.2` | |
| `llm_max_tokens` | int 1–32000 | `1024` | Completion allowance. |
| `max_tool_iterations` | int 1–20 | `4` | |
| `kb_top_k` | int 1–50 | `4` | |
| `kb_min_score` | float 0–1 | `0.2` | Cosine floor. Also the pre-retrieval injection threshold. |
| `kb_search_mode` | `hybrid\|dense\|lexical` | `hybrid` | `dense` is the pre-hybrid behaviour. |
| `kb_fetch_multiplier` | int 1–20 | `5` | Candidates per retriever, as a multiple of `top_k`. |
| `kb_mmr_lambda` | float 0–1 | `0.7` | 1.0 disables de-duplication. |
| `kb_neighbour_expansion` | bool | `true` | Stitch the next chunk onto a hit that stops mid-sentence. |
| `kb_max_chars_per_hit` | int 100–20000 | `1200` | |
| `kb_max_total_chars` | int 200–40000 | `2000` | Ceiling on one search's contribution to the prompt. |
| `retrieval_mode` | `tool\|auto\|always` | `auto` | See below. |
| `context_token_budget` | int 1000–200000 | `8000` | Whole prompt, completion reserve included. |
| `context_summary_mode` | `extractive\|llm` | `extractive` | `extractive` costs no API call. |
| `session_tool_result_chars` | int 0–8000 | `800` | Per-tool-result cap in stored history. |
| `answer_cache_enabled` | bool | `true` | |
| `answer_cache_min_score` | float 0.8–1 | `0.97` | |
| `enabled_tools` | `string[] \| null` | `null` | `null` = every tool (including ones added later). `[]` = none. **The distinction is load-bearing.** |
| `pricing` | `{model: {in, out}}` | seeded | Unknown model → cost reported as 0, shown as "unpriced". |
| `model_catalog` | `[ModelEntry]` | presets | |

`retrieval_mode` decides when the knowledge base is searched:

- `tool` — the model calls `search_kb` when it chooses to. **Two** LLM calls per knowledge question.
- `auto` *(default)* — search runs locally before the first call; results are injected only if they
  clear `kb_min_score`. **One** LLM call. Retrieval is in-process and costs no money, so its own
  score is the router — there is no classifier and no extra call to decide.
- `always` — inject whatever comes back, floor or no floor.

`search_kb` stays available to the model in all three modes.

### Knowledge base

| Endpoint | Purpose | Payload schema | Response schema |
|---|---|---|---|
| `GET /api/chatbot/admin/kb/sources` | Documents in the vector index. | — | `[{"source", "chunk_count", "first_ingested_at", "last_ingested_at"}]` |
| `GET /api/chatbot/admin/kb/documents` | Browse chunks. | Query: `source?`, `limit` (1–500, default 50), `offset` | `{"items": [{"id", "source", "chunk", "ingested_at", "text", "char_count"}], "total", "limit", "offset"}` |
| `GET /api/chatbot/admin/kb/stored` | Documents as uploaded (durable store). | Query: `limit`, `offset` | `{"items": [{"source", "content", "chunk_count", "updated_at", ...}], "total", "limit", "offset", "store_enabled"}` |
| `GET /api/chatbot/admin/kb/stored/sources` | Source names, for a dropdown. | — | `string[]` |
| `GET /api/chatbot/admin/kb/stored/{source}` | One document's raw text. | — | `text/plain`; `404` if absent |
| `POST /api/chatbot/admin/kb/ingest` | Index text. | [`IngestRequest`](#ingestrequest) | `201 {"source", "chunks_indexed", "total_chunks"}` |
| `POST /api/chatbot/admin/kb/upload` | Index an uploaded UTF-8 file (≤5MB). | `multipart/form-data`: `file`, `source?` | `201`, same shape |
| `POST /api/chatbot/admin/kb/search` | Retrieval preview with diagnostics. | `{"query": str, "top_k": int?}`; query `mode?` | See [retrieval preview](#retrieval-preview) |
| `POST /api/chatbot/admin/kb/reindex` | Rebuild the index from the durable store. | Query: `source?`, `force` | `{"reindexed": [str], "skipped": [str]}` |
| `DELETE /api/chatbot/admin/kb/sources/{source}` | Delete a document from both stores. | — | `{"source", "deleted_chunks", "total_chunks"}`; `404` if absent |
| `POST /api/chatbot/admin/kb/documents/delete` | Delete individual chunks. | `{"ids": [str]}` | `{"deleted": int, "total_chunks": int}` |

`/kb/documents` lists chunks reconstructed from the vector index; `/kb/stored` lists the documents
those chunks were made from. Only the second still means anything after an index has been wiped —
which is what `/kb/reindex` rebuilds from.

#### Retrieval preview

```json
{
  "query": "ERR_TIMEOUT_502",
  "top_k": 4,
  "min_score": 0.2,
  "mode": "hybrid",
  "embedding_backend": "onnx-minilm",
  "hits": [{
    "id": "a1b2…", "source": "errors.md", "chunk": 3,
    "text": "…", "score": 0.41,
    "lexical_rank": 0, "fused_score": 0.0328,
    "exact_match": true, "used": true
  }]
}
```

Deliberately unfiltered — an operator calibrating `kb_min_score` has to see the hits it would
exclude. `used` is whether the bot would actually have seen it.

- `score` — cosine similarity (what `kb_min_score` is compared against).
- `lexical_rank` — position in the BM25 ranking, or `null` if only the embedding index found it.
- `fused_score` — reciprocal-rank-fusion score. Comparable only within one result set.
- `exact_match` — the chunk contains a literal the query quoted (an id, SKU or error code). Such a
  hit is exempt from `kb_min_score`, which is why `used` can be true with a low `score`.

Add `?mode=dense` to preview what retrieval looked like before the lexical channel existed.

### Conversations

| Endpoint | Purpose | Payload schema | Response schema |
|---|---|---|---|
| `GET /api/chatbot/admin/conversations` | Keyset-paginated list, newest first. | Query: `q?`, `channel?`, `has_error?`, `cursor?`, `limit` (1–200) | `{"items": [...], "next_cursor": str\|null}` |
| `GET /api/chatbot/admin/conversations/{conversation_id}` | Full transcript, runs and feedback. | — | `{"conversation", "messages", "runs", "feedback"}`; `404` |
| `DELETE /api/chatbot/admin/conversations/{conversation_id}` | Delete it and everything under it. | — | `204`; `404` |
| `POST /api/chatbot/admin/conversations/{conversation_id}/feedback` | Rate a conversation. | `{"rating": int (-1…5), "comment": str?, "run_id": int?}` | `201 {"id": int}` |
| `POST /api/chatbot/admin/conversations/{conversation_id}/reset` | Close the thread and clear live memory. | — | `{"status", "scoped_session_id", "closed"}` |

Paginate with `next_cursor`, not an offset: rows arriving mid-scroll would otherwise shift the
window and produce duplicates or gaps.

### Analytics

All take `window` (`1h`, `24h`, `7d`, `30d`, `90d`, default `24h`).

| Endpoint | Purpose | Response schema |
|---|---|---|
| `GET /api/chatbot/admin/analytics/overview` | Headline counters. | `{runs, total_tokens, total_cost_usd, avg_latency_ms, error_count, feedback, kb_chunks, active_model, config_version, ...}` |
| `GET /api/chatbot/admin/analytics/timeseries` | Chart series. Also `metric` (`runs\|tokens\|cost\|latency\|errors`) and `bucket` (`hour\|day`). | `[{"bucket": str, "value": number}]` |
| `GET /api/chatbot/admin/analytics/tools` | Per-tool usage. | `[{"tool", "calls", "ok", "failed", "avg_latency_ms", "error_rate"}]` |
| `GET /api/chatbot/admin/analytics/models` | Per-model usage and cost. | `[{"model", "runs", "tokens", "cost_usd", ...}]` |
| `GET /api/chatbot/admin/analytics/channels` | Traffic by channel. | `[{"channel", "runs", ...}]` |
| `GET /api/chatbot/admin/analytics/errors` | Recent failures. Also `limit` (≤200). | `[{"run_id", "error", "model", "created_at", ...}]` |

`/analytics/tools` includes registered-but-never-called tools at zero — "this has never fired" is
the signal a tuning screen exists to surface.

### Functions (operator-defined tools)

| Endpoint | Purpose | Payload schema | Response schema |
|---|---|---|---|
| `GET /api/chatbot/admin/functions` | Built-ins and custom functions in one list. | — | `{"items": [{"name", "description", "parameters", "source": "builtin"\|"custom", "enabled", "error"}], "enabled_tools", "builtin_names"}` |
| `POST /api/chatbot/admin/functions` | Create a webhook function. | `WebhookSpec` | `201`, the stored row |
| `PUT /api/chatbot/admin/functions/{name}` | Replace one. Name is immutable. | `WebhookSpec` | The stored row; `404` |
| `DELETE /api/chatbot/admin/functions/{name}` | Delete one. | — | `204`; `404` |
| `POST /api/chatbot/admin/functions/test` | Trial call, before saving. | `{"spec": object, "arguments": object}` | `{"tool", "arguments", "result"}` |

Enabling/disabling is **not** here — it is `enabled_tools` in the versioned config, so switching a
function off is a revertible config version like any other change. `409` on a name that collides
with a built-in or an existing function. `/functions/test` returns `200` with `ok: false` in the
body when the webhook itself fails: the HTTP status describes your request, not the remote call.

### Channel API keys

| Endpoint | Purpose | Payload schema | Response schema |
|---|---|---|---|
| `GET /api/chatbot/admin/api-keys` | Issued keys. Never the secrets. | — | `{"items": [{"name", "prefix", "created_at", "last_used_at"}], "env_keys": int}` |
| `POST /api/chatbot/admin/api-keys` | Issue a key. | `{"name": str}` — lowercase slug `^[a-z0-9][a-z0-9_-]*$` | `201 {"name", "api_key", "prefix", ...}` |
| `DELETE /api/chatbot/admin/api-keys/{name}` | Revoke. | — | `204`; `404` |

**`api_key` is returned once and never again** — storage holds only a SHA-256. Show it in a
copy-once dialog and say so. A key not copied at creation is a key to revoke and reissue.
`409` on a duplicate name.

### System

| Endpoint | Purpose | Payload schema | Response schema |
|---|---|---|---|
| `GET /api/chatbot/admin/system/status` | Operational state. | — | See [system status](#system-status) |
| `GET /api/chatbot/admin/system/tools` | Tool schemas with enabled flags. | — | `[{"name", "description", "parameters", "enabled"}]` |
| `POST /api/chatbot/admin/system/llm-check` | Ping each configured provider. | — | `{"providers": [{"provider", "model", "ok", "latency_ms", "reply", "tool_calling", "error"}]}` |
| `POST /api/chatbot/admin/system/llm-probe` | Test an unsaved endpoint/model. | `{"base_url": str, "model": str}` | One provider row, same shape |
| `POST /api/chatbot/admin/system/provider-keys` | Store a provider key. Write-only. | `{"provider": "Groq"\|"OpenRouter", "api_key": str}` | `{"provider", "configured": true}` |
| `DELETE /api/chatbot/admin/system/provider-keys/{provider}` | Clear a stored key. | — | `204` |

`tool_calling` is `ok`, `salvaged`, `unsupported`, or `error: …`. **Reachable is not usable**: a
model that answers `ping` but cannot emit a tool call will silently drop `search_kb` and start
answering policy questions from memory. `salvaged` means it works but wastes a round trip per turn.

#### System status

Sections: `llm`, `knowledge_base`, `answer_cache`, `context`, `sessions`, `auth`, `storage`,
`recorder`, `config`, `tools`, `enabled_tools`.

The fields worth surfacing prominently, because nothing else reports them:

| Field | Why it matters |
|---|---|
| `knowledge_base.degraded` | `true` means the embedding model failed to load and retrieval fell back to hashing. Search still "works" and quality has collapsed. |
| `knowledge_base.lexical_index.documents` | `0` against a non-empty `chunks` means the BM25 rebuild failed — exact-term search has silently reverted to dense-only. |
| `knowledge_base.embedding_dimension` | A mismatch against the live model blocks every write. |
| `answer_cache.hit_rate` | How much traffic is being served without a model call. |
| `auth.session_secret` | `ephemeral` means `ADMIN_SESSION_SECRET` is unset — logins will not survive a restart or work across instances. |
| `auth.channel_keys` | `{env, issued}`. Zero of both locks every channel out. |
| `recorder.dropped` | Analytics events lost to a full queue. |

### Playground

| Endpoint | Purpose | Payload schema | Response schema |
|---|---|---|---|
| `POST /api/chatbot/admin/playground/chat` | One real turn against a draft config. | [`ConfigTestRequest`](#configtestrequest) | [`PlaygroundResponse`](#playgroundresponse) |
| `POST /api/chatbot/admin/playground/reset` | Clear playground memory. | Query: `session_id` (default `playground`) | `204` |

#### `ConfigTestRequest`

`{"message": str (1–8000), "session_id": str = "playground", "config_patch": object = {}, "reset_first": bool = false}`

#### `PlaygroundResponse`

`{"reply", "tool_calls", "iterations", "latency_ms", "prompt_tokens", "completion_tokens", "total_tokens", "cost_usd", "model", "provider", "fallback_used", "error"}`

Runs the real orchestrator against the real provider; only the config, the session store and (when
the draft points elsewhere) the LLM router are swapped. A failed experiment is a `200` with `error`
set, not a `500` — so render `error` in the transcript rather than as a page failure.

---

## 4. Website / payments API — `/api/website`

Returns `503` throughout when payments are disabled (`PAYMENTS_ENABLED=false` or credentials
missing).

| Endpoint | Purpose | Payload schema | Response schema | Auth |
|---|---|---|---|---|
| `POST /api/website/payments/verify` | Verify a payment and issue a licence. | [`VerifyPaymentIn`](#verifypaymentin) | [`VerifyPaymentOut`](#verifypaymentout) | none |
| `POST /api/website/payments/USDTtoLTC` | Quote USDT→LTC. | `{"amount": decimal}` | `{"usdt_amount": decimal, "ltc_amount": decimal}` | none |
| `GET /api/website/stats` | Public bot stats, human-formatted. | — | `{"total_gold", "total_elixir", "total_wall", "total_runtime", "total_users"}` (abbreviated strings, e.g. `"1.2M"`) | none |
| `GET /api/website/vars/resources` | The same figures as raw integers. | — | `{"total_gold": int, "total_elixir": int, "total_wall": int, "total_runtime_seconds": int, "total_users": int}` | `X-App-Secret` |
| `GET /api/website/auth/discord/login` | Build the OAuth authorize URL. | — | `{"url": str}` | none |
| `GET /api/website/auth/discord/callback` | Exchange the code, grant the role. | Query: `code` (required), `redirect_uri?` | `{"status", ...}` | none |
| `POST /api/website/payment/webhook` | Grant premium after an off-platform purchase. | `{"discord_id": str, ...}` | `{"status", ...}` | ⚠️ none |
| `GET /api/website/admin/verified_payments` | List verified payments. | — | `{"verified_payments": [...]}` | admin cookie |
| `POST /api/website/admin/verified_payments` | Record a manual payment. | [`AddManualTransactionIn`](#addmanualtransactionin) | `{"status", ...}` | admin cookie |

> ⚠️ `POST /api/website/payment/webhook` verifies no signature — it trusts any caller supplying a `discord_id`
> already in the database. This is the behaviour it shipped with and is preserved for compatibility,
> but anyone who learns a registered Discord id can grant themselves the premium role. Put a shared
> secret or provider signature check in front of it.

#### `VerifyPaymentIn`

Exactly **one** of three methods, or `422`:

| Method | Fields | Aliases accepted |
|---|---|---|
| Binance order | `order_id` | `orderId` |
| Redeem code(s) | `redeem_code`, or `redeem_codes` (list, max 3) | `redeemCode`, `gift_code`, `giftCode`; `redeemCodes`, `gift_codes`, `giftCodes` |
| Transaction | `tx_id` and/or `coin` | `txId`, `TX_ID`, `Coin` |

`existing_username` (`existingUsername`, `ExistingUsername`) extends an existing licence instead of
creating one.

Several gift cards can be combined (`redeem_codes`, up to 3, no duplicates): their USDT values are
summed and the total is snapped down to the highest plan price reached (e.g. 10 + 25 = 35). Redeeming
is irreversible, so if cards are redeemed but no licence can be issued the response is `400` with the
redeemed total, each card is stored in `verified_payments` with `network = REDEEM_UNFULFILLED` and an
empty key, and a Discord alert is sent for manual resolution.

The alias sprawl is deliberate — live callers send all of these interchangeably.

#### `VerifyPaymentOut`

`{"status", "verified": bool, "amount": float, "plan_days": int?, "key": str?, "message": str?, "order_id"?, "transaction_id"?, "tx_id"?, "redeem_code"?, "redeem_codes"?, "coin"?, "existing_username"?}`

#### `AddManualTransactionIn`

`{"transaction_id": str, "amount": float > 0, "coin": "USDT", "network": str, "key": str?}` —
`coin` must be USDT. `400` if `transaction_id` already exists.

### Diagnostics

| Endpoint | Purpose | Payload | Response |
|---|---|---|---|
| `GET /api/health` | Liveness. Says nothing beyond "the process is up". | — | `{"status": "ok"}` |
| `GET /debug/binance` | Can this host reach Binance? Calls Binance's own unsigned `https://api.binance.com/api/v3/time`, so it works with no credentials configured. | — | `{"reachable": bool, "status": int?, "text": str?, "error": str?, "detail": str?, "elapsed_ms": int}` |

`/debug/binance` is **always 200**, failure included — the body is the diagnosis, so a 500 would
hide it. Read it in this order:

| Body | Meaning |
|---|---|
| `reachable: true, status: 200` | Fine. Payment failures are credentials or logic, not the network. |
| `reachable: true, status: 451` (or `403` with an HTML `text`) | Binance is geo-blocking this host or cloud range. Nothing in this repo fixes that; the host has to change. |
| `reachable: false, error: "ConnectTimeout"` | Blocked or firewalled — packets leave and nothing returns. |
| `reachable: false, error: "ConnectError"` | DNS failure or no route out. |
| `reachable: false, error: "ReadTimeout"` | Reachable but slow; compare `elapsed_ms` against the 10s ceiling. |

Unauthenticated on purpose — it has to be usable on a host where nothing else works — and it exposes
nothing but Binance's public server time. It has no rate-limit row of its own, so it falls into the
shared `public` bucket (60/min per IP).

---

## 5. Errors, limits and caching

### Error shapes

| Status | Body | Meaning |
|---|---|---|
| `401` | `{"detail": "Invalid or missing API key."}` | Bad/missing `X-API-Key`, or no admin session. |
| `403` | `{"detail": "Forbidden"}` | Bad `X-App-Secret`. |
| `404` | `{"detail": str}` | Unknown id, source, function or key name. |
| `409` | `{"detail": str}` | Name already taken (functions, API keys). |
| `422` | `{"detail": [{"loc": [...], "msg": str, "type": str}]}` | Validation. `loc` maps to a form field. |
| `429` | `{"error": "rate_limit_exceeded", "message": str, "retry_after": int}` | Plus a `Retry-After` header. |
| `503` | `{"detail": "Payment backend unavailable"}` | Payments off. |
| `500` | `{"detail": "Internal server error"}` | Never leaks internals. |

The `429` body's keys are load-bearing — existing frontend code parses them. Back off using
`retry_after` (seconds).

### Rate limits

Per client, per bucket, sliding window. Callers sending `X-API-Key` are bucketed on **the key**, not
the IP — every end user of a channel adapter shares one source address, so IP bucketing would let
one adapter starve everyone behind it.

| Bucket | Endpoints | Default |
|---|---|---|
| `chat` | `POST /api/chatbot/chat`, `POST /api/chatbot/chat/stream` | 20/min |
| `chat_reset` | `POST /api/chatbot/chat/reset` | 20/min |
| `kb` | `POST /api/chatbot/kb/ingest`, `POST /api/chatbot/kb/search` | 30/min |
| `status` | `GET /api/chatbot/status`, `GET /api/chatbot/chat/history` | 120/min |
| `verify_payment` | `POST /api/website/payments/verify` | 5/min |
| `public` | everything else | 60/min |

`/chat` and `/chat/stream` **share** the `chat` bucket — same turn, same cost, so switching endpoint
must not double an allowance. The whole admin tree is exempt (an operator polling analytics would
otherwise lock themselves out).

### Caching and polling

| Thing | Interval | Note |
|---|---|---|
| Config propagation | ≤5s | A `PUT /api/chatbot/admin/config` reaches other workers within one poll. Don't poll `GET /api/chatbot/admin/config` faster. |
| Answer cache TTL | 30 min | Invalidated immediately on any config or KB change. |
| Idempotency window | 300s | `IDEMPOTENCY_TTL_SECONDS`. |
| Turn deadline | 45s | `CHAT_TURN_TIMEOUT_SECONDS`. Set your client's timeout **above** this. |

### Frontend integration checklist

1. **Load the console with `GET /api/chatbot/admin/bootstrap`**, not five parallel requests.
2. **Send `client_message_id`** from every webhook-driven channel.
3. **Branch on `degraded`**, not on the HTTP status — failures are 200s by design.
4. **Render `sources`** as citations; they are the passages the answer was actually grounded in.
5. **Use `/chat/stream`** for interactive UIs, `/chat` for bots and webhooks. The `done` event
   carries the same body under `response`, so the integration is otherwise identical.
6. **Handle the `reset` event** if you stream, or a false start stays on screen above the answer.
7. **Set your HTTP timeout above 45s**, or you will time out on a turn the server was about to
   answer — and, if you retry, pay for it twice.
8. **Never expose `X-API-Key` to a browser.** Proxy through your own backend.
