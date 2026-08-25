"""Teaser render tests (build item 3).

The two locked rules are enforced in code, so they are tested as refusals:
no client-facing page without a Stage D sign-off, and no banned client language.
"""
import copy, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from dataset import build_dataset, STATUS_NOT_ASSESSED  # noqa: E402
from render import (RenderRefused, check_client_view, client_view, html_text,  # noqa: E402
                    language_issues, sign_off, teaser)
from test_dataset import DISCOVERY  # noqa: E402


def signed_dataset():
    return sign_off(build_dataset(discovery=DISCOVERY), "Operator Name")


class LanguageGuard(unittest.TestCase):
    def test_catches_each_banned_kind(self):
        cases = {
            "We parsed the HAR file": "tooling reference",
            "This is a GDPR violation": "legal determination",
            "A critical problem": "superlative",
            "Consent is recorded — then ignored": "em dash",
        }
        for text, kind in cases.items():
            kinds = {k for k, _ in language_issues(text)}
            self.assertIn(kind, kinds, text)

    def test_clean_copy_passes(self):
        self.assertEqual(language_issues(
            "Some tools keep sending data after a decline. Bring them under the consent "
            "control so a decline stops them."), [])

    def test_html_text_ignores_style_blocks(self):
        page = "<style>.a{color:red}</style><p>Plain copy</p>"
        self.assertNotIn("color", html_text(page))
        self.assertIn("Plain copy", html_text(page))


class StageDGate(unittest.TestCase):
    def test_refuses_unsigned_dataset(self):
        d = build_dataset(discovery=DISCOVERY)
        with self.assertRaises(RenderRefused) as cm:
            teaser(d)
        self.assertIn("Stage D", str(cm.exception))

    def test_renders_once_signed(self):
        page = teaser(signed_dataset())
        self.assertIn("<!doctype html>", page)
        self.assertIn("Operator Name", page)

    def test_sign_off_records_who_and_when(self):
        d = signed_dataset()
        self.assertTrue(d["review"]["signed_off"])
        self.assertEqual(d["review"]["by"], "Operator Name")
        self.assertTrue(d["review"]["at"].startswith("20"))


class TeaserPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = signed_dataset()
        cls.page = teaser(cls.d)

    def test_every_module_on_the_scorecard(self):
        for m in self.d["modules"]:
            self.assertIn(m["name"], self.page, m["id"])

    def test_coverage_matrix_visible(self):
        self.assertIn("Not assessed", self.page)
        self.assertIn("What would complete it", self.page)

    def test_not_assessed_rows_carry_the_unlock(self):
        self.assertIn("an order export for the period", self.page)

    def test_single_file_no_external_assets(self):
        self.assertNotIn("<script", self.page)
        self.assertNotIn("src=", self.page)
        self.assertNotIn("<link", self.page)
        self.assertNotIn("http://", self.page)

    def test_printable(self):
        self.assertIn("@media print", self.page)

    def test_vendor_names_never_reach_the_client_page(self):
        text = html_text(self.page).lower()
        leaks = [w for w in ("klaviyo", "meta", "consentmo", "shopify",
                             "google tag manager") if w in text]
        self.assertEqual(leaks, [], f"vendor names in client copy: {leaks}")

    def test_internal_keys_never_reach_the_client_page(self):
        """Timings, provenance and internal field names stay in the dataset."""
        leaks = [k for k in ("first_track_ms", "first_seen_ms", "candidate_findings",
                             "vendor_inventory", "tracking_by_vendor", "timeline_source",
                             "partial_from", "route_meta") if k in self.page]
        self.assertEqual(leaks, [], f"internal keys in client page: {leaks}")

    def test_status_vocabulary_only(self):
        view = client_view(self.d)
        allowed = {"Issue", "Limitation", "Working", STATUS_NOT_ASSESSED}
        for m in view["modules"]:
            self.assertIn(m["status"], allowed)

    def test_page_language_is_clean(self):
        self.assertEqual(language_issues(html_text(self.page)), [])


class RefusesBadCopy(unittest.TestCase):
    def test_refuses_when_a_finding_breaks_the_rules(self):
        d = copy.deepcopy(signed_dataset())
        inv = [m for m in d["modules"] if m["id"] == "inventory"][0]
        inv["findings"][0]["headline"] = "Critical GDPR violation found by the crawler"
        with self.assertRaises(RenderRefused) as cm:
            teaser(d)
        msg = str(cm.exception)
        self.assertIn("Client language", msg)
        self.assertIn("legal determination", msg)

    def test_check_reports_every_issue(self):
        d = copy.deepcopy(signed_dataset())
        inv = [m for m in d["modules"] if m["id"] == "inventory"][0]
        inv["findings"][0]["fix"] = "Run the audit engine again — it is urgent"
        issues = check_client_view(client_view(d))
        kinds = {i["kind"] for i in issues}
        self.assertEqual(kinds, {"tooling reference", "superlative", "em dash"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
