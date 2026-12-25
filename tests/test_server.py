import datetime

from tests.conftest import make_ndr


def test_static_pages_and_health(server_factory):
    http, rt, fake, client = server_factory()
    status, body = http.request("GET", "/")
    assert status == 200 and "Dellivery" in body
    status, body = http.request("GET", "/chat")
    assert status == 200 and "<html" in body.lower()
    status, body = http.request("GET", "/healthz")
    assert status == 200 and body["ok"] is True and body["eval_enabled"] is True


def test_eval_hooks_disabled_without_env_flag(server_factory):
    http, rt, fake, client = server_factory(eval_enabled=False)
    status, body = http.request("POST", "/api/eval/conversations",
                                {"awb": "AWB0001", "tms_api_key": "k"})
    assert status == 404
    status, body = http.request("POST", "/api/eval/conversations/C1/messages", {"text": "hi"})
    assert status == 404


def test_eval_hook_full_flow_with_lost_write_response(server_factory):
    http, rt, fake, client = server_factory()
    ndr = make_ndr(awb="AWB1001", reason="ADDRESS_ISSUE")
    fake.register_ndr(ndr)

    status, start = http.request("POST", "/api/eval/conversations",
                                 {"awb": "AWB1001", "tms_api_key": "test-key"})
    assert status == 200
    cid = start["conversation_id"]
    assert start["messages"] and start["messages"][0]["text"]

    status, r1 = http.request("POST", f"/api/eval/conversations/{cid}/messages",
                              {"text": "The address is wrong. It is Flat 302, Shanti Apartments, "
                                       "Sector 21, near SBI ATM, pincode 560038"})
    assert status == 200 and r1["messages"]
    assert fake.writes_for("AWB1001") == []

    fake.inject({"method": "POST", "path_contains": "/address", "lose_after_write": True, "times": 1})
    status, r2 = http.request("POST", f"/api/eval/conversations/{cid}/messages", {"text": "Yes, correct"})
    assert status == 200 and r2["messages"]
    # write-back is complete before the response returns
    ship = fake.shipment("AWB1001")
    assert ship["address"]["line1"] == "Flat 302, Shanti Apartments, Sector 21"
    assert ship["address"]["pincode"] == "560038"
    assert len(fake.writes_for("AWB1001")) == 1
    assert len(fake.timeline_events("AWB1001", "ADDRESS_UPDATED")) == 1

    status, debug = http.request("GET", f"/api/eval/conversations/{cid}")
    assert status == 200
    assert debug["outcome"]["action"] == "address_update"

    # repeating the same message does not reschedule or rewrite
    status, r3 = http.request("POST", f"/api/eval/conversations/{cid}/messages", {"text": "yes"})
    assert status == 200 and r3["messages"]
    assert len(fake.writes_for("AWB1001")) == 1


def test_eval_start_unknown_awb_returns_404_and_reuses_existing(server_factory):
    http, rt, fake, client = server_factory()
    status, body = http.request("POST", "/api/eval/conversations",
                                {"awb": "NOPE", "tms_api_key": "test-key"})
    assert status == 404
    status, body = http.request("POST", "/api/eval/conversations", {"awb": "X"})
    assert status == 400

    fake.register_ndr(make_ndr(awb="AWB2002"))
    s1, a = http.request("POST", "/api/eval/conversations",
                         {"awb": "AWB2002", "tms_api_key": "test-key"})
    calls_after_first = len(fake.calls)
    s2, b = http.request("POST", "/api/eval/conversations",
                         {"awb": "AWB2002", "tms_api_key": "test-key"})
    assert s1 == s2 == 200
    assert a["conversation_id"] == b["conversation_id"]
    assert len(fake.calls) == calls_after_first  # no second TMS read


def test_ops_console_masks_pii_and_human_takeover_flow(server_factory):
    http, rt, fake, client = server_factory()
    fake.register_ndr(make_ndr(awb="AWB3003", name="Rahul Sharma", phone="9876543210",
                               reason="CUSTOMER_NOT_REACHABLE"))
    status, a = http.request("POST", "/api/eval/conversations",
                             {"awb": "AWB3003", "tms_api_key": "test-key"})
    cid = a["conversation_id"]
    http.request("POST", f"/api/eval/conversations/{cid}/messages",
                 {"text": "Call me on 9876543210 or come tomorrow morning"})

    status, listing = http.request("GET", "/api/conversations")
    assert status == 200 and listing["total"] == 1
    summary = listing["conversations"][0]
    assert "9876543210" not in str(summary)
    assert summary["customer"]["phone"].endswith("10") and "*" in summary["customer"]["phone"]
    assert summary["customer"]["name"] == "Rahul S."

    status, detail = http.request("GET", f"/api/conversations/{cid}")
    assert status == 200
    assert "9876543210" not in str(detail["timeline"])
    assert detail["address_on_file"]["line1"] == "[address on file]"
    assert detail["tms_shipment"] is not None

    status, filt = http.request("GET", "/api/conversations?takeover=true")
    assert filt["total"] == 0

    status, taken = http.request("POST", f"/api/conversations/{cid}/takeover", {"by": "priya"})
    assert status == 200 and taken["takeover"] is True and taken["takeover_by"] == "priya"
    status, filt = http.request("GET", "/api/conversations?takeover=true")
    assert filt["total"] == 1

    # while in takeover the bot stays silent but messages are stored
    status, bot = http.request("POST", f"/api/eval/conversations/{cid}/messages", {"text": "hello"})
    assert status == 200 and bot["messages"] == []
    status, replied = http.request("POST", f"/api/conversations/{cid}/reply",
                                   {"text": "Hi, Priya here from ops."})
    assert status == 200
    assert any(m["role"] == "ops" and m["text"] == "Hi, Priya here from ops." for m in replied["messages"])
    status, chat = http.request("GET", f"/api/chat/{cid}")
    assert chat["takeover"] is True and any(m["sender"] == "ops" for m in chat["messages"])

    status, rel = http.request("POST", f"/api/conversations/{cid}/release")
    assert status == 200 and rel["takeover"] is False
    status, closed = http.request("POST", f"/api/conversations/{cid}/close", {"reason": "done"})
    assert status == 200 and closed["state"] == "closed"


def test_customer_chat_endpoint_sends_and_receives(server_factory):
    http, rt, fake, client = server_factory()
    fake.register_ndr(make_ndr(awb="AWB4004", reason="COD_NOT_READY", lang="en"))
    status, a = http.request("POST", "/api/eval/conversations",
                             {"awb": "AWB4004", "tms_api_key": "test-key"})
    cid = a["conversation_id"]
    status, view = http.request("GET", f"/api/chat/{cid}")
    assert status == 200 and view["closed"] is False and view["messages"]
    status, sent = http.request("POST", f"/api/chat/{cid}/messages", {"text": "Can I pay online?"})
    assert status == 200 and sent["messages"]
    status, view2 = http.request("GET", f"/api/chat/{cid}")
    texts = [m["text"] for m in view2["messages"]]
    assert "Can I pay online?" in texts
    status, err = http.request("GET", "/api/chat/NOPE")
    assert status == 404


def test_brand_config_api_validation_and_use(server_factory):
    http, rt, fake, client = server_factory()
    status, brands = http.request("GET", "/api/brands")
    assert status == 200 and brands["default"]["tone"] == "friendly"

    status, err = http.request("PUT", "/api/brands/Wakefit", {"tone": "rude"})
    assert status == 400
    status, err = http.request("PUT", "/api/brands/Wakefit", {"allowed_actions": ["teleport"]})
    assert status == 400
    status, err = http.request("PUT", "/api/brands/Wakefit", {"languages": []})
    assert status == 400

    status, ok = http.request("PUT", "/api/brands/Wakefit",
                              {"tone": "formal", "allowed_actions": ["reattempt"],
                               "languages": ["en", "hi"]})
    assert status == 200
    assert ok["config"] == {"tone": "formal", "allowed_actions": ["reattempt"],
                            "languages": ["en", "hi"]}
    status, got = http.request("GET", "/api/brands/Wakefit")
    assert got["config"]["tone"] == "formal"

    fake.register_ndr(make_ndr(awb="AWB5005", brand="Wakefit", reason="COD_NOT_READY", lang="en"))
    status, a = http.request("POST", "/api/eval/conversations",
                             {"awb": "AWB5005", "tms_api_key": "test-key"})
    cid = a["conversation_id"]
    assert "Wakefit" in a["messages"][0]["text"]
    # prepaid is not allowed for Wakefit, so asking for it is handed to ops without a write
    status, r = http.request("POST", f"/api/eval/conversations/{cid}/messages",
                             {"text": "Can I pay online?"})
    assert status == 200 and r["messages"]
    status, detail = http.request("GET", f"/api/conversations/{cid}")
    assert detail["status"] == "handed_to_ops"
    assert fake.writes_for("AWB5005") == []


def test_metrics_and_webhook_and_timeline(server_factory):
    http, rt, fake, client = server_factory()
    ndr = make_ndr(awb="AWB6006", reason="CUSTOMER_NOT_REACHABLE")
    fake.register_ndr(ndr)
    status, wh = http.request("POST", "/api/webhooks/ndr", {"awb": "AWB6006", "ndr": ndr,
                                                            "tms_api_key": "test-key"})
    assert status == 200 and wh["ok"] is True
    status, dup = http.request("POST", "/api/webhooks/ndr", {"awb": "AWB6006", "tms_api_key": "test-key"})
    assert status == 200 and dup["duplicate"] is True
    cid = wh["conversation_id"]
    ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    tomorrow = datetime.datetime.now(ist).date() + datetime.timedelta(days=1)
    day_phrase = "today" if tomorrow.weekday() == 6 else "tomorrow"
    http.request("POST", f"/api/chat/{cid}/messages", {"text": f"{day_phrase} morning"})
    http.request("POST", f"/api/chat/{cid}/messages", {"text": "yes"})

    status, metrics = http.request("GET", "/api/metrics")
    assert status == 200
    assert metrics["total"] == 1 and metrics["contacted"] == 1
    assert metrics["rescued"] == 1 and metrics["rescued_pct"] == 100.0
    assert metrics["cost"]["per_rescued_inr"] is not None

    status, tl = http.request("GET", "/api/shipments/AWB6006/timeline")
    assert status == 200 and tl["conversation_id"] == cid
    events = [e["event"] for e in tl["timeline"]]
    assert "tms:REATTEMPT_SCHEDULED" in events
    assert any(e.startswith("tms_write") for e in events)


def test_reminder_admin_and_tick(server_factory):
    http, rt, fake, client = server_factory()
    fake.register_ndr(make_ndr(awb="AWB7007"))
    status, a = http.request("POST", "/api/eval/conversations",
                             {"awb": "AWB7007", "tms_api_key": "test-key"})
    cid = a["conversation_id"]
    status, body = http.request("POST", "/api/admin/send_reminder",
                                {"conversation_id": cid, "force": True})
    assert status == 200 and body["sent"] is True
    status, body2 = http.request("POST", "/api/admin/send_reminder", {"conversation_id": cid})
    assert status == 200 and body2["sent"] is False
    status, detail = http.request("GET", f"/api/conversations/{cid}")
    assert detail["status"] == "handed_to_ops"
    assert sum(1 for m in detail["messages"] if m["kind"] == "reminder") == 1


def test_admin_poll_creates_conversation_and_skips_duplicates(server_factory):
    http, rt, fake, client = server_factory()
    rt.cfg["tms_api_key"] = "test-key"
    fake.register_ndr(make_ndr(awb="AWB8001"))
    fake.register_ndr(make_ndr(awb="AWB8002"))
    status, poll = http.request("POST", "/api/admin/poll", {})
    assert status == 200 and poll["created"] == 2
    status, poll2 = http.request("POST", "/api/admin/poll", {})
    assert status == 200 and poll2["created"] == 0
    status, listing = http.request("GET", "/api/conversations")
    assert listing["total"] == 2
