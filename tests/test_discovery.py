"""Discovery crawl tests (build item 2).

Synthetic pages only, no network and no client data: the fixtures below are
hand-written HTML that exercises each discovery step. The seed-engagement
acceptance tests live in test_fixtures.py and need local HARs.

Run: python3 -m pytest tests/ -v   (or: python3 tests/test_discovery.py)
"""
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from discovery import discover, classify_control, role_of  # noqa: E402

HOST = "https://shop.example.com"

LANDING = """<!doctype html><html><head>
<title>Blue Widgets</title>
<meta name="generator" content="Shopify">
<script src="https://cdn.shopify.com/s/files/1/theme.js"></script>
<script src="https://www.googletagmanager.com/gtm.js?id=GTM-ABCDEF"></script>
<script src="https://cdn.consentmo.com/gdpr/banner.js"></script>
<script src="https://connect.facebook.net/en_US/fbevents.js"></script>
<script src="https://static.klaviyo.com/onsite/js/klaviyo.js"></script>
<script>
  window.Shopify = {theme: {}};
  fetch("https://api.config-security.com/event", {method: "POST"});
  var wpm = "web-pixels-manager@0.0.1";
</script>
</head><body>
<nav class="main-nav">
  <a href="/collections/all">Shop all</a>
  <a href="/blog/how-to-brew">Journal</a>
  <a href="/account">Account</a>
</nav>
<img src="https://cdn.shopify.com/cdn/shop/products/widget.jpg">
<iframe src="https://static.hotjar.com/embed/frame.html"></iframe>
<div class="product-price" itemprop="price">$20</div>
<form action="/cart/add"><button>Add to cart</button></form>
<a href="/cart">Cart</a>
<div id="consentmo-banner" class="cookie-consent-banner">
  <p>We use cookies.</p>
  <button class="btn primary">Accept All</button>
  <button class="btn">Reject All</button>
  <a href="#" class="link">Cookie Settings</a>
</div>
<div id="cookie-preferences-modal" class="consent modal">
  <button>Do Not Sell My Personal Information</button>
</div>
</body></html>"""

INNER = """<!doctype html><html><head><title>%s</title>
<script src="https://www.googletagmanager.com/gtm.js?id=GTM-ABCDEF"></script>
</head><body><h1>%s</h1><a href="/">Home</a></body></html>"""

ROBOTS = """User-agent: *
Disallow: /account
Disallow: /checkout

Sitemap: https://shop.example.com/sitemap.xml
"""

SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://shop.example.com/</loc></url>
  <url><loc>https://shop.example.com/collections/all</loc></url>
  <url><loc>https://shop.example.com/products/blue-widget</loc></url>
  <url><loc>https://shop.example.com/cart</loc></url>
  <url><loc>https://shop.example.com/checkout</loc></url>
  <url><loc>https://shop.example.com/blog/how-to-brew</loc></url>
  <url><loc>https://shop.example.com/policies/privacy</loc></url>
</urlset>"""

SITE = {
    HOST + "/": LANDING,
    HOST + "/robots.txt": ROBOTS,
    HOST + "/sitemap.xml": SITEMAP,
    HOST + "/collections/all": INNER % ("All widgets", "All widgets"),
    HOST + "/products/blue-widget": INNER % ("Blue widget", "Blue widget"),
    HOST + "/cart": INNER % ("Cart", "Cart"),
    HOST + "/blog/how-to-brew": INNER % ("How to brew", "How to brew"),
}


def fake_fetch(site):
    fetched = []

    def fetch(url):
        fetched.append(url)
        if url in site:
            return {"url": url, "final_url": url, "status": 200,
                    "headers": {"content-type": "text/html"}, "body": site[url], "error": None}
        return {"url": url, "final_url": url, "status": 404, "headers": {},
                "body": "", "error": "HTTP 404"}
    fetch.fetched = fetched
    return fetch


class EcomSite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fetch = fake_fetch(SITE)
        cls.d = discover(HOST + "/", fetch=cls.fetch, label="shop_example")

    # -- step 1: stack fingerprint ---------------------------------------
    def test_platform(self):
        fp = self.d["fingerprint"]
        self.assertEqual(fp["platform"], "shopify")
        self.assertEqual(fp["platform_confidence"], "high")

    def test_tag_managers(self):
        ids = {t["id"] for t in self.d["fingerprint"]["tag_managers"]}
        self.assertIn("gtm", ids)
        self.assertIn("shopify_web_pixels", ids)

    def test_cmp(self):
        self.assertEqual(self.d["fingerprint"]["cmp"], "consentmo")

    def test_commerce_and_site_type(self):
        fp = self.d["fingerprint"]
        self.assertTrue(fp["commerce"])
        self.assertEqual(fp["site_type"], "ecom")

    # -- step 2: page set -------------------------------------------------
    def test_page_set_roles_in_priority_order(self):
        roles = [p["role"] for p in self.d["page_set"]]
        self.assertEqual(roles, ["landing", "listing", "detail", "cart",
                                 "checkout_entry", "content"])
        self.assertEqual(self.d["page_set_gaps"], [])

    def test_page_set_urls(self):
        by_role = {p["role"]: p for p in self.d["page_set"]}
        self.assertEqual(by_role["listing"]["url"], HOST + "/collections/all")
        self.assertEqual(by_role["detail"]["url"], HOST + "/products/blue-widget")
        self.assertEqual(by_role["cart"]["url"], HOST + "/cart")
        self.assertEqual(by_role["content"]["url"], HOST + "/blog/how-to-brew")
        self.assertIn("nav", by_role["listing"]["sources"])

    def test_page_set_is_a_proposal(self):
        self.assertTrue(self.d["operator_confirmation_required"])
        self.assertTrue(all(p["confirmed"] is False for p in self.d["page_set"]))

    def test_excluded_paths_never_become_roles(self):
        urls = [p["url"] for p in self.d["page_set"]]
        self.assertNotIn(HOST + "/policies/privacy", urls)
        self.assertNotIn(HOST + "/account", urls)

    def test_robots_gates_fetching_not_proposing(self):
        """Checkout is disallowed in robots.txt: still proposed, never fetched."""
        checkout = [p for p in self.d["page_set"] if p["role"] == "checkout_entry"][0]
        self.assertEqual(checkout["url"], HOST + "/checkout")
        self.assertTrue(checkout["robots_disallowed"])
        self.assertNotIn(HOST + "/checkout", self.fetch.fetched)
        row = [r for r in self.d["vendor_inventory"] if r["role"] == "checkout_entry"][0]
        self.assertIn("robots", row["note"])

    # -- step 3: vendor inventory with source attribution -----------------
    def test_landing_inventory_attribution(self):
        row = [r for r in self.d["vendor_inventory"] if r["role"] == "landing"][0]
        v = {x["id"]: x for x in row["vendors"]}
        self.assertIn("hardcode", v["meta"]["attribution"])
        self.assertEqual(v["meta"]["kinds"], ["asset"])
        self.assertIn("hardcode", v["klaviyo"]["attribution"])
        self.assertIn("hardcode_inline", v["triplewhale"]["attribution"])
        self.assertIn("track", v["triplewhale"]["kinds"])
        self.assertIn("embed", v["hotjar"]["attribution"])

    def test_platform_pixel_layer_marker(self):
        row = [r for r in self.d["vendor_inventory"] if r["role"] == "landing"][0]
        self.assertIn("shopify_pixel_sandbox", row["source_markers"])
        self.assertIn("gtm_container", row["source_markers"])

    def test_inner_pages_inventoried(self):
        row = [r for r in self.d["vendor_inventory"] if r["role"] == "detail"][0]
        self.assertEqual(row["status"], 200)
        self.assertEqual(row["title"], "Blue widget")

    # -- step 4: consent controls ----------------------------------------
    def test_controls_enumerated_and_classified(self):
        got = {c["id"]: c["scope"] for c in self.d["consent_controls"]}
        self.assertEqual(got.get("banner_accept_all"), "granted")
        self.assertEqual(got.get("banner_reject_all"), "denied_full")
        self.assertEqual(got.get("banner_cookie_settings"), "preferences")
        self.assertEqual(got.get("prefs_do_not_sell_my_personal_information"), "denied_partial")

    def test_non_consent_buttons_ignored(self):
        self.assertNotIn("add to cart", [c["text"].lower() for c in self.d["consent_controls"]])

    # -- routes -----------------------------------------------------------
    def test_route_per_decline_control_per_region(self):
        us = [r for r in self.d["proposed_routes"] if r["region"] == "US"]
        routes = {r["route"] for r in us}
        self.assertIn("baseline", routes)
        self.assertIn("accept", routes)
        self.assertIn("banner_reject_all", routes)
        self.assertIn("prefs_do_not_sell_my_personal_information", routes)
        self.assertIn("return_visit", routes)

    def test_partial_and_full_decline_never_merge(self):
        us = [r for r in self.d["proposed_routes"] if r["region"] == "US" and r["kind"] == "decline"]
        self.assertEqual(len(us), 2)

    def test_browse_route_after_each_choice(self):
        us = [r for r in self.d["proposed_routes"] if r["region"] == "US" and r["kind"] == "browse"]
        self.assertEqual(len(us), 3)
        self.assertTrue(all(r["route"].startswith("browse_after_") for r in us))
        self.assertTrue(all("add-to-cart" in r["description"] for r in us))

    def test_purchase_is_conditional(self):
        p = [r for r in self.d["proposed_routes"] if r["route"] == "purchase"][0]
        self.assertEqual(p["status"], "conditional")
        self.assertIn("client test payment method", p["requires"])

    def test_cmp_blocked_only_when_cmp_detected(self):
        self.assertTrue(any(r["route"] == "cmp_blocked" for r in self.d["proposed_routes"]))

    def test_har_naming_convention(self):
        for r in self.d["proposed_routes"]:
            self.assertEqual(r["har_name"], f"{r['region']}_{r['route']}_1")

    def test_all_standard_regions_covered(self):
        self.assertEqual({r["region"] for r in self.d["proposed_routes"]}, {"US", "EU", "CA"})

    # -- coverage ---------------------------------------------------------
    def test_coverage_matrix(self):
        cov = {c["module"]: c for c in self.d["coverage"]}
        self.assertEqual(cov["stack_fingerprint"]["status"], "assessed")
        self.assertEqual(cov["page_set"]["status"], "assessed")
        self.assertEqual(cov["consent_controls"]["status"], "assessed")
        self.assertEqual(cov["vendor_inventory"]["status"], "partial")
        self.assertIn("capture", cov["vendor_inventory"]["unlocks"])


BARE = """<!doctype html><html><head><title>Acme Consulting</title></head><body>
<h1>Acme</h1>
<p>Book a demo with our team.</p>
<a href="/contact">Contact us</a>
<a href="/about">About</a>
</body></html>"""


class DegradedSite(unittest.TestCase):
    """No sitemap, no robots, no CMP, no commerce: everything degrades, nothing fakes."""

    @classmethod
    def setUpClass(cls):
        cls.d = discover("https://acme.example.com/",
                         fetch=fake_fetch({"https://acme.example.com/": BARE}),
                         label="acme")

    def test_site_type_lead_gen(self):
        self.assertEqual(self.d["fingerprint"]["site_type"], "lead_gen")
        self.assertFalse(self.d["fingerprint"]["commerce"])

    def test_no_cmp_no_cmp_blocked_route(self):
        self.assertIsNone(self.d["fingerprint"]["cmp"])
        self.assertFalse(any(r["route"] == "cmp_blocked" for r in self.d["proposed_routes"]))

    def test_lead_gen_roles_requested(self):
        roles = [p["role"] for p in self.d["page_set"]]
        self.assertEqual(roles, ["landing", "conversion"])
        gaps = [g["role"] for g in self.d["page_set_gaps"]]
        self.assertEqual(gaps, ["content"])

    def test_missing_controls_flagged_not_invented(self):
        self.assertEqual(self.d["consent_controls"], [])
        choices = [r for r in self.d["proposed_routes"]
                   if r["kind"] in ("accept", "decline") and r["region"] == "US"]
        self.assertTrue(choices)
        for r in choices:
            self.assertEqual(r["status"], "needs_capture_enumeration")

    def test_coverage_reports_what_is_missing(self):
        cov = {c["module"]: c for c in self.d["coverage"]}
        self.assertEqual(cov["consent_controls"]["status"], "not_assessed")
        self.assertEqual(cov["sitemap"]["status"], "partial")
        self.assertEqual(cov["page_set"]["status"], "partial")

    def test_capture_rules_carried_into_output(self):
        rules = " ".join(self.d["capture_rules"])
        self.assertIn("fresh profile per run", rules)
        self.assertIn("{region}_{route}_{n}", rules)


class UnreachableSite(unittest.TestCase):
    def test_dead_start_url_reports_error(self):
        d = discover("https://nope.example.com/", fetch=fake_fetch({}), label="nope")
        self.assertIn("error", d)
        self.assertNotIn("proposed_routes", d)


class Units(unittest.TestCase):
    def test_role_of(self):
        self.assertEqual(role_of("https://x.com/"), "landing")
        self.assertEqual(role_of("https://x.com/collections/sale"), "listing")
        self.assertEqual(role_of("https://x.com/products/thing"), "detail")
        self.assertEqual(role_of("https://x.com/checkouts/abc"), "checkout_entry")
        self.assertIsNone(role_of("https://x.com/cart/add"))
        self.assertIsNone(role_of("https://x.com/policies/refund"))

    def test_control_classification(self):
        cases = {"Accept all cookies": "granted", "Allow all": "granted",
                 "Reject all": "denied_full", "Decline": "denied_full",
                 "Do Not Sell or Share My Personal Information": "denied_partial",
                 "Necessary only": "denied_partial", "Manage preferences": "preferences",
                 "Close": "dismiss", "Add to cart": None}
        for text, want in cases.items():
            self.assertEqual(classify_control(text), want, text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
