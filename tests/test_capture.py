"""Capture driver tests (agent-driven backfill runs).

The gates matter more than the happy path: a capture from the wrong region, or
one that quietly automates a route it should not, is worse than no capture.

The browser layer drives a real Chromium against a fake site served on
localhost, so the HAR, the measured action time and the sidecar are all real.
"""
import http.server, json, os, shutil, socketserver, sys, tempfile, threading, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from capture import (CaptureRefused, automatable, control_for, find_route,  # noqa: E402
                     next_run_number, pages_to_visit, region_gate, _parent_control)

CHROME = "/opt/pw-browsers/chromium-1194/chrome-linux/chrome"

CONTROLS = [
    {"id": "banner_accept_all", "text": "Accept All", "scope": "granted", "widget": "banner"},
    {"id": "banner_reject_all", "text": "Reject All", "scope": "denied_full", "widget": "banner"},
]
ROUTES = [
    {"id": "US_baseline", "region": "US", "route": "baseline", "kind": "baseline",
     "description": "Land and browse", "requires": [], "har_name": "US_baseline_1"},
    {"id": "US_banner_reject_all", "region": "US", "route": "banner_reject_all", "kind": "decline",
     "description": "Click 'Reject All'", "requires": [], "har_name": "US_banner_reject_all_1"},
    {"id": "US_accept", "region": "US", "route": "accept", "kind": "accept",
     "description": "Click accept", "requires": [], "har_name": "US_accept_1"},
    {"id": "EU_banner_reject_all", "region": "EU", "route": "banner_reject_all", "kind": "decline",
     "description": "Click 'Reject All'", "requires": [], "har_name": "EU_banner_reject_all_1"},
    {"id": "US_purchase", "region": "US", "route": "purchase", "kind": "purchase",
     "description": "Buy something", "requires": ["client test payment method"],
     "har_name": "US_purchase_1"},
    {"id": "US_prefs_open_settings", "region": "US", "route": "prefs_open_settings",
     "kind": "preferences", "description": "Open preferences", "requires": [],
     "har_name": "US_prefs_open_settings_1"},
    {"id": "US_browse_after_banner_reject_all", "region": "US",
     "route": "browse_after_banner_reject_all", "kind": "browse",
     "description": "Browse after the decline", "requires": [],
     "har_name": "US_browse_after_banner_reject_all_1"},
]


def discovery(controls=CONTROLS, base="http://127.0.0.1:0"):
    return {
        "label": "fake", "start_url": base + "/", "final_url": base + "/",
        "fingerprint": {"cmp": "consentmo", "site_type": "ecom"},
        "consent_controls": controls,
        "page_set": [
            {"role": "landing", "url": base + "/", "robots_disallowed": False},
            {"role": "listing", "url": base + "/listing.html", "robots_disallowed": False},
            {"role": "detail", "url": base + "/detail.html", "robots_disallowed": False},
            {"role": "checkout_entry", "url": base + "/checkout.html", "robots_disallowed": True},
        ],
        "proposed_routes": ROUTES,
    }


class Gates(unittest.TestCase):
    def setUp(self):
        self.d = discovery()

    def test_purchase_is_never_automated(self):
        ok, why = automatable(find_route(self.d, "US_purchase"), self.d)
        self.assertFalse(ok)
        self.assertIn("payment", why)

    def test_preferences_is_not_automated(self):
        ok, _ = automatable(find_route(self.d, "US_prefs_open_settings"), self.d)
        self.assertFalse(ok)

    def test_consent_route_without_known_text_is_refused(self):
        d = discovery(controls=[])
        ok, why = automatable(find_route(d, "US_banner_reject_all"), d)
        self.assertFalse(ok)
        self.assertIn("enumerate", why)

    def test_known_control_is_automatable(self):
        ok, _ = automatable(find_route(self.d, "US_banner_reject_all"), self.d)
        self.assertTrue(ok)

    def test_wrong_region_is_refused_without_a_proxy(self):
        eu = find_route(self.d, "EU_banner_reject_all")
        with self.assertRaises(CaptureRefused) as cm:
            region_gate(eu, "US", None)
        self.assertIn("EU exit point", str(cm.exception))

    def test_wrong_region_passes_with_a_proxy(self):
        region_gate(find_route(self.d, "EU_banner_reject_all"), "US", "http://eu-proxy:8080")

    def test_exit_region_is_mandatory(self):
        with self.assertRaises(CaptureRefused):
            region_gate(find_route(self.d, "US_baseline"), None, None)

    def test_matching_region_passes(self):
        region_gate(find_route(self.d, "US_baseline"), "us", None)


class Naming(unittest.TestCase):
    def test_run_number_increments(self):
        d = tempfile.mkdtemp()
        try:
            self.assertEqual(next_run_number(d, "US", "baseline"), 1)
            for f in ("US_baseline_1.har", "US_baseline_2.har", "EU_baseline_7.har"):
                open(os.path.join(d, f), "w").close()
            self.assertEqual(next_run_number(d, "US", "baseline"), 3)
            self.assertEqual(next_run_number(d, "EU", "baseline"), 8)
        finally:
            shutil.rmtree(d)


class Selection(unittest.TestCase):
    def setUp(self):
        self.d = discovery()

    def test_control_lookup_by_route(self):
        c = control_for(self.d, find_route(self.d, "US_banner_reject_all"))
        self.assertEqual(c["text"], "Reject All")

    def test_accept_falls_back_to_the_granted_control(self):
        c = control_for(self.d, find_route(self.d, "US_accept"))
        self.assertEqual(c["scope"], "granted")

    def test_browse_route_finds_its_parent_choice(self):
        c = _parent_control(self.d, find_route(self.d, "US_browse_after_banner_reject_all"))
        self.assertEqual(c["id"], "banner_reject_all")

    def test_robots_disallowed_pages_are_never_visited(self):
        urls = pages_to_visit(self.d, find_route(self.d, "US_baseline"))
        self.assertTrue(all("checkout" not in u for u in urls))
        self.assertGreaterEqual(len(urls), 2, "two loads after a choice needs two pages")


PAGE = """<!doctype html><html><head><title>%s</title>
<script src="/tag.js"></script></head><body><h1>%s</h1>
<script>fetch('/collect?p=%s');</script>
%s
</body></html>"""
BANNER = """<div id="cookie-banner" class="consent">
<button onclick="choose('G111')">Accept All</button>
<button onclick="choose('G100')">Reject All</button></div>
<script>function choose(g){localStorage.setItem('consent_state',g);
document.getElementById('cookie-banner').remove();fetch('/collect?gcs='+g);}</script>"""


def fake_site(dirpath):
    open(os.path.join(dirpath, "index.html"), "w").write(PAGE % ("Home", "Home", "home", BANNER))
    for n in ("listing", "detail", "checkout"):
        open(os.path.join(dirpath, n + ".html"), "w").write(
            PAGE % (n, n, n, "<button>Add to cart</button>" if n == "detail" else ""))
    open(os.path.join(dirpath, "tag.js"), "w").write("window.__tag=1;")


@unittest.skipUnless(os.path.exists(CHROME), "chromium not available")
class Browser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("playwright not installed")
        cls.root = tempfile.mkdtemp()
        cls.site = os.path.join(cls.root, "site")
        os.makedirs(cls.site)
        fake_site(cls.site)

        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a, **kw):
                super().__init__(*a, directory=cls.site, **kw)

            def log_message(self, *a):
                pass

        cls.httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.d = discovery(base=cls.base)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.root, ignore_errors=True)

    def run_one(self, route_id, **kw):
        from capture import run_route
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        rec = run_route(self.d, find_route(self.d, route_id), "US", out,
                        executable_path=CHROME, dwell_ms=250, **kw)
        return rec, out

    def test_chrome_only_unless_overridden(self):
        from capture import run_route
        with self.assertRaises(CaptureRefused) as cm:
            run_route(self.d, find_route(self.d, "US_baseline"), "US", tempfile.mkdtemp(),
                      browser="chromium")
        self.assertIn("Chrome only", str(cm.exception))

    def test_decline_route_produces_har_and_sidecar(self):
        rec, out = self.run_one("US_banner_reject_all")
        har = os.path.join(out, "US_banner_reject_all_1.har")
        self.assertTrue(os.path.exists(har))
        self.assertGreater(rec["entries"], 3)
        with open(os.path.join(out, "US_banner_reject_all_1.route.json")) as f:
            side = json.load(f)
        self.assertEqual(len(side["actions"]), 1)
        self.assertEqual(side["actions"][0]["scope"], "denied_full")
        self.assertEqual(side["initial_state"], "no_consent_banner_showing")

    def test_action_time_is_measured_against_the_har(self):
        rec, out = self.run_one("US_banner_reject_all")
        ms = rec["action"]["ms"]
        self.assertGreater(ms, 0, "the click cannot be at time zero")
        self.assertLess(ms, 30000)
        with open(os.path.join(out, "US_banner_reject_all_1.route.json")) as f:
            side = json.load(f)
        self.assertEqual(side["actions"][0]["ms"], ms)

    def test_one_consent_action_per_session(self):
        rec, _ = self.run_one("US_banner_reject_all")
        actions = [s for s in rec["steps"] if s["kind"] == "consent_action"]
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["text"], "Reject All")

    def test_two_page_loads_after_the_choice(self):
        rec, _ = self.run_one("US_banner_reject_all")
        click = rec["action"]
        loads = [s for s in rec["steps"] if s["kind"] in ("page", "landing")]
        after = [s for s in loads if s["wall"] > [x for x in rec["steps"]
                 if x["kind"] == "consent_action"][0]["wall"]]
        self.assertGreaterEqual(len(after), 2)
        self.assertIsNotNone(click)
        self.assertEqual(rec["notes"], [])

    def test_consent_state_read_at_every_step(self):
        rec, _ = self.run_one("US_banner_reject_all")
        for s in rec["steps"]:
            self.assertIn("consent_state", s)
        after = [s for s in rec["steps"] if s["kind"] == "page"][-1]
        keys = [k for k, _ in after["consent_state"]["storage"]]
        self.assertIn("consent_state", keys, "the stored choice should be readable after the click")

    def test_baseline_touches_nothing(self):
        rec, out = self.run_one("US_baseline")
        self.assertIsNone(rec["action"])
        with open(os.path.join(out, "US_baseline_1.route.json")) as f:
            side = json.load(f)
        self.assertEqual(side["actions"], [])
        self.assertEqual([s for s in rec["steps"] if s["kind"] == "consent_action"], [])

    def test_analyzer_reads_what_the_driver_wrote(self):
        """The capture and its sidecar go straight into the analyzer."""
        from audit_engine import analyze
        rec, out = self.run_one("US_banner_reject_all")
        har = os.path.join(out, "US_banner_reject_all_1.har")
        with open(os.path.join(out, "US_banner_reject_all_1.route.json")) as f:
            meta = json.load(f)
        a = analyze(har, "US_banner_reject_all_1", meta)
        self.assertEqual(a["timeline_source"], "declared")
        self.assertEqual(a["transitions"], 1)
        self.assertEqual([w["state"] for w in a["windows"]],
                         ["no_consent_banner_showing", "denied_full"])
        self.assertGreaterEqual(a["windows"][-1]["pages_loaded"], 2)

    def test_second_run_increments_the_name(self):
        from capture import run_route
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        r = find_route(self.d, "US_baseline")
        run_route(self.d, r, "US", out, executable_path=CHROME, dwell_ms=250)
        run_route(self.d, r, "US", out, executable_path=CHROME, dwell_ms=250)
        self.assertTrue(os.path.exists(os.path.join(out, "US_baseline_1.har")))
        self.assertTrue(os.path.exists(os.path.join(out, "US_baseline_2.har")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
