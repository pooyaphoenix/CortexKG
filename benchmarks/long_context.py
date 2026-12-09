"""Builds long contexts: your scenario documents (needles) hidden in generated filler."""
import random
import re

from benchmarks.token_meter import count_tokens

_FA = re.compile(r"[\u0600-\u06FF]")
_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")

EN = {
    "co": ["Brightwave", "Cobalt Ridge", "Helix Dynamics", "Northpine", "Solara Labs", "Tidewater",
           "Ironleaf", "Vantage Row", "Quillon", "Marlowe & Finch", "Oakhaven", "Pelican Systems"],
    "person": ["Maria Keller", "Tom Brandt", "Aisha Rahman", "Luca Moretti", "Elena Sorokina",
               "Daniel Okoye", "Hannah Weiss", "Kenji Ito", "Priya Nair", "Oscar Lindqvist"],
    "city": ["Oslo", "Lyon", "Denver", "Kraków", "Osaka", "Porto", "Leeds", "Austin", "Ghent"],
    "svc": ["logistics", "cloud hosting", "payroll", "facility cleaning", "market research",
            "cold storage", "translation", "fleet maintenance", "catering"],
    "node_letters": "ABCDEFGHJKLMNPQRSTUVW",  # no X/Y/Z on purpose
}
EN_T = [
    "In Q{q}, {co} signed a {n}-month contract with {co2} covering {svc} for the {city} office.",
    "{person} was appointed head of {svc} at {co} and relocated to {city}.",
    "The {city} branch of {co} reported a {n}% change in {svc} costs compared with last year.",
    "Server Node {nl}-{n} at {co} was scheduled for routine maintenance by {person}.",
    "{co} opened a new {svc} facility in {city}; {person} will oversee the first {n} weeks.",
    "An internal memo at {co} noted that {svc} spending in {city} would be reviewed in Q{q}.",
]

FA = {
    "co": ["شرکت سپهر داده", "شرکت آرین نگار", "گروه صنعتی کوشا", "شرکت پایدار رایانه", "هلدینگ آسمان",
           "شرکت نیلوفر تدبیر", "شرکت ماهان پردازش", "گروه بازرگانی دریا", "شرکت رهام صنعت"],
    "person": ["آقای رضا کریمی", "خانم نگار احمدی", "آقای امیر صادقی", "خانم مریم فلاحی",
               "آقای حسین نوری", "خانم الهام رضایی"],
    "city": ["شیراز", "اصفهان", "تبریز", "مشهد", "رشت", "کرمان", "یزد"],
    "svc": ["حمل و نقل", "خدمات ابری", "تبلیغات", "تامین مواد اولیه", "آموزش نیروی انسانی", "نگهداری تجهیزات"],
}
FA_T = [
    "{co} در سال {y} قراردادی {n} ماهه با {co2} در زمینه {svc} در شهر {city} امضا کرد.",
    "{person} به عنوان مدیر بخش {svc} در {co} منصوب شد و به {city} منتقل شد.",
    "شعبه {city} متعلق به {co} کاهش {n} درصدی هزینه‌های {svc} را گزارش کرد.",
    "{co} کارخانه جدیدی برای {svc} در {city} افتتاح کرد و {person} نظارت بر آن را بر عهده گرفت.",
    "در یادداشت داخلی {co} آمده بود که هزینه‌های {svc} در {city} بازبینی خواهد شد.",
]


def detect_lang(documents: list[str]) -> str:
    return "fa" if any(_FA.search(d) for d in documents) else "en"


def _sentence(rng: random.Random, lang: str) -> str:
    if lang == "fa":
        s = rng.choice(FA_T).format(
            co=rng.choice(FA["co"]), co2=rng.choice(FA["co"]), person=rng.choice(FA["person"]),
            city=rng.choice(FA["city"]), svc=rng.choice(FA["svc"]),
            n=rng.randint(2, 48), y=rng.randint(1395, 1404))
        return s.translate(_FA_DIGITS)
    return rng.choice(EN_T).format(
        co=rng.choice(EN["co"]), co2=rng.choice(EN["co"]), person=rng.choice(EN["person"]),
        city=rng.choice(EN["city"]), svc=rng.choice(EN["svc"]), q=rng.randint(1, 4),
        n=rng.randint(10, 98), nl=rng.choice(EN["node_letters"]))


def _filler_doc(rng, lang, forbidden, sentences):
    while True:
        doc = " ".join(_sentence(rng, lang) for _ in range(sentences))
        if not any(f.lower() in doc.lower() for f in forbidden):  # never leak the answer
            return doc


def build_long_context(documents, target_tokens, key_entities, seed=7, filler_sentences=3):
    """Returns (docs, needle_indices). Needles keep their original order; filler is spread
    evenly before / between / after them, so facts sit at the start, middle and end."""
    lang = detect_lang(documents)
    rng = random.Random(f"{seed}-{target_tokens}-{documents[0][:24]}")
    total = sum(count_tokens(d) for d in documents)
    filler = []
    while total < target_tokens:
        doc = _filler_doc(rng, lang, key_entities, filler_sentences)
        filler.append(doc)
        total += count_tokens(doc) + 1

    gaps = len(documents) + 1
    buckets = [[] for _ in range(gaps)]
    for i, f in enumerate(filler):
        buckets[i % gaps].append(f)

    docs, needle_idx = [], []
    for i, needle in enumerate(documents):
        docs += buckets[i]
        needle_idx.append(len(docs))
        docs.append(needle)
    docs += buckets[-1]
    return docs, needle_idx