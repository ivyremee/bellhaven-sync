"""Normalisation helpers so '1120 W. Main St' and '1120 West Main Street' compare equal."""
import re
from difflib import SequenceMatcher

STREET_ABBR = {
    "st": "street", "str": "street", "ave": "avenue", "av": "avenue", "rd": "road",
    "dr": "drive", "ln": "lane", "blvd": "boulevard", "ct": "court", "pl": "place",
    "pkwy": "parkway", "hwy": "highway", "cir": "circle", "trl": "trail", "ter": "terrace",
    "sq": "square", "pk": "pike", "n": "north", "s": "south", "e": "east", "w": "west",
    "ne": "northeast", "nw": "northwest", "se": "southeast", "sw": "southwest",
    "ste": "suite", "apt": "apartment",
}

# Words that carry no identity in a facility name.
NAME_STOPWORDS = {
    "the", "of", "at", "and", "a", "senior", "living", "bellhaven",
    "care", "center", "centre", "nursing", "rehabilitation", "rehab", "health",
    "healthcare", "assisted", "memory", "community", "communities",
}


def _tokens(text):
    return re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower().replace("&", " and ")).split()


def norm_street(street):
    toks = [STREET_ABBR.get(t, t) for t in _tokens(street)]
    # Drop suite/unit tails, they are inconsistently recorded.
    if "suite" in toks:
        toks = toks[: toks.index("suite")]
    return " ".join(toks)


def street_number(street):
    m = re.match(r"\s*(\d+)", street or "")
    return m.group(1) if m else ""


def norm_zip(z):
    m = re.match(r"\s*(\d{5})", str(z or ""))
    return m.group(1) if m else ""


def norm_text(s):
    return " ".join(_tokens(s))


def name_core(name):
    """Distinctive part of a facility name: 'Bellhaven Health Care Center of Ashland' -> 'ashland'."""
    return " ".join(t for t in _tokens(name) if t not in NAME_STOPWORDS)


def similarity(a, b):
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def norm_phone(p):
    digits = re.sub(r"\D", "", p or "")
    return digits[-10:] if len(digits) >= 10 else digits
