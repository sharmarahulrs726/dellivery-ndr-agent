"""In-memory fake TMS transport for tests and the offline eval harness.

It mirrors the sandbox contract: same endpoints, validation rules, timeline
events and Idempotency-Key dedupe.  Failure injection can return 500/429 or
simulate "write applied, response lost" so retry + idempotency logic is
exercised through the real TMSClient retry loop.
"""
from __future__ import annotations

import copy
import datetime
import json
from urllib.parse import parse_qs, urlsplit

from .tms_client import TransportHTTPError

DEFAULT_SERVICEABLE = {
    "560038", "226010", "411021", "400021", "110016", "600020", "500032",
    "641012", "800012", "400013", "110033", "400012", "110014", "560001",
    "560002", "110001", "400001", "600001", "500001", "700001", "700012",
}

SLOTS = ("morning", "afternoon", "evening")


class FakeTMS:
    def __init__(self, today: datetime.date | None = None, serviceable=None, now_iso_fn=None):
        self.today = today or datetime.date.today()
        self.serviceable = set(DEFAULT_SERVICEABLE)
        if serviceable:
            self.serviceable |= set(serviceable)
        self.shipments: dict[str, dict] = {}
        self.ndrs: dict[str, dict] = {}
        self.idempotency: dict[str, tuple] = {}
        self.fail_rules: list[dict] = []
        self.calls: list[tuple] = []
        self.write_calls: list[dict] = []
        self.applied_writes: list[dict] = []
        self.now_iso_fn = now_iso_fn or (
            lambda: datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"))

    # -- seeding ----------------------------------------------------------
    def register_ndr(self, ndr: dict):
        ndr = copy.deepcopy(ndr)
        awb = ndr["awb"]
        self.ndrs[awb] = ndr
        address = dict(ndr.get("address") or {})
        self.shipments[awb] = {
            "awb": awb,
            "brand": ndr.get("brand"),
            "status": "NDR",
            "payment_mode": ndr.get("payment_mode") or "COD",
            "cod_amount": ndr.get("cod_amount"),
            "address": {
                "line1": address.get("line1") or "",
                "landmark": address.get("landmark"),
                "city": address.get("city") or "",
                "pincode": str(address.get("pincode") or ""),
            },
            "next_attempt": None,
            "payment_link": None,
            "opted_out": False,
            "timeline": [{
                "at": ndr.get("attempted_at") or self.now_iso_fn(),
                "event": "DELIVERY_FAILED",
                "detail": ndr.get("reason_code") or "",
            }],
        }
        return ndr

    def inject(self, rule: dict):
        """Rule keys: method, path_contains, status (for error), headers,
        lose_after_write (bool), times (default 1)."""
        rule = dict(rule)
        rule.setdefault("times", 1)
        self.fail_rules.append(rule)

    # -- transport --------------------------------------------------------
    def transport(self, method, url, headers, data, timeout):
        parts = urlsplit(url)
        path = parts.path
        query = parse_qs(parts.query)
        body = json.loads(data.decode()) if data else None
        key = None
        for k, v in (headers or {}).items():
            if k.lower() == "idempotency-key":
                key = v
        self.calls.append((method, path + ("?" + parts.query if parts.query else "")))

        # failure rules
        for rule in list(self.fail_rules):
            if rule.get("method") and rule["method"] != method:
                continue
            if rule.get("path_contains") and rule["path_contains"] not in path:
                continue
            if rule["times"] <= 0:
                continue
            rule["times"] -= 1
            if rule.get("lose_after_write"):
                try:
                    self._handle(method, path, query, body, key)
                except TransportHTTPError:
                    pass
                raise ConnectionResetError("connection reset: response lost after write")
            status = rule.get("status", 500)
            payload = {"error": {"code": rule.get("code", "INTERNAL" if status >= 500 else "ERROR"),
                                 "message": rule.get("message", "simulated failure")}}
            raise TransportHTTPError(status, payload, rule.get("headers") or {})

        return self._handle(method, path, query, body, key)

    # -- routing ----------------------------------------------------------
    def _handle(self, method, path, query, body, key):
        # idempotent replay for writes
        if method == "POST" and key:
            existing = self.idempotency.get(key)
            if existing:
                emethod, epath, _ebody, eresp = existing
                if emethod == method and epath == path:
                    self.write_calls.append({"method": method, "path": path, "key": key, "replay": True, "body": body})
                    return copy.deepcopy(eresp)
                raise TransportHTTPError(409, {"error": {"code": "IDEMPOTENCY_CONFLICT",
                                                         "message": "key reused with different payload"}})

        def ok(resp, record_write=False):
            if method == "POST":
                self.write_calls.append({"method": method, "path": path, "key": key, "replay": False, "body": body})
                if record_write:
                    self.applied_writes.append({"method": method, "path": path,
                                                "body": copy.deepcopy(body), "key": key})
            if method == "POST" and key:
                self.idempotency[key] = (method, path, copy.deepcopy(body), copy.deepcopy(resp))
            return copy.deepcopy(resp)

        def err(status, code, message):
            raise TransportHTTPError(status, {"error": {"code": code, "message": message}})

        if method == "GET" and path == "/v1/ndr":
            if "awb" in query:
                awb = query["awb"][0]
                ndr = self.ndrs.get(awb)
                if not ndr:
                    return {"data": [], "page": 1, "per_page": 1, "total": 0, "next_page": None}
                row = copy.deepcopy(ndr)
                row["status"] = "closed" if self.shipments[awb]["status"] == "RTO_CONFIRMED" else "open"
                return {"data": [row], "page": 1, "per_page": 1, "total": 1, "next_page": None}
            status_filter = query.get("status", ["open"])[0]
            page = int(query.get("page", ["1"])[0])
            per_page = int(query.get("per_page", ["50"])[0])
            rows = []
            for awb, ndr in self.ndrs.items():
                open_ = self.shipments[awb]["status"] != "RTO_CONFIRMED"
                if status_filter == "open" and not open_:
                    continue
                if status_filter == "closed" and open_:
                    continue
                row = copy.deepcopy(ndr)
                row["status"] = "open" if open_ else "closed"
                rows.append(row)
            start = (page - 1) * per_page
            chunk = rows[start:start + per_page]
            nxt = page + 1 if start + per_page < len(rows) else None
            return {"data": chunk, "page": page, "per_page": per_page, "total": len(rows), "next_page": nxt}

        if method == "GET" and path.startswith("/v1/shipments/"):
            awb = path.split("/")[3]
            ship = self.shipments.get(awb)
            if not ship:
                err(404, "NOT_FOUND", "shipment not found")
            return copy.deepcopy(ship)

        if method == "GET" and path.startswith("/v1/pincodes/"):
            pin = path.split("/")[3]
            valid = len(pin) == 6 and pin.isdigit()
            return {"pincode": pin, "valid": valid, "serviceable": valid and pin in self.serviceable}

        if method == "POST" and path.startswith("/v1/shipments/"):
            segs = path.split("/")
            awb = segs[3]
            action = segs[4] if len(segs) > 4 else ""
            ship = self.shipments.get(awb)
            if not ship:
                err(404, "NOT_FOUND", "shipment not found")
            body = body or {}
            if action == "reattempt":
                date_s, slot = body.get("date"), body.get("slot")
                try:
                    d = datetime.date.fromisoformat(str(date_s))
                except Exception:
                    err(422, "BAD_DATE", "date must be YYYY-MM-DD")
                lo, hi = self.today, self.today + datetime.timedelta(days=3)
                if d < lo or d > hi:
                    err(422, "BAD_DATE", f"date must be between {lo.isoformat()} and {hi.isoformat()}")
                if d.weekday() == 6:
                    err(422, "SUNDAY", "No deliveries on Sunday")
                if slot not in SLOTS:
                    err(422, "BAD_SLOT", "slot must be morning, afternoon or evening")
                ship["next_attempt"] = {"date": d.isoformat(), "slot": slot}
                ship["status"] = "REATTEMPT_SCHEDULED"
                ship["timeline"].append({"at": self.now_iso_fn(), "event": "REATTEMPT_SCHEDULED",
                                         "detail": f"{d.isoformat()} {slot}: {body.get('note') or ''}"})
                return ok(self._summary(ship), record_write=True)
            if action == "address":
                line1 = str(body.get("line1") or "").strip()
                if len(line1) < 5:
                    err(422, "BAD_ADDRESS", "line1 is required")
                pin = str(body.get("pincode") or "")
                if len(pin) != 6 or not pin.isdigit():
                    err(422, "BAD_PINCODE", "pincode must be 6 digits")
                if pin not in self.serviceable:
                    err(422, "NOT_SERVICEABLE", "We do not deliver to this pincode")
                ship["address"] = {
                    "line1": line1,
                    "landmark": body.get("landmark") or None,
                    "city": body.get("city") or ship["address"].get("city") or "",
                    "pincode": pin,
                }
                ship["timeline"].append({"at": self.now_iso_fn(), "event": "ADDRESS_UPDATED",
                                         "detail": f"{line1}, {pin}"})
                return ok(self._summary(ship), record_write=True)
            if action == "payment-mode":
                if body.get("mode") != "prepaid":
                    err(422, "BAD_MODE", "mode must be prepaid")
                ship["payment_mode"] = "PREPAID_PENDING"
                ship["payment_link"] = f"https://pay.dellivery.example/{awb}"
                ship["timeline"].append({"at": self.now_iso_fn(), "event": "PREPAID_LINK_SENT", "detail": ""})
                return ok(self._summary(ship), record_write=True)
            if action == "rto":
                ship["status"] = "RTO_CONFIRMED"
                ship["next_attempt"] = None
                ship["timeline"].append({"at": self.now_iso_fn(), "event": "RTO_CONFIRMED",
                                         "detail": body.get("reason") or ""})
                return ok(self._summary(ship), record_write=True)
            if action == "opt-out":
                ship["opted_out"] = True
                ship["timeline"].append({"at": self.now_iso_fn(), "event": "CUSTOMER_OPTED_OUT", "detail": ""})
                return ok(self._summary(ship), record_write=True)
            err(404, "NOT_FOUND", "unknown action")

        if method == "POST" and path == "/v1/webhooks":
            return {"ok": True, "url": (body or {}).get("url")}

        if method == "POST" and path == "/v1/sandbox/ndr":
            awb = "DLV" + str(len(self.ndrs) + 1).zfill(8)
            ndr = {
                "ndr_id": "NDR" + str(len(self.ndrs) + 1).zfill(8),
                "awb": awb,
                "brand": "Wakefit",
                "reason_code": (body or {}).get("reason_code") or "CUSTOMER_NOT_REACHABLE",
                "courier_remark": "simulated",
                "attempt_no": 1,
                "attempted_at": self.now_iso_fn(),
                "payment_mode": "COD",
                "cod_amount": 499,
                "customer": {"name": (body or {}).get("customer_name") or "Test",
                             "phone": "9876543210",
                             "preferred_language": (body or {}).get("language") or "en"},
                "address": {"line1": "12, Test Street", "city": "Mumbai", "pincode": "400013"},
                "items": [{"sku": "SKU1", "name": "Kurta", "qty": 1}],
            }
            self.register_ndr(ndr)
            return ndr

        err(404, "NOT_FOUND", f"no route {method} {path}")

    def _summary(self, ship):
        return {
            "awb": ship["awb"],
            "status": ship["status"],
            "next_attempt": ship["next_attempt"],
            "address": copy.deepcopy(ship["address"]),
            "payment_mode": ship["payment_mode"],
            "payment_link": ship["payment_link"],
            "opted_out": ship["opted_out"],
        }

    # -- helpers for assertions --------------------------------------------
    def shipment(self, awb):
        return self.shipments[awb]

    def timeline_events(self, awb, event=None):
        tl = self.shipments[awb]["timeline"]
        if event:
            return [e for e in tl if e.get("event") == event]
        return tl

    def writes_for(self, awb):
        return [w for w in self.applied_writes if f"/v1/shipments/{awb}/" in w["path"]]
