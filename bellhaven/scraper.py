"""Scrape every Bellhaven community from the public website.

Two traps this handles:
1. The directory (/communities) is paginated and clamps out-of-range pages
   back to the last page, so we stop when a page adds no new slugs.
2. The directory lists 34 communities while the homepage claims 35: the
   newest community (Findlay) is only linked from a homepage notice.
   We therefore also collect /communities/<slug> links from the homepage.
"""
import html
import re
import time
import urllib.request
from html.parser import HTMLParser
from urllib.parse import urljoin

from . import config

USER_AGENT = "bellhaven-reconciler/1.0 (CRM data-quality exercise)"


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", "replace")


class _LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            for key, value in attrs:
                if key == "href" and value:
                    self.hrefs.append(value)


def _community_slugs(page_html):
    parser = _LinkParser()
    parser.feed(page_html)
    slugs = []
    for href in parser.hrefs:
        m = re.fullmatch(r"/communities/([a-z0-9-]+)", href.strip())
        if m and m.group(1) not in slugs:
            slugs.append(m.group(1))
    return slugs


def discover_slugs(base_url=None, fetch_fn=fetch):
    """Return every community slug from the directory pages + homepage."""
    base = (base_url or config.BASE_URL).rstrip("/")
    seen, ordered = set(), []

    def add(slugs):
        new = [s for s in slugs if s not in seen]
        for s in new:
            seen.add(s)
            ordered.append(s)
        return len(new)

    # Homepage first: catches communities not yet in the directory.
    add(_community_slugs(fetch_fn(base + "/")))
    page = 1
    while page <= 20:  # hard cap; real site has 3 pages
        added = add(_community_slugs(fetch_fn(f"{base}/communities?page={page}")))
        if added == 0:  # clamped repeat of the last page
            break
        page += 1
    return ordered


def _text(fragment):
    fragment = re.sub(r"<br\s*/?>", "\n", fragment)
    fragment = re.sub(r"<[^>]+>", " ", fragment)
    return html.unescape(fragment).strip()


def parse_detail(slug, page_html, base_url=None):
    """Parse one /communities/<slug> page into a location dict."""
    base = (base_url or config.BASE_URL).rstrip("/")
    name_m = re.search(r"<h1>(.*?)</h1>", page_html, re.S)
    name = _text(name_m.group(1)) if name_m else slug

    fields = {}
    for dt, dd in re.findall(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", page_html, re.S):
        fields[_text(dt).lower()] = dd

    street = city = state = zip_code = ""
    if "address" in fields:
        lines = [ln.strip() for ln in _text(fields["address"]).split("\n") if ln.strip()]
        if lines:
            street = lines[0]
        if len(lines) > 1:
            m = re.match(r"(.+?),\s*([A-Z]{2})\s+(\d{5}(?:-\d{4})?)", lines[1])
            if m:
                city, state, zip_code = m.group(1), m.group(2), m.group(3)

    care = []
    if "care offerings" in fields:
        care = [_text(b) for b in re.findall(r'class="badge"[^>]*>(.*?)</span>',
                                             fields["care offerings"], re.S)]

    return {
        "slug": slug,
        "name": name,
        "street": street,
        "city": city,
        "state": state,
        "zip": zip_code,
        "care_offerings": care,
        "administrator": _text(fields.get("administrator", "")),
        "phone": _text(fields.get("phone", "")),
        "url": f"{base}/communities/{slug}",
    }


def scrape_all(base_url=None, fetch_fn=fetch, delay=0.1):
    base = (base_url or config.BASE_URL).rstrip("/")
    locations = []
    for slug in discover_slugs(base, fetch_fn):
        locations.append(parse_detail(slug, fetch_fn(f"{base}/communities/{slug}"), base))
        if delay:
            time.sleep(delay)  # be polite; 35 small pages
    locations.sort(key=lambda loc: loc["slug"])
    return locations
