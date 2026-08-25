#!/usr/bin/env python3
"""Audit Engine v1 - discovery crawl (build item 2).

Fingerprints the stack, proposes the capture page set, inventories vendors per
page with source attribution, and enumerates consent controls into proposed
routes. Static crawl only: it reads served HTML, response headers and sitemaps.
Anything a tag manager or a platform pixel layer injects at runtime is not
visible here and is reported as such; captures (item 1) resolve it.

Usage:
  python3 discovery.py crawl https://example.com [--label acme] [--out DIR]
      [--max-pages 12] [--regions US,EU,CA] [--cache DIR] [--offline]

Outputs (in --out, default ./discovery/<label>):
  discovery.json   full machine-readable result (feeds the runbook app)
  summary.txt      human-readable summary

The proposed page set and routes are proposals. Operator confirmation is a
human gate: nothing here locks evidence or starts a capture.
"""
import argparse, hashlib, json, os, re, sys
from html.parser import HTMLParser
from urllib import error, request
from urllib.parse import urljoin, urldefrag, urlparse
from urllib.robotparser import RobotFileParser
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from audit_engine import CMPS, SOURCES, VENDORS, classify  # noqa: E402

STACK = json.load(open(os.path.join(HERE, "stack_registry.json")))

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 " \
     "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
MAX_BYTES = 3_000_000
VENDOR_NAME = {v["id"]: v["name"] for v in VENDORS}


def _rx(pats):
    return [re.compile(p, re.I) for p in pats]


PLATFORMS = [{**p, "rx": _rx(p["detect"])} for p in STACK["platforms"]]
TAG_MANAGERS = [{**t, "rx": _rx(t["detect"])} for t in STACK["tag_managers"]]
COMMERCE_RX = _rx(STACK["commerce_signals"])
SITE_TYPE_RX = {k: _rx(v) for k, v in STACK["site_type_signals"].items()}
PAGE_ROLES = [{**r, "rx": _rx(r["url"])} for r in STACK["page_roles"]]
ROLE_EXCLUDE_RX = _rx(STACK["page_role_excludes"])
CONTROL_HINTS = [h.lower() for h in STACK["consent_controls"]["container_hints"]]
PREFS_HINTS = [h.lower() for h in STACK["consent_controls"]["preferences_hints"]]
CONTROL_CLASSES = [{"scope": c["scope"], "rx": _rx(c["match"])}
                   for c in STACK["consent_controls"]["classify"]]


# --------------------------------------------------------------------------
# fetching
# --------------------------------------------------------------------------

def http_fetch(url, timeout=20):
    """Fetch a URL. Never raises: failures come back as status 0 with an error."""
    req = request.Request(url, headers={"User-Agent": UA,
                                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                                        "Accept-Language": "en-US,en;q=0.9"})
    try:
        with request.urlopen(req, timeout=timeout) as r:
            raw = r.read(MAX_BYTES)
            charset = r.headers.get_content_charset() or "utf-8"
            return {"url": url, "final_url": r.geturl(), "status": r.status,
                    "headers": {k.lower(): v for k, v in r.headers.items()},
                    "body": raw.decode(charset, "replace"), "error": None}
    except error.HTTPError as e:
        try:
            body = e.read(MAX_BYTES).decode("utf-8", "replace")
        except Exception:
            body = ""
        return {"url": url, "final_url": url, "status": e.code,
                "headers": {k.lower(): v for k, v in (e.headers or {}).items()},
                "body": body, "error": f"HTTP {e.code}"}
    except Exception as e:
        return {"url": url, "final_url": url, "status": 0, "headers": {},
                "body": "", "error": str(e)}


def cached_fetch(cache_dir, inner=http_fetch, offline=False):
    """Read-through disk cache so a crawl is re-runnable without re-hitting the site."""
    os.makedirs(cache_dir, exist_ok=True)

    def fetch(url):
        path = os.path.join(cache_dir, hashlib.sha1(url.encode()).hexdigest() + ".json")
        if os.path.exists(path):
            return json.load(open(path))
        if offline:
            return {"url": url, "final_url": url, "status": 0, "headers": {},
                    "body": "", "error": "not in cache (offline)"}
        res = inner(url)
        json.dump(res, open(path, "w"))
        return res
    return fetch


# --------------------------------------------------------------------------
# HTML scanning
# --------------------------------------------------------------------------

RESOURCE_ATTRS = {"script": ("src",), "link": ("href",), "img": ("src", "data-src"),
                  "iframe": ("src",), "embed": ("src",), "source": ("src",),
                  "video": ("src", "poster")}
CLICKABLE = ("button", "a")


class PageScan(HTMLParser):
    """One pass over served HTML: resources, links, inline script, clickables."""

    def __init__(self, base_url=""):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.title = None
        self.resources = []      # {"url":..., "tag":...}
        self.links = []          # absolute, same-document links stripped
        self.nav_links = []
        self.inline_script = []
        self.clickables = []     # {"text","tag","attrs","in_consent","in_prefs"}
        self._stack = []         # [(tag, attrblob)]
        self._cap = None         # (tag, [chunks], attrblob, in_consent, in_prefs)
        self._in_script = False
        self._in_title = False

    # -- helpers ---------------------------------------------------------
    def _abs(self, u):
        if not u:
            return None
        u = urldefrag(urljoin(self.base_url, u.strip()))[0]
        return u or None

    def _ancestor_blob(self):
        return " ".join(b for _, b in self._stack)

    def _consent_context(self):
        blob = self._ancestor_blob().lower()
        in_consent = any(h in blob for h in CONTROL_HINTS)
        in_prefs = in_consent and any(h in blob for h in PREFS_HINTS)
        return in_consent, in_prefs

    # -- parser hooks ----------------------------------------------------
    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        blob = " ".join(f"{k}={v}" for k, v in a.items())
        self._stack.append((tag, blob))
        if tag == "script":
            self._in_script = True
        if tag == "title":
            self._in_title = True
        for attr in RESOURCE_ATTRS.get(tag, ()):
            u = self._abs(a.get(attr))
            if u and u.startswith(("http://", "https://")):
                self.resources.append({"url": u, "tag": tag})
        if tag == "a":
            u = self._abs(a.get("href"))
            if u and u.startswith(("http://", "https://")):
                self.links.append(u)
                anc = [t for t, _ in self._stack]
                blobs = self._ancestor_blob().lower()
                if any(t in ("nav", "header") for t in anc) or "nav" in blobs or "menu" in blobs:
                    self.nav_links.append(u)
        if tag == "meta" and a.get("name", "").lower() == "generator":
            self.resources.append({"url": "meta-generator:" + a.get("content", ""), "tag": "meta"})
        if tag in CLICKABLE or a.get("role", "").lower() == "button":
            in_consent, in_prefs = self._consent_context()
            self._cap = (tag, [], blob, in_consent, in_prefs)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if self._cap is not None and self._cap[0] == tag:
            self._cap = None
        self._pop(tag)

    def handle_data(self, data):
        if self._in_script:
            self.inline_script.append(data)
        if self._in_title and self.title is None and data.strip():
            self.title = data.strip()[:160]
        if self._cap is not None:
            self._cap[1].append(data)

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False
        if tag == "title":
            self._in_title = False
        if self._cap is not None and self._cap[0] == tag:
            t, chunks, blob, in_consent, in_prefs = self._cap
            text = re.sub(r"\s+", " ", "".join(chunks)).strip()
            if text and len(text) <= 80:
                self.clickables.append({"text": text, "tag": t, "attrs": blob[:200],
                                        "in_consent": in_consent, "in_prefs": in_prefs})
            self._cap = None
        self._pop(tag)

    def _pop(self, tag):
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                del self._stack[i:]
                return


def scan_page(res):
    """Parse one fetch result into the structure the rest of the module reads."""
    body = res.get("body") or ""
    s = PageScan(res.get("final_url") or res.get("url") or "")
    try:
        s.feed(body)
        s.close()
    except Exception:
        pass  # malformed markup: keep whatever was parsed before the break
    header_blob = "\n".join(f"{k}: {v}" for k, v in (res.get("headers") or {}).items())
    return {"url": res.get("final_url") or res.get("url"), "status": res.get("status"),
            "error": res.get("error"), "title": s.title, "resources": s.resources,
            "links": s.links, "nav_links": s.nav_links,
            "inline_script": "\n".join(s.inline_script), "clickables": s.clickables,
            "haystack": body + "\n" + header_blob}


# --------------------------------------------------------------------------
# step 1: stack fingerprint
# --------------------------------------------------------------------------

def _hits(rx_list, text, limit=3):
    out = []
    for rx in rx_list:
        m = rx.search(text)
        if m:
            out.append(m.group(0)[:80])
            if len(out) >= limit:
                break
    return out


def fingerprint(pages):
    """Platform, tag managers, CMP, commerce presence, site type, with evidence."""
    text = "\n".join(p["haystack"] for p in pages)

    platforms = []
    for p in PLATFORMS:
        ev = _hits(p["rx"], text, limit=4)
        if ev:
            platforms.append({"id": p["id"], "name": p["name"], "commerce": p["commerce"],
                              "evidence": ev, "signals": len(ev)})
    platforms.sort(key=lambda p: (-p["signals"], p["id"]))
    primary = next((p for p in platforms if p["commerce"]), platforms[0] if platforms else None)

    tag_managers = []
    for t in TAG_MANAGERS:
        ev = _hits(t["rx"], text)
        if ev:
            tag_managers.append({"id": t["id"], "name": t["name"], "evidence": ev})

    cmps = []
    for c in CMPS:
        ev = _hits(c["detect"], text)
        if ev:
            cmps.append({"id": c["id"], "name": c["name"], "evidence": ev})

    commerce_ev = _hits(COMMERCE_RX, text, limit=4)
    commerce = bool(commerce_ev) or bool(primary and primary["commerce"])

    lead_ev = _hits(SITE_TYPE_RX["lead_gen"], text, limit=3)
    content_ev = _hits(SITE_TYPE_RX["content"], text, limit=3)
    if commerce:
        site_type, st_ev = "ecom", commerce_ev or ["commerce platform detected"]
    elif lead_ev:
        site_type, st_ev = "lead_gen", lead_ev
    else:
        site_type, st_ev = "content", content_ev

    confidence = "low"
    if primary:
        confidence = "high" if primary["signals"] >= 2 else "medium"
    return {
        "platform": primary["id"] if primary else None,
        "platform_name": primary["name"] if primary else None,
        "platform_confidence": confidence,
        "platforms_seen": platforms,
        "tag_managers": tag_managers,
        "cmp": cmps[0]["id"] if cmps else None,
        "cmps_seen": cmps,
        "commerce": commerce,
        "commerce_evidence": commerce_ev,
        "site_type": site_type,
        "site_type_evidence": st_ev,
    }


# --------------------------------------------------------------------------
# step 2: crawl-determined page set
# --------------------------------------------------------------------------

def read_robots(base, fetch):
    """Return (RobotFileParser or None, [sitemap urls])."""
    res = fetch(urljoin(base, "/robots.txt"))
    if res["status"] != 200 or not res["body"]:
        return None, []
    rp = RobotFileParser()
    try:
        rp.parse(res["body"].splitlines())
    except Exception:
        rp = None
    sitemaps = re.findall(r"(?im)^\s*sitemap:\s*(\S+)", res["body"])
    return rp, sitemaps


def read_sitemaps(urls, fetch, budget=5):
    """Flatten sitemap and sitemap-index files into a URL list."""
    seen, out, queue = set(), [], list(urls)
    while queue and budget > 0:
        u = queue.pop(0)
        if u in seen:
            continue
        seen.add(u)
        budget -= 1
        res = fetch(u)
        if res["status"] != 200 or not res["body"].lstrip().startswith("<"):
            continue
        try:
            root = ET.fromstring(res["body"])
        except ET.ParseError:
            continue
        tag = root.tag.split("}")[-1]
        locs = [e.text.strip() for e in root.iter() if e.tag.split("}")[-1] == "loc" and e.text]
        if tag == "sitemapindex":
            queue.extend(locs[:budget])
        else:
            out.extend(locs)
    return out


def role_of(url):
    path = urlparse(url).path or "/"
    if any(rx.search(path) for rx in ROLE_EXCLUDE_RX):
        return None
    for r in sorted(PAGE_ROLES, key=lambda r: r["priority"]):
        for rx in r["rx"]:
            if rx.search(path):
                return r["id"]
    return None


def same_site(url, host):
    h = (urlparse(url).hostname or "").lower()
    host = host.lower()
    return h == host or h.endswith("." + host) or host.endswith("." + h)


def propose_page_set(start_url, landing, sitemap_urls, site_type, robots):
    """Propose one page per required role from sitemap plus nav. Operator confirms."""
    host = urlparse(start_url).hostname or ""
    candidates = {}

    def add(url, source):
        if not url or not url.startswith(("http://", "https://")) or not same_site(url, host):
            return
        url = urldefrag(url)[0]
        c = candidates.setdefault(url, {"url": url, "sources": []})
        if source not in c["sources"]:
            c["sources"].append(source)

    for u in landing["nav_links"]:
        add(u, "nav")
    for u in landing["links"]:
        add(u, "link")
    for u in sitemap_urls:
        add(u, "sitemap")

    by_role = {}
    for c in candidates.values():
        r = role_of(c["url"])
        if r:
            by_role.setdefault(r, []).append(c)

    def rank(c):
        p = urlparse(c["url"]).path
        return (0 if "nav" in c["sources"] else (1 if "sitemap" in c["sources"] else 2),
                p.count("/"), len(p), c["url"])

    def disallowed(url):
        if robots is None:
            return False
        try:
            return not robots.can_fetch(UA, url)
        except Exception:
            return False

    required = [r for r in sorted(PAGE_ROLES, key=lambda r: r["priority"])
                if site_type in r["required_for"]]
    page_set, gaps = [], []
    for r in required:
        if r["id"] == "landing":
            page_set.append({"role": "landing", "name": r["name"], "url": landing["url"],
                             "sources": ["start"], "confirmed": False, "alternates": [],
                             "robots_disallowed": disallowed(landing["url"])})
            continue
        found = sorted(by_role.get(r["id"], []), key=rank)
        if found:
            page_set.append({"role": r["id"], "name": r["name"], "url": found[0]["url"],
                             "sources": found[0]["sources"], "confirmed": False,
                             "alternates": [c["url"] for c in found[1:4]],
                             "robots_disallowed": disallowed(found[0]["url"])})
        else:
            gaps.append({"role": r["id"], "name": r["name"],
                         "unlocks": "operator supplies a URL for this role, or confirms the site has none"})
    return page_set, gaps, len(candidates)


# --------------------------------------------------------------------------
# step 3: vendor inventory per page with source attribution
# --------------------------------------------------------------------------

SOURCE_MARK_RX = {s["id"]: s["detect"] for s in SOURCES}
TM_URL_RX = {t["id"]: t["rx"] for t in TAG_MANAGERS}


def _attribution(url, tag):
    for tid, rxs in TM_URL_RX.items():
        if any(rx.search(url) for rx in rxs):
            return "platform_pixel_layer" if tid in ("shopify_web_pixels",) else "tag_manager"
    if tag == "iframe":
        return "embed"
    return "hardcode"


def page_inventory(page):
    """Vendors visible in the served document, attributed by how they got there."""
    found = {}
    for r in page["resources"]:
        vid, kind = classify(r["url"])
        if not vid:
            continue
        attribution = _attribution(r["url"], r["tag"])
        v = found.setdefault(vid, {"id": vid, "name": VENDOR_NAME.get(vid, vid),
                                   "kinds": [], "attribution": [], "evidence": []})
        if kind not in v["kinds"]:
            v["kinds"].append(kind)
        if attribution not in v["attribution"]:
            v["attribution"].append(attribution)
        if len(v["evidence"]) < 3:
            v["evidence"].append(r["url"][:120])
    inline = page["inline_script"]
    if inline:
        for chunk in re.findall(r"https?://[^\s\"'<>\\)]+", inline):
            vid, kind = classify(chunk)
            if not vid:
                continue
            v = found.setdefault(vid, {"id": vid, "name": VENDOR_NAME.get(vid, vid),
                                       "kinds": [], "attribution": [], "evidence": []})
            if kind not in v["kinds"]:
                v["kinds"].append(kind)
            if "hardcode_inline" not in v["attribution"]:
                v["attribution"].append("hardcode_inline")
            if len(v["evidence"]) < 3:
                v["evidence"].append(chunk[:120])
    markers = []
    for sid, rxs in SOURCE_MARK_RX.items():
        if any(rx.search(page["haystack"]) for rx in rxs):
            markers.append(sid)
    return sorted(found.values(), key=lambda v: v["id"]), markers


# --------------------------------------------------------------------------
# step 4: consent control enumeration
# --------------------------------------------------------------------------

def _slug(text):
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", text.lower())).strip("_")[:40] or "control"


def classify_control(text):
    t = text.strip().lower()
    for c in CONTROL_CLASSES:
        for rx in c["rx"]:
            if rx.search(t):
                return c["scope"]
    return None


def enumerate_controls(pages):
    """Every consent button or preferences widget found in served HTML becomes a control."""
    controls, seen = [], set()
    for p in pages:
        for c in p["clickables"]:
            if not c["in_consent"]:
                continue
            scope = classify_control(c["text"])
            if not scope:
                continue
            prefix = "prefs" if c["in_prefs"] else "banner"
            cid = f"{prefix}_{_slug(c['text'])}"
            if cid in seen:
                continue
            seen.add(cid)
            controls.append({"id": cid, "text": c["text"], "scope": scope,
                             "widget": "preferences" if c["in_prefs"] else "banner",
                             "found_on": p["url"]})
    return controls


# --------------------------------------------------------------------------
# routes
# --------------------------------------------------------------------------

CAPTURE_RULES = [
    "one consent action per session",
    "never pogo-stick between choices",
    "fresh profile per run",
    "record exact button text",
    "read consent state at every step",
    "minimum two page loads after any choice",
    "Chrome only",
    "HAR named {region}_{route}_{n} at export",
]


def propose_routes(controls, cmp_id, site_type, regions):
    """Standard route set per region, one route per consent control found."""
    conversion = "add-to-cart" if site_type == "ecom" else "key conversion"
    enumerated = bool(controls)
    choices = [c for c in controls if c["scope"] in ("granted", "denied_full", "denied_partial")]
    prefs = [c for c in controls if c["scope"] == "preferences"]
    if not enumerated:
        # CMP banners are usually injected at runtime: placeholders, resolved at capture.
        choices = [{"id": "banner_accept", "text": "(enumerate at capture)", "scope": "granted",
                    "widget": "banner", "found_on": None},
                   {"id": "banner_decline", "text": "(enumerate at capture)", "scope": "denied_full",
                    "widget": "banner", "found_on": None}]

    routes = []
    for region in regions:
        def add(rid, kind, desc, requires=None, status="proposed", note=None):
            routes.append({"id": f"{region}_{rid}", "region": region, "route": rid, "kind": kind,
                           "description": desc, "requires": requires or [],
                           "status": status, "note": note,
                           "har_name": f"{region}_{rid}_1"})

        add("baseline", "baseline", "Land and browse with no consent interaction")
        for c in choices:
            kind = "accept" if c["scope"] == "granted" else "decline"
            rid = c["id"] if kind == "decline" else f"accept_{c['id']}" if len(
                [x for x in choices if x["scope"] == "granted"]) > 1 else "accept"
            add(rid, kind,
                f"Click {c['text']!r} ({c['scope']}) then continue browsing",
                note=None if enumerated else "control not visible in served HTML, enumerate at capture time",
                status="proposed" if enumerated else "needs_capture_enumeration")
            add(f"browse_after_{c['id']}", "browse",
                f"After {c['text']!r}: browse plus {conversion}")
        for c in prefs:
            add(f"prefs_open_{_slug(c['text'])}", "preferences",
                f"Open {c['text']!r} and enumerate nested controls",
                note="each nested control found becomes its own route on the next pass")
        add("purchase", "purchase", "Complete a purchase to the confirmation page",
            requires=["client test payment method"], status="conditional",
            note="manual run backfills this when no test payment is available")
        add("return_visit", "return_visit", "Return with the stored consent choice, no new interaction")
        if cmp_id:
            add("cmp_blocked", "cmp_blocked", "Block the CMP host and confirm fail-open behavior",
                note=f"CMP detected: {cmp_id}")
    return routes


# --------------------------------------------------------------------------
# orchestration
# --------------------------------------------------------------------------

def coverage_matrix(fp, page_set, gaps, controls, sitemap_count, inventory_pages):
    def row(module, status, have, unlocks):
        return {"module": module, "status": status, "have": have, "unlocks": unlocks}
    rows = [
        row("stack_fingerprint",
            "assessed" if fp["platform"] else "partial",
            "served HTML plus response headers",
            None if fp["platform"] else "platform not matched by the registry, operator confirms and the pattern is added"),
        row("page_set",
            "assessed" if not gaps else ("partial" if page_set else "not_assessed"),
            f"{len(page_set)} roles proposed from {sitemap_count} candidate URLs",
            None if not gaps else "operator supplies URLs for " + ", ".join(g["role"] for g in gaps)),
        row("vendor_inventory", "partial",
            f"{inventory_pages} pages of served HTML",
            "captures resolve anything injected by a tag manager or platform pixel layer; tag manager export resolves dormant and uninitialized tags"),
        row("consent_controls",
            "assessed" if controls else "not_assessed",
            f"{len(controls)} controls in served HTML" if controls else "no controls in served HTML",
            None if controls else "CMP renders its banner at runtime, controls are enumerated during the first capture"),
        row("sitemap", "assessed" if sitemap_count else "partial",
            f"{sitemap_count} candidate URLs",
            None if sitemap_count else "no sitemap reachable, page set came from nav and on-page links only"),
    ]
    return rows


def discover(start_url, fetch=None, label=None, max_pages=12, regions=None, respect_robots=True):
    fetch = fetch or http_fetch
    regions = regions or list(STACK["regions"])
    label = label or (urlparse(start_url).hostname or "site").replace(".", "_")

    landing_res = fetch(start_url)
    landing = scan_page(landing_res)
    if landing["status"] != 200 and not landing["haystack"].strip():
        return {"label": label, "start_url": start_url, "error": landing["error"] or f"status {landing['status']}",
                "fetched": [{"url": start_url, "status": landing["status"], "error": landing["error"]}]}

    base = f"{urlparse(landing['url']).scheme}://{urlparse(landing['url']).netloc}"
    robots, sitemap_urls = read_robots(base, fetch)
    if not respect_robots:
        robots = None
    sitemaps = sitemap_urls or [urljoin(base, "/sitemap.xml")]
    sitemap_pages = read_sitemaps(sitemaps, fetch)

    fp = fingerprint([landing])
    page_set, gaps, candidate_count = propose_page_set(
        start_url, landing, sitemap_pages, fp["site_type"], robots)

    scanned = {landing["url"]: landing}
    for entry in page_set[:max_pages]:
        if entry["url"] in scanned or entry["robots_disallowed"]:
            continue
        scanned[entry["url"]] = scan_page(fetch(entry["url"]))

    pages = list(scanned.values())
    fp = fingerprint(pages)  # re-run with the full page set

    inventory = []
    for entry in page_set:
        p = scanned.get(entry["url"])
        if p is None:
            why = "robots.txt disallows this path" if entry["robots_disallowed"] else "not fetched (max-pages)"
            inventory.append({"role": entry["role"], "url": entry["url"], "status": None,
                              "vendors": [], "source_markers": [],
                              "note": why + "; capture resolves it"})
            continue
        vendors, markers = page_inventory(p)
        inventory.append({"role": entry["role"], "url": entry["url"], "status": p["status"],
                          "title": p["title"], "vendors": vendors, "source_markers": markers,
                          "note": None})

    controls = enumerate_controls(pages)
    routes = propose_routes(controls, fp["cmp"], fp["site_type"], regions)

    return {
        "label": label,
        "start_url": start_url,
        "final_url": landing["url"],
        "pages_fetched": len(pages),
        "fingerprint": fp,
        "page_set": page_set,
        "page_set_gaps": gaps,
        "candidate_urls": candidate_count,
        "sitemap_urls": len(sitemap_pages),
        "vendor_inventory": inventory,
        "consent_controls": controls,
        "proposed_routes": routes,
        "capture_rules": CAPTURE_RULES,
        "coverage": coverage_matrix(fp, page_set, gaps, controls, len(sitemap_pages), len(pages)),
        "operator_confirmation_required": True,
        "note": "Static crawl. Runtime-injected vendors and consent controls are not visible here and are resolved by captures. Page set and routes are proposals until the operator confirms them.",
    }


def summarize(d):
    L = [f"== discovery :: {d['label']} :: {d['start_url']} =="]
    if d.get("error"):
        L.append(f"  FAILED: {d['error']}")
        return "\n".join(L)
    fp = d["fingerprint"]
    L.append(f"pages fetched {d['pages_fetched']}, candidates {d['candidate_urls']}, sitemap urls {d['sitemap_urls']}")
    L.append("")
    L.append("STACK FINGERPRINT")
    L.append(f"  platform      {fp['platform_name'] or 'not matched'} ({fp['platform_confidence']} confidence)")
    L.append(f"  tag managers  {', '.join(t['name'] for t in fp['tag_managers']) or '-'}")
    L.append(f"  CMP           {fp['cmp'] or 'none detected'}")
    L.append(f"  commerce      {'yes' if fp['commerce'] else 'no'}")
    L.append(f"  site type     {fp['site_type']}")
    L.append("")
    L.append("PROPOSED PAGE SET (operator confirms)")
    for p in d["page_set"]:
        flag = "  (robots disallow: capture only)" if p.get("robots_disallowed") else ""
        L.append(f"  {p['role']:<15} {p['url'][:88]}  [{'+'.join(p['sources'])}]{flag}")
    for g in d["page_set_gaps"]:
        L.append(f"  {g['role']:<15} NOT FOUND: {g['unlocks']}")
    L.append("")
    L.append("VENDOR INVENTORY (served HTML only)")
    for row in d["vendor_inventory"]:
        names = ", ".join(f"{v['name']}[{'/'.join(v['attribution'])}]" for v in row["vendors"]) or "-"
        L.append(f"  {row['role']:<15} {names}")
        if row["source_markers"]:
            L.append(f"  {'':<15} markers: {', '.join(row['source_markers'])}")
    L.append("")
    L.append("CONSENT CONTROLS")
    if d["consent_controls"]:
        for c in d["consent_controls"]:
            L.append(f"  {c['id']:<32} {c['scope']:<15} {c['widget']:<12} {c['text']!r}")
    else:
        L.append("  none in served HTML, enumerate during the first capture")
    L.append("")
    L.append(f"PROPOSED ROUTES ({len(d['proposed_routes'])})")
    w = max([len(r["id"]) for r in d["proposed_routes"]] or [10])
    for r in d["proposed_routes"]:
        req = f"  requires: {', '.join(r['requires'])}" if r["requires"] else ""
        note = f"  ({r['note']})" if r["note"] else ""
        L.append(f"  {r['id']:<{w}}  {r['status']:<26}{req}{note}".rstrip())
    L.append("")
    L.append("COVERAGE")
    for c in d["coverage"]:
        L.append(f"  {c['module']:<20} {c['status']:<13} {c['unlocks'] or ''}")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    cr = sub.add_parser("crawl")
    cr.add_argument("url")
    cr.add_argument("--label", default=None)
    cr.add_argument("--out", default=None)
    cr.add_argument("--max-pages", type=int, default=12)
    cr.add_argument("--regions", default=",".join(STACK["regions"]))
    cr.add_argument("--cache", default=None, help="read-through fetch cache directory")
    cr.add_argument("--offline", action="store_true", help="serve only from --cache, never hit the network")
    cr.add_argument("--ignore-robots", action="store_true")
    args = ap.parse_args()

    if args.offline and not args.cache:
        ap.error("--offline requires --cache")
    label = args.label or (urlparse(args.url).hostname or "site").replace(".", "_")
    fetch = cached_fetch(args.cache, offline=args.offline) if args.cache else http_fetch
    d = discover(args.url, fetch=fetch, label=label, max_pages=args.max_pages,
                 regions=[r.strip().upper() for r in args.regions.split(",") if r.strip()],
                 respect_robots=not args.ignore_robots)
    out = args.out or os.path.join(HERE, "discovery", label)
    os.makedirs(out, exist_ok=True)
    json.dump(d, open(os.path.join(out, "discovery.json"), "w"), indent=1)
    s = summarize(d)
    open(os.path.join(out, "summary.txt"), "w").write(s)
    print(s)


if __name__ == "__main__":
    main()
