"""HTTP server: eval hooks, ops console API, WhatsApp-style web chat,
TMS polling/webhook ingest and background reminders.

Run:  python -m app.server   (or `python app/server.py`)
"""
from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from .agent import ConversationAgent, RESCUE_ACTIONS, RESOLVED_ACTIONS
from .metrics import compute_metrics, display_status
from .store import (DEFAULT_BRAND_CONFIG, Store, VALID_ACTIONS, VALID_LANGS,
                    VALID_TONES, masked_name, masked_phone, mask_pii, now_iso)
from .tms_client import DEFAULT_BASE_URL, TMSClient, TMSClientError

logger = logging.getLogger("dellivery.server")

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

_TRUTHY = {"1", "true", "yes", "on"}


def _truthy(v):
    return str(v or "").strip().lower() in _TRUTHY


def load_config(env=None):
    env = os.environ if env is None else env
    eval_enabled = _truthy(env.get("EVAL_ENABLED", "0"))
    reminder_default = "10" if eval_enabled else "900"
    cfg = {
        "host": env.get("HOST", "127.0.0.1"),
        "port": int(env.get("PORT", "8000")),
        "store_path": env.get("STORE_PATH", "data/store.json"),
        "tms_base_url": env.get("TMS_BASE_URL", DEFAULT_BASE_URL),
        "tms_api_key": env.get("TMS_API_KEY", ""),
        "eval_enabled": eval_enabled,
        "reminder_delay": float(env.get("REMINDER_DELAY_SECONDS", reminder_default)),
        "channel_cost": float(env.get("CHANNEL_COST_INR", "0.40")),
        "llm_cost": float(env.get("LLM_COST_INR", "0.0")),
        "poll_enabled": _truthy(env.get("POLL_ENABLED", "1")) if env.get("TMS_API_KEY") else False,
        "poll_interval": float(env.get("POLL_INTERVAL_SECONDS", "120")),
        "poll_max_pages": int(env.get("POLL_MAX_PAGES", "10")),
        "webhook_url": env.get("WEBHOOK_URL", ""),
        "start_threads": _truthy(env.get("START_THREADS", "1")),
    }
    return cfg


class RouteError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class Runtime:
    def __init__(self, cfg=None):
        self.cfg = cfg or load_config()
        self.store = Store(self.cfg["store_path"])
        self.lock = threading.RLock()
        self.clients: dict[str, TMSClient] = {}
        self.poll_cursor = 1
        self.agent = ConversationAgent(
            self.store,
            self.get_client,
            reminder_delay=self.cfg["reminder_delay"],
            channel_cost=self.cfg["channel_cost"],
            llm_cost=self.cfg["llm_cost"],
        )
        self._stop = threading.Event()
        self._threads = []

    # -- TMS clients --------------------------------------------------------
    def make_client(self, api_key):
        return TMSClient(base_url=self.cfg["tms_base_url"], api_key=api_key or self.cfg["tms_api_key"])

    def get_client(self, api_key=""):
        key = api_key or self.cfg["tms_api_key"]
        cache_key = f"{self.cfg['tms_base_url']}|{key}"
        with self.lock:
            client = self.clients.get(cache_key)
            if client is None:
                client = self.make_client(key)
                self.clients[cache_key] = client
            return client

    # -- eval hooks (M3/test contract) --------------------------------------
    def eval_start_conversation(self, awb, tms_api_key):
        if not awb or not tms_api_key:
            raise RouteError(400, "BAD_REQUEST", "awb and tms_api_key are required")
        with self.lock:
            existing = self.store.find_by_awb(awb)
            if existing is not None:
                greeting = next((m["text"] for m in existing.get("messages", []) if m.get("kind") == "greeting"),
                                existing.get("messages", [{}])[0].get("text", ""))
                return {"conversation_id": existing["id"], "messages": [{"text": greeting}]}
        client = self.get_client(tms_api_key)
        try:
            ndr = client.get_ndr_for_awb(awb)
        except TMSClientError as e:
            raise RouteError(502, e.code or "TMS_ERROR", f"TMS read failed: {e.message}")
        if not ndr:
            raise RouteError(404, "NDR_NOT_FOUND", f"no NDR found for AWB {awb}")
        with self.lock:
            existing = self.store.find_by_awb(awb)
            if existing is not None:
                greeting = next((m["text"] for m in existing.get("messages", []) if m.get("kind") == "greeting"), "")
                return {"conversation_id": existing["id"], "messages": [{"text": greeting}]}
            conv = self.agent.start_conversation(ndr, tms_api_key=tms_api_key, via="eval")
            greeting = next((m["text"] for m in conv["messages"] if m.get("kind") == "greeting"), "")
        return {"conversation_id": conv["id"], "messages": [{"text": greeting}]}

    def eval_message(self, cid, text):
        if not isinstance(text, str):
            raise RouteError(400, "BAD_REQUEST", "text is required")
        with self.lock:
            conv = self.store.get(cid)
            if conv is None:
                raise RouteError(404, "NOT_FOUND", "conversation not found")
            replies = self.agent.handle_message(conv, text)
        return {"messages": [{"text": r} for r in replies]}

    # -- customer channel ---------------------------------------------------
    def chat_message(self, cid, text):
        if not isinstance(text, str) or not text.strip():
            raise RouteError(400, "BAD_REQUEST", "text is required")
        with self.lock:
            conv = self.store.get(cid)
            if conv is None:
                raise RouteError(404, "NOT_FOUND", "conversation not found")
            replies = self.agent.handle_message(conv, text)
        return {"messages": [{"text": r} for r in replies]}

    # -- ops actions --------------------------------------------------------
    def _conv_or_404(self, cid):
        conv = self.store.get(cid)
        if conv is None:
            raise RouteError(404, "NOT_FOUND", "conversation not found")
        return conv

    def takeover(self, cid, by="ops"):
        with self.lock:
            conv = self._conv_or_404(cid)
            self.agent.takeover(conv, by=by)
            return conv

    def release(self, cid):
        with self.lock:
            conv = self._conv_or_404(cid)
            self.agent.release(conv)
            return conv

    def ops_reply(self, cid, text):
        if not isinstance(text, str) or not text.strip():
            raise RouteError(400, "BAD_REQUEST", "text is required")
        with self.lock:
            conv = self._conv_or_404(cid)
            self.agent.ops_reply(conv, text)
            return conv

    def ops_close(self, cid, reason=""):
        with self.lock:
            conv = self._conv_or_404(cid)
            self.agent.ops_close(conv, reason=reason)
            return conv

    # -- ingest: poll + webhook --------------------------------------------
    def poll_once(self):
        key = self.cfg.get("tms_api_key")
        if not key:
            raise RouteError(400, "NO_TMS_KEY", "TMS_API_KEY is not configured on the server")
        client = self.get_client(key)
        fetched = created = pages = 0
        page = self.poll_cursor
        while pages < self.cfg["poll_max_pages"]:
            try:
                body = client.list_ndr_page(status="open", page=page, per_page=50)
            except TMSClientError as e:
                logger.warning("poll_failed page=%s code=%s", page, e.code)
                break
            rows = body.get("data") or []
            fetched += len(rows)
            with self.lock:
                for row in rows:
                    awb = row.get("awb")
                    if not awb or self.store.find_by_awb(awb):
                        continue
                    self.agent.start_conversation(row, tms_api_key=key, via="poll")
                    created += 1
            pages += 1
            nxt = body.get("next_page")
            if not nxt or not rows:
                self.poll_cursor = 1
                break
            page = nxt
            self.poll_cursor = page
        else:
            self.poll_cursor = page
        if fetched or created:
            logger.info("poll_cycle fetched=%s created=%s pages=%s", fetched, created, pages)
        return {"fetched": fetched, "created": created, "pages": pages, "next_cursor": self.poll_cursor}

    def handle_webhook(self, payload):
        if not isinstance(payload, dict):
            raise RouteError(400, "BAD_REQUEST", "JSON object expected")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        ndr = payload.get("ndr") if isinstance(payload.get("ndr"), dict) else data.get("ndr") if isinstance(data.get("ndr"), dict) else None
        awb = payload.get("awb") or data.get("awb") or (ndr or {}).get("awb")
        if not awb:
            raise RouteError(400, "BAD_REQUEST", "awb missing in webhook payload")
        with self.lock:
            existing = self.store.find_by_awb(awb)
            if existing is not None:
                return {"ok": True, "duplicate": True, "conversation_id": existing["id"]}
        key = self.cfg.get("tms_api_key") or (payload.get("tms_api_key") if isinstance(payload.get("tms_api_key"), str) else "")
        if ndr is None:
            if not key:
                raise RouteError(400, "NO_TMS_KEY", "TMS_API_KEY not configured and payload has no NDR object")
            try:
                ndr = self.get_client(key).get_ndr_for_awb(awb)
            except TMSClientError as e:
                raise RouteError(502, e.code, e.message)
            if not ndr:
                raise RouteError(404, "NDR_NOT_FOUND", f"no NDR for AWB {awb}")
        with self.lock:
            existing = self.store.find_by_awb(awb)
            if existing is not None:
                return {"ok": True, "duplicate": True, "conversation_id": existing["id"]}
            conv = self.agent.start_conversation(ndr, tms_api_key=key, via="webhook")
        return {"ok": True, "conversation_id": conv["id"]}

    # -- serialization ------------------------------------------------------
    def conv_summary(self, c):
        msgs = c.get("messages") or []
        last = msgs[-1] if msgs else {}
        outcome = c.get("outcome") or {}
        return {
            "id": c.get("id"),
            "awb": c.get("awb"),
            "brand": c.get("brand"),
            "reason_code": c.get("reason_code"),
            "lang": c.get("lang"),
            "status": display_status(c),
            "state": c.get("state"),
            "takeover": bool(c.get("takeover")),
            "takeover_by": c.get("takeover_by"),
            "reminder_sent": bool(c.get("reminder_sent")),
            "escalated": bool(c.get("escalated")),
            "item_name": c.get("item_name"),
            "created_at": c.get("created_at"),
            "updated_at": c.get("updated_at"),
            "resolved_at": c.get("resolved_at"),
            "last_intent": c.get("last_intent"),
            "outcome_action": outcome.get("action"),
            "outcome": {
                k: outcome.get(k)
                for k in ("action", "date", "slot", "day_offset", "pincode", "landmark", "tms_status",
                          "payment_link", "status", "at")
                if k in outcome
            },
            "customer": {
                "name": masked_name((c.get("customer") or {}).get("name")),
                "phone": masked_phone((c.get("customer") or {}).get("phone")),
                "city": c.get("city"),
            },
            "last_message": {
                "role": last.get("role"),
                "text": mask_pii(last.get("text", ""))[:140],
                "at": last.get("at"),
            },
            "message_count": len(msgs),
        }

    def conv_detail(self, c, fetch_tms=True):
        detail = self.conv_summary(c)
        detail["messages"] = [
            {"id": m.get("id"), "role": m.get("role"), "text": m.get("text"),
             "kind": m.get("kind"), "at": m.get("at")}
            for m in (c.get("messages") or [])
        ]
        detail["timeline"] = c.get("timeline") or []
        pending = c.get("pending")
        if pending:
            pending = dict(pending)
            if pending.get("line1"):
                pending["line1"] = "[address on file]"
            detail["pending"] = pending
        else:
            detail["pending"] = None
        outcome = dict(c.get("outcome") or {})
        if outcome.get("line1"):
            outcome["line1"] = "[address on file]"
        detail["outcome"] = outcome or None
        detail["attempts"] = c.get("attempts") or []
        detail["reminder_due_at"] = c.get("reminder_due_at")
        detail["address_on_file"] = {
            "line1": "[address on file]",
            "city": (c.get("address") or {}).get("city"),
            "pincode": (c.get("address") or {}).get("pincode"),
        }
        if fetch_tms and c.get("awb"):
            try:
                ship = self.get_client(c.get("tms_api_key") or "").get_shipment(c["awb"], retries=1)
                ship = dict(ship)
                addr = dict(ship.get("address") or {})
                if addr.get("line1"):
                    addr["line1"] = "[address on file]"
                ship["address"] = addr
                detail["tms_shipment"] = ship
            except Exception as e:
                detail["tms_shipment"] = None
                detail["tms_error"] = mask_pii(str(e))[:200]
        return detail

    def shipment_timeline(self, awb):
        conv = self.store.find_by_awb(awb)
        local = []
        if conv:
            for e in conv.get("timeline", []):
                local.append({"at": e.get("at"), "event": e.get("event"), "detail": e.get("detail", ""),
                              "source": "ops" if str(e.get("event", "")).startswith("ops") else "agent"})
        tms_events = []
        tms_error = None
        key = (conv or {}).get("tms_api_key") or self.cfg.get("tms_api_key")
        if key:
            try:
                ship = self.get_client(key).get_shipment(awb, retries=1)
                for e in ship.get("timeline") or []:
                    tms_events.append({"at": e.get("at"), "event": f"tms:{e.get('event')}",
                                       "detail": mask_pii(e.get("detail") or ""), "source": "tms"})
            except Exception as e:
                tms_error = mask_pii(str(e))[:200]
        merged = sorted(local + tms_events, key=lambda x: x.get("at") or "")
        out = {"awb": awb, "conversation_id": (conv or {}).get("id"), "timeline": merged}
        if tms_error:
            out["tms_error"] = tms_error
        return out

    # -- background threads -------------------------------------------------
    def _reminder_loop(self):
        while not self._stop.is_set():
            try:
                with self.lock:
                    self.agent.reminder_tick()
            except Exception:
                logger.exception("reminder_loop_error")
            self._stop.wait(1.0)

    def _poll_loop(self):
        first = True
        while not self._stop.is_set():
            if not first:
                self._stop.wait(self.cfg["poll_interval"])
            first = False
            if self._stop.is_set():
                break
            try:
                self.poll_once()
            except RouteError:
                break
            except Exception:
                logger.exception("poll_loop_error")

    def _register_webhook(self):
        url = self.cfg.get("webhook_url")
        key = self.cfg.get("tms_api_key")
        if not (url and key):
            return
        try:
            self.get_client(key).register_webhook(url)
            logger.info("webhook_registered")
        except Exception as e:
            logger.warning("webhook_register_failed %s", mask_pii(str(e))[:120])

    def start_background(self):
        if not self.cfg.get("eval_enabled") and self.cfg.get("start_threads", True):
            self._register_webhook()
        t1 = threading.Thread(target=self._reminder_loop, name="reminder-loop", daemon=True)
        t1.start()
        self._threads.append(t1)
        if self.cfg.get("poll_enabled") and self.cfg.get("tms_api_key"):
            t2 = threading.Thread(target=self._poll_loop, name="tms-poller", daemon=True)
            t2.start()
            self._threads.append(t2)

    def stop_background(self):
        self._stop.set()
        for t in self._threads:
            t.join(timeout=2.0)


# ---------------------------------------------------------------------------
# HTTP layer
# ---------------------------------------------------------------------------

def _content_type_for_static(filename):
    guessed, _ = mimetypes.guess_type(filename)
    if guessed:
        if guessed.startswith("text/") or guessed in ("application/javascript", "application/json"):
            return guessed + ("; charset=utf-8" if "charset" not in guessed else "")
        return guessed
    return "application/octet-stream"


class AppHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, runtime: Runtime):
        super().__init__(addr, Handler)
        self.runtime = runtime


class Handler(BaseHTTPRequestHandler):
    server_version = "DelliveryNDR/1.0"
    protocol_version = "HTTP/1.1"

    # -- helpers ------------------------------------------------------------
    @property
    def rt(self) -> Runtime:
        return self.server.runtime

    def log_message(self, fmt, *args):
        logger.debug("http %s", mask_pii(fmt % args))

    def _send_bytes(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _error(self, status, code, message):
        self._json(status, {"error": {"code": code, "message": message}})

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 1_000_000:
            raise RouteError(413, "TOO_LARGE", "request body too large")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise RouteError(400, "BAD_JSON", "invalid JSON body")
        return data if isinstance(data, dict) else {}

    def _static(self, rel):
        rel = rel.lstrip("/")
        safe = os.path.normpath(os.path.join(STATIC_DIR, rel))
        if not safe.startswith(os.path.normpath(STATIC_DIR)) or not os.path.isfile(safe):
            self._error(404, "NOT_FOUND", "file not found")
            return
        with open(safe, "rb") as f:
            body = f.read()
        self._send_bytes(200, body, _content_type_for_static(safe))

    # -- verbs --------------------------------------------------------------
    def do_OPTIONS(self):
        self._send_bytes(204, b"", "text/plain")

    def do_HEAD(self):
        self._dispatch("GET")

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def _dispatch(self, method):
        parts = urlsplit(self.path)
        path = parts.path
        query = parse_qs(parts.query)
        rt = self.rt
        try:
            if method == "GET":
                if path in ("/", "/index.html"):
                    return self._static("index.html")
                if path in ("/chat", "/chat/"):
                    return self._static("chat.html")
                if path.startswith("/static/"):
                    return self._static(path[len("/static/"):])
                if path == "/healthz":
                    return self._json(200, {"ok": True, "time": now_iso(),
                                            "eval_enabled": rt.cfg["eval_enabled"]})
                if path == "/favicon.ico":
                    return self._send_bytes(204, b"", "image/x-icon")
                if path == "/api/metrics":
                    convs = rt.store.all()
                    return self._json(200, compute_metrics(convs, rt.cfg["channel_cost"], rt.cfg["llm_cost"]))
                if path == "/api/conversations":
                    return self._json(200, self._list_conversations(query))
                m = re.fullmatch(r"/api/conversations/([^/]+)", path)
                if m:
                    with rt.lock:
                        conv = rt._conv_or_404(unquote(m.group(1)))
                        return self._json(200, rt.conv_detail(conv))
                m = re.fullmatch(r"/api/shipments/([^/]+)/timeline", path)
                if m:
                    return self._json(200, rt.shipment_timeline(unquote(m.group(1))))
                if path == "/api/brands":
                    return self._json(200, self._brands_payload())
                m = re.fullmatch(r"/api/brands/(.+)", path)
                if m:
                    brand = unquote(m.group(1))
                    return self._json(200, {"brand": brand, "config": rt.store.brand_cfg(brand)})
                m = re.fullmatch(r"/api/chat/([^/]+)", path)
                if m:
                    return self._json(200, self._chat_view(unquote(m.group(1))))
                if rt.cfg["eval_enabled"]:
                    m = re.fullmatch(r"/api/eval/conversations/([^/]+)", path)
                    if m:
                        with rt.lock:
                            conv = rt._conv_or_404(unquote(m.group(1)))
                            return self._json(200, {
                                "conversation_id": conv["id"],
                                "status": display_status(conv),
                                "outcome": rt.conv_summary(conv)["outcome"],
                                "last_intent": conv.get("last_intent"),
                                "messages": [{"role": x["role"], "text": x["text"], "kind": x.get("kind")}
                                             for x in conv.get("messages", [])],
                            })
                self._error(404, "NOT_FOUND", "route not found")
                return

            if method == "POST":
                body = self._read_json()
                # --- test hooks (flag-gated) --------------------------------
                if path == "/api/eval/conversations":
                    if not rt.cfg["eval_enabled"]:
                        return self._error(404, "NOT_FOUND", "eval hooks disabled (set EVAL_ENABLED=1)")
                    payload = rt.eval_start_conversation(body.get("awb"), body.get("tms_api_key"))
                    return self._json(200, payload)
                m = re.fullmatch(r"/api/eval/conversations/([^/]+)/messages", path)
                if m:
                    if not rt.cfg["eval_enabled"]:
                        return self._error(404, "NOT_FOUND", "eval hooks disabled (set EVAL_ENABLED=1)")
                    payload = rt.eval_message(unquote(m.group(1)), body.get("text"))
                    return self._json(200, payload)
                # --- customer chat ------------------------------------------
                m = re.fullmatch(r"/api/chat/([^/]+)/messages", path)
                if m:
                    return self._json(200, rt.chat_message(unquote(m.group(1)), body.get("text")))
                # --- ops actions --------------------------------------------
                m = re.fullmatch(r"/api/conversations/([^/]+)/takeover", path)
                if m:
                    with rt.lock:
                        conv = rt.takeover(unquote(m.group(1)), by=body.get("by") or "ops")
                        return self._json(200, rt.conv_detail(conv, fetch_tms=False))
                m = re.fullmatch(r"/api/conversations/([^/]+)/release", path)
                if m:
                    with rt.lock:
                        conv = rt.release(unquote(m.group(1)))
                        return self._json(200, rt.conv_detail(conv, fetch_tms=False))
                m = re.fullmatch(r"/api/conversations/([^/]+)/reply", path)
                if m:
                    with rt.lock:
                        conv = rt.ops_reply(unquote(m.group(1)), body.get("text"))
                        return self._json(200, rt.conv_detail(conv, fetch_tms=False))
                m = re.fullmatch(r"/api/conversations/([^/]+)/close", path)
                if m:
                    with rt.lock:
                        conv = rt.ops_close(unquote(m.group(1)), reason=body.get("reason") or "")
                        return self._json(200, rt.conv_detail(conv, fetch_tms=False))
                # --- ingest / admin -----------------------------------------
                if path == "/api/webhooks/ndr":
                    return self._json(200, rt.handle_webhook(body))
                if path == "/api/admin/poll":
                    return self._json(200, rt.poll_once())
                if path == "/api/admin/reminders/tick":
                    with rt.lock:
                        sent = rt.agent.reminder_tick()
                    return self._json(200, {"sent": sent})
                if path == "/api/admin/send_reminder":
                    cid = body.get("conversation_id")
                    now = body.get("now")
                    with rt.lock:
                        conv = rt._conv_or_404(cid)
                        if body.get("force"):
                            conv["reminder_sent"] = False
                            conv["reminder_due_at"] = time.time() - 1
                        text = rt.agent.maybe_send_reminder(conv, now=now)
                        if text is not None:
                            rt.store.put(conv)
                    return self._json(200, {"sent": text is not None})
                self._error(404, "NOT_FOUND", "route not found")
                return

            if method == "PUT":
                body = self._read_json()
                m = re.fullmatch(r"/api/brands/(.+)", path)
                if m:
                    brand = unquote(m.group(1))
                    if "tone" in body and body["tone"] not in VALID_TONES:
                        raise RouteError(400, "BAD_CONFIG", f"tone must be one of {sorted(VALID_TONES)}")
                    if "allowed_actions" in body:
                        if not isinstance(body["allowed_actions"], list) or any(a not in VALID_ACTIONS for a in body["allowed_actions"]):
                            raise RouteError(400, "BAD_CONFIG", f"allowed_actions must be a list from {sorted(VALID_ACTIONS)}")
                    if "languages" in body:
                        if not isinstance(body["languages"], list) or not body["languages"] or any(l not in VALID_LANGS for l in body["languages"]):
                            raise RouteError(400, "BAD_CONFIG", f"languages must be a non-empty list from {sorted(VALID_LANGS)}")
                    cfg = rt.store.set_brand_cfg(brand, body)
                    return self._json(200, {"brand": brand, "config": cfg})
                self._error(404, "NOT_FOUND", "route not found")
                return

            self._error(405, "METHOD_NOT_ALLOWED", "method not allowed")
        except RouteError as e:
            self._error(e.status, e.code, e.message)
        except Exception:
            logger.error("unhandled_error %s %s\n%s", method, mask_pii(path), traceback.format_exc())
            self._error(500, "INTERNAL", "internal server error")

    # -- view helpers -------------------------------------------------------
    def _list_conversations(self, query):
        rt = self.rt
        convs = rt.store.all()

        def q1(name, default=""):
            vals = query.get(name)
            return vals[0] if vals else default

        status = q1("status")
        outcome = q1("outcome")
        reason = q1("reason")
        lang = q1("lang")
        brand = q1("brand")
        takeover = q1("takeover")
        search = q1("q").strip().lower()
        limit = int(q1("limit", "500") or 500)

        out = []
        for c in convs:
            summary = rt.conv_summary(c)
            if status and summary["status"] != status:
                continue
            if outcome:
                if outcome in ("none", ""):
                    continue
                if summary["outcome_action"] != outcome and summary["last_intent"] != outcome \
                        and (outcome == "no_reply" and summary["outcome_action"] != "no_reply"):
                    continue
            if reason and c.get("reason_code") != reason:
                continue
            if lang and c.get("lang") != lang:
                continue
            if brand and c.get("brand") != brand:
                continue
            if takeover:
                want = _truthy(takeover)
                if bool(c.get("takeover")) != want:
                    continue
            if search:
                hay = " ".join([str(c.get("awb", "")), str(c.get("brand", "")), str(c.get("id", "")),
                                str(c.get("reason_code", "")), str(summary["customer"]["name"]),
                                str(c.get("city", ""))]).lower()
                if search not in hay:
                    continue
            out.append(summary)
        out.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
        return {"conversations": out[:limit], "total": len(out)}

    def _brands_payload(self):
        rt = self.rt
        brands = set(rt.store.brand_config.keys())
        for c in rt.store.all():
            if c.get("brand"):
                brands.add(c["brand"])
        brands.discard("_default")
        return {
            "default": rst_default(rt),
            "brands": sorted(brands),
            "configs": {b: rt.store.brand_cfg(b) for b in sorted(brands)},
        }

    def _chat_view(self, cid):
        rt = self.rt
        with rt.lock:
            conv = rt._conv_or_404(cid)
            msgs = []
            for m in conv.get("messages", []):
                role = "customer" if m.get("role") == "customer" else "agent"
                msgs.append({"id": m.get("id"), "role": role, "sender": m.get("role"),
                             "text": m.get("text"), "kind": m.get("kind"), "at": m.get("at")})
            closed = conv.get("state") in ("opted_out", "closed", "done") or conv.get("status") in ("closed",)
            return {
                "id": conv["id"],
                "awb": conv["awb"],
                "brand": conv.get("brand"),
                "lang": conv.get("lang"),
                "status": display_status(conv),
                "closed": bool(closed),
                "takeover": bool(conv.get("takeover")),
                "messages": msgs,
            }


def rst_default(rt):
    cfg = dict(DEFAULT_BRAND_CONFIG)
    cfg.update(rt.store.brand_config.get("_default", {}))
    return cfg


def create_server(runtime: Runtime, host=None, port=None):
    host = runtime.cfg["host"] if host is None else host
    port = runtime.cfg["port"] if port is None else port
    srv = AppHTTPServer((host, port), runtime)
    return srv


def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = load_config()
    rt = Runtime(cfg)
    srv = create_server(rt)
    if cfg.get("start_threads", True):
        rt.start_background()
    host, port = srv.server_address[0], srv.server_address[1]
    logger.info("listening on http://%s:%s eval_enabled=%s reminder_delay=%ss",
                host, port, cfg["eval_enabled"], cfg["reminder_delay"])
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        rt.stop_background()
        srv.server_close()


if __name__ == "__main__":
    main()
