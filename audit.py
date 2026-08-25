#!/usr/bin/env python3
"""Audit Engine v1 - the guided workflow.

One command runs the whole engagement. Every stage lives in the browser,
including the ones a human has to do: switching exit region, running a route by
hand, waiting on client exports, approving evidence, judging findings.

  python3 audit.py start [--engagement acme] [--port 8765]

The server is local only. It binds 127.0.0.1, mints a token at startup and
rejects any request without it, so another page open in your browser cannot
reach it. Captures never leave the machine: they are parsed here, by the same
analyzer the rest of the pipeline uses.

State lives in engagements/<label>/engagement.json and survives a restart.
"""
import argparse, json, os, secrets, sys, threading, traceback, webbrowser
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import audit_engine, capture as capture_mod, dataset  # noqa: E402
import discovery as discovery_mod, render  # noqa: E402

APP = os.path.join(HERE, "app.html")
ENGAGEMENTS = os.path.join(HERE, "engagements")
MAX_BODY = 64 * 1024 * 1024


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------
# stages
# --------------------------------------------------------------------------

STAGES = [
    {"id": "intake", "name": "Intake", "who": "you",
     "blurb": "What the site is meant to do, who owns it, and which inputs exist."},
    {"id": "discovery", "name": "Discovery", "who": "engine",
     "blurb": "Fingerprint the stack, propose the pages and the routes. You confirm them."},
    {"id": "capture", "name": "Captures", "who": "both",
     "blurb": "One session per route. Some run here, some you run by hand and upload."},
    {"id": "evidence", "name": "Evidence lock", "who": "you",
     "blurb": "Approve every capture. Analysis runs on locked evidence only."},
    {"id": "analysis", "name": "Analysis", "who": "engine",
     "blurb": "Parse every capture, compare, and propose candidate findings."},
    {"id": "findings", "name": "Findings review", "who": "you",
     "blurb": "Accept, reword, downgrade or kill each one. Judgment stays yours."},
    {"id": "deliver", "name": "Deliver", "who": "engine",
     "blurb": "Render the scorecard from what you signed off."},
]


def blank(label):
    return {
        "label": label, "created_at": now(), "intake": {},
        "discovery": {"status": "pending", "confirmed": False, "url": None},
        "exit_region": {"current": None, "confirmed_at": None, "confirmed_by": None},
        "captures": [], "lock": {"locked": False, "at": None, "by": None},
        "analyses": [], "dataset": None, "decisions": {},
        "review": {"signed_off": False, "by": None, "at": None},
        "deliverable": None,
    }


def stage_status(state, disc):
    """Which stages are locked, ready, or done. The UI renders straight off this."""
    s = {}
    answers = state.get("intake") or {}
    intake_done = bool(answers.get("label") and answers.get("site") and answers.get("regions")
                       and answers.get("expected_gated"))
    s["intake"] = "done" if intake_done else "ready"

    d = state["discovery"]
    if not intake_done:
        s["discovery"] = "locked"
    elif d.get("confirmed"):
        s["discovery"] = "done"
    else:
        s["discovery"] = "ready"

    caps = state["captures"]
    if s["discovery"] != "done":
        s["capture"] = "locked"
    elif caps:
        s["capture"] = "done"
    else:
        s["capture"] = "ready"

    if not caps:
        s["evidence"] = "locked"
    elif state["lock"]["locked"]:
        s["evidence"] = "done"
    else:
        s["evidence"] = "ready"

    if not state["lock"]["locked"]:
        s["analysis"] = "locked"
    elif state.get("dataset"):
        s["analysis"] = "done"
    else:
        s["analysis"] = "ready"

    if not state.get("dataset"):
        s["findings"] = "locked"
    else:
        pending = [f for f in all_findings(state["dataset"])
                   if state["decisions"].get(f["id"], {}).get("decision") in (None, "pending")]
        s["findings"] = "ready" if pending else "done"

    if s["findings"] != "done":
        s["deliver"] = "locked"
    elif state["review"]["signed_off"] and state.get("deliverable"):
        s["deliver"] = "done"
    else:
        s["deliver"] = "ready"
    return s


def all_findings(ds):
    out = []
    for m in (ds or {}).get("modules") or []:
        for f in m.get("findings") or []:
            out.append({**f, "module": m["id"], "module_name": m["name"]})
    return out


def apply_decisions(ds, decisions):
    """Stage D. Killed findings vanish, downgrades soften, rewordings replace."""
    out = json.loads(json.dumps(ds))
    for m in out["modules"]:
        kept = []
        for f in m.get("findings") or []:
            d = decisions.get(f["id"]) or {}
            if d.get("decision") == "kill":
                continue
            if d.get("decision") == "downgrade":
                f["status"] = dataset.STATUS_LIMITATION
            for k in ("headline", "what_happens", "fix"):
                if (d.get("client") or {}).get(k):
                    f[k] = d["client"][k]
            kept.append(f)
        m["findings"] = kept
        m["status"] = dataset.module_status(m["coverage"], kept)
    return out


# --------------------------------------------------------------------------
# engagement store
# --------------------------------------------------------------------------

class Engagement:
    def __init__(self, label):
        self.label = label
        self.dir = os.path.join(ENGAGEMENTS, label)
        os.makedirs(os.path.join(self.dir, "captures"), exist_ok=True)
        self.path = os.path.join(self.dir, "engagement.json")
        self.lock = threading.RLock()
        if os.path.exists(self.path):
            with open(self.path) as f:
                self.state = json.load(f)
        else:
            self.state = blank(label)
            self.save()

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f, indent=1)
        os.replace(tmp, self.path)

    def file(self, *parts):
        return os.path.join(self.dir, *parts)

    def read_json(self, name):
        p = self.file(name)
        if not os.path.exists(p):
            return None
        with open(p) as f:
            return json.load(f)

    def write_json(self, name, obj):
        with open(self.file(name), "w") as f:
            json.dump(obj, f, indent=1)


# --------------------------------------------------------------------------
# jobs
# --------------------------------------------------------------------------

JOBS = {}
JOBS_LOCK = threading.Lock()


def start_job(kind, fn):
    jid = secrets.token_hex(6)
    job = {"id": jid, "kind": kind, "status": "running", "log": [], "error": None,
           "started": now()}
    with JOBS_LOCK:
        JOBS[jid] = job

    def log(msg):
        job["log"].append(msg)

    def run():
        try:
            fn(log)
            job["status"] = "done"
        except Exception as e:
            job["status"] = "failed"
            job["error"] = f"{type(e).__name__}: {e}"
            job["log"].append(traceback.format_exc().strip().splitlines()[-1])
        job["finished"] = now()

    threading.Thread(target=run, daemon=True).start()
    return jid


# --------------------------------------------------------------------------
# actions
# --------------------------------------------------------------------------

class ActionError(Exception):
    pass


def act_save_intake(eng, body):
    eng.state["intake"] = body.get("answers") or {}
    if eng.state["intake"].get("site"):
        eng.state["discovery"]["url"] = eng.state["intake"]["site"]
    return {}


def act_run_discovery(eng, body):
    url = (body.get("url") or eng.state["intake"].get("site") or "").strip()
    if not url:
        raise ActionError("no site URL: answer the intake question first")
    if not url.startswith("http"):
        url = "https://" + url
    eng.state["discovery"].update({"status": "running", "url": url, "confirmed": False})

    def job(log):
        log(f"crawling {url}")
        fetch = discovery_mod.cached_fetch(eng.file("crawl-cache"))
        d = discovery_mod.discover(url, fetch=fetch, label=eng.label,
                                   regions=eng.state["intake"].get("regions") or None)
        eng.write_json("discovery.json", d)
        with eng.lock:
            eng.state["discovery"]["status"] = "done" if not d.get("error") else "failed"
            eng.state["discovery"]["error"] = d.get("error")
            eng.save()
        if d.get("error"):
            raise ActionError(d["error"])
        log(f"{len(d.get('proposed_routes') or [])} routes proposed, "
            f"{len(d.get('consent_controls') or [])} consent controls found")
    return {"job": start_job("discovery", job)}


def act_confirm_discovery(eng, body):
    if not eng.read_json("discovery.json"):
        raise ActionError("run the crawl first")
    eng.state["discovery"]["confirmed"] = True
    eng.state["discovery"]["confirmed_at"] = now()
    return {}


def act_confirm_region(eng, body):
    region = (body.get("region") or "").upper()
    by = (body.get("by") or "").strip()
    if not region:
        raise ActionError("name the region")
    if not by:
        raise ActionError("record who confirmed the exit point")
    eng.state["exit_region"] = {"current": region, "confirmed_at": now(), "confirmed_by": by}
    return {}


def act_run_capture(eng, body):
    disc = eng.read_json("discovery.json")
    if not disc:
        raise ActionError("run discovery first")
    route_id = body.get("route_id")
    exit_region = eng.state["exit_region"].get("current")
    if not exit_region:
        raise ActionError("confirm your exit region before capturing")

    route = capture_mod.find_route(disc, route_id)

    def job(log):
        log(f"running {route_id} from {exit_region}")
        rec = capture_mod.run_route(disc, route, exit_region, eng.file("captures"),
                                    proxy=body.get("proxy") or None,
                                    browser=body.get("browser") or "chrome",
                                    executable_path=body.get("executable_path") or None,
                                    dwell_ms=int(body.get("dwell_ms") or 2500))
        _register_capture(eng, rec["har"], rec["sidecar"], route_id, route["region"], "auto")
        log(f"captured {rec['har']}, {rec['entries']} requests")
        for n in rec["notes"]:
            log("note: " + n)
    return {"job": start_job("capture:" + route_id, job)}


def act_upload_capture(eng, body):
    name = os.path.basename(body.get("name") or "")
    content = body.get("content")
    if not name.endswith(".har"):
        raise ActionError("that is not a capture file")
    if not content:
        raise ActionError("empty file")
    try:
        json.loads(content)
    except Exception:
        raise ActionError("that file is not readable as a capture")
    with open(eng.file("captures", name), "w") as f:
        f.write(content)
    route_id = body.get("route_id")
    meta = body.get("meta") or {"initial_state": "unknown", "actions": []}
    side = name.replace(".har", ".route.json")
    with open(eng.file("captures", side), "w") as f:
        json.dump(meta, f, indent=1)
    disc = eng.read_json("discovery.json") or {}
    region = None
    for r in disc.get("proposed_routes") or []:
        if r["id"] == route_id:
            region = r["region"]
    _register_capture(eng, name, side, route_id, region, "manual")
    return {}


def _register_capture(eng, har, side, route_id, region, source):
    with eng.lock:
        eng.state["captures"] = [c for c in eng.state["captures"] if c["har"] != har]
        eng.state["captures"].append({
            "har": har, "sidecar": side, "route_id": route_id, "region": region,
            "source": source, "added_at": now(), "approved": False,
            "verdicts": validate_capture(eng, har, side)})
        eng.save()


def validate_capture(eng, har, side):
    """Stage B checks, run by the same analyzer the findings come from."""
    path = eng.file("captures", har)
    meta = {}
    sp = eng.file("captures", side)
    if os.path.exists(sp):
        with open(sp) as f:
            meta = json.load(f)
    try:
        a = audit_engine.analyze(path, os.path.splitext(har)[0], meta)
    except Exception as e:
        return [{"id": "har_parse", "ok": False, "detail": f"{type(e).__name__}: {e}"}]
    v = list(a["validation"])
    name_ok = discovery_har_name(har)
    v.insert(1, {"id": "file_name", "ok": bool(name_ok),
                 "detail": name_ok or "expected {region}_{route}_{n}.har"})
    return v


def discovery_har_name(name):
    import re
    m = re.match(r"^([A-Za-z]{2,3})_(.+)_(\d+)\.har$", name)
    return f"{m.group(1).upper()} / {m.group(2)} / run {m.group(3)}" if m else None


def act_approve_capture(eng, body):
    if eng.state["lock"]["locked"]:
        raise ActionError("the evidence set is locked")
    for c in eng.state["captures"]:
        if c["har"] == body.get("har"):
            c["approved"] = bool(body.get("approved"))
            return {}
    raise ActionError("no such capture")


def act_remove_capture(eng, body):
    if eng.state["lock"]["locked"]:
        raise ActionError("the evidence set is locked")
    eng.state["captures"] = [c for c in eng.state["captures"] if c["har"] != body.get("har")]
    return {}


def act_lock(eng, body):
    caps = eng.state["captures"]
    by = (body.get("by") or "").strip()
    if not caps:
        raise ActionError("there is no evidence to lock")
    if not all(c["approved"] for c in caps):
        raise ActionError("every capture needs your approval before the set can be locked")
    if not by:
        raise ActionError("record who is locking the set")
    eng.state["lock"] = {"locked": True, "at": now(), "by": by}
    return {}


def act_unlock(eng, body):
    eng.state["lock"] = {"locked": False, "at": None, "by": None}
    eng.state["dataset"] = None
    eng.state["deliverable"] = None
    return {}


def act_run_analysis(eng, body):
    if not eng.state["lock"]["locked"]:
        raise ActionError("lock the evidence set first. No analysis on unlocked evidence.")
    disc = eng.read_json("discovery.json")
    caps = list(eng.state["captures"])

    def job(log):
        analyses = []
        for c in caps:
            meta = {}
            sp = eng.file("captures", c["sidecar"])
            if os.path.exists(sp):
                with open(sp) as f:
                    meta = json.load(f)
            log(f"analysing {c['har']}")
            analyses.append(audit_engine.analyze(eng.file("captures", c["har"]),
                                                 os.path.splitext(c["har"])[0], meta))
        have = list(eng.state["intake"].get("have") or [])
        if eng.state["intake"].get("expected_gated"):
            have.append("intake_intent")
        ds = dataset.build_dataset(disc, analyses, have, eng.label,
                                   eng.state["intake"].get("site"))
        eng.write_json("dataset.json", ds)
        with eng.lock:
            eng.state["analyses"] = [a["label"] for a in analyses]
            eng.state["dataset"] = ds
            eng.save()
        log(f"{len(all_findings(ds))} candidate findings for review")
    return {"job": start_job("analysis", job)}


def act_decide(eng, body):
    fid = body.get("id")
    decision = body.get("decision")
    if decision not in ("accept", "reword", "downgrade", "kill", "pending"):
        raise ActionError("unknown decision")
    eng.state["decisions"][fid] = {"decision": decision, "client": body.get("client") or {},
                                   "at": now()}
    return {}


def act_deliver(eng, body):
    by = (body.get("by") or "").strip()
    if not by:
        raise ActionError("record who is signing off")
    ds = eng.state.get("dataset")
    if not ds:
        raise ActionError("run the analysis first")
    pending = [f["id"] for f in all_findings(ds)
               if (eng.state["decisions"].get(f["id"]) or {}).get("decision") in (None, "pending")]
    if pending:
        raise ActionError(
            f"{len(pending)} finding(s) still have no decision. Stage D is a human gate: accept, "
            "reword, downgrade or kill every one before anything renders.")
    final = apply_decisions(ds, eng.state["decisions"])
    final = render.sign_off(final, by)
    try:
        page = render.teaser(final, body.get("title") or "Measurement scan")
    except render.RenderRefused as e:
        raise ActionError(str(e))
    with open(eng.file("teaser.html"), "w") as f:
        f.write(page)
    eng.write_json("dataset_final.json", final)
    eng.state["review"] = final["review"]
    eng.state["deliverable"] = "teaser.html"
    return {}


ACTIONS = {
    "save_intake": act_save_intake, "run_discovery": act_run_discovery,
    "confirm_discovery": act_confirm_discovery, "confirm_region": act_confirm_region,
    "run_capture": act_run_capture, "upload_capture": act_upload_capture,
    "approve_capture": act_approve_capture, "remove_capture": act_remove_capture,
    "lock": act_lock, "unlock": act_unlock, "run_analysis": act_run_analysis,
    "decide": act_decide, "deliver": act_deliver,
}


def route_plan(disc):
    """Each route with whether the engine can run it, and why not when it cannot."""
    out = []
    for r in capture_mod.routes_of(disc or {}):
        auto, why = capture_mod.automatable(r, disc)
        control = capture_mod.control_for(disc, r)
        out.append({**r, "auto": auto, "why": why,
                    "control_text": control["text"] if control else None,
                    "steps": capture_mod_steps(r)})
    return out


def capture_mod_steps(route):
    """The manual instructions, so a hand-run matches what the engine would do."""
    from runbook_steps import STEPS_FOR
    return STEPS_FOR(route)


def snapshot(eng):
    disc = eng.read_json("discovery.json")
    return {
        "state": eng.state,
        "stages": STAGES,
        "stage_status": stage_status(eng.state, disc),
        "discovery": disc,
        "routes": route_plan(disc),
        "findings": all_findings(eng.state.get("dataset")),
        "has_teaser": bool(eng.state.get("deliverable")),
    }


# --------------------------------------------------------------------------
# server
# --------------------------------------------------------------------------

def make_handler(eng, token):
    class Handler(BaseHTTPRequestHandler):
        server_version = "AuditEngine/1"

        def log_message(self, *a):
            pass

        # Local only. A page on another site must not be able to drive this.
        def _guard(self):
            host = (self.headers.get("Host") or "").split(":")[0]
            if host not in ("127.0.0.1", "localhost"):
                self._json(403, {"error": "this server answers on 127.0.0.1 only"})
                return False
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
                self._json(403, {"error": "cross-origin request refused"})
                return False
            given = self.headers.get("X-Audit-Token") or \
                parse_qs(urlparse(self.path).query).get("t", [""])[0]
            if not secrets.compare_digest(given or "", token):
                self._json(403, {"error": "bad or missing token"})
                return False
            return True

        def _json(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                with open(APP, "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if not self._guard():
                return
            if path == "/api/state":
                return self._json(200, snapshot(eng))
            if path == "/api/job":
                jid = parse_qs(urlparse(self.path).query).get("id", [""])[0]
                job = JOBS.get(jid)
                return self._json(200, job) if job else self._json(404, {"error": "no such job"})
            if path == "/api/file":
                name = os.path.basename(parse_qs(urlparse(self.path).query).get("name", [""])[0])
                p = eng.file(name)
                if not os.path.exists(p):
                    return self._json(404, {"error": "not found"})
                with open(p, "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            return self._json(404, {"error": "not found"})

        def do_POST(self):
            if not self._guard():
                return
            if urlparse(self.path).path != "/api/action":
                return self._json(404, {"error": "not found"})
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return self._json(413, {"error": "too large"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._json(400, {"error": "bad json"})
            fn = ACTIONS.get(body.get("action"))
            if not fn:
                return self._json(400, {"error": f"unknown action {body.get('action')!r}"})
            try:
                with eng.lock:
                    extra = fn(eng, body) or {}
                    eng.save()
            except ActionError as e:
                return self._json(400, {"error": str(e)})
            except Exception as e:
                return self._json(500, {"error": f"{type(e).__name__}: {e}"})
            return self._json(200, {**snapshot(eng), **extra})
    return Handler


def serve(label, port=8765, open_browser=True, token=None):
    eng = Engagement(label)
    token = token or secrets.token_urlsafe(24)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(eng, token))
    url = f"http://127.0.0.1:{httpd.server_address[1]}/?t={token}"
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    return httpd, url, eng


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("--engagement", default="engagement")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    try:
        httpd, url, eng = serve(args.engagement, args.port, not args.no_browser)
    except OSError as e:
        print(f"could not bind port {args.port}: {e}", file=sys.stderr)
        print("pass --port with a free one", file=sys.stderr)
        return 2
    print(f"engagement {eng.label}  ->  {eng.dir}")
    print(f"open {url}")
    print("ctrl-c to stop")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped. state is saved, run the same command to pick up where you left off.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
