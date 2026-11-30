"""Scrape every Bellhaven community from the public website.

Discovery deliberately crawls more than the paginated directory: the homepage and About page
are also scanned for /communities/<slug> links, because the directory can lag behind the
rest of the site (e.g. a featured community that is missing from the directory list).
"""
import re
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from . import config

LABELS = ["address", "care offerings", "care offering", "care", "administrator", "phone"]
ADDR_RE = re.compile(
    r"^(?P<street>.+?),\s*(?P<city>[A-Za-z .'\-]+?),\s*(?P<state>[A-Z]{2})\.?\s+(?P<zip>\d{5})(?:-\d{4})?\b"
)
COMMUNITY_PATH = re.compile(r"^/communities/([a-z0-9\-]+)/?$")


def _get(session, url):
    r = session.get(url, timeout=30)
    r.raise_for_status()
    return BeautifulSoup(r.text, "html.parser")


def discover_slugs(session, base_url):
    """Return (ordered slugs, where each was found, directory's advertised count)."""
    found, sources, advertised = [], {}, None

    def harvest(soup, source):
        for a in soup.find_all("a", href=True):
            path = urlparse(urljoin(base_url + "/", a["href"])).path
            m = COMMUNITY_PATH.match(path)
            if m:
                slug = m.group(1)
                if slug not in sources:
                    found.append(slug)
                    sources[slug] = []
                if source not in sources[slug]:
                    sources[slug].append(source)

    # Paginated directory: follow page=N until a page yields nothing new.
    page = 1
    while page < 50:
        soup = _get(session, f"{base_url}/communities?page={page}")
        if advertised is None:
            m = re.search(r"(\d+)\s+communities\s+listed", soup.get_text(" "), re.I)
            advertised = int(m.group(1)) if m else None
        before = len(found)
        harvest(soup, "directory")
        has_next = any("next" in a.get_text().lower() for a in soup.find_all("a", href=True))
        if len(found) == before or not has_next:
            break
        page += 1

    for extra in ("/", "/about"):
        try:
            harvest(_get(session, base_url + extra), "homepage" if extra == "/" else "about page")
        except requests.HTTPError:
            pass
    return found, sources, advertised


def _lines(soup):
    for tag in soup(["script", "style", "nav", "header", "footer"]):
        tag.decompose()
    return [l.strip() for l in soup.get_text("\n").splitlines() if l.strip()]


def _label_of(line):
    low = line.lower().rstrip(":")
    for lab in LABELS:
        if low == lab or low.startswith(lab + ":"):
            return lab
    return None


def parse_community(soup, slug, url):
    h1 = soup.find("h1")
    name = h1.get_text(" ", strip=True) if h1 else ""
    lines = _lines(soup)

    fields, current = {}, None
    for line in lines:
        lab = _label_of(line)
        if lab:
            current = lab
            rest = line.split(":", 1)[1].strip() if ":" in line else ""
            fields.setdefault(lab, [])
            if rest:
                fields[lab].append(rest)
        elif current:
            if line.lower().startswith("back to") or line == name:
                current = None
                continue
            fields[current].append(line)

    addr_text = ", ".join(fields.get("address", []))
    m = ADDR_RE.search(addr_text)
    if not m:  # fall back: search the whole page text for an address-shaped line pair
        joined = ", ".join(lines)
        m = ADDR_RE.search(joined[joined.find(name) + len(name):] if name else joined)
    street = city = state = zipc = ""
    if m:
        street, city, state, zipc = (m.group(g).strip() for g in ("street", "city", "state", "zip"))

    care_raw = fields.get("care offerings") or fields.get("care offering") or fields.get("care") or []
    offerings = []
    for chunk in care_raw:
        for part in re.split(r"[,;·|•]", chunk):
            part = part.strip()
            if part and part not in offerings:
                offerings.append(part)

    phone = (fields.get("phone") or [""])[0]
    admin = (fields.get("administrator") or [""])[0]
    return {
        "slug": slug, "url": url, "name": name, "street": street, "city": city,
        "state": state, "zip": zipc, "care_offerings": offerings, "phone": phone,
        "administrator": admin, "parse_ok": bool(name and street and zipc),
    }


def care_type_for(offerings):
    """Map website offerings to CRM care types (first = primary)."""
    out = []
    for o in offerings:
        ct = config.CARE_MAP.get(o.lower().strip())
        if ct and ct not in out:
            out.append(ct)
    return out


def scrape(base_url=None, session=None):
    base_url = (base_url or config.BASE_URL).rstrip("/")
    session = session or requests.Session()
    slugs, sources, advertised = discover_slugs(session, base_url)
    locations = []
    for slug in slugs:
        url = f"{base_url}/communities/{slug}"
        loc = parse_community(_get(session, url), slug, url)
        loc["found_on"] = sources[slug]
        loc["care_types"] = care_type_for(loc["care_offerings"])
        locations.append(loc)
    meta = {"advertised_in_directory": advertised, "scraped": len(locations),
            "not_in_directory": [s for s in slugs if "directory" not in sources[s]],
            "parse_failures": [l["slug"] for l in locations if not l["parse_ok"]]}
    return locations, meta
