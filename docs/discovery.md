# Discovery note: NDR rescue agent for Dellivery

## 1. Who uses it
- **Customer (buyer)** of a D2C brand: got a "delivery failed" NDR (non-delivery report) and needs to fix the problem in their own language, on a WhatsApp-style chat.
- **Dellivery ops agent**: works a live queue of failed deliveries, sees what the bot did, takes over a chat when needed.
- **Brand ops / founder** (customer of Dellivery): watches RTO (return-to-origin) rate, re-attempt success and cost per rescued shipment. The brand chooses tone, allowed actions and languages.
- **Dellivery engineer (us)**: owns the TMS integration, deploy and tests.

## 2. Today's process (from brief + kick-off)
1. Courier marks a delivery failed: customer not reachable, address issue, COD not ready, refused, etc. The TMS creates an NDR event.
2. An ops person calls the customer by hand, often many times, in whatever language they can manage.
3. If they reach the customer they note a new slot, a corrected address or a refusal, then update the TMS by hand.
4. If the customer cannot be reached, the shipment goes back (RTO). Each RTO costs the brand **₹150–₹200**.
5. Roughly **18% of COD orders** fail the first attempt; 2,000 NDR events are in the pilot pack.

**Pain points seen in the kick-off:** slower response out of work hours, inconsistent handling by different agents, no structured record of what the customer said, missed call-backs, and no easy way for ops to see the full history of one shipment.

## 3. What we will ship (scope)
- Pull NDR events from the TMS by polling (and accept a webhook when configured).
- Start the right chat for each failure reason and reply in the customer's language: **English, Hinglish, Hindi, Tamil (script)**.
- Collect a structured outcome and read it back to the customer for confirmation:
  - **Re-attempt**: new date (today to +3 days, not Sunday) and slot (morning/afternoon/evening).
  - **Address fix**: corrected address line, landmark, pincode checked for serviceability before any write.
  - **Prepaid switch** for COD-not-ready: sends the TMS payment link.
  - **RTO confirmed** when the customer refuses or did not order.
- Write the outcome back to the TMS safely (idempotent), with one reminder if the customer does not reply, then hand to ops. STOP opts out. Abuse closes the chat politely with an ops contact and no write.
- Ops console: live list, filters, conversation view, takeover/reply/release/close, per-shipment timeline, metrics (contacted, resolved, rescued %, time to resolve, cost).
- Safety: PII masked in logs/timeline/ops views, no refund or discount promises.
- Brand config: tone, allowed actions, languages.
- Eval harness on the 300 sample conversations + ₹ cost per rescued shipment.

## 4. Out of scope (this pilot)
- Voice calls for non-responders (bonus, not built). The handoff to ops is the fallback.
- Real WhatsApp / Telegram / Twilio channel. We ship a WhatsApp-style web chat and keep the channel layer easy to swap.
- Payments collection: TMS issues the prepaid link; we only switch mode and share it.
- Refunds, coupons and address changes outside the NDR flow.
- Multi-tenant auth and roles for the ops console (single shared view for the pilot).
- Auto-retrying shipments the TMS rejects (out-of-range date, unsupported pincode, Sunday): the agent asks again or hands to ops.

## 5. Success metrics
| Metric | Definition | Pilot target |
|---|---|---|
| RTO rate | RTOs ÷ NDRs in a period | Lower than baseline (baseline from brand ops) |
| Rescue rate | (re-attempt + address fix + prepaid) ÷ NDRs contacted | Track; ~60–75% on sample data |
| Re-attempt success | Delivered on re-attempt ÷ re-attempts scheduled | Compare with manual calls |
| Time to resolve | NDR created → outcome written | Under 15 minutes in working hours |
| Contact rate | Customers who reply ÷ conversations started | Track |
| Cost per rescued shipment | (conversations × channel cost + LLM cost) ÷ rescued | Under ₹10 (achieved ₹0.66 offline) |
| Safety | PII leaks, unwarranted promises, opt-out misses | Zero |

## 6. Risks and mitigations
- **Double reschedule if a TMS write response is lost.** Use a deterministic `Idempotency-Key` per (AWB, action, payload), reuse it on every retry. Tested with a fake TMS that drops the response after writing.
- **TMS limits and failures** (30 req/min, random 500s). Shared token bucket per key, retry with exponential backoff + jitter, honour `Retry-After`; validation errors (4xx) are not retried.
- **Bad dates/pincodes** (Sunday, out of range, unserviceable). Validate before writing, offer the nearest valid day, ask again for pincode; never write invalid data.
- **Misunderstood message** (language mix, off-topic, abuse). Rule-based intent handling with confirm-before-write; clarify or steer back; close politely on abuse; STOP always wins.
- **PII leakage.** No external LLM is called, so prompts never leave the process; logs, timelines and ops views are masked. Chat itself shows the customer their own text.
- **Reminder spam.** Exactly one reminder, then `needs_ops`; a customer reply reopens the bot.
- **Store is a JSON file.** Fine for a 5-day pilot on one instance; swap for a real DB before multi-instance rollout.
