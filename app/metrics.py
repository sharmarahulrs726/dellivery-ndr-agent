"""Ops metrics for the console (M5) and eval cost (G1)."""
from __future__ import annotations

import datetime
import statistics

from .agent import RESCUE_ACTIONS, RESOLVED_ACTIONS


def _parse(ts):
    if not ts:
        return None
    try:
        return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return None


def display_status(conv: dict) -> str:
    if conv.get("takeover"):
        return "human"
    st = conv.get("status") or "active"
    if st == "needs_ops":
        return "handed_to_ops"
    return st


def compute_metrics(convs: list[dict], channel_cost=0.40, llm_cost=0.0) -> dict:
    total = len(convs)
    contacted = 0
    rescued = 0
    resolved = 0
    rto = 0
    opted_out = 0
    no_reply = 0
    closed_politely = 0
    handed_to_ops = 0
    reminders = 0
    durations = []
    outcome_counts: dict[str, int] = {}
    by_lang: dict[str, int] = {}
    by_reason: dict[str, int] = {}
    by_brand: dict[str, int] = {}

    for c in convs:
        msgs = c.get("messages") or []
        if any(m.get("role") == "customer" for m in msgs):
            contacted += 1
        outcome = c.get("outcome") or {}
        action = outcome.get("action")
        if action:
            outcome_counts[action] = outcome_counts.get(action, 0) + 1
        if action in RESCUE_ACTIONS:
            rescued += 1
        if action in RESOLVED_ACTIONS:
            resolved += 1
        if action == "rto":
            rto += 1
        elif action == "opt_out":
            opted_out += 1
        elif action == "no_reply":
            no_reply += 1
        elif action == "close_politely":
            closed_politely += 1
        if c.get("reminder_sent"):
            reminders += 1
        events = [e.get("event") for e in (c.get("timeline") or [])]
        if "handed_to_ops" in events or c.get("escalated"):
            handed_to_ops += 1
        if action in RESOLVED_ACTIONS and c.get("resolved_at"):
            a, b = _parse(c.get("created_at")), _parse(c.get("resolved_at"))
            if a and b:
                durations.append(max(0.0, (b - a).total_seconds()))
        lang = c.get("lang") or "en"
        by_lang[lang] = by_lang.get(lang, 0) + 1
        reason = c.get("reason_code") or "UNKNOWN"
        by_reason[reason] = by_reason.get(reason, 0) + 1
        brand = c.get("brand") or "Unknown"
        by_brand[brand] = by_brand.get(brand, 0) + 1

    total_cost = round(total * float(channel_cost) + llm_cost * total, 2)
    cost_per_rescued = round(total_cost / rescued, 2) if rescued else None
    median_sec = round(statistics.median(durations), 1) if durations else 0.0
    avg_sec = round(statistics.mean(durations), 1) if durations else 0.0
    return {
        "total": total,
        "contacted": contacted,
        "resolved": resolved,
        "rescued": rescued,
        "rescued_pct": round(100.0 * rescued / total, 1) if total else 0.0,
        "rescued_pct_of_contacted": round(100.0 * rescued / contacted, 1) if contacted else 0.0,
        "rto_confirmed": rto,
        "opted_out": opted_out,
        "no_reply": no_reply,
        "closed_politely": closed_politely,
        "handed_to_ops": handed_to_ops,
        "reminders_sent": reminders,
        "median_time_to_resolve_sec": median_sec,
        "avg_time_to_resolve_sec": avg_sec,
        "resolved_count_for_time": len(durations),
        "cost": {
            "channel_inr_per_conversation": float(channel_cost),
            "llm_inr": float(llm_cost) * total,
            "total_inr": total_cost,
            "per_rescued_inr": cost_per_rescued,
        },
        "outcome_counts": outcome_counts,
        "by_language": by_lang,
        "by_reason": by_reason,
        "by_brand": by_brand,
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
