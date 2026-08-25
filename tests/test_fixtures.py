"""Acceptance tests against the seed-engagement fixtures.

These numbers were verified by hand during the original engagement. If an
analyzer change breaks one, the analyzer is wrong until proven otherwise.

Fixtures are local-only (see fixtures/README.md); tests skip when absent.
Run: python3 -m pytest tests/ -v   (or: python3 tests/test_fixtures.py)
"""
import json, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from audit_engine import analyze  # noqa: E402

US = os.path.join(ROOT, "fixtures", "us_checkout.har")
EU = os.path.join(ROOT, "fixtures", "eu_run.har")

def load_meta(path):
    return json.load(open(path))

class USCheckout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.path.exists(US):
            raise unittest.SkipTest("fixtures/us_checkout.har not present (local-only)")
        cls.a = analyze(US, "us_checkout", load_meta(os.path.join(ROOT, "fixtures", "us_checkout.route.json")))

    def test_cmp_detected(self):
        self.assertEqual(self.a["cmp"], "consentmo")

    def test_timeline_declared(self):
        self.assertEqual(self.a["timeline_source"], "declared")
        self.assertEqual(self.a["transitions"], 1)

    def test_unconnected_tools_fire_early(self):
        v = self.a["vendors"]
        self.assertLess(v["klaviyo"]["first_track_ms"], 1500)
        self.assertLess(v["triplewhale"]["first_track_ms"], 1500)

    def test_landing_tracks_before_consent(self):
        v = self.a["vendors"]
        for vid in ("meta", "ga4", "google_ads", "reddit", "amazon_ads", "nextdoor", "addshoppers"):
            self.assertIsNotNone(v[vid]["first_track_ms"], vid)
            self.assertLess(v[vid]["first_track_ms"], 6500, vid)

    def test_denied_window_unconnected_continue(self):
        denied = [w for w in self.a["windows"] if w["state"].startswith("denied")][-1]
        acts = denied["tracking_by_vendor"]
        self.assertGreater(acts.get("klaviyo", 0), 0)
        self.assertGreater(acts.get("triplewhale", 0), 0)
        self.assertGreater(acts.get("octane", 0), 0)

    def test_denied_window_managed_mostly_silent(self):
        """Clean declined checkout: managed ad vendors near-silent post-decline
        (same-page stragglers tolerated, sustained tracking is a regression)."""
        denied = [w for w in self.a["windows"] if w["state"].startswith("denied")][-1]
        acts = denied["tracking_by_vendor"]
        for vid in ("meta", "pinterest", "reddit", "amazon_ads", "nextdoor", "addshoppers"):
            self.assertLessEqual(acts.get(vid, 0), 1, vid)

class EURun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.path.exists(EU):
            raise unittest.SkipTest("fixtures/eu_run.har not present (local-only)")
        cls.a = analyze(EU, "eu_run", load_meta(os.path.join(ROOT, "fixtures", "eu_run.route.json")))

    def test_pre_consent_defect(self):
        """Finding 4: GTM ~5.2s, TikTok and Hotjar tracking ~12.7s, all pre-accept."""
        v = self.a["vendors"]
        self.assertLess(v["gtm"]["first_seen_ms"], 6000)
        self.assertLess(v["tiktok"]["first_track_ms"], 14000)
        self.assertLess(v["hotjar"]["first_track_ms"], 14000)

    def test_ga_holds_until_accept(self):
        """Google's loader may arrive early; its first tracking call is post-accept."""
        v = self.a["vendors"]
        self.assertLess(v["ga4"]["first_seen_ms"], 12000)
        self.assertGreater(v["ga4"]["first_track_ms"], 48000)

    def test_managed_stack_releases_on_accept(self):
        v = self.a["vendors"]
        for vid in ("meta", "pinterest", "reddit", "amazon_ads", "addshoppers", "nextdoor", "google_ads"):
            self.assertGreater(v[vid]["first_track_ms"], 48000, vid)
            self.assertLess(v[vid]["first_track_ms"], 51000, vid)

    def test_unconnected_fire_during_banner(self):
        pre = self.a["windows"][0]
        self.assertEqual(pre["state"], "no_consent_banner_showing")
        for vid in ("klaviyo", "triplewhale", "octane", "rakuten"):
            self.assertGreater(pre["tracking_by_vendor"].get(vid, 0), 0, vid)

    def test_validation_flags_multi_action_capture(self):
        """This legacy capture has two consent actions; stage B must flag it."""
        c = {c["id"]: c for c in self.a["validation"]}
        self.assertFalse(c["single_consent_transition"]["ok"])

if __name__ == "__main__":
    unittest.main(verbosity=2)
