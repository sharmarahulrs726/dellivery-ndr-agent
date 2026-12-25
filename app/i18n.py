"""Multilingual templates and language helpers (en, hinglish, hi, ta)."""
from __future__ import annotations

import datetime
import re

LANGS = ("en", "hinglish", "hi", "ta")

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")

_HINGLISH_HINTS = {
    "hai", "hain", "nahi", "nahin", "nhi", "haan", "han", "ha", "kya", "kyun", "kyu",
    "karo", "kardo", "kar", "karna", "kijiye", "kripya", "bhejo", "bhejein", "bhej",
    "chahiye", "chaiye", "chahta", "chahti", "tha", "thi", "the", "mein", "me", "se",
    "ka", "ki", "ke", "ko", "aur", "par", "bhaiya", "bhai", "sahi", "galat", "theek",
    "thik", "aaj", "kal", "parso", "subah", "dopahar", "shaam", "sham", "ghar", "paisa",
    "paise", "cash", "abhi", "baad", "wapas", "mat", "dimaag", "bekaar", "pagal", "band",
    "nahin", "bol", "raha", "hoon", "hun", "aap", "tum", "log", "mera", "meri", "apna",
    "batao", "bata", "do", "dena", "de", "jayega", "aa", "jao", "ja", "lena", "lunga",
    "karunga", "karva", "address", "pin", "landmark", "sorry", "phone", "order", "delivery",
}


def detect_lang(text: str, default: str = "en") -> str:
    """Detect language from script first, then Roman-Hindi hints."""
    if not text:
        return default
    if _DEVANAGARI_RE.search(text):
        return "hi"
    if _TAMIL_RE.search(text):
        return "ta"
    words = re.findall(r"[a-zA-Z]+", text.lower())
    if not words:
        return default
    hits = sum(1 for w in words if w in _HINGLISH_HINTS)
    # Hindi words that are also common English are few; 1 strong hit is enough
    # for short replies like "Haan sahi hai" or "kal dopahar".
    if hits >= 1 and (hits / max(len(words), 1) >= 0.2 or hits >= 2):
        return "hinglish"
    return "en"


def choose_initial_lang(preferred, city, cfg_langs):
    lang = (preferred or "").strip().lower()
    if lang in ("hi", "hindi", "hin"):
        lang = "hi"
    elif lang in ("ta", "tamil"):
        lang = "ta"
    elif lang in ("hinglish", "hi-en"):
        lang = "hinglish"
    elif lang in ("en", "english"):
        lang = "en"
    else:
        lang = None
    if not lang:
        c = (city or "").lower()
        if any(x in c for x in ("chennai", "coimbatore", "madurai", "tiruchirappalli", "trichy",
                                "salem", "tirunelveli", "vellore", "erode", "thanjavur", "tirupur")):
            lang = "ta"
        elif any(x in c for x in ("lucknow", "kanpur", "varanasi", "prayagraj", "patna", "bhopal",
                                  "jaipur", "agra", "meerut", "delhi", "ghaziabad", "noida")):
            lang = "hinglish"
        else:
            lang = "en"
    if cfg_langs and lang not in cfg_langs:
        lang = "en" if "en" in cfg_langs else cfg_langs[0]
    return lang


_WEEKDAYS = {
    "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    "hinglish": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    "hi": ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"],
    "ta": ["திங்கள்", "செவ்வாய்", "புதன்", "வியாழன்", "வெள்ளி", "சனி", "ஞாயிறு"],
}
_MONTHS = {
    "en": ["January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"],
    "hinglish": ["January", "February", "March", "April", "May", "June", "July", "August",
                 "September", "October", "November", "December"],
    "hi": ["जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त",
           "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"],
    "ta": ["ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்", "ஜூலை", "ஆகஸ்ட்",
           "செப்டம்பர்", "அக்டோபர்", "நவம்பர்", "டிசம்பர்"],
}


def format_date(d: datetime.date, lang: str = "en") -> str:
    wd = _WEEKDAYS.get(lang, _WEEKDAYS["en"])[d.weekday()]
    mo = _MONTHS.get(lang, _MONTHS["en"])[d.month - 1]
    return f"{wd}, {d.day} {mo}"


SLOT_LABELS = {
    "en": {"morning": "morning (9am-12pm)", "afternoon": "afternoon (12pm-4pm)", "evening": "evening (4pm-8pm)"},
    "hinglish": {"morning": "subah (9-12)", "afternoon": "dopahar (12-4)", "evening": "shaam (4-8)"},
    "hi": {"morning": "सुबह (9-12 बजे)", "afternoon": "दोपहर (12-4 बजे)", "evening": "शाम (4-8 बजे)"},
    "ta": {"morning": "காலை (9-12)", "afternoon": "மதியம் (12-4)", "evening": "மாலை (4-8)"},
}


TEMPLATES = {
    "en": {
        "salutation_friendly": "Hi {name}!",
        "salutation_formal": "Hello {name},",
        "fallback_name": "there",
        "greet_CUSTOMER_NOT_REACHABLE": "{prefix} This is {brand} customer support. We tried to deliver your {item} order today, but our courier could not reach you. Would you like us to try again? Tell us a day (today, tomorrow or day after) and a time slot (morning, afternoon or evening).",
        "greet_ADDRESS_ISSUE": "{prefix} This is {brand} customer support. We tried to deliver your {item} order, but the delivery address is incomplete or wrong. Please reply with your full address: house/flat number and street, a nearby landmark, and your 6-digit pincode.",
        "greet_COD_NOT_READY": "{prefix} This is {brand} customer support. Your {item} order is Cash on Delivery. You can pay online instead (prepaid) and we will deliver it again. Reply YES to switch to prepaid.",
        "greet_CUSTOMER_REFUSED": "{prefix} This is {brand} customer support. Our courier marked your {item} order as refused. Do you still want the delivery? Reply YES to schedule another attempt, or say RETURN if you want to send it back.",
        "greet_FUTURE_DELIVERY_REQUESTED": "{prefix} This is {brand} customer support. You asked us to deliver your {item} order later. Tell us a day (today, tomorrow or day after) and a time slot (morning, afternoon or evening), and we will schedule it.",
        "greet_DEFAULT": "{prefix} This is {brand} customer support about your {item} order. Tell us how we can help: schedule a re-attempt, correct the address, pay online or return the order.",
        "ask_both": "Please tell us a day (today, tomorrow or day after) and a time slot (morning, afternoon or evening).",
        "ask_day": "Which day works for you: today, tomorrow or day after?",
        "ask_slot": "Which time slot works for you: morning, afternoon or evening?",
        "ask_address": "Please share your full address: house/flat number and street, a nearby landmark, and your 6-digit pincode.",
        "ask_line1": "Please share the full address with house/flat number and street.",
        "ask_landmark": "Please share a nearby landmark.",
        "ask_pincode": "Please share your 6-digit pincode.",
        "bad_pincode_fmt": "The pincode {pin} is not 6 digits. Please send the correct 6-digit pincode.",
        "unserviceable_pincode": "Sorry, we do not deliver to pincode {pin}. Please share a different 6-digit pincode.",
        "sunday_na": "Sorry, we do not deliver on Sunday. Please choose another day, for example {alt}.",
        "date_range": "We can schedule a re-attempt only from today to 3 days ahead. Please pick another day.",
        "confirm_reattempt": "Please confirm: re-attempt on {date}, {slot}? Reply YES to confirm or NO to change.",
        "confirm_address": "Please confirm your updated delivery address:\n{line1}\nLandmark: {landmark}\nPincode: {pincode}\nReply YES to confirm or NO to change.",
        "confirm_prepaid": "Please confirm: switch this order to prepaid (pay online)? Reply YES to confirm.",
        "confirm_rto": "Please confirm: mark this order for return to the sender (RTO)? Reply YES to confirm or NO to cancel.",
        "done_reattempt": "Thank you! Your re-attempt is scheduled for {date}, {slot}. Our courier will try again then.",
        "done_address": "Thank you! Your delivery address is updated. Our courier will deliver to the new address.",
        "done_prepaid": "Your order is now prepaid. Pay using this link: {link}\nWe will deliver again after payment is confirmed.",
        "done_rto": "Thank you. Your order is marked for return to the sender (RTO). No delivery will be attempted.",
        "optout_confirmed": "You are opted out. We will not message you again about this order.",
        "abuse_close": "I am sorry for the inconvenience. I will end this chat here. For more help, please contact {brand} customer care.",
        "no_promise": "I am sorry, I cannot offer a discount, refund or free delivery. I can arrange a re-attempt or a return instead. Which would you like?",
        "redirect": "I can help only with your {brand} delivery. Would you like a re-attempt, an address correction, online payment or a return?",
        "clarify": "I did not understand. I can help with your {brand} delivery: send a day and slot for re-attempt, your new address with pincode, YES for prepaid, or RETURN for RTO.",
        "already_done": "Your request is already confirmed. Thank you!",
        "not_allowed": "Sorry, this option is not available for this order. I have informed our operations team, who will contact you.",
        "no_yes": "Okay. Please tell us what you would like to change.",
        "tms_error": "Sorry, I could not update our delivery system right now. Please try again in a moment.",
        "reminder_CUSTOMER_NOT_REACHABLE": "Reminder: we are still waiting for your reply about your {brand} delivery. Reply here to schedule a re-attempt.",
        "reminder_ADDRESS_ISSUE": "Reminder: we are waiting for your corrected address and 6-digit pincode for your {brand} order.",
        "reminder_COD_NOT_READY": "Reminder: your {brand} order is Cash on Delivery. Reply YES if you want to pay online (prepaid) instead.",
        "reminder_CUSTOMER_REFUSED": "Reminder: do you still want your {brand} order? Reply YES for another attempt or RETURN to send it back.",
        "reminder_FUTURE_DELIVERY_REQUESTED": "Reminder: we are waiting for your preferred day and time slot for your {brand} delivery.",
        "reminder_generic": "Reminder: we are still waiting for your reply about your {brand} order. Reply here to reschedule, fix the address, pay online or return it. If you do not reply, our operations team will contact you.",
    },
    "hinglish": {
        "salutation_friendly": "Hi {name}!",
        "salutation_formal": "Namaste {name},",
        "fallback_name": "ji",
        "greet_CUSTOMER_NOT_REACHABLE": "{prefix} Main {brand} customer support se bol raha hoon. Aaj aapka {item} order deliver karne ki koshish ki thi, lekin courier aap tak nahi pahunch paya. Kya hum dobara try karein? Din batayein (aaj, kal ya parso) aur time slot (subah, dopahar ya shaam).",
        "greet_ADDRESS_ISSUE": "{prefix} Main {brand} customer support se bol raha hoon. Aapka {item} order deliver karne ki koshish ki thi, lekin address adhura ya galat lag raha hai. Kripya poora address bhejein: house/flat number aur street, paas ka landmark, aur 6 digit ka pincode.",
        "greet_COD_NOT_READY": "{prefix} Main {brand} customer support se bol raha hoon. Aapka {item} order Cash on Delivery hai. Aap ise online pay (prepaid) kar sakte hain, phir hum dobara deliver karenge. Prepaid karna ho to YES likhein.",
        "greet_CUSTOMER_REFUSED": "{prefix} Main {brand} customer support se bol raha hoon. Courier ne aapka {item} order refused mark kiya hai. Kya aapko delivery abhi bhi chahiye? Dobara try ke liye YES likhein, ya wapas bhejne ke liye RETURN likhein.",
        "greet_FUTURE_DELIVERY_REQUESTED": "{prefix} Main {brand} customer support se bol raha hoon. Aapne {item} order baad mein deliver karne ko kaha tha. Din batayein (aaj, kal ya parso) aur slot (subah, dopahar ya shaam), hum schedule kar denge.",
        "greet_DEFAULT": "{prefix} Main {brand} customer support se bol raha hoon, aapke {item} order ke baare mein. Batayein hum kaise madad karein: re-attempt, address theek, online payment ya return.",
        "ask_both": "Din batayein (aaj, kal ya parso) aur time slot (subah, dopahar ya shaam).",
        "ask_day": "Kaun sa din theek hai: aaj, kal ya parso?",
        "ask_slot": "Kaun sa time slot theek hai: subah, dopahar ya shaam?",
        "ask_address": "Kripya poora address bhejein: house/flat number aur street, paas ka landmark, aur 6 digit ka pincode.",
        "ask_line1": "Kripya house/flat number aur street ke saath poora address bhejein.",
        "ask_landmark": "Kripya paas ka landmark batayein.",
        "ask_pincode": "Kripya apna 6 digit pincode bhejein.",
        "bad_pincode_fmt": "Pincode {pin} 6 digit ka nahi hai. Kripya sahi 6 digit pincode bhejein.",
        "unserviceable_pincode": "Maaf kijiye, hum pincode {pin} par deliver nahi karte. Kripya koi dusra 6 digit pincode bhejein.",
        "sunday_na": "Sorry, Sunday ko delivery nahi hoti. Kripya koi aur din chunein, jaise {alt}.",
        "date_range": "Re-attempt sirf aaj se 3 din aage tak schedule ho sakta hai. Kripya dusra din chunein.",
        "confirm_reattempt": "Confirm karein: {date}, {slot} ko re-attempt? YES likhein confirm ke liye, ya NO change ke liye.",
        "confirm_address": "Apna naya address confirm karein:\n{line1}\nLandmark: {landmark}\nPincode: {pincode}\nYES likhein confirm ke liye, ya NO change ke liye.",
        "confirm_prepaid": "Confirm karein: order ko prepaid (online payment) par switch karein? YES likhein confirm ke liye.",
        "confirm_rto": "Confirm karein: order ko sender ko wapas (RTO) mark karein? YES likhein confirm ke liye, ya NO cancel ke liye.",
        "done_reattempt": "Dhanyavaad! Aapka re-attempt {date}, {slot} ke liye schedule ho gaya hai. Courier tab dobara try karega.",
        "done_address": "Dhanyavaad! Aapka delivery address update ho gaya hai. Courier naye address par deliver karega.",
        "done_prepaid": "Aapka order ab prepaid hai. Is link se pay karein: {link}\nPayment confirm hone ke baad hum dobara deliver karenge.",
        "done_rto": "Dhanyavaad. Aapka order sender ko wapas (RTO) mark kar diya gaya hai. Ab koi delivery attempt nahi hoga.",
        "optout_confirmed": "Aap opt out ho gaye hain. Hum aapko is order ke baare mein dobara message nahi karenge.",
        "abuse_close": "Pareshani ke liye maaf kijiye. Main ye chat yahan band kar raha hoon. Zyada madad ke liye {brand} customer care se sampark karein.",
        "no_promise": "Maaf kijiye, main discount, refund ya free delivery nahi de sakta. Main re-attempt ya return arrange kar sakta hoon. Aapko kaun sa chahiye?",
        "redirect": "Main sirf aapke {brand} delivery mein madad kar sakta hoon. Kya aap re-attempt, address correction, online payment ya return chahte hain?",
        "clarify": "Main samajh nahi paya. Main aapke {brand} order mein madad kar sakta hoon: re-attempt ke liye din aur slot bhejein, naya address pincode ke saath, prepaid ke liye YES, ya RTO ke liye RETURN.",
        "already_done": "Aapki request already confirm ho chuki hai. Dhanyavaad!",
        "not_allowed": "Sorry, ye option is order ke liye available nahi hai. Maine operations team ko inform kar diya hai, wo aapse sampark karegi.",
        "no_yes": "Theek hai. Bataiye aap kya change karna chahte hain.",
        "tms_error": "Sorry, abhi humara delivery system update nahi ho paya. Kripya thodi der mein dobara try karein.",
        "reminder_CUSTOMER_NOT_REACHABLE": "Reminder: hum aapke {brand} delivery ke jawab ka intezaar kar rahe hain. Re-attempt schedule karne ke liye yahan reply karein.",
        "reminder_ADDRESS_ISSUE": "Reminder: hum aapke {brand} order ke sahi address aur 6 digit pincode ka intezaar kar rahe hain.",
        "reminder_COD_NOT_READY": "Reminder: aapka {brand} order Cash on Delivery hai. Online pay (prepaid) karna ho to YES likhein.",
        "reminder_CUSTOMER_REFUSED": "Reminder: kya aapko apna {brand} order abhi bhi chahiye? Dobara try ke liye YES, wapas bhejne ke liye RETURN likhein.",
        "reminder_FUTURE_DELIVERY_REQUESTED": "Reminder: hum aapki {brand} delivery ke liye pasandida din aur time slot ka intezaar kar rahe hain.",
        "reminder_generic": "Reminder: hum aapke {brand} order ke jawab ka intezaar kar rahe hain. Reschedule, address theek, online pay ya return ke liye yahan reply karein. Jawab na milne par hamari operations team sampark karegi.",
    },
    "hi": {
        "salutation_friendly": "नमस्ते {name}!",
        "salutation_formal": "नमस्ते {name},",
        "fallback_name": "जी",
        "greet_CUSTOMER_NOT_REACHABLE": "{prefix} मैं {brand} कस्टमर सपोर्ट से बोल रहा हूँ। आज आपका {item} ऑर्डर डिलीवर करने की कोशिश की गई थी, लेकिन कूरियर आप तक नहीं पहुँच सका। क्या हम दोबारा कोशिश करें? कृपया दिन बताइए (आज, कल या परसों) और समय (सुबह, दोपहर या शाम)।",
        "greet_ADDRESS_ISSUE": "{prefix} मैं {brand} कस्टमर सपोर्ट से बोल रहा हूँ। आपका {item} ऑर्डर डिलीवर करने की कोशिश की गई, लेकिन पता अधूरा या गलत लगता है। कृपया पूरा पता भेजें: मकान/फ्लैट नंबर और गली, पास का लैंडमार्क, और 6 अंकों का पिनकोड।",
        "greet_COD_NOT_READY": "{prefix} मैं {brand} कस्टमर सपोर्ट से बोल रहा हूँ। आपका {item} ऑर्डर कैश ऑन डिलीवरी है। आप इसे ऑनलाइन भुगतान (प्रीपेड) कर सकते हैं, फिर हम दोबारा डिलीवर करेंगे। प्रीपेड करना हो तो YES लिखें।",
        "greet_CUSTOMER_REFUSED": "{prefix} मैं {brand} कस्टमर सपोर्ट से बोल रहा हूँ। कूरियर ने आपका {item} ऑर्डर refused मार्क किया है। क्या आपको डिलीवरी अभी भी चाहिए? दोबारा कोशिश के लिए YES लिखें, या वापस भेजने के लिए RETURN लिखें।",
        "greet_FUTURE_DELIVERY_REQUESTED": "{prefix} मैं {brand} कस्टमर सपोर्ट से बोल रहा हूँ। आपने {item} ऑर्डर बाद में डिलीवर करने को कहा था। दिन (आज, कल या परसों) और समय (सुबह, दोपहर या शाम) बताइए, हम शेड्यूल कर देंगे।",
        "greet_DEFAULT": "{prefix} मैं {brand} कस्टमर सपोर्ट से बोल रहा हूँ, आपके {item} ऑर्डर के बारे में। बताइए हम कैसे मदद करें: दोबारा डिलीवरी, पता सुधार, ऑनलाइन भुगतान या वापसी।",
        "ask_both": "कृपया दिन बताइए (आज, कल या परसों) और समय (सुबह, दोपहर या शाम)।",
        "ask_day": "कौन सा दिन ठीक है: आज, कल या परसों?",
        "ask_slot": "कौन सा समय ठीक है: सुबह, दोपहर या शाम?",
        "ask_address": "कृपया पूरा पता भेजें: मकान/फ्लैट नंबर और गली, पास का लैंडमार्क, और 6 अंकों का पिनकोड।",
        "ask_line1": "कृपया मकान/फ्लैट नंबर और गली के साथ पूरा पता भेजें।",
        "ask_landmark": "कृपया पास का लैंडमार्क बताइए।",
        "ask_pincode": "कृपया अपना 6 अंकों का पिनकोड भेजें।",
        "bad_pincode_fmt": "पिनकोड {pin} 6 अंकों का नहीं है। कृपया सही 6 अंकों का पिनकोड भेजें।",
        "unserviceable_pincode": "माफ़ कीजिए, हम पिनकोड {pin} पर डिलीवर नहीं करते। कृपया कोई दूसरा 6 अंकों का पिनकोड भेजें।",
        "sunday_na": "माफ़ कीजिए, रविवार को डिलीवरी नहीं होती। कृपया कोई दूसरा दिन चुनें, जैसे {alt}।",
        "date_range": "दोबारा डिलीवरी आज से 3 दिन आगे तक ही शेड्यूल हो सकती है। कृपया दूसरा दिन चुनें।",
        "confirm_reattempt": "पुष्टि कीजिए: {date}, {slot} को दोबारा डिलीवरी? पुष्टि के लिए YES लिखें, बदलने के लिए NO।",
        "confirm_address": "कृपया अपना नया पता पुष्टि करें:\n{line1}\nलैंडमार्क: {landmark}\nपिनकोड: {pincode}\nपुष्टि के लिए YES लिखें, बदलने के लिए NO।",
        "confirm_prepaid": "पुष्टि कीजिए: ऑर्डर को प्रीपेड (ऑनलाइन भुगतान) करें? पुष्टि के लिए YES लिखें।",
        "confirm_rto": "पुष्टि कीजिए: ऑर्डर को वापस (RTO) भेजें? पुष्टि के लिए YES लिखें, रद्द करने के लिए NO।",
        "done_reattempt": "धन्यवाद! आपकी दोबारा डिलीवरी {date}, {slot} के लिए शेड्यूल हो गई है। कूरियर तब फिर कोशिश करेगा।",
        "done_address": "धन्यवाद! आपका डिलीवरी पता अपडेट हो गया है। कूरियर नए पते पर डिलीवर करेगा।",
        "done_prepaid": "आपका ऑर्डर अब प्रीपेड है। इस लिंक से भुगतान करें: {link}\nभुगतान की पुष्टि के बाद हम दोबारा डिलीवर करेंगे।",
        "done_rto": "धन्यवाद। आपका ऑर्डर वापस (RTO) भेजने के लिए मार्क कर दिया गया है। अब कोई डिलीवरी कोशिश नहीं होगी।",
        "optout_confirmed": "आप ऑप्ट आउट हो गए हैं। हम इस ऑर्डर के बारे में आपको दोबारा संदेश नहीं भेजेंगे।",
        "abuse_close": "असुविधा के लिए माफ़ी। मैं यह चैट यहीं बंद कर रहा हूँ। अधिक सहायता के लिए {brand} कस्टमर केयर से संपर्क करें।",
        "no_promise": "माफ़ कीजिए, मैं छूट, रिफंड या मुफ़्त डिलीवरी नहीं दे सकता। मैं दोबारा डिलीवरी या वापसी की व्यवस्था कर सकता हूँ। आपको क्या चाहिए?",
        "redirect": "मैं केवल आपके {brand} डिलीवरी में मदद कर सकता हूँ। क्या आप दोबारा डिलीवरी, पता सुधार, ऑनलाइन भुगतान या वापसी चाहते हैं?",
        "clarify": "मैं समझ नहीं पाया। मैं आपके {brand} ऑर्डर में मदद कर सकता हूँ: दोबारा डिलीवरी के लिए दिन और समय भेजें, पिनकोड के साथ नया पता, प्रीपेड के लिए YES, या RTO के लिए RETURN।",
        "already_done": "आपका अनुरोध पहले ही पुष्ट हो चुका है। धन्यवाद!",
        "not_allowed": "माफ़ कीजिए, यह विकल्प इस ऑर्डर के लिए उपलब्ध नहीं है। मैंने ऑपरेशंस टीम को सूचित कर दिया है, वे आपसे संपर्क करेंगे।",
        "no_yes": "ठीक है। बताइए आप क्या बदलना चाहते हैं।",
        "tms_error": "माफ़ कीजिए, अभी हमारा डिलीवरी सिस्टम अपडेट नहीं हो सका। कृपया थोड़ी देर में दोबारा कोशिश करें।",
        "reminder_CUSTOMER_NOT_REACHABLE": "याद दिलाना: हम आपके {brand} डिलीवरी के जवाब का इंतज़ार कर रहे हैं। दोबारा डिलीवरी तय करने के लिए यहाँ जवाब दें।",
        "reminder_ADDRESS_ISSUE": "याद दिलाना: हम आपके {brand} ऑर्डर के सही पते और 6 अंकों के पिनकोड का इंतज़ार कर रहे हैं।",
        "reminder_COD_NOT_READY": "याद दिलाना: आपका {brand} ऑर्डर कैश ऑन डिलीवरी है। ऑनलाइन भुगतान (प्रीपेड) के लिए YES लिखें।",
        "reminder_CUSTOMER_REFUSED": "याद दिलाना: क्या आपको अपना {brand} ऑर्डर अभी भी चाहिए? दोबारा कोशिश के लिए YES, वापस भेजने के लिए RETURN लिखें।",
        "reminder_FUTURE_DELIVERY_REQUESTED": "याद दिलाना: हम आपकी {brand} डिलीवरी के लिए पसंदीदा दिन और समय का इंतज़ार कर रहे हैं।",
        "reminder_generic": "याद दिलाना: हम आपके {brand} ऑर्डर के जवाब का इंतज़ार कर रहे हैं। दोबारा डिलीवरी, पता सुधार, ऑनलाइन भुगतान या वापसी के लिए यहाँ जवाब दें। जवाब न मिलने पर हमारी ऑपरेशंस टीम संपर्क करेगी।",
    },
    "ta": {
        "salutation_friendly": "வணக்கம் {name}!",
        "salutation_formal": "வணக்கம் {name},",
        "fallback_name": "அவர்களே",
        "greet_CUSTOMER_NOT_REACHABLE": "{prefix} நான் {brand} வாடிக்கையாளர் சேவையிலிருந்து பேசுகிறேன். இன்று உங்கள் {item} ஆர்டரை டெலிவரி செய்ய முயற்சித்தோம், ஆனால் கூரியர் உங்களை அடைய முடியவில்லை. மீண்டும் முயற்சிக்கவா? நாள் (இன்று, நாளை அல்லது நாளை மறுநாள்) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) சொல்லுங்கள்.",
        "greet_ADDRESS_ISSUE": "{prefix} நான் {brand} வாடிக்கையாளர் சேவையிலிருந்து பேசுகிறேன். உங்கள் {item} ஆர்டரை டெலிவரி செய்ய முயற்சித்தோம், ஆனால் முகவரி முழுமையாக இல்லை அல்லது தவறாக உள்ளது. முழு முகவரியை அனுப்புங்கள்: வீடு/ஃபிளாட் எண் மற்றும் தெரு, அருகில் உள்ள அடையாளம் (landmark), மற்றும் 6 இலக்க பின்கோடு.",
        "greet_COD_NOT_READY": "{prefix} நான் {brand} வாடிக்கையாளர் சேவையிலிருந்து பேசுகிறேன். உங்கள் {item} ஆர்டர் கேஷ் ஆன் டெலிவரி. நீங்கள் ஆன்லைனில் பணம் செலுத்தலாம் (prepaid), பிறகு மீண்டும் டெலிவரி செய்வோம். மாற்ற வேண்டுமெனில் YES என்று அனுப்புங்கள்.",
        "greet_CUSTOMER_REFUSED": "{prefix} நான் {brand} வாடிக்கையாளர் சேவையிலிருந்து பேசுகிறேன். கூரியர் உங்கள் {item} ஆர்டரை மறுத்ததாக (refused) பதிவு செய்துள்ளார். டெலிவரி இன்னும் வேண்டுமா? மீண்டும் முயற்சிக்க YES என்றும், திருப்பி அனுப்ப RETURN என்றும் அனுப்புங்கள்.",
        "greet_FUTURE_DELIVERY_REQUESTED": "{prefix} நான் {brand} வாடிக்கையாளர் சேவையிலிருந்து பேசுகிறேன். {item} ஆர்டரை பிறகு டெலிவரி செய்யச் சொன்னீர்கள். நாள் (இன்று, நாளை அல்லது நாளை மறுநாள்) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) சொல்லுங்கள், நாங்கள் திட்டமிடுவோம்.",
        "greet_DEFAULT": "{prefix} உங்கள் {item} ஆர்டர் பற்றி {brand} வாடிக்கையாளர் சேவை பேசுகிறது. எப்படி உதவ வேண்டும்? மீண்டும் டெலிவரி, முகவரி திருத்தம், ஆன்லைன் பணம் அல்லது திருப்பி அனுப்புதல்.",
        "ask_both": "நாள் (இன்று, நாளை அல்லது நாளை மறுநாள்) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) சொல்லுங்கள்.",
        "ask_day": "எந்த நாள் வசதி: இன்று, நாளை அல்லது நாளை மறுநாள்?",
        "ask_slot": "எந்த நேரம் வசதி: காலை, மதியம் அல்லது மாலை?",
        "ask_address": "முழு முகவரியை அனுப்புங்கள்: வீடு/ஃபிளாட் எண் மற்றும் தெரு, அருகில் உள்ள அடையாளம், மற்றும் 6 இலக்க பின்கோடு.",
        "ask_line1": "வீடு/ஃபிளாட் எண் மற்றும் தெருவுடன் முழு முகவரியை அனுப்புங்கள்.",
        "ask_landmark": "அருகில் உள்ள அடையாளத்தை (landmark) சொல்லுங்கள்.",
        "ask_pincode": "உங்கள் 6 இலக்க பின்கோடை அனுப்புங்கள்.",
        "bad_pincode_fmt": "பின்கோடு {pin} 6 இலக்கங்கள் இல்லை. சரியான 6 இலக்க பின்கோடை அனுப்புங்கள்.",
        "unserviceable_pincode": "மன்னிக்கவும், {pin} பின்கோடுக்கு நாங்கள் டெலிவரி செய்ய மாட்டோம். வேறு 6 இலக்க பின்கோடை அனுப்புங்கள்.",
        "sunday_na": "மன்னிக்கவும், ஞாயிற்றுக்கிழமை டெலிவரி இல்லை. வேறு நாளைத் தேர்ந்தெடுங்கள், உதாரணமாக {alt}.",
        "date_range": "மீண்டும் டெலிவரி இன்று முதல் 3 நாட்கள் வரை மட்டுமே திட்டமிட முடியும். வேறு நாளைத் தேர்ந்தெடுங்கள்.",
        "confirm_reattempt": "உறுதிப்படுத்துங்கள்: {date}, {slot} மீண்டும் டெலிவரி செய்யவா? உறுதிக்கு YES, மாற்றுவதற்கு NO அனுப்புங்கள்.",
        "confirm_address": "உங்கள் புதிய முகவரியை உறுதிப்படுத்துங்கள்:\n{line1}\nஅடையாளம்: {landmark}\nபின்கோடு: {pincode}\nஉறுதிக்கு YES, மாற்றுவதற்கு NO அனுப்புங்கள்.",
        "confirm_prepaid": "உறுதிப்படுத்துங்கள்: ஆர்டரை prepaid (ஆன்லைன் பணம்) ஆக மாற்றவா? உறுதிக்கு YES அனுப்புங்கள்.",
        "confirm_rto": "உறுதிப்படுத்துங்கள்: ஆர்டரை திருப்பி அனுப்ப (RTO) பதிவு செய்யவா? உறுதிக்கு YES, ரத்து செய்ய NO அனுப்புங்கள்.",
        "done_reattempt": "நன்றி! உங்கள் மீண்டும் டெலிவரி {date}, {slot} க்கு திட்டமிடப்பட்டது. கூரியர் அப்போது மீண்டும் முயற்சிப்பார்.",
        "done_address": "நன்றி! உங்கள் டெலிவரி முகவரி புதுப்பிக்கப்பட்டது. கூரியர் புதிய முகவரிக்கு டெலிவரி செய்வார்.",
        "done_prepaid": "உங்கள் ஆர்டர் இப்போது prepaid. இந்த இணைப்பில் பணம் செலுத்துங்கள்: {link}\nபணம் உறுதியான பிறகு மீண்டும் டெலிவரி செய்வோம்.",
        "done_rto": "நன்றி. உங்கள் ஆர்டர் திருப்பி அனுப்ப (RTO) பதிவு செய்யப்பட்டது. இனி டெலிவரி முயற்சி இருக்காது.",
        "optout_confirmed": "நீங்கள் opt out செய்யப்பட்டுள்ளீர்கள். இந்த ஆர்டர் பற்றி இனி செய்தி அனுப்ப மாட்டோம்.",
        "abuse_close": "சிரமத்திற்கு வருந்துகிறேன். இந்த அரட்டையை இங்கே முடிக்கிறேன். மேலும் உதவிக்கு {brand} வாடிக்கையாளர் சேவையை அணுகுங்கள்.",
        "no_promise": "மன்னிக்கவும், தள்ளுபடி, ரீஃபண்ட் அல்லது இலவச டெலிவரி தர முடியாது. மீண்டும் டெலிவரி அல்லது திருப்பி அனுப்புதலை ஏற்பாடு செய்ய முடியும். எது வேண்டும்?",
        "redirect": "நான் உங்கள் {brand} டெலிவரி குறித்து மட்டுமே உதவ முடியும். மீண்டும் டெலிவரி, முகவரி திருத்தம், ஆன்லைன் பணம் அல்லது திருப்பி அனுப்புதல் எது வேண்டும்?",
        "clarify": "எனக்கு புரியவில்லை. உங்கள் {brand} ஆர்டருக்கு நான் உதவ முடியும்: மீண்டும் டெலிவரிக்கு நாள் மற்றும் நேரம், பின்கோடுடன் புதிய முகவரி, prepaid க்கு YES, அல்லது RTO க்கு RETURN அனுப்புங்கள்.",
        "already_done": "உங்கள் கோரிக்கை ஏற்கனவே உறுதிப்படுத்தப்பட்டது. நன்றி!",
        "not_allowed": "மன்னிக்கவும், இந்த விருப்பம் இந்த ஆர்டருக்கு கிடைக்கவில்லை. செயல்பாட்டுக் குழுவுக்கு தெரிவித்துள்ளேன், அவர்கள் உங்களைத் தொடர்பு கொள்வார்கள்.",
        "no_yes": "சரி. என்ன மாற்ற வேண்டும் என்று சொல்லுங்கள்.",
        "tms_error": "மன்னிக்கவும், இப்போது டெலிவரி அமைப்பை புதுப்பிக்க முடியவில்லை. சிறிது நேரத்தில் மீண்டும் முயற்சிக்கவும்.",
        "reminder_CUSTOMER_NOT_REACHABLE": "நினைவூட்டல்: உங்கள் {brand} டெலிவரி பற்றிய பதிலுக்காக காத்திருக்கிறோம். மீண்டும் டெலிவரி திட்டமிட இங்கே பதிலளிக்கவும்.",
        "reminder_ADDRESS_ISSUE": "நினைவூட்டல்: உங்கள் {brand} ஆர்டருக்கான சரியான முகவரி மற்றும் 6 இலக்க பின்கோடுக்காக காத்திருக்கிறோம்.",
        "reminder_COD_NOT_READY": "நினைவூட்டல்: உங்கள் {brand} ஆர்டர் கேஷ் ஆன் டெலிவரி. ஆன்லைனில் பணம் செலுத்த (prepaid) YES அனுப்புங்கள்.",
        "reminder_CUSTOMER_REFUSED": "நினைவூட்டல்: உங்கள் {brand} ஆர்டர் இன்னும் வேண்டுமா? மீண்டும் முயற்சிக்க YES, திருப்பி அனுப்ப RETURN அனுப்புங்கள்.",
        "reminder_FUTURE_DELIVERY_REQUESTED": "நினைவூட்டல்: உங்கள் {brand} டெலிவரிக்கு விருப்பமான நாள் மற்றும் நேரத்திற்காக காத்திருக்கிறோம்.",
        "reminder_generic": "நினைவூட்டல்: உங்கள் {brand} ஆர்டர் பற்றிய பதிலுக்காக காத்திருக்கிறோம். மீண்டும் டெலிவரி, முகவரி திருத்தம், ஆன்லைன் பணம் அல்லது திருப்பி அனுப்புதலுக்கு இங்கே பதிலளிக்கவும். பதில் இல்லையெனில் எங்கள் செயல்பாட்டுக் குழு தொடர்பு கொள்ளும்.",
    },
}


def t(lang: str, key: str, **kwargs) -> str:
    lang = lang if lang in TEMPLATES else "en"
    table = TEMPLATES[lang]
    tpl = table.get(key)
    if tpl is None:
        tpl = TEMPLATES["en"].get(key, key)
    try:
        return tpl.format(**kwargs)
    except Exception:
        return tpl
