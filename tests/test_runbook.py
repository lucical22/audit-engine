"""Runbook app tests (build item 4).

Three layers:
  build      the seed is inlined correctly and safely
  core       the in-browser parsing logic, run under node
  browser    the app driven in Chromium: intake, gates, drop, approve, lock

The node and browser layers skip when those tools are absent.
"""
import json, os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import synthetic as syn  # noqa: E402
from runbook import build_app  # noqa: E402

NODE = shutil.which("node")
CHROME = "/opt/pw-browsers/chromium-1194/chrome-linux/chrome"

DISCOVERY = {
    "label": "acme", "start_url": "https://shop.example.com/",
    "final_url": "https://shop.example.com/",
    "fingerprint": {"cmp": "consentmo", "site_type": "ecom"},
    "proposed_routes": [
        {"id": "EU_baseline", "region": "EU", "route": "baseline", "kind": "baseline",
         "description": "Land and browse with no consent interaction", "requires": [],
         "status": "proposed", "har_name": "EU_baseline_1"},
        {"id": "EU_banner_reject_all", "region": "EU", "route": "banner_reject_all",
         "kind": "decline", "description": "Click 'Reject All' then continue browsing",
         "requires": [], "status": "proposed", "har_name": "EU_banner_reject_all_1"},
        {"id": "US_purchase", "region": "US", "route": "purchase", "kind": "purchase",
         "description": "Complete a purchase", "requires": ["client test payment method"],
         "status": "conditional", "har_name": "US_purchase_1"},
    ],
}


def capture_entries():
    return [
        syn.page(0, "https://shop.example.com/"),
        syn.entry(300, "https://www.googletagmanager.com/gtm.js?id=GTM-1"),
        syn.entry(520, "https://a.klaviyo.com/api/track"),
        syn.entry(800, "https://www.facebook.com/tr?id=1&ev=PageView"),
        syn.entry(900, "https://www.google-analytics.com/g/collect?v=2&gcs=G111"),
        syn.entry(1100, "https://cdn.consentmo.com/gdpr/banner.js"),
        syn.page(12000, "https://shop.example.com/collections/all"),
        syn.entry(15000, "https://a.klaviyo.com/api/track"),
        syn.page(18000, "https://shop.example.com/products/blue-widget"),
    ]


class Build(unittest.TestCase):
    def test_registry_is_inlined(self):
        app = build_app(None, "x")
        self.assertIn('"vendors"', app)
        self.assertIn('"consentmo"', app)

    def test_discovery_routes_are_seeded(self):
        app = build_app(DISCOVERY, "acme")
        self.assertIn("EU_banner_reject_all", app)

    def test_single_file_no_external_assets(self):
        app = build_app(DISCOVERY, "acme")
        self.assertNotIn("src=\"http", app)
        self.assertNotIn("<link", app)

    def test_seed_cannot_close_the_script_block(self):
        """A pattern containing </script> must not break out of the seed."""
        reg = {"vendors": [{"id": "x", "name": "X", "category": "ads",
                            "track": ["</script><script>alert(1)</script>"], "assets": []}],
               "cmps": [], "sources": []}
        app = build_app(None, "x", registry=reg)
        self.assertNotIn("</script><script>alert(1)", app)
        self.assertIn("<\\/script>", app)

    def test_missing_markers_is_an_error(self):
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as f:
            f.write("<html>no markers</html>")
            path = f.name
        try:
            with self.assertRaises(ValueError):
                build_app(None, "x", template=path)
        finally:
            os.unlink(path)


@unittest.skipUnless(NODE, "node not available")
class Core(unittest.TestCase):
    """The in-browser parsing logic, extracted and run under node."""

    @classmethod
    def setUpClass(cls):
        html = open(os.path.join(ROOT, "runbook.html")).read()
        start = html.index("const CORE = (function () {")
        end = html.index("if (typeof module !== \"undefined\") module.exports = CORE;")
        cls.core_js = html[start:end] + "\nmodule.exports = CORE;\n"

    def run_js(self, body):
        with tempfile.TemporaryDirectory() as d:
            core = os.path.join(d, "core.js")
            open(core, "w").write(self.core_js)
            script = os.path.join(d, "run.js")
            open(script, "w").write(
                "const CORE = require('./core.js');\n"
                "const REG = CORE.compile(require('./reg.json'));\n" + body)
            shutil.copy(os.path.join(ROOT, "vendor_registry.json"), os.path.join(d, "reg.json"))
            open(os.path.join(d, "har.json"), "w").write(json.dumps(syn.har(capture_entries())))
            r = subprocess.run([NODE, script], cwd=d, capture_output=True, text=True, timeout=60)
            if r.returncode:
                self.fail(r.stderr.strip())
            return json.loads(r.stdout)

    def test_har_name_convention(self):
        got = self.run_js("""
          console.log(JSON.stringify({
            good: CORE.parseHarName('EU_banner_reject_all_2.har'),
            bad: CORE.parseHarName('capture (1).har'),
            noext: CORE.parseHarName('EU_baseline_1'),
          }));""")
        self.assertEqual(got["good"], {"region": "EU", "route": "banner_reject_all", "n": 2})
        self.assertIsNone(got["bad"])
        self.assertIsNone(got["noext"])

    def test_vendor_and_cmp_detection_matches_the_registry(self):
        got = self.run_js("""
          const har = require('./har.json');
          const a = CORE.analyzeHar(har, REG);
          console.log(JSON.stringify({entries: a.entries, cmp: a.cmp, pages: a.pages.length,
            klaviyo: a.vendors.klaviyo, gcs: a.gcs.length,
            gtmTrack: a.vendors.gtm ? a.vendors.gtm.track : null}));""")
        self.assertEqual(got["entries"], 9)
        self.assertEqual(got["cmp"], "consentmo")
        self.assertEqual(got["pages"], 3)
        self.assertEqual(got["klaviyo"]["firstTrackMs"], 520)
        self.assertEqual(got["gcs"], 1)
        self.assertEqual(got["gtmTrack"], 0, "a container load is an asset, not a tracking call")

    def test_declared_timeline_beats_gcs(self):
        got = self.run_js("""
          const har = require('./har.json');
          const a = CORE.analyzeHar(har, REG);
          const declared = CORE.timeline(a, {initial_state:'no_consent_banner_showing',
            actions:[{ms:10000, control:'Reject All', scope:'denied_full'}]});
          const bare = CORE.timeline(a, {});
          console.log(JSON.stringify({d: declared.source, dw: declared.windows.length,
                                      b: bare.source}));""")
        self.assertEqual(got["d"], "declared")
        self.assertEqual(got["dw"], 2)
        self.assertEqual(got["b"], "single_state")

    def test_validate_flags_undeclared_and_thin_captures(self):
        got = self.run_js("""
          const har = require('./har.json');
          const a = CORE.analyzeHar(har, REG);
          const bare = CORE.validate(a, {}, 'EU_baseline_1.har', 'baseline');
          const declared = CORE.validate(a, {initial_state:'no_consent_banner_showing',
            actions:[{ms:10000, control:'Reject All', scope:'denied_full'}]},
            'EU_banner_reject_all_1.har', 'banner_reject_all');
          const misnamed = CORE.validate(a, {}, 'capture.har', 'baseline');
          const f = v => v.filter(x => !x.ok).map(x => x.id);
          console.log(JSON.stringify({bare: f(bare), declared: f(declared),
                                      misnamed: f(misnamed),
                                      loads: declared.filter(x => x.id === 'post_choice_page_loads')}));""")
        self.assertIn("consent_timeline_source", got["bare"])
        self.assertIn("file_name", got["misnamed"])
        self.assertNotIn("consent_timeline_source", got["declared"])
        self.assertNotIn("cmp_detected", got["declared"])
        self.assertEqual(got["loads"][0]["ok"], True, "two page loads after the decline")

    def test_pogo_stick_is_flagged(self):
        got = self.run_js("""
          const har = require('./har.json');
          const a = CORE.analyzeHar(har, REG);
          const v = CORE.validate(a, {initial_state:'no_consent_banner_showing', actions:[
            {ms:8000, control:'Accept', scope:'G111'},
            {ms:14000, control:'Reject All', scope:'denied_full'}]},
            'EU_banner_reject_all_1.har', 'banner_reject_all');
          console.log(JSON.stringify(v.filter(x => x.id === 'single_consent_transition')));""")
        self.assertFalse(got[0]["ok"])
        self.assertIn("pogo-stick", got[0]["detail"])


@unittest.skipUnless(os.path.exists(CHROME), "chromium not available")
class Browser(unittest.TestCase):
    """The app driven end to end, the way an operator drives it."""

    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("playwright not installed")
        cls.dir = tempfile.mkdtemp()
        cls.app = os.path.join(cls.dir, "acme.html")
        open(cls.app, "w").write(build_app(DISCOVERY, "acme"))
        cls.har = os.path.join(cls.dir, "EU_banner_reject_all_1.har")
        json.dump(syn.har(capture_entries()), open(cls.har, "w"))
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=CHROME)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def setUp(self):
        self.page = self.browser.new_page()
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.goto("file://" + self.app)

    def tearDown(self):
        self.assertEqual(self.errors, [], "javascript errors on the page")
        self.page.close()

    def tab(self, name):
        self.page.click(f"nav button[data-tab={name}]")

    def test_loads_without_errors(self):
        self.assertEqual(self.page.title(), "Audit runbook")
        self.assertIn("of", self.page.inner_text("#intakeCount"))

    def test_intake_follow_ups_are_adaptive(self):
        self.assertEqual(self.page.locator("[data-q=checkout_platform]").count(), 0)
        self.page.select_option("[data-q=business_model]", "ecommerce")
        self.assertEqual(self.page.locator("[data-q=checkout_platform]").count(), 1)
        self.assertEqual(self.page.locator("[data-q=paid_platforms]").count(), 0)
        self.page.select_option("[data-q=paid_media]", "yes")
        self.assertEqual(self.page.locator("[data-q=paid_platforms]").count(), 1)

    def test_region_answers_drive_consent_intent_questions(self):
        self.assertEqual(self.page.locator("[data-q=consent_intent_eu]").count(), 0)
        self.page.check("input[data-q=regions][data-opt=EU]")
        self.assertEqual(self.page.locator("[data-q=consent_intent_eu]").count(), 1)
        self.assertEqual(self.page.locator("[data-q=consent_intent_us]").count(), 0)

    def test_routes_come_from_discovery(self):
        self.tab("routes")
        text = self.page.inner_text("#routeList")
        for rid in ("EU_baseline", "EU_banner_reject_all", "US_purchase"):
            self.assertIn(rid, text)

    def test_regions_filter_the_route_list(self):
        self.page.check("input[data-q=regions][data-opt=EU]")
        self.tab("routes")
        text = self.page.inner_text("#routeList")
        self.assertIn("EU_baseline", text)
        self.assertNotIn("US_purchase", text)

    def test_capture_rules_are_on_every_route(self):
        self.tab("routes")
        self.page.click("#routeList .rt-head")
        body = self.page.inner_text("#routeList .rt-body")
        self.assertIn("Fresh browser profile", body)
        self.assertIn("Chrome", body)
        self.assertIn("two or more page loads", body.lower())
        self.assertIn("EU_baseline_1.har", body)

    def test_drop_parses_the_capture_and_shows_verdicts(self):
        self.tab("evidence")
        self.page.set_input_files("#fileHar", self.har)
        self.page.wait_for_selector("#artifacts .card")
        text = self.page.inner_text("#artifacts")
        self.assertIn("EU_banner_reject_all_1.har", text)
        self.assertIn("consentmo", text)
        self.assertIn("har_parse", text)
        self.assertIn("cmp_detected", text)
        self.assertIn("9 entries", text)

    def test_declared_action_from_the_route_changes_the_verdict(self):
        self.tab("routes")
        self.page.click("#routeList .rt-head >> nth=1")
        self.page.fill("#routeList .rt-body >> nth=1 >> input[type=text]", "Reject All")
        self.page.fill("#routeList .rt-body >> nth=1 >> input[type=number]", "10000")
        self.page.select_option("#routeList .rt-body >> nth=1 >> select >> nth=1", "denied_full")
        self.tab("evidence")
        self.page.set_input_files("#fileHar", self.har)
        self.page.wait_for_selector("#artifacts .card")
        text = self.page.inner_text("#artifacts")
        self.assertIn("declared", text)

    def test_lock_requires_approval_of_every_capture(self):
        self.tab("evidence")
        self.page.set_input_files("#fileHar", self.har)
        self.page.wait_for_selector("#artifacts .card")
        self.tab("manifest")
        self.assertTrue(self.page.is_disabled("[data-testid=lock]"))
        self.tab("evidence")
        self.page.check("input[data-approve='0']")
        self.tab("manifest")
        self.assertFalse(self.page.is_disabled("[data-testid=lock]"))

    def test_lock_records_who_and_when_and_freezes_the_set(self):
        self.tab("evidence")
        self.page.set_input_files("#fileHar", self.har)
        self.page.wait_for_selector("#artifacts .card")
        self.page.check("input[data-approve='0']")
        self.tab("manifest")
        self.page.fill("#lockBy", "Operator Name")
        self.page.click("[data-testid=lock]")
        self.assertIn("Evidence locked", self.page.inner_text("#hLock"))
        self.assertIn("Operator Name", self.page.inner_text("#lockPanel"))
        self.tab("evidence")
        self.assertTrue(self.page.is_disabled("input[data-approve='0']"))
        self.tab("intake")
        self.assertTrue(self.page.is_disabled("[data-q=business_model]"))

    def test_manifest_export_carries_intake_lock_and_artifacts(self):
        self.page.check("input[data-q=regions][data-opt=EU]")
        self.page.fill("[data-q=label]", "acme")
        self.page.dispatch_event("[data-q=label]", "change")
        self.tab("evidence")
        self.page.set_input_files("#fileHar", self.har)
        self.page.wait_for_selector("#artifacts .card")
        self.page.check("input[data-approve='0']")
        self.tab("manifest")
        self.page.fill("#lockBy", "Operator Name")
        self.page.click("[data-testid=lock]")
        with self.page.expect_download() as dl:
            self.page.click("[data-testid=export-manifest]")
        path = dl.value.path()
        m = json.load(open(path))
        self.assertTrue(m["lock"]["locked"])
        self.assertEqual(m["lock"]["by"], "Operator Name")
        self.assertEqual(m["intake"]["regions"], ["EU"])
        self.assertEqual(len(m["artifacts"]), 1)
        self.assertTrue(m["artifacts"][0]["approved"])

    def test_state_survives_a_reload(self):
        self.page.check("input[data-q=regions][data-opt=EU]")
        self.page.reload()
        self.assertTrue(self.page.is_checked("input[data-q=regions][data-opt=EU]"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
