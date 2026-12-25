"""Conversation store with JSON persistence, timeline helpers and PII masking.

Safety notes (M6)
-----------------
* The agent is rule-based and calls no third-party LLM, so no prompt ever
  leaves this process.  ``mask_pii`` is still applied to every log line,
  timeline detail and ops-visible customer field so phone numbers and
  addresses do not leak into logs or the ops board.
* The customer's own chat still shows the chat text (they are a party to the
  conversation).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid

_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?([6-9]\d{9})(?!\d)")
_PINCODE_RE = re.compile(r"\b\d{6}\b")


def mask_pii(text) -> str:
    """Mask phone numbers and 6-digit pincodes in free text."""
    if not text:
        return ""
    s = str(text)
    s = _PHONE_RE.sub("[phone]", s)
    s = _PINCODE_RE.sub("[pincode]", s)
    return s


def masked_phone(phone) -> str:
    s = re.sub(r"\D", "", str(phone or ""))
    if len(s) < 4:
        return "[phone]" if s else ""
    return "*" * (len(s) - 2) + s[-2:]


def masked_name(name) -> str:
    s = (name or "").strip()
    if not s:
        return ""
    parts = s.split()
    first = parts[0]
    if len(parts) > 1:
        return first + " " + parts[-1][:1] + "."
    return first


def mask_address(line1: str) -> str:
    return "[address on file]" if line1 else ""


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def iso_to_epoch(iso: str):
    try:
        return time.mktime(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
    except Exception:
        return None


DEFAULT_BRAND_CONFIG = {
    "tone": "friendly",
    "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
    "languages": ["en", "hinglish", "hi", "ta"],
}

VALID_TONES = {"friendly", "formal"}
VALID_ACTIONS = {"reattempt", "address_update", "prepaid", "rto"}
VALID_LANGS = {"en", "hinglish", "hi", "ta"}


class Store:
    """Thread-safe JSON-backed store.  ``path=':memory:'`` disables disk IO."""

    def __init__(self, path=None):
        self.path = path or os.environ.get("STORE_PATH", "data/store.json")
        self.lock = threading.RLock()
        self.conversations: dict[str, dict] = {}
        self.brand_config: dict[str, dict] = {}
        self._load()

    # persistence --------------------------------------------------------
    def _load(self):
        if self.path == ":memory:":
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            self.conversations = data.get("conversations", {}) or {}
            self.brand_config = data.get("brand_config", {}) or {}
        except Exception:
            pass

    def save(self):
        if self.path == ":memory:":
            return
        with self.lock:
            snapshot = {"conversations": self.conversations, "brand_config": self.brand_config}
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except Exception:
            pass

    # conversations ------------------------------------------------------
    def new_id(self):
        return "C" + uuid.uuid4().hex[:10]

    def put(self, conv):
        with self.lock:
            self.conversations[conv["id"]] = conv
        self.save()
        return conv

    def get(self, cid):
        with self.lock:
            return self.conversations.get(cid)

    def find_by_awb(self, awb):
        with self.lock:
            for c in self.conversations.values():
                if c.get("awb") == awb:
                    return c
        return None

    def all(self):
        with self.lock:
            return list(self.conversations.values())

    # brand config (G2) --------------------------------------------------
    def brand_cfg(self, brand):
        cfg = dict(DEFAULT_BRAND_CONFIG)
        cfg.update(self.brand_config.get("_default", {}))
        cfg.update(self.brand_config.get(brand or "", {}))
        cfg["allowed_actions"] = list(cfg.get("allowed_actions") or [])
        cfg["languages"] = list(cfg.get("languages") or ["en"])
        return cfg

    def set_brand_cfg(self, brand, cfg):
        clean = {}
        if "tone" in cfg and cfg["tone"] in VALID_TONES:
            clean["tone"] = cfg["tone"]
        if "allowed_actions" in cfg:
            clean["allowed_actions"] = [a for a in cfg["allowed_actions"] if a in VALID_ACTIONS]
        if "languages" in cfg:
            langs = [l for l in cfg["languages"] if l in VALID_LANGS]
            if langs:
                clean["languages"] = langs
        with self.lock:
            cur = dict(self.brand_config.get(brand, {}))
            cur.update(clean)
            self.brand_config[brand] = cur
        self.save()
        return self.brand_cfg(brand)


def add_timeline(conv, event, detail="", source="agent"):
    entry = {
        "at": now_iso(),
        "event": event,
        "detail": mask_pii(str(detail))[:300],
        "source": source,
    }
    conv.setdefault("timeline", []).append(entry)
    return entry


def add_message(conv, role, text, kind="reply"):
    msg = {
        "id": "M" + uuid.uuid4().hex[:8],
        "role": role,
        "text": text,
        "kind": kind,
        "at": now_iso(),
    }
    conv.setdefault("messages", []).append(msg)
    conv["updated_at"] = msg["at"]
    return msg
