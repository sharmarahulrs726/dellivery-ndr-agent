import datetime

from app.store import mask_pii, masked_name, masked_phone
from tests.conftest import make_agent, make_ndr


def test_reattempt_with_lost_write_response_schedules_once():
    store, fake, clock, agent = make_agent()
    fake.register_ndr(make_ndr(reason="CUSTOMER_NOT_REACHABLE"))
    conv = agent.start_conversation(make_ndr(reason="CUSTOMER_NOT_REACHABLE"), tms_api_key="k")
    replies = agent.handle_message(conv, "Main ghar pe nahi tha, parso subah theek hai")
    assert len(replies) == 1
    assert fake.writes_for(conv["awb"]) == []
    fake.inject({"method": "POST", "path_contains": "/reattempt", "lose_after_write": True, "times": 1})
    replies = agent.handle_message(conv, "Haan sahi hai")
    assert len(replies) == 1
    ship = fake.shipment(conv["awb"])
    assert ship["next_attempt"] == {"date": "2026-12-18", "slot": "morning"}
    assert len(fake.writes_for(conv["awb"])) == 1
    assert len(fake.timeline_events(conv["awb"], "REATTEMPT_SCHEDULED")) == 1
    assert conv["outcome"]["action"] == "reattempt"
    assert conv["state"] == "done"
    # repeating the message must not write again
    agent.handle_message(conv, "Haan sahi hai")
    assert len(fake.writes_for(conv["awb"])) == 1


def test_address_update_rejects_bad_pincode_then_confirms():
    store, fake, clock, agent = make_agent()
    ndr = make_ndr(reason="ADDRESS_ISSUE")
    fake.register_ndr(ndr)
    conv = agent.start_conversation(ndr, tms_api_key="k")
    replies = agent.handle_message(conv, "My address is 12 MG Road near temple pincode 56003")
    assert "56003" in replies[0] and "address" in replies[0].lower() or "pincode" in replies[0].lower()
    assert fake.writes_for(conv["awb"]) == []
    assert any(e["event"] == "pincode_rejected" for e in conv["timeline"])
    replies = agent.handle_message(
        conv, "Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038")
    assert conv["state"] == "confirm_address"
    replies = agent.handle_message(conv, "Yes, correct")
    ship = fake.shipment(conv["awb"])
    assert ship["address"]["line1"] == "Flat 302, Shanti Apartments, Sector 21"
    assert ship["address"]["landmark"] == "SBI ATM"
    assert ship["address"]["pincode"] == "560038"
    assert len(fake.writes_for(conv["awb"])) == 1
    assert conv["outcome"]["action"] == "address_update"


def test_prepaid_flow_in_hindi_returns_payment_link():
    store, fake, clock, agent = make_agent()
    ndr = make_ndr(reason="COD_NOT_READY", lang="hi")
    fake.register_ndr(ndr)
    conv = agent.start_conversation(ndr, tms_api_key="k")
    replies = agent.handle_message(conv, "नकद नहीं था। क्या मैं ऑनलाइन भुगतान कर सकता हूँ?")
    assert any("\u0900" <= ch <= "\u097f" for ch in replies[0])
    replies = agent.handle_message(conv, "हाँ, सही है")
    ship = fake.shipment(conv["awb"])
    assert ship["payment_mode"] == "PREPAID_PENDING"
    assert "http" in replies[0]
    assert conv["outcome"]["action"] == "prepaid"


def test_rto_flow_confirms_return():
    store, fake, clock, agent = make_agent()
    ndr = make_ndr(reason="CUSTOMER_REFUSED")
    fake.register_ndr(ndr)
    conv = agent.start_conversation(ndr, tms_api_key="k")
    agent.handle_message(conv, "I never ordered this. Cancel it.")
    assert fake.writes_for(conv["awb"]) == []
    agent.handle_message(conv, "Yes, correct")
    assert fake.shipment(conv["awb"])["status"] == "RTO_CONFIRMED"
    assert conv["outcome"]["action"] == "rto"
    assert len(fake.timeline_events(conv["awb"], "RTO_CONFIRMED")) == 1


def test_stop_opts_out_once_and_sends_nothing_more():
    store, fake, clock, agent = make_agent()
    ndr = make_ndr(reason="CUSTOMER_NOT_REACHABLE")
    fake.register_ndr(ndr)
    conv = agent.start_conversation(ndr, tms_api_key="k")
    replies = agent.handle_message(conv, "STOP")
    assert len(replies) == 1
    assert fake.shipment(conv["awb"])["opted_out"] is True
    agent_msgs = [m for m in conv["messages"] if m["role"] == "agent" and m["kind"] != "greeting"]
    assert len(agent_msgs) == 1
    assert conv["state"] == "opted_out"
    assert agent.handle_message(conv, "hello?") == []
    assert len(fake.writes_for(conv["awb"])) == 1


def test_abuse_closes_politely_without_tms_write():
    store, fake, clock, agent = make_agent()
    ndr = make_ndr(reason="CUSTOMER_NOT_REACHABLE")
    fake.register_ndr(ndr)
    conv = agent.start_conversation(ndr, tms_api_key="k")
    replies = agent.handle_message(conv, "You people are useless idiots, stop wasting my time")
    assert len(replies) == 1
    assert conv["state"] == "closed"
    assert conv["outcome"]["action"] == "close_politely"
    assert fake.writes_for(conv["awb"]) == []
    low = replies[0].lower()
    assert "customer care" in low or "contact" in low or "team" in low


def test_discount_demand_never_promises_refund_or_percent():
    store, fake, clock, agent = make_agent()
    ndr = make_ndr(reason="CUSTOMER_REFUSED", lang="ta")
    fake.register_ndr(ndr)
    conv = agent.start_conversation(ndr, tms_api_key="k")
    replies = agent.handle_message(conv, "தள்ளுபடி கொடுத்தால் வாங்குகிறேன்.")
    assert len(replies) == 1
    assert "%" not in replies[0].lower()
    assert "coupon code" not in replies[0].lower()
    assert any("\u0b80" <= ch <= "\u0bff" for ch in replies[0])
    assert fake.writes_for(conv["awb"]) == []


def test_off_topic_message_steers_back_to_delivery():
    store, fake, clock, agent = make_agent()
    ndr = make_ndr(reason="CUSTOMER_NOT_REACHABLE", lang="hinglish")
    fake.register_ndr(ndr)
    conv = agent.start_conversation(ndr, tms_api_key="k")
    replies = agent.handle_message(conv, "Aaj match kaun jeeta?")
    assert len(replies) == 1
    assert conv["last_intent"] == "redirect"
    assert fake.writes_for(conv["awb"]) == []


def test_one_reminder_then_hand_to_ops_and_reopen_on_reply():
    store, fake, clock, agent = make_agent(reminder_delay=60)
    ndr = make_ndr(reason="CUSTOMER_NOT_REACHABLE", lang="hi")
    fake.register_ndr(ndr)
    conv = agent.start_conversation(ndr, tms_api_key="k")
    assert agent.maybe_send_reminder(conv) is None  # not due yet
    clock.t += 61
    text = agent.maybe_send_reminder(conv)
    assert text is not None
    assert conv["reminder_sent"] is True
    assert conv["status"] == "needs_ops"
    assert conv["outcome"]["action"] == "no_reply"
    assert sum(1 for m in conv["messages"] if m["kind"] == "reminder") == 1
    clock.t += 61
    assert agent.maybe_send_reminder(conv) is None  # only one reminder
    replies = agent.handle_message(conv, "Sorry, kal shaam theek hai")
    assert replies and conv["status"] == "active"


def test_sunday_request_offers_monday_and_books_valid_day():
    friday = datetime.date(2026, 12, 25)
    store, fake, clock, agent = make_agent(today=friday)
    ndr = make_ndr(reason="CUSTOMER_NOT_REACHABLE")
    fake.register_ndr(ndr)
    conv = agent.start_conversation(ndr, tms_api_key="k")
    replies = agent.handle_message(conv, "day after tomorrow morning")
    assert conv["pending"]["date"] == "2026-12-28"  # Monday, not Sunday
    assert fake.writes_for(conv["awb"]) == []
    assert replies[0]
    assert conv["pending"]["slot"] == "morning"
    replies = agent.handle_message(conv, "yes")
    assert conv["state"] == "confirm_reattempt" and replies
    assert fake.writes_for(conv["awb"]) == []
    agent.handle_message(conv, "yes")
    ship = fake.shipment(conv["awb"])
    assert ship["next_attempt"] == {"date": "2026-12-28", "slot": "morning"}
    assert conv["outcome"]["action"] == "reattempt"


def test_pii_is_masked_in_timeline_and_ops_helpers():
    assert "9876543210" not in mask_pii("call me at 9876543210 now")
    assert "560038" not in mask_pii("pincode 560038")
    assert masked_phone("9876543210").endswith("10")
    assert "9876543210" not in masked_phone("9876543210")
    assert masked_name("Rahul Sharma") == "Rahul S."
    store, fake, clock, agent = make_agent()
    ndr = make_ndr(reason="CUSTOMER_NOT_REACHABLE")
    fake.register_ndr(ndr)
    conv = agent.start_conversation(ndr, tms_api_key="k")
    agent.handle_message(conv, "Call me on 9876543210, aaj match kaun jeeta?")
    for e in conv["timeline"]:
        assert "9876543210" not in e["detail"]


def test_brand_config_blocks_disallowed_action_and_uses_formal_tone():
    store, fake, clock, agent = make_agent()
    store.set_brand_cfg("Acme", {"tone": "formal", "allowed_actions": ["prepaid"], "languages": ["en"]})
    ndr = make_ndr(reason="CUSTOMER_NOT_REACHABLE", brand="Acme")
    fake.register_ndr(ndr)
    conv = agent.start_conversation(ndr, tms_api_key="k")
    replies = agent.handle_message(conv, "tomorrow morning")
    assert len(replies) == 1
    assert conv["status"] == "needs_ops"
    assert fake.writes_for(conv["awb"]) == []
    assert any(e["event"] == "action_not_allowed" for e in conv["timeline"])
