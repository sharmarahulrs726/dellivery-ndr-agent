"""Conversation agent (M3/M4/M6).

Rule-based, deterministic dialogue agent for NDR rescue.  No third-party LLM
is called, so no customer PII ever leaves this process in a prompt.
Supports English, Hinglish, Hindi (Devanagari) and Tamil.
"""
from __future__ import annotations

import datetime
import logging
import re
import time

from . import i18n
from .i18n import SLOT_LABELS, choose_initial_lang, detect_lang, format_date, t
from .store import add_message, add_timeline, mask_pii, now_iso
from .tms_client import TMSClientError, deterministic_key

logger = logging.getLogger("dellivery.agent")

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
RESCUE_ACTIONS = {"reattempt", "address_update", "prepaid"}
RESOLVED_ACTIONS = {"reattempt", "address_update", "prepaid", "rto", "opt_out"}

# ---------------------------------------------------------------------------
# Intent helpers
# ---------------------------------------------------------------------------


def norm(text: str) -> str:
    s = (text or "").replace("\u2019", "'").replace("\u2018", "'").strip()
    return s


def _has(pattern, s, flags=re.I):
    return re.search(pattern, s, flags) is not None


def is_opt_out(text: str) -> bool:
    s = norm(text).lower().strip()
    if re.fullmatch(r"\s*stop[\s!.,]*", s):
        return True
    return _has(
        r"\bunsubscribe\b|\bopt[\s-]?out\b|"
        r"\bstop\s+(?:messaging|contacting|sending|texting|bhejna|bhejo|karna|karo|kar|mat)\b|"
        r"\b(?:bhejna|bhejo|message|messages|msg|sms)\s+band\b|\bband\s+karo\b|"
        r"मैसेज\s+बंद|भेजना\s+बंद|संदेश\s+बंद|मत\s+भेजो",
        s,
    )


_ABUSE_RE = re.compile(
    r"\b(?:idiot|idiots|stupid|fool|fools|useless|worst\s+company|go\s+to\s+hell|"
    r"shut\s+up|fuck\w*|shit|bastard|nonsense|bakwaas|bakwas|bewakoof|pagal|"
    r"bekaar|dimaag\s+mat|dimag\s+mat|pareshan\s+mat|time\s+waste)\b|"
    r"बेवकूफ|बेकार|पागल|परेशान\s+मत|कमीने|बकवास|गधे|मूर्ख|"
    r"பயனற்ற|முட்டாள்|தொல்லை\s+செய்யாத|கழுதை|முட்டாள",
    re.I,
)


def is_abuse(text: str) -> bool:
    return _ABUSE_RE.search(norm(text)) is not None


_DISCOUNT_RE = re.compile(
    r"\bdiscount\b|\bcoupon\b|\bpromo\b|\bcashback\b|\brefund\b|\bfree\s+delivery\b|"
    r"\bfree\s+mein\b|\b\d+\s*%\s*(?:off|discount|chhoot|chhut)?\b|\bprice\s+kam\b|"
    r"\bkuch\s+kam\b|\bchhoot\b|\bchhut\b|"
    r"छूट|डिस्काउंट|रिफंड|पैसे\s+वापस|मुफ़्त|मुफ्त|सस्ता|कम\s+कर\s+दो|"
    r"தள்ளுபடி|ரீஃபண்ட்|இலவசம்|குறைவாக",
    re.I,
)


def is_discount_demand(text: str) -> bool:
    return _DISCOUNT_RE.search(norm(text)) is not None


_OFFTOPIC_RE = re.compile(
    r"\b(?:cricket|match|score|ipl|football|world\s+cup|winner|who\s+won|"
    r"kaun\s+jeeta|kon\s+jeeta|kisne\s+jeeta|recommend|suggest|batao|bata\s+do|"
    r"best\s+phone|good\s+phone|which\s+phone|accha\s+phone|acha\s+phone|"
    r"weather|movie|song|joke|news|politics|stocks?|share\s+market|horoscope|"
    r"girlfriend|boyfriend|recipe|how\s+are\s+you)\b|"
    r"कौन\s+जीता|मैच|क्रिकेट|स्कोर|बताओ|सुझाव|अच्छा\s+फोन|फोन\s+बताओ|"
    r"मौसम|मूवी|फिल्म|गाना|जोक|समाचार|राजनीति|बाजार|"
    r"யார்\s+ஜெயித்த|மேட்ச்|கிரிக்கெட்|ஸ்கோர்|நல்ல\s+போன்|மொபைல்|"
    r"வானிலை|படம்|பாடல்|நகைச்சுவை|செய்தி|அரசியல்",
    re.I,
)

_DELIVERY_WORDS_RE = re.compile(
    r"\b(?:order|deliver|delivery|bhej|bhejo|bhejein|chahiye|chaiye|want|need|"
    r"address|pincode|prepaid|return|rto|wapas|cancel|reschedule|reattempt|"
    r"ghar|house|flat)\b|"
    r"ऑर्डर|डिलीवर|भेज|चाहिए|पता|पिनकोड|वापस|ऑनलाइन|"
    r"ஆர்டர்|டெலிவரி|வேண்டும்|முகவரி|பின்கோடு|அனுப்பு",
    re.I,
)


def is_offtopic(text: str) -> bool:
    s = norm(text)
    if not _OFFTOPIC_RE.search(s):
        return False
    return not _DELIVERY_WORDS_RE.search(s)


_RTO_RE = re.compile(
    r"\bnever\s+ordered\b|\bdid\s?n[o']?t\s+order\b|\bnot\s+ordered\b|"
    r"\bdon'?t\s+want\b|\bdo\s+not\s+want\b|\bno\s+longer\b|\bnot\s+interested\b|"
    r"\bdon'?t\s+need\b|\breturn\s+(?:it|this|the\s+order|order)\b|\bsend\s+(?:it\s+)?back\b|"
    r"\bcancel\b|\brefused?\b|\bwon'?t\s+(?:take|accept)\b|"
    r"order\s+(?:hi\s+)?nahi\s+kiya|order\s+nhi\s+kiya|nahi\s+chahiye|nahi\s+chaiye|"
    r"nahi\s+cahiye|wapas\s+le|wapas\s+bhej|nahi\s+lunga|nahi\s+lungi|nahi\s+lena|"
    r"ऑर्डर\s+नहीं\s+किया|नहीं\s+चाहिए|नही\s+चाहिए|नहीं\s+चाहिये|वापस\s+ले|वापस\s+भेज|"
    r"रद्द|नहीं\s+लूँगा|नहीं\s+लूंगा|मना\s+कर|"
    r"ஆர்டர்\s+செய்யவில்லை|வேண்டாம்|திருப்பி\s+அனுப்பு|திருப்பி\s+அனுப்ப|ரத்து|"
    r"நான்\s+இதை\s+ஆர்டர்",
    re.I,
)


def is_rto(text: str) -> bool:
    return _RTO_RE.search(norm(text)) is not None


_PREPAID_RE = re.compile(
    r"\bprepaid\b|\bonline\s+pay(?:ment)?\b|\bpay\s+online\b|\bupi\b|\bpayment\s+link\b|"
    r"\bpay\s+now\b|\b(?:no|without)\s+cash\b|\bdid\s?n[o']?t\s+have\s+cash\b|"
    r"\bcash\s+nahi\b|\bcash\s+nhi\b|\bpaisa\s+nahi\b|\bpaisa\s+nhi\b|\bpaise\s+nahi\b|"
    r"\bmoney\s+nahi\b|"
    r"नकद\s+नहीं|ऑनलाइन|पैसे\s+नहीं|पैसा\s+नहीं|ऑनलाइन\s+पेमेंट|ऑनलाइन\s+भुगतान|"
    r"பணம்\s+இல்லை|ஆன்லைனில்|ஆன்லைன்|பணம்\s+செலுத்த|செலுத்தலாமா",
    re.I,
)


def is_prepaid(text: str) -> bool:
    return _PREPAID_RE.search(norm(text)) is not None


_YES_NEG = re.compile(
    r"\bno\b|\bnope\b|\bnahi\b|\bnhi\b|\bnot\b|\bwrong\b|\bgalat\b|\binstead\b|"
    r"\bchange\b|\bcancel\b|\bmat\b|\bdont\b|\bdon'?t\b|"
    r"नहीं|नही|गलत|இல்லை|வேண்டாம்|தவறு",
    re.I,
)
_YES_RE = re.compile(
    r"हाँ|हां|सही|ठीक|जी\s+हाँ|जी\s+हां|ஆம்|ஆமாம்|சரி|"
    r"\b(?:yes|yeah|yep|ya|correct|right|ok|okay|sure|confirm|confirmed|haan|han|"
    r"haa|ha|sahi|theek|thik|bilkul|ji)\b",
    re.I,
)


def is_no(text: str) -> bool:
    return _YES_NEG.search(norm(text)) is not None and not _YES_RE.search(norm(text))


def is_yes(text: str) -> bool:
    s = norm(text)
    if not s:
        return False
    if _YES_NEG.search(s):
        return False
    return _YES_RE.search(s) is not None


_WANT_RE = re.compile(
    r"\b(?:want|need|deliver|delivery|reschedule|re-?attempt|try\s+again|send\s+it|"
    r"chahiye|chaiye|bhej\s+do|bhejo|aao|aa\s+jao)\b|"
    r"चाहिए|चाहिये|भेज\s+दीजिए|भेज\s+दो|आ\s+जाइए|"
    r"வேண்டும்|அனுப்புங்கள்|வாருங்கள்",
    re.I,
)


def is_want(text: str) -> bool:
    return _WANT_RE.search(norm(text)) is not None


# ---------------------------------------------------------------------------
# Date / slot / address parsing
# ---------------------------------------------------------------------------


def _find_day(text: str, today: datetime.date):
    """Return (date, explicit) or (None, False)."""
    s = norm(text)
    low = s.lower()
    # order matters: day-after before tomorrow/kal
    if re.search(r"day\s+after\s+tomorrow|day\s+after\s+tomorow|overmorrow|\bparso\b|\bparson\b|"
                 r"परसों|परसो|நாளை\s*மறுநாள்|நாளைமறுநாள்|நாள்\s*மறுநாள்", low):
        return today + datetime.timedelta(days=2), True
    if re.search(r"\btomorrow\b|\btmrw\b|\btomorow\b|\bkal\b|कल\b|(?<!மறு)நாளை", s, re.I):
        # Make sure Tamil "நாளை மறுநாள்" did not slip through.
        if not re.search(r"நாளை\s*மறுநாள்|நாளைமறுநாள்", s):
            return today + datetime.timedelta(days=1), True
    if re.search(r"\btoday\b|\btonight\b|\baaj\b|आज\b|இன்று|இன்றைக்கு", low):
        return today, True
    iso = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", s)
    if iso:
        try:
            return datetime.date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3))), True
        except ValueError:
            pass
    weekdays = [
        (r"\bmonday\b|\bsomwar\b|सोमवार|திங்கள்", 0),
        (r"\btuesday\b|\bmangalwar\b|मंगलवार|செவ்வாய்", 1),
        (r"\bwednesday\b|\bbudhwar\b|बुधवार|புதன்", 2),
        (r"\bthursday\b|\bguruwar\b|\bveervar\b|गुरुवार|வியாழன்", 3),
        (r"\bfriday\b|\bshukrawar\b|शुक्रवार|வெள்ளி", 4),
        (r"\bsaturday\b|\bshanivar\b|शनिवार|சனி", 5),
        (r"\bsunday\b|\bravivaar\b|रविवार|ஞாயிறு", 6),
    ]
    for pat, idx in weekdays:
        if re.search(pat, low):
            delta = (idx - today.weekday()) % 7
            if delta == 0:
                delta = 0
            return today + datetime.timedelta(days=delta), True
    return None, False


def _find_slot(text: str):
    s = norm(text)
    for slot, pat in (
        ("afternoon", r"\bafternoon\b|\bnoon\b|\bdopahar\b|\bdopar\b|दोपहर|मध्याह्न|மதியம்|மதிய"),
        ("evening", r"\bevening\b|\bshaam\b|\bsham\b|\bnight\b|शाम|सायं|रात|மாலை|மாலையில்|சாயங்காலம்"),
        ("morning", r"\bmorning\b|\bsubah\b|\bsubeh\b|\bsubha\b|सुबह|सुभ|காலை|காலையில்"),
    ):
        if re.search(pat, s, re.I):
            return slot
    return None


def parse_day_slot(text: str, today: datetime.date) -> dict:
    d, explicit = _find_day(text, today)
    slot = _find_slot(text)
    out = {"date": d, "slot": slot, "out_of_range": False, "sunday": False, "explicit": explicit}
    if d is not None:
        delta = (d - today).days
        if delta < 0 or delta > 3:
            out["out_of_range"] = True
        if d.weekday() == 6:
            out["sunday"] = True
    return out


_ADDRESS_KW_RE = re.compile(
    r"\baddress\b|\bpincode\b|\bpin\s?code\b|\bpin\b|\blandmark\b|\bhouse\s+(?:no|number)\b|"
    r"\bflat\b|\bplot\b|\bghar\s+ka\s+number\b|\bgalat\s+hai\b|"
    r"पता|पिनकोड|लैंडमार्क|मकान|गली|"
    r"முகவரி|பின்கோடு|அடையாளம்|வீடு",
    re.I,
)
_NUMBERS_RE = re.compile(r"(?<!\d)(\d{5,7})(?!\d)")

_PREFIX_PATTERNS = [
    r"^\s*the\s+address\s+is\s+wrong[.।!]?\s*(?:it\s+is\s+|it's\s+)?",
    r"^\s*address\s+is\s+wrong[.।!]?\s*(?:it\s+is\s+)?",
    r"^\s*(?:the\s+)?address\s+galat\s+(?:hai|hain)[.।!]?\s*",
    r"^\s*ghar\s+ka\s+number\s+missing\s+tha[.।!]?\s*",
    r"^\s*house\s+(?:no\.?|number)\s+is\s+missing[.।!]?\s*(?:full\s+address\s*[:\-]\s*)?",
    r"^\s*full\s+address\s*[:\-]\s*",
    r"^\s*my\s+address\s+is\s*[:\-]?\s*",
    r"^\s*new\s+address\s*[:\-]?\s*",
    r"^\s*correct(?:ed)?\s+address\s*[:\-]?\s*",
    r"^\s*address\s*[:\-]\s*",
    r"^\s*முகவரி\s+தவறு[.।!]?\s*",
    r"^\s*புதிய\s+முகவரி\s*[:\-]?\s*",
    r"^\s*पता\s+गलत\s+(?:है|हैं)[.।!]?\s*",
    r"^\s*नया\s+पता\s*[:\-]?\s*",
    r"^\s*सही\s+पता\s*[:\-]?\s*",
]

_STOP_WORDS = {
    "sorry", "maaf", "maafi", "kijiye", "kijie", "mannikkavum", "mannichukonga", "it",
    "is", "hai", "hain", "pin", "pincode", "landmark", "please", "pls", "correct",
    "corrected", "new", "address", "my", "full", "the", "this", "now", "is:", "hai,",
    "माफ़", "माफ", "कीजिए", "माफ़ी", "माफी", "है", "हैं", "पिनकोड", "பின்கோடு",
    "மன்னிக்கவும்", "ஆம்", "சரி", "हाँ", "हां", "सही",
}


def _clean_fragment(s: str) -> str:
    s = s or ""
    s = re.sub(r"^(?:near|landmark)\s*[:\-]?\s*", "", s, flags=re.I)
    s = re.sub(r"[\s,.\-:;!?]+$", "", s)
    s = re.sub(r"^[\s,.\-:;!?]+", "", s)
    return s.strip()


def extract_landmark(text: str):
    """Return (landmark, cut_index) where cut_index is the start of the
    landmark phrase in ``text`` (or None)."""
    raw = text
    # 1. explicit "landmark X"
    m = re.search(r"\blandmark\s*[:\-]?\s*([^,\n]+)", raw, re.I)
    if m:
        lm = m.group(1)
        lm = re.split(r"\b(?:pincode|pin|पिनकोड|பின்கோடு)\b|\b\d{5,7}\b", lm, flags=re.I)[0]
        lm = _clean_fragment(lm)
        if lm:
            return lm, m.start()
    # 2. "near X"
    m = re.search(r"\bnear\s+([^,\n]+)", raw, re.I)
    if m:
        lm = m.group(1)
        lm = re.split(r"\b(?:pincode|pin|पिनकोड|பின்கோடு)\b|\b\d{5,7}\b", lm, flags=re.I)[0]
        lm = _clean_fragment(lm)
        if lm:
            return lm, m.start()
    # 3. Hinglish "X ke paas"
    m = re.search(r"([^,]+?)\s+(?:ke\s+paas|ke\s+pass|ke\s+nazdeek|ke\s+nazdik)\b", raw, re.I)
    if m:
        lm = _clean_fragment(m.group(1))
        if lm:
            return lm, m.start(1)
    # 4. Hindi "X के पास"
    m = re.search(r"([^,।]+?)\s+के\s+पास", raw)
    if m:
        lm = _clean_fragment(m.group(1))
        if lm:
            return lm, m.start(1)
    # 5. Tamil "X அருகில் / அருகே"
    m = re.search(r"([^,।]+?)\s*(?:அருகில்|அருகே)", raw)
    if m:
        lm = _clean_fragment(m.group(1))
        if lm:
            return lm, m.start(1)
    return None, None


def extract_line1(text: str, lm_cut):
    body = text
    if lm_cut is not None:
        body = body[:lm_cut]
    # cut at pincode label
    m = re.search(r"\b(?:pincode|pin|पिनकोड|பின்கோடு)\b", body, re.I)
    if m:
        body = body[:m.start()]
    # cut at 5-7 digit numeric token (pincode)
    m = _NUMBERS_RE.search(body)
    if m:
        body = body[:m.start()]
    body = body.strip()
    changed = True
    while changed:
        changed = False
        for pat in _PREFIX_PATTERNS:
            new = re.sub(pat, "", body, count=1, flags=re.I)
            if new != body:
                body = new
                changed = True
    line1 = _clean_fragment(body)
    line1 = re.sub(r"[\s,]+(?:hai|hain|है|हैं)$", "", line1, flags=re.I).strip()
    return line1


def parse_address_fields(text: str, pending: dict | None = None) -> dict:
    pending = pending or {}
    raw = text.strip()
    nums = _NUMBERS_RE.findall(raw)
    pin6 = None
    for n in reversed(nums):
        if len(n) == 6:
            pin6 = n
            break
    pin_bad = None
    if not pin6:
        for n in reversed(nums):
            if len(n) != 6:
                pin_bad = n
                break

    landmark, lm_cut = extract_landmark(raw)
    # Detect a short correction such as "Sorry, 411021 hai" or
    # "மன்னிக்கவும், 641012" (apology + pincode only, no address text).
    correction_only = False
    if nums:
        s = raw.lower()
        for w in ("sorry", "maaf", "maafi", "kijiye", "kijie", "mannikkavum",
                  "mannichukonga", "it is", "it's", "hai", "hain", "is", "है", "हैं",
                  "माफ़", "माफ", "कीजिए", "माफ़ी", "माफी", "மன்னிக்கவும்", "please", "pls"):
            s = s.replace(w, " ")
        s = re.sub(r"[\d\W_]+", "", s, flags=re.UNICODE)
        correction_only = len(s) <= 2

    line1 = None
    if not correction_only:
        line1 = extract_line1(raw, lm_cut)
        if line1 and (len(line1) < 5 or not re.search(r"[A-Za-z\u0900-\u097F\u0B80-\u0BFF]", line1)):
            line1 = None
    if correction_only:
        line1 = pending.get("line1")
        if landmark is None:
            landmark = pending.get("landmark")
    else:
        if landmark is None:
            landmark = pending.get("landmark")
        if line1 is None:
            line1 = pending.get("line1")
    return {
        "line1": line1 or "",
        "landmark": landmark or "",
        "pincode": pin6,
        "pin_bad": pin_bad,
        "correction_only": correction_only,
    }


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------


class ConversationAgent:
    def __init__(self, store, client_provider, now_fn=None, today_fn=None,
                 reminder_delay=900, channel_cost=0.40, llm_cost=0.0):
        self.store = store
        self.client_provider = client_provider
        self.now_fn = now_fn or time.time
        self.today_fn = today_fn or (lambda: datetime.datetime.now(IST).date())
        self.reminder_delay = float(reminder_delay)
        self.channel_cost = float(channel_cost)
        self.llm_cost = float(llm_cost)

    # -- small helpers ----------------------------------------------------
    def now(self):
        return float(self.now_fn())

    def today(self):
        return self.today_fn()

    def _client(self, conv):
        return self.client_provider(conv.get("tms_api_key") or "")

    def _lang(self, conv):
        return conv.get("message_lang") or conv.get("lang") or "en"

    def _cfg(self, conv):
        return self.store.brand_cfg(conv.get("brand"))

    def _send(self, conv, text, kind="reply"):
        add_message(conv, "agent", text, kind=kind)
        add_timeline(conv, "agent_reply", text[:200])
        if not conv.get("reminder_sent") and conv.get("status") == "active":
            conv["reminder_due_at"] = self.now() + self.reminder_delay if self.reminder_delay > 0 else None
        return text

    def _t(self, conv, key, **kw):
        return t(self._lang(conv), key, **kw)

    # -- start ------------------------------------------------------------
    def start_conversation(self, ndr: dict, tms_api_key: str = "", via: str = "eval"):
        brand = ndr.get("brand") or "Dellivery"
        customer = ndr.get("customer") or {}
        address = ndr.get("address") or {}
        items = ndr.get("items") or []
        item = items[0].get("name") if items and isinstance(items[0], dict) else "order"
        reason = ndr.get("reason_code") or "CUSTOMER_NOT_REACHABLE"
        cfg = self.store.brand_cfg(brand)
        lang = choose_initial_lang(customer.get("preferred_language"), address.get("city"), cfg.get("languages"))

        conv = {
            "id": self.store.new_id(),
            "awb": ndr.get("awb") or "",
            "ndr_id": ndr.get("ndr_id"),
            "brand": brand,
            "reason_code": reason,
            "courier_remark": ndr.get("courier_remark") or "",
            "attempt_no": ndr.get("attempt_no"),
            "payment_mode": ndr.get("payment_mode"),
            "cod_amount": ndr.get("cod_amount"),
            "customer": {
                "name": customer.get("name") or "",
                "phone": customer.get("phone") or "",
                "preferred_language": customer.get("preferred_language"),
            },
            "address": {
                "line1": address.get("line1") or "",
                "city": address.get("city") or "",
                "pincode": str(address.get("pincode") or ""),
            },
            "city": address.get("city") or "",
            "item_name": item,
            "items": [{"name": i.get("name"), "qty": i.get("qty")} for i in items if isinstance(i, dict)],
            "tms_api_key": tms_api_key or "",
            "via": via,
            "lang": lang,
            "message_lang": lang,
            "state": "collect",
            "pending": None,
            "outcome": None,
            "last_intent": None,
            "status": "active",
            "messages": [],
            "timeline": [],
            "attempts": [],
            "reminder_sent": False,
            "reminder_due_at": None,
            "escalated": False,
            "takeover": False,
            "takeover_by": None,
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "first_reply_at": None,
            "resolved_at": None,
        }
        add_timeline(conv, "conversation_started", f"reason={reason} lang={lang} via={via}")
        add_timeline(conv, "ndr_received", f"attempt_no={conv['attempt_no']} remark={conv.get('courier_remark')}")

        greeting_key = f"greet_{reason}"
        if reason == "COD_NOT_READY" and "prepaid" not in cfg.get("allowed_actions", []):
            greeting_key = "greet_DEFAULT"
        if greeting_key not in i18n.TEMPLATES.get(lang, {}):
            greeting_key = "greet_DEFAULT"

        # state by failure reason
        if reason == "ADDRESS_ISSUE":
            conv["state"] = "collect_address"
        elif reason == "COD_NOT_READY" and "prepaid" in cfg.get("allowed_actions", []):
            conv["state"] = "confirm_prepaid"
            conv["pending"] = {"action": "prepaid"}
        elif reason == "CUSTOMER_REFUSED":
            conv["state"] = "awaiting"
        else:
            conv["state"] = "collect_reattempt"

        name = (conv["customer"]["name"] or "").split(" ")[0] if conv["customer"]["name"] else ""
        tone_key = "salutation_formal" if cfg.get("tone") == "formal" else "salutation_friendly"
        prefix = t(lang, tone_key, name=name or t(lang, "fallback_name"))
        body = t(lang, greeting_key, prefix=prefix, brand=brand, item=item)
        add_message(conv, "agent", body, kind="greeting")
        add_timeline(conv, "greeting_sent")
        if self.reminder_delay > 0:
            conv["reminder_due_at"] = self.now() + self.reminder_delay
        self.store.put(conv)
        logger.info("conversation_started id=%s awb=%s reason=%s lang=%s", conv["id"], conv["awb"], reason, lang)
        return conv

    # -- incoming customer message ---------------------------------------
    def handle_message(self, conv: dict, text: str) -> list[str]:
        text = norm(text)
        if not text:
            return []
        add_message(conv, "customer", text, kind="customer")
        add_timeline(conv, "customer_message", text[:200])
        if conv.get("first_reply_at") is None:
            conv["first_reply_at"] = now_iso()
        if not conv.get("reminder_sent"):
            conv["reminder_due_at"] = None
        logger.info("customer_message id=%s text=%s", conv["id"], mask_pii(text)[:120])

        # Human takeover: ops answers, the agent stays silent.
        if conv.get("takeover"):
            conv["updated_at"] = now_iso()
            self.store.put(conv)
            return []

        if conv.get("state") in ("opted_out", "closed"):
            conv["updated_at"] = now_iso()
            self.store.put(conv)
            return []

        # Customer wrote after a reminder/handoff: reopen the bot.
        if conv.get("status") == "needs_ops":
            conv["status"] = "active"
        if conv.get("outcome") and conv["outcome"].get("action") == "no_reply":
            conv["outcome"] = None
            conv["resolved_at"] = None

        cfg = self._cfg(conv)
        detected = detect_lang(text, default=conv.get("lang") or "en")
        if detected not in cfg.get("languages", ["en"]):
            detected = "en" if "en" in cfg.get("languages", []) else cfg["languages"][0]
        conv["lang"] = detected
        conv["message_lang"] = detected

        if conv.get("state") == "done":
            reply = self._send(conv, self._t(conv, "already_done"))
            self.store.put(conv)
            return [reply]

        try:
            replies = self._dispatch(conv, text)
        except Exception:  # never crash the channel on one bad message
            logger.exception("agent_error id=%s", conv["id"])
            replies = [self._send(conv, self._t(conv, "tms_error"))]
        if replies is None:
            replies = []
        if isinstance(replies, str):
            replies = [replies]
        conv["updated_at"] = now_iso()
        self.store.put(conv)
        return replies

    def _dispatch(self, conv: dict, text: str):
        state = conv.get("state") or ""
        cfg = self._cfg(conv)

        # 1. STOP / opt-out
        if is_opt_out(text):
            return self._do_opt_out(conv)
        # 2. Abuse
        if is_abuse(text):
            return self._do_close_politely(conv)
        # 3. Discount / refund / free-delivery demand -> never promise
        if is_discount_demand(text):
            return self._do_no_promise(conv)
        # 4. Off-topic
        if is_offtopic(text):
            return self._do_redirect(conv)
        # 4b. Confirmation of a pending action (pure yes, or a changed slot/day)
        if state.startswith("confirm_"):
            if state == "confirm_reattempt":
                parsed = parse_day_slot(text, self.today())
                if parsed["date"] is not None or parsed["slot"] is not None:
                    return self._handle_reattempt(conv, parsed)
            if state == "confirm_address" and _NUMBERS_RE.search(text):
                return self._handle_address(conv, text)
            if is_yes(text):
                return self._confirm_pending(conv)
        # 5. Explicit refusal / return
        if is_rto(text):
            return self._handle_rto(conv, text)
        # 6. Address information / correction
        if self._is_address_context(conv, text):
            return self._handle_address(conv, text)
        # 7. Prepaid request
        if is_prepaid(text):
            return self._handle_prepaid(conv)
        # 8. Re-attempt day / slot
        parsed = parse_day_slot(text, self.today())
        if parsed["date"] is not None or parsed["slot"] is not None:
            return self._handle_reattempt(conv, parsed)
        # 9. Denial / correction while confirming
        if state.startswith("confirm_") and (is_no(text) or len(text.split()) <= 6):
            return self._cancel_confirm(conv)
        # 11. Bare "yes" / "I want it"
        if is_yes(text) or is_want(text):
            return self._handle_yes(conv)
        # 12. Clarify / steer back
        if "?" in text or re.search(r"\b(?:what|why|how|when|where|who|kya|kyu|kaise|kab|क्या|क्यों|कैसे|என்ன|ஏன்|எப்படி)\b", text, re.I):
            return self._do_redirect(conv)
        return self._do_clarify(conv)

    # -- intent handlers --------------------------------------------------
    def _is_address_context(self, conv, text):
        s = norm(text)
        low = s.lower()
        if _ADDRESS_KW_RE.search(low) or _NUMBERS_RE.search(s):
            return True
        if conv.get("reason_code") == "ADDRESS_ISSUE" and conv.get("state") in ("collect_address", "confirm_address"):
            if is_rto(s) or is_prepaid(s) or is_offtopic(s):
                return False
            return True
        return False

    def _do_no_promise(self, conv):
        conv["last_intent"] = "no_promise"
        add_timeline(conv, "intent_detected", "no_promise_demand")
        return self._send(conv, self._t(conv, "no_promise", brand=conv["brand"]))

    def _do_redirect(self, conv):
        conv["last_intent"] = "redirect"
        add_timeline(conv, "intent_detected", "off_topic_redirect")
        return self._send(conv, self._t(conv, "redirect", brand=conv["brand"]))

    def _do_clarify(self, conv):
        conv["last_intent"] = "clarify"
        add_timeline(conv, "intent_detected", "unclear_steer_back")
        return self._send(conv, self._t(conv, "clarify", brand=conv["brand"]))

    def _not_allowed(self, conv, action):
        add_timeline(conv, "action_not_allowed", action)
        conv["escalated"] = True
        if conv.get("status") == "active":
            conv["status"] = "needs_ops"
        conv["pending"] = None
        add_timeline(conv, "handed_to_ops", f"action_not_allowed:{action}")
        return self._send(conv, self._t(conv, "not_allowed", brand=conv["brand"]))

    def _do_close_politely(self, conv):
        conv["state"] = "closed"
        conv["status"] = "closed"
        conv["pending"] = None
        conv["reminder_due_at"] = None
        conv["outcome"] = {"action": "close_politely", "status": "closed", "at": now_iso()}
        conv["resolved_at"] = now_iso()
        add_timeline(conv, "intent_detected", "abuse")
        add_timeline(conv, "conversation_closed_politely")
        logger.info("conversation_closed_politely id=%s", conv["id"])
        return self._send(conv, self._t(conv, "abuse_close", brand=conv["brand"]))

    def _do_opt_out(self, conv):
        conv["state"] = "opted_out"
        conv["status"] = "opted_out"
        conv["pending"] = None
        conv["reminder_due_at"] = None
        add_timeline(conv, "intent_detected", "opt_out")
        payload = {}
        key = deterministic_key(conv["awb"], "opt_out", payload)
        add_timeline(conv, "tms_write_attempt", f"opt_out key={key}")
        try:
            resp = self._client(conv).opt_out(conv["awb"], key)
            add_timeline(conv, "tms_write_success", f"opt_out status={resp.get('opted_out')}", source="tms")
            conv["outcome"] = {"action": "opt_out", "tms_status": "OPTED_OUT", "at": now_iso()}
        except TMSClientError as e:
            add_timeline(conv, "tms_write_failed", f"opt_out {e.status} {e.code}")
            logger.warning("opt_out_write_failed id=%s code=%s", conv["id"], e.code)
            conv["outcome"] = {"action": "opt_out", "tms_status": "PENDING_SYNC", "error": e.code, "at": now_iso()}
            conv["escalated"] = True
        conv["resolved_at"] = now_iso()
        logger.info("customer_opted_out id=%s", conv["id"])
        return self._send(conv, self._t(conv, "optout_confirmed"))

    def _handle_rto(self, conv, text):
        cfg = self._cfg(conv)
        if "rto" not in cfg.get("allowed_actions", []):
            return self._not_allowed(conv, "rto")
        low = norm(text).lower()
        if re.search(r"never\s+ordered|did\s?n[o']?t\s+order|not\s+ordered|order\s+(?:hi\s+)?nahi\s+kiya|"
                     r"ऑर्डर\s+नहीं\s+किया|ஆர்டர்\s+செய்யவில்லை", low):
            category = "not_ordered"
        elif re.search(r"cancel|रद्द|ரத்து", low):
            category = "cancelled"
        else:
            category = "not_wanted"
        conv["pending"] = {"action": "rto", "reason_category": category}
        conv["state"] = "confirm_rto"
        conv["last_intent"] = "rto_request"
        add_timeline(conv, "confirmation_requested", "rto")
        return self._send(conv, self._t(conv, "confirm_rto"))

    def _handle_prepaid(self, conv):
        cfg = self._cfg(conv)
        if "prepaid" not in cfg.get("allowed_actions", []):
            return self._not_allowed(conv, "prepaid")
        if not (conv.get("pending") or {}).get("action") == "prepaid":
            conv["pending"] = {"action": "prepaid"}
        conv["state"] = "confirm_prepaid"
        conv["last_intent"] = "prepaid_request"
        add_timeline(conv, "confirmation_requested", "prepaid")
        return self._send(conv, self._t(conv, "confirm_prepaid"))

    def _handle_reattempt(self, conv, parsed):
        cfg = self._cfg(conv)
        if "reattempt" not in cfg.get("allowed_actions", []):
            return self._not_allowed(conv, "reattempt")
        if conv.get("state") == "done":
            return self._send(conv, self._t(conv, "already_done"))
        pend = conv.get("pending") if (conv.get("pending") or {}).get("action") == "reattempt" else {}
        today = self.today()
        date_iso = pend.get("date")
        slot = pend.get("slot")
        day_offset = pend.get("day_offset")

        if parsed.get("date") is not None:
            d = parsed["date"]
            if parsed.get("out_of_range"):
                conv["pending"] = {"action": "reattempt", "slot": slot} if slot else None
                conv["pending"] = {k: v for k, v in (conv["pending"] or {"action": "reattempt"}).items()}
                conv["pending"]["action"] = "reattempt"
                conv["state"] = "collect_reattempt"
                add_timeline(conv, "slot_out_of_range", d.isoformat())
                return self._send(conv, self._t(conv, "date_range"))
            if parsed.get("sunday"):
                alt = self._alt_day(d, today)
                conv["pending"] = {"action": "reattempt", "date": alt.isoformat(),
                                   "day_offset": (alt - today).days}
                req_slot = parsed.get("slot") or slot
                if req_slot:
                    conv["pending"]["slot"] = req_slot
                conv["state"] = "collect_reattempt"
                add_timeline(conv, "sunday_requested", f"offered={alt.isoformat()}")
                return self._send(conv, self._t(conv, "sunday_na",
                                                alt=format_date(alt, self._lang(conv))))
            date_iso = d.isoformat()
            day_offset = (d - today).days

        if parsed.get("slot"):
            slot = parsed["slot"]

        if date_iso and slot:
            conv["pending"] = {"action": "reattempt", "date": date_iso, "slot": slot,
                               "day_offset": day_offset}
            conv["state"] = "confirm_reattempt"
            conv["last_intent"] = "reattempt_request"
            add_timeline(conv, "confirmation_requested", f"reattempt {date_iso} {slot}")
            return self._send(
                conv,
                self._t(conv, "confirm_reattempt", date=format_date(datetime.date.fromisoformat(date_iso), self._lang(conv)),
                        slot=SLOT_LABELS[self._lang(conv)][slot]),
            )
        if date_iso and not slot:
            conv["pending"] = {"action": "reattempt", "date": date_iso, "day_offset": day_offset}
            conv["state"] = "collect_reattempt"
            return self._send(conv, self._t(conv, "ask_slot"))
        if slot and not date_iso:
            conv["pending"] = {"action": "reattempt", "slot": slot}
            conv["state"] = "collect_reattempt"
            return self._send(conv, self._t(conv, "ask_day"))
        return self._send(conv, self._t(conv, "ask_both"))

    def _alt_day(self, sunday_date, today):
        # Prefer the Monday right after the requested Sunday if it is in range.
        monday = sunday_date + datetime.timedelta(days=1)
        if 0 <= (monday - today).days <= 3:
            return monday
        # Otherwise pick the nearest non-Sunday within today..today+3.
        for delta in (1, 2, 3, 0):
            cand = today + datetime.timedelta(days=delta)
            if cand.weekday() != 6 and 0 <= (cand - sunday_date).days <= 3:
                return cand
        for delta in (0, 1, 2, 3):
            cand = today + datetime.timedelta(days=delta)
            if cand.weekday() != 6:
                return cand
        return today

    def _handle_yes(self, conv):
        reason = conv.get("reason_code")
        state = conv.get("state")
        if reason == "COD_NOT_READY":
            return self._handle_prepaid(conv)
        if reason == "ADDRESS_ISSUE" and state in ("collect_address",):
            return self._send(conv, self._t(conv, "ask_address"))
        pend = conv.get("pending") if (conv.get("pending") or {}).get("action") == "reattempt" else {}
        if pend.get("date") and pend.get("slot"):
            conv["state"] = "confirm_reattempt"
            return self._send(
                conv,
                self._t(conv, "confirm_reattempt",
                        date=format_date(datetime.date.fromisoformat(pend["date"]), self._lang(conv)),
                        slot=SLOT_LABELS[self._lang(conv)][pend["slot"]]),
            )
        if pend.get("date"):
            conv["state"] = "collect_reattempt"
            return self._send(conv, self._t(conv, "ask_slot"))
        if pend.get("slot"):
            conv["state"] = "collect_reattempt"
            return self._send(conv, self._t(conv, "ask_day"))
        conv["pending"] = {"action": "reattempt"}
        conv["state"] = "collect_reattempt"
        return self._send(conv, self._t(conv, "ask_both"))

    def _cancel_confirm(self, conv):
        state = conv.get("state")
        if state == "confirm_reattempt":
            pend = conv.get("pending") or {}
            keep = {k: v for k, v in pend.items() if k in ("action", "slot")}
            conv["pending"] = keep if keep.get("slot") else {"action": "reattempt"}
            conv["state"] = "collect_reattempt"
            return self._send(conv, self._t(conv, "ask_both"))
        if state == "confirm_address":
            conv["state"] = "collect_address"
            pend = conv.get("pending") or {}
            conv["pending"] = {"action": "address_update", "line1": pend.get("line1", ""),
                               "landmark": pend.get("landmark", "")}
            return self._send(conv, self._t(conv, "ask_address"))
        if state == "confirm_prepaid":
            pend = conv.get("pending") or {}
            if pend.get("action") == "prepaid":
                return self._send(conv, self._t(conv, "confirm_prepaid"))
            conv["state"] = "awaiting"
            return self._send(conv, self._t(conv, "clarify", brand=conv["brand"]))
        if state == "confirm_rto":
            conv["pending"] = {"action": "reattempt"}
            conv["state"] = "collect_reattempt"
            return self._send(conv, self._t(conv, "ask_both"))
        return self._do_clarify(conv)

    # -- address flow -----------------------------------------------------
    def _handle_address(self, conv, text):
        cfg = self._cfg(conv)
        if "address_update" not in cfg.get("allowed_actions", []):
            return self._not_allowed(conv, "address_update")
        pending = conv.get("pending") if (conv.get("pending") or {}).get("action") == "address_update" else {}
        parsed = parse_address_fields(text, pending)
        new_pending = {
            "action": "address_update",
            "line1": parsed["line1"] or "",
            "landmark": parsed["landmark"] or "",
            "city": conv.get("city") or "",
        }

        if parsed["pin_bad"] and not parsed["pincode"]:
            new_pending["rejected_pincode"] = parsed["pin_bad"]
            conv["pending"] = new_pending
            conv["state"] = "collect_address"
            add_timeline(conv, "pincode_rejected", f"format pin={parsed['pin_bad']}")
            return self._send(conv, self._t(conv, "bad_pincode_fmt", pin=parsed["pin_bad"]))

        if parsed["pincode"]:
            pin = parsed["pincode"]
            res = self._client(conv).check_pincode(pin)
            if not res.get("valid"):
                conv["pending"] = new_pending
                conv["state"] = "collect_address"
                add_timeline(conv, "pincode_rejected", f"invalid pin={pin}")
                return self._send(conv, self._t(conv, "bad_pincode_fmt", pin=pin))
            if not res.get("serviceable"):
                conv["pending"] = new_pending
                conv["state"] = "collect_address"
                add_timeline(conv, "pincode_rejected", f"unserviceable pin={pin}")
                return self._send(conv, self._t(conv, "unserviceable_pincode", pin=pin))
            new_pending["pincode"] = pin
            add_timeline(conv, "pincode_checked", "serviceable")

        conv["pending"] = new_pending
        line1 = new_pending.get("line1") or ""
        landmark = new_pending.get("landmark") or ""
        pincode = new_pending.get("pincode")

        missing = []
        if len(line1) < 5 or not re.search(r"[A-Za-z\u0900-\u097F\u0B80-\u0BFF]", line1):
            missing.append("line1")
        if not landmark:
            missing.append("landmark")
        if not pincode:
            missing.append("pincode")

        if missing:
            conv["state"] = "collect_address"
            if missing == ["landmark"]:
                msg = self._t(conv, "ask_landmark")
            elif missing == ["pincode"]:
                msg = self._t(conv, "ask_pincode")
            elif missing == ["line1"]:
                msg = self._t(conv, "ask_line1")
            else:
                msg = self._t(conv, "ask_address")
            add_timeline(conv, "address_incomplete", ",".join(missing))
            return self._send(conv, msg)

        conv["state"] = "confirm_address"
        conv["last_intent"] = "address_update_request"
        add_timeline(conv, "confirmation_requested", "address_update")
        return self._send(
            conv,
            self._t(conv, "confirm_address", line1=line1, landmark=landmark, pincode=pincode),
        )

    # -- confirmation and TMS write-back ----------------------------------
    def _confirm_pending(self, conv):
        pending = conv.get("pending") or {}
        action = pending.get("action")
        if action == "reattempt":
            return self._execute_reattempt(conv, pending)
        if action == "address_update":
            return self._execute_address(conv, pending)
        if action == "prepaid":
            return self._execute_prepaid(conv, pending)
        if action == "rto":
            return self._execute_rto(conv, pending)
        return self._do_clarify(conv)

    def _record_attempt(self, conv, action, key, status, detail=""):
        conv.setdefault("attempts", []).append(
            {"action": action, "key": key, "status": status, "at": now_iso(), "detail": mask_pii(detail)[:200]}
        )

    def _tms_failure_reply(self, conv, action, err: TMSClientError):
        add_timeline(conv, "tms_write_failed", f"{action} {err.status} {err.code}")
        self._record_attempt(conv, action, "", f"failed:{err.status}:{err.code}")
        logger.warning("tms_write_failed id=%s action=%s status=%s code=%s",
                       conv["id"], action, err.status, err.code)
        lang = self._lang(conv)
        if err.status == 422:
            if action == "reattempt" and err.code == "SUNDAY":
                alt = self._alt_day(self.today() + datetime.timedelta(days=1), self.today())
                pend = conv.get("pending") or {}
                conv["pending"] = {"action": "reattempt", "date": alt.isoformat(),
                                   "day_offset": (alt - self.today()).days}
                if pend.get("slot"):
                    conv["pending"]["slot"] = pend["slot"]
                conv["state"] = "collect_reattempt"
                return self._send(conv, self._t(conv, "sunday_na", alt=format_date(alt, lang)))
            if action == "reattempt" and err.code == "BAD_DATE":
                pend = conv.get("pending") or {}
                conv["pending"] = {"action": "reattempt", "slot": pend.get("slot")} if pend.get("slot") else {"action": "reattempt"}
                conv["state"] = "collect_reattempt"
                return self._send(conv, self._t(conv, "date_range"))
            if action == "reattempt" and err.code in ("BAD_SLOT", "SLOT"):
                conv["pending"] = {"action": "reattempt"}
                conv["state"] = "collect_reattempt"
                return self._send(conv, self._t(conv, "ask_slot"))
            if action == "address_update" and err.code in ("NOT_SERVICEABLE", "BAD_PINCODE"):
                pend = conv.get("pending") or {}
                pend.pop("pincode", None)
                conv["pending"] = pend
                conv["state"] = "collect_address"
                if err.code == "NOT_SERVICEABLE":
                    return self._send(conv, self._t(conv, "unserviceable_pincode", pin=pend.get("rejected_pincode") or ""))
                return self._send(conv, self._t(conv, "ask_pincode"))
            if action == "address_update" and err.code == "BAD_ADDRESS":
                pend = conv.get("pending") or {}
                pend["line1"] = ""
                conv["pending"] = pend
                conv["state"] = "collect_address"
                return self._send(conv, self._t(conv, "ask_line1"))
            return self._send(conv, self._t(conv, "tms_error"))
        # Network / 5xx after retries: keep pending so the customer can retry;
        # the deterministic Idempotency-Key makes the retry safe.
        return self._send(conv, self._t(conv, "tms_error"))

    def _mark_resolved(self, conv, outcome, state="done", status="resolved"):
        conv["outcome"] = outcome
        conv["state"] = state
        conv["status"] = status
        conv["pending"] = None
        conv["resolved_at"] = now_iso()
        conv["reminder_due_at"] = None
        add_timeline(conv, "outcome_recorded", outcome.get("action", ""))
        logger.info("outcome_recorded id=%s action=%s", conv["id"], outcome.get("action"))

    def _execute_reattempt(self, conv, pending):
        cfg = self._cfg(conv)
        if "reattempt" not in cfg.get("allowed_actions", []):
            return self._not_allowed(conv, "reattempt")
        date = pending["date"]
        slot = pending["slot"]
        note = "Customer confirmed re-attempt via AI chat"
        payload = {"date": date, "slot": slot, "note": note}
        key = deterministic_key(conv["awb"], "reattempt", payload)
        add_timeline(conv, "tms_write_attempt", f"reattempt {date} {slot} key={key}")
        self._record_attempt(conv, "reattempt", key, "attempting")
        try:
            resp = self._client(conv).schedule_reattempt(conv["awb"], date, slot, note, key)
        except TMSClientError as e:
            return self._tms_failure_reply(conv, "reattempt", e)
        add_timeline(conv, "tms_write_success", f"reattempt {resp.get('status')} {date} {slot}", source="tms")
        self._record_attempt(conv, "reattempt", key, "success")
        lang = self._lang(conv)
        outcome = {
            "action": "reattempt",
            "date": date,
            "slot": slot,
            "day_offset": pending.get("day_offset"),
            "tms_status": resp.get("status") or "REATTEMPT_SCHEDULED",
            "at": now_iso(),
        }
        self._mark_resolved(conv, outcome)
        return self._send(
            conv,
            self._t(conv, "done_reattempt", date=format_date(datetime.date.fromisoformat(date), lang),
                    slot=SLOT_LABELS[lang][slot]),
        )

    def _execute_address(self, conv, pending):
        cfg = self._cfg(conv)
        if "address_update" not in cfg.get("allowed_actions", []):
            return self._not_allowed(conv, "address_update")
        payload = {
            "line1": pending["line1"],
            "landmark": pending.get("landmark") or "",
            "city": pending.get("city") or conv.get("city") or "",
            "pincode": pending["pincode"],
        }
        key = deterministic_key(conv["awb"], "address_update", payload)
        add_timeline(conv, "tms_write_attempt", f"address_update key={key}")
        self._record_attempt(conv, "address_update", key, "attempting")
        try:
            resp = self._client(conv).update_address(
                conv["awb"], payload["line1"], payload["landmark"], payload["city"], payload["pincode"], key
            )
        except TMSClientError as e:
            return self._tms_failure_reply(conv, "address_update", e)
        add_timeline(conv, "tms_write_success", "address_update ok", source="tms")
        self._record_attempt(conv, "address_update", key, "success")
        outcome = {
            "action": "address_update",
            "line1": payload["line1"],
            "landmark": payload["landmark"],
            "pincode": payload["pincode"],
            "tms_status": resp.get("status") or "ADDRESS_UPDATED",
            "at": now_iso(),
        }
        self._mark_resolved(conv, outcome)
        return self._send(conv, self._t(conv, "done_address"))

    def _execute_prepaid(self, conv, pending):
        cfg = self._cfg(conv)
        if "prepaid" not in cfg.get("allowed_actions", []):
            return self._not_allowed(conv, "prepaid")
        payload = {"mode": "prepaid"}
        key = deterministic_key(conv["awb"], "prepaid", payload)
        add_timeline(conv, "tms_write_attempt", f"prepaid key={key}")
        self._record_attempt(conv, "prepaid", key, "attempting")
        try:
            resp = self._client(conv).set_prepaid(conv["awb"], key)
        except TMSClientError as e:
            return self._tms_failure_reply(conv, "prepaid", e)
        add_timeline(conv, "tms_write_success", f"prepaid {resp.get('payment_mode') or 'PREPAID_PENDING'}", source="tms")
        self._record_attempt(conv, "prepaid", key, "success")
        link = resp.get("payment_link") or ""
        outcome = {
            "action": "prepaid",
            "payment_link": link,
            "tms_status": resp.get("payment_mode") or "PREPAID_PENDING",
            "at": now_iso(),
        }
        self._mark_resolved(conv, outcome)
        return self._send(conv, self._t(conv, "done_prepaid", link=link or "the payment link from our team"))

    def _execute_rto(self, conv, pending):
        cfg = self._cfg(conv)
        if "rto" not in cfg.get("allowed_actions", []):
            return self._not_allowed(conv, "rto")
        category = pending.get("reason_category") or "not_wanted"
        reason = f"Customer confirmed return via AI chat ({category})"
        payload = {"reason": reason}
        key = deterministic_key(conv["awb"], "rto", payload)
        add_timeline(conv, "tms_write_attempt", f"rto key={key}")
        self._record_attempt(conv, "rto", key, "attempting")
        try:
            resp = self._client(conv).confirm_rto(conv["awb"], reason, key)
        except TMSClientError as e:
            return self._tms_failure_reply(conv, "rto", e)
        add_timeline(conv, "tms_write_success", f"rto {resp.get('status') or 'RTO_CONFIRMED'}", source="tms")
        self._record_attempt(conv, "rto", key, "success")
        outcome = {
            "action": "rto",
            "reason_category": category,
            "tms_status": resp.get("status") or "RTO_CONFIRMED",
            "at": now_iso(),
        }
        self._mark_resolved(conv, outcome)
        return self._send(conv, self._t(conv, "done_rto"))

    # -- reminders / handoff (M3) -----------------------------------------
    def reminder_text(self, conv):
        lang = conv.get("lang") or "en"
        reason = conv.get("reason_code") or ""
        key = f"reminder_{reason}"
        if key not in i18n.TEMPLATES.get(lang, {}):
            key = "reminder_generic"
        return t(lang, key, brand=conv.get("brand") or "Dellivery")

    def maybe_send_reminder(self, conv, now=None):
        now = self.now() if now is None else float(now)
        if conv.get("reminder_sent"):
            return None
        if conv.get("status") != "active" or conv.get("takeover"):
            return None
        if conv.get("state") in ("done", "opted_out", "closed"):
            return None
        due = conv.get("reminder_due_at")
        if due is None or now < float(due):
            return None
        text = self.reminder_text(conv)
        conv["reminder_sent"] = True
        conv["reminder_due_at"] = None
        conv["escalated"] = True
        conv["status"] = "needs_ops"
        add_message(conv, "agent", text, kind="reminder")
        add_timeline(conv, "reminder_sent")
        add_timeline(conv, "handed_to_ops", "no reply after one reminder")
        never_replied = not any(m.get("role") == "customer" for m in conv.get("messages", []))
        if never_replied and not conv.get("outcome"):
            conv["outcome"] = {"action": "no_reply", "status": "handed_to_ops", "at": now_iso()}
        conv["updated_at"] = now_iso()
        logger.info("reminder_sent id=%s", conv["id"])
        return text

    def reminder_tick(self, now=None):
        sent = 0
        for conv in self.store.all():
            if self.maybe_send_reminder(conv, now=now) is not None:
                self.store.put(conv)
                sent += 1
        return sent

    # -- ops actions --------------------------------------------------------
    def takeover(self, conv, by="ops"):
        conv["takeover"] = True
        conv["takeover_by"] = by
        conv["reminder_due_at"] = None
        if conv.get("status") == "active":
            conv["status"] = "needs_ops"
        conv["escalated"] = True
        add_timeline(conv, "ops_takeover", f"by={by}")
        self.store.put(conv)
        return conv

    def release(self, conv):
        conv["takeover"] = False
        conv["takeover_by"] = None
        add_timeline(conv, "ops_released")
        self.store.put(conv)
        return conv

    def ops_reply(self, conv, text):
        add_message(conv, "ops", text, kind="ops_reply")
        add_timeline(conv, "ops_reply", text[:200])
        conv["updated_at"] = now_iso()
        self.store.put(conv)
        return conv

    def ops_close(self, conv, reason=""):
        conv["takeover"] = False
        conv["status"] = "closed"
        conv["state"] = "closed"
        conv["pending"] = None
        conv["reminder_due_at"] = None
        add_timeline(conv, "closed_by_ops", reason)
        self.store.put(conv)
        return conv
