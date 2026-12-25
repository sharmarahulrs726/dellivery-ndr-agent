# Dellivery NDR rescue agent

An AI chat agent for Dellivery that contacts customers whose Cash-on-Delivery (COD)
order failed delivery, fixes the problem in their language on a WhatsApp-style chat,
and writes the outcome back to the transport system (TMS).

Built for the Dellivery FDE pilot brief in `re.txt`.

## What is included

| Requirement | Where |
|---|---|
| M1 Discovery note (max 2 pages) | `docs/discovery.md` |
| M2 TMS client: retries/backoff, rate limiting, pagination, idempotent writes | `app/tms_client.py` |
| M3 Conversation agent: right flow per reason, en/hinglish/hi/ta, structured outcome, one reminder, polite close | `app/agent.py`, `app/i18n.py` |
| M4 Write-back + per-shipment timeline | `app/agent.py`, `/api/shipments/{awb}/timeline` |
| M5 Ops console: live list, filters, conversation view, human takeover, metrics | `app/static/index.html`, `app/server.py` |
| M6 Safety: PII masked, no refund/discount promises, STOP opt-out | `app/store.py`, `app/agent.py` |
| G1 Eval harness on 300 sample conversations + ₹ cost per rescue | `app/eval_harness.py`, `docs/eval_report.md` |
| G2 Brand config: tone, allowed actions, languages | `app/store.py`, `/api/brands/{brand}` |
| Bonus: pincode serviceability check, Hindi/Tamil script replies | `app/tms_client.py`, `app/i18n.py` |
| Walkthrough notes: wrong-reschedule role-play, trade-offs, week-1 metrics | `docs/walkthrough.md` |
| Tests | `tests/` |

Not built: outbound voice call for non-responders (bonus). After one reminder the
conversation goes to `needs_ops` for a human call.

## Architecture

```
TMS (poll / webhook) ──► agent orchestrator ──► customer web chat (WhatsApp-style)
                              │
                              ├──► TMS write-back (idempotent)
                              └──► ops console (live list, takeover, timeline, metrics)
```

- `app/server.py` – HTTP server (stdlib `ThreadingHTTPServer`), eval hooks, ops API,
  customer chat API, webhook, poller and reminder threads.
- `app/agent.py` – deterministic rule-based conversation agent. No external LLM is
  called, so PII never leaves the process and LLM cost is ₹0.
- `app/tms_client.py` – TMS client:
  - retries on 5xx / 429 / network errors with exponential backoff + jitter,
    honours `Retry-After`; 4xx validation errors are raised immediately;
  - token bucket shared per `(base_url, api_key)` mirroring the 30 req/min limit;
  - pagination via `iter_all_ndr` (`next_page`);
  - deterministic `Idempotency-Key = sha256(awb|action|payload)`, reused on every
    retry so a write whose response was lost is not applied twice;
  - pincode serviceability check with cache.
- `app/i18n.py` – templates and helpers for English, Hinglish, Hindi and Tamil.
- `app/store.py` – JSON store (atomic write), PII masking, brand config.
- `app/metrics.py` – contacted, resolved, rescued %, time to resolve, cost.
- `app/eval_harness.py` – offline eval on the 300 sample conversations against an
  in-memory fake TMS that mirrors the sandbox contract.
- `app/fake_tms.py` – fake TMS transport with failure injection (500, 429,
  `lose_after_write`).

## Quick start

Needs Python 3.10+ (no third-party runtime packages).

```bash
# 1. Optional: start the server with eval hooks enabled
EVAL_ENABLED=1 py -3 -m app.server
# Windows PowerShell: $env:EVAL_ENABLED="1"; py -3 -m app.server

# 2. Open the ops console
#    http://127.0.0.1:8000/
#    Customer chat: http://127.0.0.1:8000/chat?c=<conversation_id>
```

On Windows the `python` command may be a Microsoft Store placeholder; use `py -3`
or the `python` from python.org.

### Environment variables

| Name | Default | Purpose |
|---|---|---|
| `HOST` | `127.0.0.1` | Bind address (`0.0.0.0` on a container/host) |
| `PORT` | `8000` | HTTP port |
| `STORE_PATH` | `data/store.json` | JSON persistence file (`:memory:` disables disk) |
| `EVAL_ENABLED` | `0` | Enables `/api/eval/*` test hooks |
| `TMS_BASE_URL` | sandbox URL | TMS base URL |
| `TMS_API_KEY` | empty | Default TMS key for polling, webhook lookups and console view |
| `REMINDER_DELAY_SECONDS` | `900` (`10` when `EVAL_ENABLED=1`) | Wait before the single reminder |
| `CHANNEL_COST_INR` | `0.40` | Estimated per-conversation channel cost |
| `LLM_COST_INR` | `0.0` | LLM cost per conversation (rule-based agent uses none) |
| `POLL_ENABLED` | `1` when `TMS_API_KEY` is set | Background NDR polling |
| `POLL_INTERVAL_SECONDS` | `120` | Poll interval |
| `POLL_MAX_PAGES` | `10` | Max pages per poll cycle |
| `WEBHOOK_URL` | empty | Register this URL with the TMS at startup |
| `START_THREADS` | `1` | Start background reminder/poller threads |
| `LOG_LEVEL` | `INFO` | Log level |

Do not commit TMS keys. Set them as environment variables on the host.

## TMS integration notes

- Sandbox: `https://d2fx6o52qv8n2b.cloudfront.net` (create a key with
  `POST /v1/sandbox/tenants {"name": "..."}`).
- Limit: 30 requests per minute per key. The client's token bucket is shared per
  base URL + key across all conversations.
- Write endpoints used: `/v1/shipments/{awb}/reattempt`, `/address`,
  `/payment-mode`, `/rto`, `/opt-out`; all accept `Idempotency-Key`.
- Reads: `GET /v1/ndr?awb=...`, `GET /v1/ndr?status=open&page=..&per_page=..`,
  `GET /v1/shipments/{awb}`, `GET /v1/pincodes/{pin}`.

## Test hooks (exact contract)

Enabled only when `EVAL_ENABLED` is truthy (`1`/`true`/`yes`/`on`). Off by default.

```
POST /api/eval/conversations
  body: {"awb": "...", "tms_api_key": "..."}
  200:  {"conversation_id": "...", "messages": [{"text": "..."}]}
  404:  unknown AWB; 400: missing field; 502: TMS read failed

POST /api/eval/conversations/{id}/messages
  body: {"text": "..."}
  200:  {"messages": [{"text": "..."}]}
```

- Start reads the NDR from the TMS with the supplied key and starts the right
  conversation for the failure reason.
- A message call is synchronous: the agent finishes acting, including any TMS
  write-back, before it returns the replies.
- Starting a conversation for an AWB that already has one returns the existing
  `conversation_id` and greeting; it does not create a duplicate.
- `GET /api/eval/conversations/{id}` is a debug view (status, outcome, messages).

## Ops console API

- `GET /` – ops console; `GET /chat?c=<id>` – customer chat.
- `GET /api/conversations?status=&outcome=&reason=&lang=&brand=&takeover=&q=`
- `GET /api/conversations/{id}` – detail with messages, timeline, masked address,
  live TMS shipment.
- `POST /api/conversations/{id}/takeover|release|reply|close`
- `GET /api/metrics` – total, contacted, resolved, rescued %, time to resolve, cost.
- `GET /api/shipments/{awb}/timeline` – merged agent + TMS timeline.
- `GET /api/brands`, `PUT /api/brands/{brand}` – tone, allowed actions, languages.
- `POST /api/webhooks/ndr`, `POST /api/admin/poll`, `POST /api/admin/reminders/tick`.
- `GET /api/chat/{id}`, `POST /api/chat/{id}/messages` – customer channel.

PII: phone numbers and pincodes are masked in logs, timeline details and ops
customer fields; the street address is shown as `[address on file]` on the ops
side. The customer's own chat still shows their messages.

## Eval results (G1)

Run:

```bash
py -3 -X utf8 -m app.eval_harness --write-docs
```

Latest result on the 300 sample conversations (`docs/eval_report.md`):

- Action accuracy: **100.0%**
- Full outcome accuracy (action + date/slot, address fields, bad pincode
  rejection, no double write): **100.0%**
- Rescued (re-attempt, address fix, prepaid): **183**
- Assumed channel cost ₹0.40/conversation, LLM ₹0.00 → total **₹120.00**,
  **₹0.66 per rescued shipment** (target: under ₹10).

## Tests

```bash
py -3 -m pip install -r requirements-dev.txt
py -3 -X utf8 -m pytest -q
```

Covers TMS retries/backoff, 429 `Retry-After`, 4xx not retried, pagination,
shared rate limit, lost-response idempotency (no double reschedule), all agent
flows and languages, reminder/handoff, safety masking, brand config, eval hook
flag gating, synchronous write-back, ops takeover/reply/close, customer chat.

## Deployment

- **Docker:** `docker build -t dellivery-ndr . && docker run -p 8000:8000 -e TMS_API_KEY=... dellivery-ndr`
  (`Dockerfile` sets `HOST=0.0.0.0`, `EVAL_ENABLED=1`, port 8000).
- **Render:** `render.yaml` blueprint (web service, `python -m app.server`,
  `EVAL_ENABLED=1`; set `TMS_API_KEY` and optionally `WEBHOOK_URL` in the dashboard).
- **Procfile:** `web: python -m app.server` for other PaaS hosts.

Set `EVAL_ENABLED=1` on the public deployment so the automated test hooks respond.
`STORE_PATH` must point to a writable path on the host.

## Limitations

- Rule-based agent handles the four pilot languages and common phrasings; an
  unseen wording gets a clarify/redirect reply, not a guess.
- JSON file store is for a single instance; use a database before scaling out.
- No console authentication or user roles in this pilot.
- Voice call follow-up for non-responders is not built.
