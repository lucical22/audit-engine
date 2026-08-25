"""Coverage matrix and dataset build tests (build item 3).

Synthetic captures only. The locked seed-engagement truths live in
test_fixtures.py and need the operator's own HARs.
"""
import copy, json, os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import synthetic as syn  # noqa: E402
from audit_engine import analyze  # noqa: E402
from dataset import (MODULES, build_dataset, module_coverage, module_status,  # noqa: E402
                     STATUS_ISSUE, STATUS_LIMITATION, STATUS_NOT_ASSESSED, STATUS_WORKING)

DISCOVERY = {
    "label": "shop_example", "start_url": "https://shop.example.com/",
    "final_url": "https://shop.example.com/",
    "fingerprint": {"platform_name": "Shopify", "site_type": "ecom", "cmp": "consentmo",
                    "tag_managers": [{"id": "gtm", "name": "Google Tag Manager"}]},
    "vendor_inventory": [
        {"role": "landing", "vendors": [{"id": "meta", "name": "Meta"},
                                        {"id": "klaviyo", "name": "Klaviyo"}]},
        {"role": "cart", "vendors": [{"id": "meta", "name": "Meta"}]},
    ],
}

ROUTE_META = {"initial_state": "no_consent_banner_showing",
              "actions": [{"ms": 10000, "control": "banner_reject_all", "scope": "denied_full"}]}


def synthetic_analysis():
    entries = [
        syn.page(0, "https://shop.example.com/"),
        syn.entry(300, "https://www.googletagmanager.com/gtm.js?id=GTM-1"),
        syn.entry(500, "https://a.klaviyo.com/api/track"),
        syn.entry(800, "https://www.facebook.com/tr?id=1&ev=PageView"),
        syn.entry(900, "https://www.google-analytics.com/g/collect?v=2&gcs=G111"),
        syn.page(12000, "https://shop.example.com/collections/all"),
        syn.entry(15000, "https://a.klaviyo.com/api/track"),
        syn.page(18000, "https://shop.example.com/products/blue-widget"),
        syn.entry(20000, "https://a.klaviyo.com/api/track"),
    ]
    with tempfile.NamedTemporaryFile("w", suffix=".har", delete=False) as f:
        json.dump(syn.har(entries), f)
        path = f.name
    try:
        return analyze(path, "synthetic_eu", ROUTE_META)
    finally:
        os.unlink(path)


class CoverageRules(unittest.TestCase):
    def test_every_module_declares_required_inputs(self):
        self.assertEqual(len(MODULES), 6)
        for m in MODULES:
            self.assertTrue(m["core"], m["id"])

    def test_nothing_present(self):
        for m in MODULES:
            self.assertEqual(module_coverage(m, set())["coverage"], "not_assessed", m["id"])

    def test_discovery_alone_is_partial_only_where_it_helps(self):
        have = {"discovery"}
        got = {m["id"]: module_coverage(m, have)["coverage"] for m in MODULES}
        self.assertEqual(got["consent"], "partial")
        self.assertEqual(got["inventory"], "partial")
        self.assertEqual(got["events"], "not_assessed")
        self.assertEqual(got["parity"], "not_assessed")

    def test_captures_without_client_inputs_stay_partial(self):
        have = {"discovery", "captures"}
        got = {m["id"]: module_coverage(m, have)["coverage"] for m in MODULES}
        for mid in ("consent", "inventory", "events", "parameters"):
            self.assertEqual(got[mid], "partial", mid)

    def test_all_inputs_assessed(self):
        have = {"discovery", "captures", "intake_intent", "cmp_config", "tag_manager_export",
                "measurement_plan", "platform_specs", "orders_csv", "platform_report_csv",
                "utm_taxonomy", "ga4_csv", "campaign_link_crawl"}
        for m in MODULES:
            self.assertEqual(module_coverage(m, have)["coverage"], "assessed", m["id"])

    def test_unlocks_names_the_missing_inputs(self):
        parity = [m for m in MODULES if m["id"] == "parity"][0]
        cov = module_coverage(parity, {"discovery"})
        self.assertEqual(cov["unlocks"], ["orders_csv", "platform_report_csv"])

    def test_status_derivation(self):
        self.assertEqual(module_status("not_assessed", []), STATUS_NOT_ASSESSED)
        self.assertEqual(module_status("assessed", []), STATUS_WORKING)
        self.assertEqual(module_status("partial", []), STATUS_LIMITATION)
        self.assertEqual(module_status("assessed", [{"status": STATUS_ISSUE}]), STATUS_ISSUE)
        self.assertEqual(module_status("partial", [{"status": STATUS_ISSUE}]), STATUS_ISSUE)


class ProspectScan(unittest.TestCase):
    """Zero client access: discovery only."""

    @classmethod
    def setUpClass(cls):
        cls.d = build_dataset(discovery=DISCOVERY)

    def test_scope_and_evidence(self):
        self.assertEqual(self.d["scope"], "prospect_scan")
        self.assertEqual(self.d["evidence"]["captures"], [])
        self.assertTrue(self.d["evidence"]["discovery"])

    def test_coverage_summary(self):
        self.assertEqual(self.d["coverage_summary"],
                         {"assessed": 0, "partial": 2, "not_assessed": 4})

    def test_never_claims_depth_it_does_not_have(self):
        by_id = {m["id"]: m for m in self.d["modules"]}
        self.assertEqual(by_id["parity"]["status"], STATUS_NOT_ASSESSED)
        self.assertEqual(by_id["parity"]["findings"], [])
        self.assertEqual(by_id["consent"]["findings"], [])

    def test_not_assessed_rows_say_what_unlocks_them(self):
        for m in self.d["modules"]:
            if m["coverage"] == "not_assessed":
                self.assertTrue(m["unlocks_text"], m["id"])
                self.assertNotIn("_", m["unlocks_text"], m["id"])

    def test_inventory_finding_from_page_source(self):
        inv = [m for m in self.d["modules"] if m["id"] == "inventory"][0]
        self.assertEqual([f["id"] for f in inv["findings"]], ["inventory_visible_tools"])
        self.assertEqual(inv["status"], STATUS_LIMITATION)

    def test_review_starts_unsigned(self):
        self.assertFalse(self.d["review"]["signed_off"])


class EngagementWithCaptures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.a = synthetic_analysis()
        cls.d = build_dataset(discovery=DISCOVERY, analyses=[cls.a])

    def test_analysis_plumbing(self):
        self.assertEqual(self.a["timeline_source"], "declared")
        self.assertEqual([w["state"] for w in self.a["windows"]],
                         ["no_consent_banner_showing", "denied_full"])

    def test_scope_is_engagement(self):
        self.assertEqual(self.d["scope"], "engagement")
        self.assertEqual(self.d["evidence"]["captures"], ["synthetic_eu"])

    def test_consent_findings(self):
        c = [m for m in self.d["modules"] if m["id"] == "consent"][0]
        ids = [f["id"] for f in c["findings"]]
        self.assertIn("consent_before_choice", ids)
        self.assertIn("consent_after_decline", ids)
        self.assertIn("consent_ungated", ids)
        self.assertEqual(c["status"], STATUS_ISSUE)

    def test_counts_are_pluralised(self):
        for m in self.d["modules"]:
            for f in m["findings"]:
                self.assertNotIn("1 tools", f["what_happens"], f["id"])

    def test_findings_carry_headline_what_happens_fix(self):
        for m in self.d["modules"]:
            for f in m["findings"]:
                for key in ("headline", "what_happens", "fix"):
                    self.assertTrue(f[key].strip(), f["id"])

    def test_no_severity_scores(self):
        blob = json.dumps(self.d)
        for word in ("severity", "score", "priority", "P1", "critical"):
            self.assertNotIn(word.lower(), blob.lower(), word)

    def test_one_container_load_is_not_a_second_install(self):
        """The wording claims more than one load, so it must only fire on more than one."""
        inv = [m for m in self.d["modules"] if m["id"] == "inventory"][0]
        self.assertNotIn("inventory_load_points", [f["id"] for f in inv["findings"]])

    def test_two_container_loads_do_flag(self):
        a = copy.deepcopy(self.a)
        a["source_marks"] = [{"ms": 300, "source": "gtm_container"},
                             {"ms": 9000, "source": "gtm_container"}]
        d = build_dataset(analyses=[a])
        inv = [m for m in d["modules"] if m["id"] == "inventory"][0]
        self.assertIn("inventory_load_points", [f["id"] for f in inv["findings"]])

    def test_tag_manager_is_not_counted_as_a_marketing_tool(self):
        disc = copy.deepcopy(DISCOVERY)
        disc["vendor_inventory"] = [{"role": "landing", "vendors": [
            {"id": "gtm", "name": "Google Tag Manager"}, {"id": "meta", "name": "Meta"}]}]
        d = build_dataset(discovery=disc)
        inv = [m for m in d["modules"] if m["id"] == "inventory"][0]
        f = [x for x in inv["findings"] if x["id"] == "inventory_visible_tools"][0]
        self.assertIn("1 tool is visible", f["what_happens"])

    def test_opt_out_start_is_a_limitation_not_an_issue(self):
        """Under a granted default, tracking from landing needs intent to judge."""
        meta = {"initial_state": "granted_default",
                "actions": [{"ms": 10000, "control": "do_not_sell", "scope": "denied_partial"}]}
        entries = [syn.page(0, "https://s.example.com/"),
                   syn.entry(500, "https://www.facebook.com/tr?id=1"),
                   syn.page(12000, "https://s.example.com/b"),
                   syn.page(15000, "https://s.example.com/c")]
        with tempfile.NamedTemporaryFile("w", suffix=".har", delete=False) as f:
            json.dump(syn.har(entries), f)
            path = f.name
        try:
            a = analyze(path, "synthetic_us", meta)
        finally:
            os.unlink(path)
        d = build_dataset(analyses=[a])
        c = [m for m in d["modules"] if m["id"] == "consent"][0]
        before = [f for f in c["findings"] if f["id"] == "consent_before_choice"][0]
        self.assertEqual(before["status"], STATUS_LIMITATION)


if __name__ == "__main__":
    unittest.main(verbosity=2)
