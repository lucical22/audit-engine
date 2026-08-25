"""Guided workflow tests.

The server is the spine now, so the gates are tested through the API the browser
actually calls, and one test walks a whole engagement end to end.
"""
import http.server, json, os, shutil, socketserver, sys, tempfile, threading, unittest
import urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import audit  # noqa: E402
import synthetic as syn  # noqa: E402
from test_capture import fake_site  # noqa: E402

CHROME = "/opt/pw-browsers/chromium-1194/chrome-linux/chrome"


class Server:
    """The real server, on an ephemeral port, in a thread."""

    def __init__(self, label="test"):
        self.tmp = tempfile.mkdtemp()
        self._orig = audit.ENGAGEMENTS
        audit.ENGAGEMENTS = self.tmp
        self.httpd, self.url, self.eng = audit.serve(label, port=0, open_browser=False,
                                                     token="tok-test")
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        audit.ENGAGEMENTS = self._orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def raw(self, path, data=None, token="tok-test", host=None, origin=None):
        req = urllib.request.Request(self.base + path,
                                     data=json.dumps(data).encode() if data is not None else None,
                                     method="POST" if data is not None else "GET")
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("X-Audit-Token", token)
        if host:
            req.add_header("Host", host)
        if origin:
            req.add_header("Origin", origin)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def act(self, action, **kw):
        return self.raw("/api/action", dict(action=action, **kw))

    def state(self):
        return self.raw("/api/state")[1]

    def wait(self, job_id, timeout=120):
        import time
        for _ in range(timeout * 4):
            code, job = self.raw("/api/job?id=" + job_id)
            if job.get("status") != "running":
                return job
            time.sleep(0.25)
        raise AssertionError("job never finished")


class Guard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Server("guard")

    @classmethod
    def tearDownClass(cls):
        cls.s.stop()

    def test_no_token_is_refused(self):
        code, body = self.s.raw("/api/state", token=None)
        self.assertEqual(code, 403)
        self.assertIn("token", body["error"])

    def test_wrong_token_is_refused(self):
        self.assertEqual(self.s.raw("/api/state", token="nope")[0], 403)

    def test_cross_origin_is_refused(self):
        """Another page in the browser must not be able to drive the engagement."""
        code, body = self.s.raw("/api/state", origin="https://evil.example.com")
        self.assertEqual(code, 403)
        self.assertIn("cross-origin", body["error"])

    def test_non_loopback_host_is_refused(self):
        code, _ = self.s.raw("/api/state", host="audit.example.com")
        self.assertEqual(code, 403)

    def test_app_html_is_served_without_a_token(self):
        req = urllib.request.Request(self.s.base + "/")
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertIn(b"<title>Audit engine</title>", r.read())

    def test_unknown_action_is_rejected(self):
        code, body = self.s.act("drop_everything")
        self.assertEqual(code, 400)
        self.assertIn("unknown action", body["error"])


class Gates(unittest.TestCase):
    def setUp(self):
        self.s = Server("gates")

    def tearDown(self):
        self.s.stop()

    def test_stages_start_locked(self):
        st = self.s.state()["stage_status"]
        self.assertEqual(st["intake"], "ready")
        for stage in ("discovery", "capture", "evidence", "analysis", "findings", "deliver"):
            self.assertEqual(st[stage], "locked", stage)

    def test_intake_unlocks_discovery(self):
        self.s.act("save_intake", answers={"label": "x", "site": "https://x.test",
                                           "regions": ["US"], "expected_gated": "all of them"})
        st = self.s.state()["stage_status"]
        self.assertEqual(st["intake"], "done")
        self.assertEqual(st["discovery"], "ready")
        self.assertEqual(st["capture"], "locked")

    def test_analysis_refuses_unlocked_evidence(self):
        code, body = self.s.act("run_analysis")
        self.assertEqual(code, 400)
        self.assertIn("No analysis on unlocked evidence", body["error"])

    def test_lock_refuses_with_nothing_to_lock(self):
        code, body = self.s.act("lock", by="Someone")
        self.assertEqual(code, 400)
        self.assertIn("no evidence", body["error"])

    def test_capture_refuses_before_discovery(self):
        code, body = self.s.act("run_capture", route_id="US_baseline")
        self.assertEqual(code, 400)
        self.assertIn("run discovery first", body["error"])

    def test_capture_refuses_before_the_exit_region_is_confirmed(self):
        self.s.eng.write_json("discovery.json", {"label": "gates", "proposed_routes": [
            {"id": "US_baseline", "region": "US", "route": "baseline", "kind": "baseline",
             "requires": [], "har_name": "US_baseline_1"}]})
        code, body = self.s.act("run_capture", route_id="US_baseline")
        self.assertEqual(code, 400)
        self.assertIn("exit region", body["error"])

    def test_region_confirmation_records_who(self):
        code, _ = self.s.act("confirm_region", region="EU", by="Operator Name")
        self.assertEqual(code, 200)
        ex = self.s.state()["state"]["exit_region"]
        self.assertEqual(ex["current"], "EU")
        self.assertEqual(ex["confirmed_by"], "Operator Name")
        self.assertTrue(ex["confirmed_at"])

    def test_region_confirmation_needs_a_name(self):
        code, body = self.s.act("confirm_region", region="EU", by="")
        self.assertEqual(code, 400)
        self.assertIn("who confirmed", body["error"])

    def test_upload_rejects_a_file_that_is_not_a_capture(self):
        code, body = self.s.act("upload_capture", name="US_baseline_1.har",
                                content="this is not json", route_id="US_baseline")
        self.assertEqual(code, 400)
        self.assertIn("not readable", body["error"])

    def test_confirm_discovery_refuses_before_the_crawl(self):
        code, body = self.s.act("confirm_discovery")
        self.assertEqual(code, 400)
        self.assertIn("run the crawl", body["error"])

    def test_state_survives_a_restart(self):
        self.s.act("save_intake", answers={"label": "x", "site": "https://x.test",
                                           "regions": ["US"], "expected_gated": "all"})
        reopened = audit.Engagement("gates")
        self.assertEqual(reopened.state["intake"]["site"], "https://x.test")
        self.assertTrue(os.path.exists(self.s.eng.path))


class Decisions(unittest.TestCase):
    """Stage D applied to the dataset."""

    def setUp(self):
        self.ds = {"modules": [{"id": "consent", "name": "Consent", "coverage": "partial",
                                "status": "Issue", "findings": [
            {"id": "a", "status": "Issue", "headline": "H1", "what_happens": "W1", "fix": "F1"},
            {"id": "b", "status": "Issue", "headline": "H2", "what_happens": "W2", "fix": "F2"}]}]}

    def test_kill_removes_the_finding(self):
        out = audit.apply_decisions(self.ds, {"a": {"decision": "kill"}})
        self.assertEqual([f["id"] for f in out["modules"][0]["findings"]], ["b"])

    def test_downgrade_softens_the_status(self):
        out = audit.apply_decisions(self.ds, {"a": {"decision": "downgrade"},
                                              "b": {"decision": "downgrade"}})
        self.assertTrue(all(f["status"] == "Limitation" for f in out["modules"][0]["findings"]))
        self.assertEqual(out["modules"][0]["status"], "Limitation")

    def test_reword_replaces_the_copy(self):
        out = audit.apply_decisions(self.ds, {"a": {"decision": "reword",
                                                    "client": {"headline": "Better words"}}})
        self.assertEqual(out["modules"][0]["findings"][0]["headline"], "Better words")
        self.assertEqual(out["modules"][0]["findings"][0]["what_happens"], "W1")

    def test_killing_everything_drops_the_module_to_working(self):
        out = audit.apply_decisions(self.ds, {"a": {"decision": "kill"}, "b": {"decision": "kill"}})
        self.assertEqual(out["modules"][0]["findings"], [])
        self.assertEqual(out["modules"][0]["status"], "Limitation")

    def test_the_original_is_untouched(self):
        audit.apply_decisions(self.ds, {"a": {"decision": "kill"}})
        self.assertEqual(len(self.ds["modules"][0]["findings"]), 2)


class EndToEnd(unittest.TestCase):
    """Intake to a signed-off scorecard, against a site served on localhost."""

    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp()
        cls.site = os.path.join(cls.root, "site")
        os.makedirs(cls.site)
        fake_site(cls.site)

        class H(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a, **kw):
                super().__init__(*a, directory=cls.site, **kw)

            def log_message(self, *a):
                pass

        cls.httpd = socketserver.TCPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.site_url = f"http://127.0.0.1:{cls.httpd.server_address[1]}/"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.root, ignore_errors=True)

    def setUp(self):
        self.s = Server("e2e")

    def tearDown(self):
        self.s.stop()

    def test_full_engagement(self):
        s = self.s
        # 1 intake
        code, _ = s.act("save_intake", answers={
            "label": "e2e", "site": self.site_url, "regions": ["US"],
            "business_model": "ecommerce", "paid_media": "no",
            "primary_conversions": "orders", "expected_gated": "advertising tools",
            "owner_consent": "Legal", "owner_analytics": "Data", "owner_tags": "Data",
            "owner_site": "Eng", "have": ["cmp_config"]})
        self.assertEqual(code, 200)

        # 2 discovery
        code, body = s.act("run_discovery")
        self.assertEqual(code, 200)
        job = s.wait(body["job"])
        self.assertEqual(job["status"], "done", job.get("error"))
        d = s.state()["discovery"]
        self.assertTrue(d["proposed_routes"])
        self.assertEqual(s.act("confirm_discovery")[0], 200)
        self.assertEqual(s.state()["stage_status"]["discovery"], "done")

        # 3 region, then a capture the operator ran by hand
        self.assertEqual(s.act("confirm_region", region="US", by="Operator")[0], 200)
        har = json.dumps(syn.har([
            syn.page(0, self.site_url),
            syn.entry(500, "https://a.klaviyo.com/api/track"),
            syn.entry(900, "https://www.google-analytics.com/g/collect?v=2&gcs=G111"),
            syn.page(12000, self.site_url + "listing.html"),
            syn.entry(15000, "https://a.klaviyo.com/api/track"),
            syn.page(18000, self.site_url + "detail.html")]))
        route_id = s.state()["routes"][0]["id"]
        name = route_id + "_1.har"
        code, _ = s.act("upload_capture", name=name, content=har, route_id=route_id,
                        meta={"initial_state": "no_consent_banner_showing",
                              "actions": [{"ms": 10000, "control": "banner_reject_all",
                                           "scope": "denied_full"}]})
        self.assertEqual(code, 200)
        caps = s.state()["state"]["captures"]
        self.assertEqual(len(caps), 1)
        self.assertTrue(any(v["id"] == "har_parse" and v["ok"] for v in caps[0]["verdicts"]))

        # 4 evidence lock, refused until approved
        self.assertEqual(s.act("lock", by="Operator")[0], 400)
        self.assertEqual(s.act("approve_capture", har=name, approved=True)[0], 200)
        self.assertEqual(s.act("lock", by="Operator")[0], 200)
        self.assertTrue(s.state()["state"]["lock"]["locked"])

        # 5 analysis
        code, body = s.act("run_analysis")
        self.assertEqual(code, 200)
        job = s.wait(body["job"])
        self.assertEqual(job["status"], "done", job.get("error"))
        snap = s.state()
        self.assertTrue(snap["state"]["dataset"])
        self.assertTrue(snap["findings"])
        self.assertEqual(snap["stage_status"]["findings"], "ready")

        # 6 findings: deliver refuses while any decision is pending
        self.assertEqual(s.act("deliver", by="Operator")[0], 400)
        for f in snap["findings"]:
            self.assertEqual(s.act("decide", id=f["id"], decision="accept")[0], 200)
        self.assertEqual(s.state()["stage_status"]["findings"], "done")

        # 7 deliver
        self.assertEqual(s.act("deliver", by="")[0], 400)
        code, _ = s.act("deliver", by="Luciano Calvaruso")
        self.assertEqual(code, 200)
        self.assertTrue(s.state()["has_teaser"])
        page = urllib.request.urlopen(
            s.base + "/api/file?name=teaser.html&t=tok-test", timeout=10).read().decode()
        self.assertIn("Luciano Calvaruso", page)
        self.assertIn("Not assessed", page)
        for leak in ("klaviyo", "Klaviyo", "first_track_ms"):
            self.assertNotIn(leak, page, leak)

    def test_deliver_refuses_copy_that_breaks_the_client_rules(self):
        s = self.s
        s.act("save_intake", answers={"label": "e2e", "site": self.site_url, "regions": ["US"],
                                      "expected_gated": "all"})
        code, body = s.act("run_discovery")
        s.wait(body["job"])
        s.act("confirm_discovery")
        s.act("confirm_region", region="US", by="Operator")
        har = json.dumps(syn.har([syn.page(0, self.site_url),
                                  syn.entry(500, "https://a.klaviyo.com/api/track"),
                                  syn.page(9000, self.site_url + "listing.html")]))
        rid = s.state()["routes"][0]["id"]
        s.act("upload_capture", name=rid + "_1.har", content=har, route_id=rid)
        s.act("approve_capture", har=rid + "_1.har", approved=True)
        s.act("lock", by="Operator")
        code, body = s.act("run_analysis")
        s.wait(body["job"])
        fs = s.state()["findings"]
        if not fs:
            self.skipTest("no candidate findings from this capture")
        for i, f in enumerate(fs):
            if i == 0:
                s.act("decide", id=f["id"], decision="reword",
                      client={"headline": "A critical GDPR violation"})
            else:
                s.act("decide", id=f["id"], decision="accept")
        code, body = s.act("deliver", by="Operator")
        self.assertEqual(code, 400)
        self.assertIn("Client language", body["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
