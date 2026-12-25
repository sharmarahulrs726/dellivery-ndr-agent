import datetime
import json
import os
import sys
import threading
import urllib.error
import urllib.request

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.agent import ConversationAgent  # noqa: E402
from app.fake_tms import FakeTMS  # noqa: E402
from app.server import Runtime, create_server, load_config  # noqa: E402
from app.store import Store  # noqa: E402
from app.tms_client import TMSClient  # noqa: E402


class Clock:
    def __init__(self, today=datetime.date(2026, 12, 16), start=1780000000.0):
        self.today_date = today
        self.t = start

    def now(self):
        return self.t

    def today(self):
        return self.today_date


def make_ndr(awb="AWB0001", reason="CUSTOMER_NOT_REACHABLE", brand="Dellivery",
             lang="en", name="Test Customer", phone="9876543210",
             pincode="400013", city="Mumbai"):
    return {
        "ndr_id": "NDR-" + awb,
        "awb": awb,
        "brand": brand,
        "reason_code": reason,
        "courier_remark": "simulated NDR",
        "attempt_no": 1,
        "attempted_at": "2026-12-16T03:00:00.000Z",
        "payment_mode": "COD",
        "cod_amount": 499,
        "customer": {"name": name, "phone": phone, "preferred_language": lang},
        "address": {"line1": "12, Old Street", "city": city, "pincode": pincode},
        "items": [{"sku": "SKU1", "name": "Kurta", "qty": 1}],
    }


def make_agent(fake=None, today=datetime.date(2026, 12, 16), reminder_delay=60):
    store = Store(":memory:")
    fake = fake or FakeTMS(today=today)
    clock = Clock(today=today)
    clients = {}

    def provider(api_key):
        key = api_key or "test-key"
        if key not in clients:
            clients[key] = TMSClient(
                base_url="http://fake-tms",
                api_key=key,
                rate_per_min=100000,
                max_retries=4,
                _transport=fake.transport,
                _sleep=lambda _s: None,
                shared_bucket_enabled=False,
            )
        return clients[key]

    agent = ConversationAgent(
        store, provider, now_fn=clock.now, today_fn=clock.today,
        reminder_delay=reminder_delay, channel_cost=0.40, llm_cost=0.0,
    )
    return store, fake, clock, agent


class Http:
    def __init__(self, base):
        self.base = base

    def request(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read()
                ct = r.headers.get("Content-Type", "")
                if "json" in ct:
                    return r.status, json.loads(raw)
                return r.status, raw.decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, raw.decode("utf-8", "ignore")


@pytest.fixture
def server_factory():
    servers = []

    def build(eval_enabled=True, fake=None):
        if fake is None:
            ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
            fake = FakeTMS(today=datetime.datetime.now(ist).date())
        env = {
            "EVAL_ENABLED": "1" if eval_enabled else "0",
            "STORE_PATH": ":memory:",
            "START_THREADS": "0",
            "HOST": "127.0.0.1",
            "PORT": "0",
        }
        rt = Runtime(load_config(env))
        client = TMSClient(
            base_url="http://fake-tms",
            api_key="test-key",
            rate_per_min=100000,
            max_retries=4,
            _transport=fake.transport,
            _sleep=lambda _s: None,
            shared_bucket_enabled=False,
        )
        rt.make_client = lambda api_key: client
        srv = create_server(rt, host="127.0.0.1", port=0)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        host, port = srv.server_address
        servers.append((srv, rt))
        return Http(f"http://{host}:{port}"), rt, fake, client

    yield build
    for srv, _rt in servers:
        srv.shutdown()
        srv.server_close()
