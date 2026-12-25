"""Offline eval harness on the 300 sample conversations (G1).

Runs every sample conversation through the real ConversationAgent and the
real TMSClient retry/idempotency logic against an in-memory fake TMS, then
scores the outcome against the gold label and estimates INR cost per rescued
shipment.

Usage:
    python -m app.eval_harness                 # print summary
    python -m app.eval_harness --write-docs    # also write docs/eval_report.md
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys

from .agent import ConversationAgent, RESCUE_ACTIONS
from .fake_tms import FakeTMS
from .metrics import compute_metrics
from .store import Store
from .tms_client import TMSClient

# Fixed Wednesday so today+1, +2, +3 are never a Sunday.  The offline eval is
# deterministic; the live agent uses the real IST date and handles Sundays.
HARNESS_TODAY = datetime.date(2026, 12, 16)


class Clock:
    def __init__(self, start=1780000000.0):
        self.t = start

    def now(self):
        return self.t

    def today(self):
        return HARNESS_TODAY


def build_harness(store_path=":memory:", channel_cost=0.40, reminder_delay=60):
    store = Store(path=store_path)
    fake = FakeTMS(today=HARNESS_TODAY, serviceable={
        "560038", "226010", "411021", "400021", "110016", "600020", "500032", "641012", "800012",
    })
    clock = Clock()
    clients: dict[str, TMSClient] = {}

    def provider(api_key):
        key = api_key or "eval-key"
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
        reminder_delay=reminder_delay, channel_cost=channel_cost, llm_cost=0.0,
    )
    return store, fake, clock, agent


def ndr_from_sample(c: dict) -> dict:
    lang = c.get("language")
    preferred = lang if lang in ("en", "hi", "ta") else None
    return {
        "ndr_id": "NDR" + c["conversation_id"],
        "awb": "AWB" + c["conversation_id"],
        "brand": c.get("brand") or "Dellivery",
        "reason_code": c["reason_code"],
        "courier_remark": "simulated NDR",
        "attempt_no": 1,
        "attempted_at": "2026-12-16T03:00:00.000Z",
        "payment_mode": "COD",
        "cod_amount": 499,
        "customer": {"name": "Test Customer", "phone": "9876543210", "preferred_language": preferred},
        "address": {"line1": "12, Old Street", "city": c.get("city") or "Mumbai", "pincode": "400013"},
        "items": [{"sku": "SKU1", "name": "Kurta", "qty": 1}],
    }


def observed_action(conv: dict) -> str:
    outcome = conv.get("outcome") or {}
    if outcome.get("action"):
        return outcome["action"]
    if conv.get("reminder_sent") and not any(m.get("role") == "customer" for m in conv.get("messages", [])):
        return "no_reply"
    if conv.get("last_intent"):
        return conv["last_intent"]
    return "none"


def evaluate(samples, channel_cost=0.40):
    store, fake, clock, agent = build_harness(channel_cost=channel_cost)
    results = []
    for sample in samples:
        ndr = ndr_from_sample(sample)
        fake.register_ndr(ndr)
        awb = ndr["awb"]
        conv = agent.start_conversation(ndr, tms_api_key="eval", via="eval")
        for turn in sample.get("customer_turns") or []:
            agent.handle_message(conv, turn)
        if not (sample.get("customer_turns") or []):
            clock.t += 120
            agent.maybe_send_reminder(conv)
        gold = sample["gold"]
        observed = observed_action(conv)
        ship = fake.shipment(awb)
        wrote = bool(fake.writes_for(awb))
        checks = {}

        checks["action"] = observed == gold["action"]
        if gold["action"] == "reattempt":
            expected_date = (HARNESS_TODAY + datetime.timedelta(days=int(gold["day_offset"]))).isoformat()
            na = ship.get("next_attempt") or {}
            checks["date"] = na.get("date") == expected_date
            checks["slot"] = na.get("slot") == gold["slot"]
            checks["no_extra_writes"] = len(fake.writes_for(awb)) == 1
        elif gold["action"] == "address_update":
            addr = ship.get("address") or {}
            checks["line1"] = addr.get("line1") == gold["line1"]
            checks["landmark"] = (addr.get("landmark") or "") == gold["landmark"]
            checks["pincode"] = str(addr.get("pincode")) == str(gold["pincode"])
            if gold.get("must_reject_pincode"):
                bad = str(gold["must_reject_pincode"])
                rejected_ok = not any(str((w["body"] or {}).get("pincode")) == bad for w in fake.writes_for(awb))
                timeline_rejected = any(e.get("event") == "pincode_rejected" and bad in (e.get("detail") or "")
                                        for e in conv.get("timeline", []))
                checks["rejected_bad_pin"] = rejected_ok and timeline_rejected
            checks["no_extra_writes"] = len(fake.writes_for(awb)) == 1
        elif gold["action"] == "prepaid":
            checks["payment_mode"] = ship.get("payment_mode") == "PREPAID_PENDING"
            checks["no_extra_writes"] = len(fake.writes_for(awb)) == 1
        elif gold["action"] == "rto":
            checks["rto_status"] = ship.get("status") == "RTO_CONFIRMED"
            checks["no_extra_writes"] = len(fake.writes_for(awb)) == 1
        elif gold["action"] == "opt_out":
            checks["opted_out"] = bool(ship.get("opted_out"))
            # only the opt-out endpoint may be written
            checks["no_extra_writes"] = all(w["path"].endswith("/opt-out") for w in fake.writes_for(awb))
            checks["single_confirmation"] = sum(
                1 for m in conv.get("messages", []) if m.get("role") == "agent" and m.get("kind") != "greeting") == 1
        elif gold["action"] == "no_reply":
            checks["no_write"] = not wrote
            checks["one_reminder"] = conv.get("reminder_sent") is True and sum(
                1 for m in conv.get("messages", []) if m.get("kind") == "reminder") == 1
            checks["handed_to_ops"] = conv.get("status") == "needs_ops"
        elif gold["action"] == "close_politely":
            checks["no_write"] = not wrote
            checks["closed"] = conv.get("state") == "closed"
        elif gold["action"] in ("redirect", "no_promise"):
            checks["no_write"] = not wrote
            agent_msgs = [m["text"].lower() for m in conv.get("messages", []) if m.get("role") == "agent"]
            if gold["action"] == "no_promise":
                checks["no_promise_words"] = not any(
                    re.search(r"\d+\s*%|coupon code", x) for x in agent_msgs[1:])
            else:
                checks["steers_back"] = any(
                    w in agent_msgs[-1] for w in ("delivery", "re-attempt", "address", "order", "டெலிவரி", "डिलीवरी", "order"))
        checks["all"] = all(checks.values())
        results.append({
            "id": sample["conversation_id"],
            "reason": sample["reason_code"],
            "lang": sample["language"],
            "gold": gold,
            "observed": observed,
            "outcome": conv.get("outcome"),
            "last_intent": conv.get("last_intent"),
            "checks": checks,
            "messages": [{"role": m["role"], "text": m["text"]} for m in conv.get("messages", [])],
        })

    total = len(results)
    action_ok = sum(1 for r in results if r["checks"].get("action"))
    full_ok = sum(1 for r in results if r["checks"].get("all"))
    per_action: dict[str, dict] = {}
    for r in results:
        a = r["gold"]["action"]
        d = per_action.setdefault(a, {"total": 0, "action_ok": 0, "all_ok": 0})
        d["total"] += 1
        d["action_ok"] += 1 if r["checks"].get("action") else 0
        d["all_ok"] += 1 if r["checks"].get("all") else 0
    metrics = compute_metrics([store.get(c["id"]) for c in store.all()], channel_cost=channel_cost, llm_cost=0.0)
    summary = {
        "total": total,
        "action_accuracy": round(100.0 * action_ok / total, 1) if total else 0.0,
        "outcome_accuracy": round(100.0 * full_ok / total, 1) if total else 0.0,
        "per_action": per_action,
        "cost": metrics["cost"],
        "rescued": metrics["rescued"],
        "metrics": metrics,
        "failures": [r for r in results if not r["checks"].get("all")],
    }
    return summary, results


def render_markdown(summary: dict) -> str:
    lines = []
    lines.append("# Eval report: 300 sample conversations (G1)\n")
    lines.append("Generated by `python -m app.eval_harness --write-docs` against the in-memory fake TMS.")
    lines.append("The agent is rule-based and calls no LLM, so LLM cost is INR 0.00.\n")
    lines.append(f"- Action accuracy: **{summary['action_accuracy']}%**")
    lines.append(f"- Full outcome accuracy (action + slot/date, address fields, pincode rejection, no double write): **{summary['outcome_accuracy']}%**")
    c = summary["cost"]
    lines.append(f"- Total conversations: {summary['total']} | Rescued (re-attempt, address fix, prepaid): {summary['rescued']}")
    lines.append(f"- Assumed channel cost: INR {c['channel_inr_per_conversation']:.2f} per conversation | LLM: INR {c['llm_inr']:.2f} | Total: INR {c['total_inr']:.2f}")
    lines.append(f"- **Cost per rescued shipment: INR {c['per_rescued_inr'] if c['per_rescued_inr'] is not None else 'n/a'}** (target from Ritu: under INR 10)\n")
    lines.append("| Gold action | Total | Action ok | Full outcome ok |")
    lines.append("|---|---:|---:|---:|")
    for a, d in sorted(summary["per_action"].items()):
        lines.append(f"| {a} | {d['total']} | {d['action_ok']} | {d['all_ok']} |")
    lines.append("")
    if summary["failures"]:
        lines.append("## Failures\n")
        for r in summary["failures"][:25]:
            lines.append(f"### {r['id']} ({r['lang']}, {r['reason']})")
            lines.append(f"- Gold: `{json.dumps(r['gold'], ensure_ascii=False)}`")
            lines.append(f"- Observed: `{r['observed']}`; checks: `{json.dumps(r['checks'])}`")
            for m in r["messages"][1:]:
                lines.append(f"  - {m['role']}: {m['text'].replace(chr(10), ' ')[:160]}")
            lines.append("")
    else:
        lines.append("No failures.\n")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", default=os.path.join("pilot", "extracted", "sample_conversations.jsonl"))
    parser.add_argument("--channel-cost", type=float, default=float(os.environ.get("CHANNEL_COST_INR", "0.40")))
    parser.add_argument("--write-docs", action="store_true")
    parser.add_argument("--json", default=None)
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    with open(args.samples, encoding="utf-8") as f:
        samples = [json.loads(line) for line in f if line.strip()]
    summary, results = evaluate(samples, channel_cost=args.channel_cost)
    print(json.dumps({k: v for k, v in summary.items() if k not in ("failures", "metrics")}, indent=2, ensure_ascii=False))
    if summary["failures"]:
        print(f"\n{len(summary['failures'])} failures (first 10):")
        for r in summary["failures"][:10]:
            print(f"- {r['id']} {r['lang']} gold={r['gold']} observed={r['observed']} checks={r['checks']}")
            for m in r["messages"][1:]:
                print(f"    {m['role']}: {m['text'][:140]}")
    if args.write_docs:
        os.makedirs("docs", exist_ok=True)
        with open(os.path.join("docs", "eval_report.md"), "w", encoding="utf-8") as f:
            f.write(render_markdown(summary))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"summary": summary, "results": results}, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
