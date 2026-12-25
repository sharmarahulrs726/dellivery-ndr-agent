# Walkthrough notes

## 1. Role-play: explaining a wrong reschedule to the Dellivery ops head

**Ops head:** "A customer says the agent booked the wrong day. What happened?"

**Me:** "First, the agent never writes a reschedule before the customer confirms it. It reads the day and slot back, and only writes when the customer says yes. If a customer changes the slot after that, the second message is a new request: the agent makes a fresh confirmation and writes the new day only after the second yes.

There are three ways a wrong day can still appear:
1. **The customer confirmed a day the agent offered.** This is not a system error, but it is our wording. The TMS only accepts today to +3 days and never a Sunday. So if the customer asks for a Sunday, we say Sunday is not available and offer the nearest valid day, usually Monday. We do not write until they accept that date.
2. **The same logical reschedule is retried after a lost response.** The TMS sometimes applies a write and then drops the response. We do not create a second booking. Every write carries an `Idempotency-Key` built from AWB + action + payload. The retry sends the same key, so the TMS returns the first result and keeps one timeline entry. Our test with an injected lost response shows one write and one `REATTEMPT_SCHEDULED` event.
3. **A race with a human.** If ops takes over the chat, the bot stops replying. Ops should make changes through the console. If ops and the bot write different slots for the same AWB, the last write wins in the TMS — this is why the console shows the takeover state clearly. For the pilot we keep one active writer per conversation.

To find any specific case, open the shipment timeline in the console: it shows every customer message, the confirmation, each TMS write attempt with its key, and the result. For a wrong reschedule we can see whether it was a customer-confirmed change, a Sunday alternative, or a duplicate-key retry."

**Ops head:** "What do we tell the customer?"

**Me:** "That we are sorry for the confusion and we will deliver on the day they confirmed. If the TMS shows a different day, ops can correct it from the console's Refresh from TMS view. We track wrong-reschedule complaints as a pilot metric."

## 2. Scoping trade-offs
- **No external LLM.** A rule-based agent is deterministic, handles code-mixed Hindi/Hinglish/Tamil, and keeps PII inside our process. Trade-off: it is less flexible on unusual phrasing; the clarify/redirect path asks the customer again, and hidden edge cases may need new rules. LLM cost is ₹0.
- **Web chat, not WhatsApp API.** The brief accepts a WhatsApp-style web chat. This avoids Meta/Twilio onboarding time in a 5-day pilot and keeps the channel cost as a configurable estimate (₹0.40 per conversation).
- **Polling first, webhook supported.** Polling works with the sandbox without public ingress. The webhook route is implemented and a URL can be registered with `WEBHOOK_URL`.
- **One reminder, not a sequence.** The brief asks for one reminder. After it, the conversation goes to `needs_ops` so a human can call.
- **Confirm before write.** Every TMS write is shown to the customer and confirmed first, which prevents most wrong reschedules at the cost of one extra message.
- **JSON store.** Enough for one pilot instance; swap for a database for multi-instance deployment.
- **Not built:** outbound voice call (bonus); console auth/roles; payment collection itself (the TMS supplies the link).

## 3. What I would measure in week 1 of a real rollout
- **Funnel:** NDRs received → conversations started → customers who replied → outcomes confirmed → TMS writes succeeded.
- **Rescue rate** by failure reason and by language, versus the manual baseline.
- **RTO rate** for contacted vs non-contacted shipments (the number the brand cares about).
- **Re-attempt success**: delivered on re-attempt ÷ re-attempts scheduled, compared with manual calls.
- **Time to resolve**: NDR created → outcome written, and median first reply time.
- **Bot containment**: conversations resolved without takeover; takeover rate and reasons.
- **Safety:** bad pincode rejections, TMS write failures/retries, duplicate-write attempts blocked by idempotency, STOP opt-outs honoured.
- **Cost:** channel cost per conversation and cost per rescued shipment (target under ₹10).
- **Complaints:** wrong reschedule or "agent promised a discount/refund" reports (target zero).
