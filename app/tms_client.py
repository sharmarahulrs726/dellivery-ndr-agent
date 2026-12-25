"""TMS client (M2): retries with backoff, client-side rate limiting,
pagination, and idempotent write-backs.

Key design points
-----------------
* Retries: 5xx / 429 / network errors (including a lost response to a write)
  are retried with exponential backoff + jitter.  ``Retry-After`` on 429 is
  honoured.  Other 4xx validation errors are raised as ``TMSClientError``.
* Rate limit: token bucket mirroring the TMS limit (30 req/min/key).  Buckets
  are shared per (base_url, api_key) across client instances, so many
  conversations for the same key do not exceed the TMS quota.
* Idempotency: callers supply a deterministic ``Idempotency-Key`` for a
  logical write (hash of awb + action + canonical payload).  The same key is
  reused for every retry, so a write whose response was lost is safely
  retried and the TMS dedupes it -- no double reschedule.
* Testability: ``_transport`` and ``_sleep`` can be injected.  The default
  transport uses urllib; tests inject an in-memory fake that can drop
  responses after applying a write.
"""
from __future__ import annotations

import hashlib
import json
import random
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

DEFAULT_BASE_URL = "https://d2fx6o52qv8n2b.cloudfront.net"


class TMSClientError(Exception):
    def __init__(self, status, code, message, body=None):
        super().__init__(f"TMS {status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.body = body or {}


class TransportHTTPError(Exception):
    """Raised by a transport for a non-2xx HTTP response."""

    def __init__(self, status, payload, headers=None):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.payload = payload or {}
        self.headers = headers or {}


def deterministic_key(awb: str, action: str, payload: dict) -> str:
    """Stable idempotency key for one logical write on one shipment."""
    canon = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    h = hashlib.sha256(f"{awb}|{action}|{canon}".encode()).hexdigest()
    return f"{action}-{h[:24]}"


class TokenBucket:
    def __init__(self, rate_per_min: int = 30, capacity: float | None = None):
        self.rate = rate_per_min / 60.0
        self.capacity = capacity if capacity is not None else float(max(1, min(rate_per_min, 30)))
        self.tokens = self.capacity
        self.updated = time.monotonic()
        self.lock = threading.Lock()

    def acquire(self):
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                wait = (1 - self.tokens) / self.rate
            time.sleep(min(max(wait, 0.01), 5.0))


_BUCKETS: dict[tuple, TokenBucket] = {}
_BUCKETS_LOCK = threading.Lock()


def shared_bucket(base_url: str, api_key: str, rate_per_min: int) -> TokenBucket:
    key = (base_url, api_key, rate_per_min)
    with _BUCKETS_LOCK:
        b = _BUCKETS.get(key)
        if b is None:
            b = TokenBucket(rate_per_min)
            _BUCKETS[key] = b
        return b


def _default_transport(method, url, headers, data, timeout):
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if not raw:
                return {}
            try:
                return json.loads(raw)
            except Exception:
                return {"raw": raw.decode(errors="ignore")[:200]}
    except urllib.error.HTTPError as e:
        raw = e.read() or b"{}"
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {"error": {"code": "UNPARSEABLE", "message": raw.decode(errors="ignore")[:200]}}
        headers_out = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
        raise TransportHTTPError(e.code, payload, headers_out)


class TMSClient:
    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        api_key: str = "",
        rate_per_min: int = 30,
        max_retries: int = 5,
        timeout: float = 15.0,
        _transport=None,
        _sleep=None,
        shared_bucket_enabled: bool = True,
    ):
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.api_key = api_key
        self.rate_per_min = rate_per_min
        self.max_retries = max_retries
        self.timeout = timeout
        self._transport = _transport or _default_transport
        self._sleep = _sleep or time.sleep
        self._bucket = (
            shared_bucket(self.base_url, self.api_key, rate_per_min)
            if shared_bucket_enabled
            else TokenBucket(rate_per_min)
        )
        self._pin_cache: dict[str, dict] = {}
        self._pin_lock = threading.Lock()
        self.stats = {"requests": 0, "retries": 0, "rate_limited": 0}

    # -- core request -----------------------------------------------------
    def request(self, method, path, body=None, idempotency_key=None, retries=None):
        retries = self.max_retries if retries is None else retries
        url = self.base_url + path
        last_exc = None
        for attempt in range(retries + 1):
            self._bucket.acquire()
            data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            if idempotency_key:
                headers["Idempotency-Key"] = idempotency_key
            self.stats["requests"] += 1
            try:
                return self._transport(method, url, headers, data, self.timeout)
            except TransportHTTPError as e:
                payload = e.payload if isinstance(e.payload, dict) else {}
                err = payload.get("error", {}) if isinstance(payload.get("error"), dict) else {}
                code = err.get("code", "HTTP")
                msg = err.get("message", str(payload)[:200])
                if e.status == 429 and attempt < retries:
                    self.stats["rate_limited"] += 1
                    self.stats["retries"] += 1
                    self._sleep_backoff(attempt, e.headers.get("retry-after"))
                    continue
                if e.status >= 500 and attempt < retries:
                    self.stats["retries"] += 1
                    self._sleep_backoff(attempt, None)
                    continue
                raise TMSClientError(e.status, code, msg, payload)
            except Exception as e:  # network error, timeout or lost response
                last_exc = e
                if attempt < retries:
                    self.stats["retries"] += 1
                    self._sleep_backoff(attempt, None)
                    continue
                raise TMSClientError(0, "NETWORK", str(e))
        raise TMSClientError(0, "NETWORK", str(last_exc))

    def _sleep_backoff(self, attempt, retry_after):
        if retry_after:
            try:
                # Honour Retry-After, but clamp so a single request cannot hang.
                self._sleep(min(max(float(retry_after), 0.05), 20.0))
                return
            except (TypeError, ValueError):
                pass
        delay = min(0.25 * (2 ** attempt), 3.0) + random.uniform(0, 0.15)
        self._sleep(delay)

    # -- reads --------------------------------------------------------------
    def get_shipment(self, awb, retries=None):
        return self.request("GET", f"/v1/shipments/{awb}", retries=retries)

    def get_ndr_for_awb(self, awb, retries=None):
        """Return the NDR record for an AWB (data[0]) or None."""
        body = self.request("GET", f"/v1/ndr?awb={awb}", retries=retries)
        data = body.get("data") or []
        return data[0] if data else None

    def list_ndr_page(self, status="open", page=1, per_page=50, retries=None):
        return self.request("GET", f"/v1/ndr?status={status}&page={page}&per_page={per_page}", retries=retries)

    def iter_all_ndr(self, status="open", per_page=50, limit=None, start_page=1):
        """Yield every NDR row, following ``next_page`` until it is null."""
        page, seen = start_page, 0
        while True:
            body = self.list_ndr_page(status=status, page=page, per_page=per_page)
            rows = body.get("data") or []
            for row in rows:
                yield row
                seen += 1
                if limit and seen >= limit:
                    return
            nxt = body.get("next_page")
            if not nxt or not rows:
                return
            page = nxt

    def check_pincode(self, pincode, use_cache=True):
        """Bonus: pincode serviceability (also used before address writes)."""
        pincode = str(pincode)
        if use_cache:
            with self._pin_lock:
                if pincode in self._pin_cache:
                    return dict(self._pin_cache[pincode])
        try:
            res = self.request("GET", f"/v1/pincodes/{pincode}", retries=2)
        except TMSClientError:
            res = {
                "pincode": pincode,
                "valid": len(pincode) == 6 and pincode.isdigit(),
                "serviceable": len(pincode) == 6 and pincode.isdigit(),
            }
        if use_cache:
            with self._pin_lock:
                self._pin_cache[pincode] = dict(res)
        return res

    # -- writes (all idempotent via deterministic key) --------------------
    def schedule_reattempt(self, awb, date, slot, note, idempotency_key):
        return self.request(
            "POST", f"/v1/shipments/{awb}/reattempt",
            {"date": date, "slot": slot, "note": (note or "")[:500]},
            idempotency_key=idempotency_key,
        )

    def update_address(self, awb, line1, landmark, city, pincode, idempotency_key):
        return self.request(
            "POST", f"/v1/shipments/{awb}/address",
            {"line1": line1, "landmark": landmark or "", "city": city or "", "pincode": pincode},
            idempotency_key=idempotency_key,
        )

    def set_prepaid(self, awb, idempotency_key):
        return self.request(
            "POST", f"/v1/shipments/{awb}/payment-mode",
            {"mode": "prepaid"}, idempotency_key=idempotency_key,
        )

    def confirm_rto(self, awb, reason, idempotency_key):
        return self.request(
            "POST", f"/v1/shipments/{awb}/rto",
            {"reason": (reason or "customer confirmed return")[:500]},
            idempotency_key=idempotency_key,
        )

    def opt_out(self, awb, idempotency_key):
        return self.request(
            "POST", f"/v1/shipments/{awb}/opt-out", {}, idempotency_key=idempotency_key,
        )

    def register_webhook(self, url):
        return self.request("POST", "/v1/webhooks", {"url": url})
