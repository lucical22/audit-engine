#!/usr/bin/env python3
"""Audit Engine v1 - analyzer core.

Parses a HAR capture, attributes requests to vendors via the shared registry,
builds a consent-state timeline, segments the session into consent windows,
runs stage-B validation checks, and produces first-pass candidate findings for
the consent and inventory modules plus a coverage matrix.

Usage:
  python3 audit_engine.py analyze <capture.har> [--label us_browse] [--out DIR]

Outputs (in --out, default ./analysis/<label>):
  analysis.json      full machine-readable result
  summary.txt        human-readable summary
"""
import json, re, sys, os, argparse
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
REGISTRY = json.load(open(os.path.join(HERE, "vendor_registry.json")))

def _compile(pats):
    return [re.compile(p, re.I) for p in pats]

VENDORS = []
for v in REGISTRY["vendors"]:
    VENDORS.append({
        "id": v["id"], "name": v["name"], "category": v["category"],
        "track": _compile(v.get("track", [])), "assets": _compile(v.get("assets", [])),
    })
CMPS = [{"id": c["id"], "name": c["name"], "detect": _compile(c["detect"])} for c in REGISTRY["cmps"]]
SOURCES = [{"id": s["id"], "name": s["name"], "detect": _compile(s["detect"])} for s in REGISTRY["sources"]]

GCS_RE = re.compile(r"[?&]gcs=(G1[01]{2})")
EN_RE = re.compile(r"[?&]en=([^&]+)")

def ts(entry):
    return datetime.fromisoformat(entry["startedDateTime"].replace("Z", "+00:00")).timestamp()

def classify(url):
    """Return (vendor_id, kind) where kind is 'track' or 'asset', or (None, None)."""
    for v in VENDORS:
        for rx in v["track"]:
            if rx.search(url):
                return v["id"], "track"
        for rx in v["assets"]:
            if rx.search(url):
                return v["id"], "asset"
    return None, None

def detect_cmp(url):
    for c in CMPS:
        for rx in c["detect"]:
            if rx.search(url):
                return c["id"]
    return None

def detect_source_marker(url):
    for s in SOURCES:
        for rx in s["detect"]:
            if rx.search(url):
                return s["id"]
    return None

def is_page_doc(entry):
    mt = (entry.get("response", {}).get("content", {}) or {}).get("mimeType", "") or ""
    if not mt.startswith("text/html"):
        return False
    if entry["request"]["method"] != "GET":
        return False
    u = entry["request"]["url"]
    if any(x in u for x in ["web-pixels", "/wpm@", ".js", ".css", "sandbox"]):
        return False
    return True

MANAGED_HINT = {"meta","ga4","google_ads","tiktok","pinterest","reddit","nextdoor","amazon_ads","addshoppers","hotjar"}

def infer_cessation(requests, dur_ms):
    """Infer a consent-action moment: latest first-cluster tracking call among managed
    vendors, when managed vendors go silent for the rest of the session while
    unmanaged vendors continue. Returns ms or None."""
    managed = [r["ms"] for r in requests if r["vendor"] in MANAGED_HINT and r["kind"] == "track"]
    unmanaged = [r["ms"] for r in requests if r["vendor"] not in MANAGED_HINT and r["kind"] == "track"]
    if not managed or not unmanaged:
        return None
    last_managed = max(managed)
    # managed silent for at least 40% of session after their last call, unmanaged active after
    if dur_ms - last_managed > 0.4 * dur_ms and any(m > last_managed + 5000 for m in unmanaged):
        return last_managed
    return None

def analyze(har_path, label, meta=None):
    meta = meta or {}
    with open(har_path) as f:
        har = json.load(f)
    entries = har["log"]["entries"]
    t0 = min(ts(e) for e in entries)
    dur_ms = int((max(ts(e) for e in entries) - t0) * 1000)

    requests = []       # attributed vendor requests
    consent_marks = []  # gcs signals over time
    cmp_hits = {}
    source_marks = []   # gtm loads / sandbox inits with times
    pages = []          # page document loads

    for e in entries:
        u = e["request"]["url"]
        m = int((ts(e) - t0) * 1000)
        vid, kind = classify(u)
        if vid:
            ev = None
            g = GCS_RE.search(u)
            en = EN_RE.search(u)
            if en:
                ev = en.group(1)
            body = (e["request"].get("postData") or {}).get("text", "")
            if not ev and body:
                try:
                    ev = json.loads(body).get("event")
                except Exception:
                    pass
            requests.append({"ms": m, "vendor": vid, "kind": kind, "url_host": u.split("/")[2] if "://" in u else "", "event": ev})
            if g:
                consent_marks.append({"ms": m, "gcs": g.group(1), "event": ev})
        c = detect_cmp(u)
        if c:
            cmp_hits[c] = cmp_hits.get(c, 0) + 1
        s = detect_source_marker(u)
        if s:
            source_marks.append({"ms": m, "source": s})
        if is_page_doc(e):
            pages.append({"ms": m, "url": u[:120]})

    # --- consent windows: declared actions > gcs transitions > cessation inference ---
    timeline_source = None
    boundaries = []  # (ms, state_after)
    declared = sorted(meta.get("actions", []), key=lambda a: a["ms"]) if meta else []
    if declared:
        timeline_source = "declared"
        state0 = meta.get("initial_state", "granted_default")
        boundaries = [(a["ms"], a.get("scope", "denied")) for a in declared]
        windows = []
        cur, start = state0, 0
        for ms_b, st in boundaries:
            windows.append({"state": cur, "start_ms": start, "end_ms": ms_b})
            cur, start = st, ms_b
        windows.append({"state": cur, "start_ms": start, "end_ms": dur_ms})
    elif len({m["gcs"] for m in consent_marks}) > 1:
        timeline_source = "gcs"
        windows = []
        cur_state, cur_start = None, 0
        for mark in consent_marks:
            st = mark["gcs"]
            if cur_state is None:
                cur_state, cur_start = st, 0
            elif st != cur_state:
                windows.append({"state": cur_state, "start_ms": cur_start, "end_ms": mark["ms"]})
                cur_state, cur_start = st, mark["ms"]
        if cur_state is not None:
            windows.append({"state": cur_state, "start_ms": cur_start, "end_ms": dur_ms})
    else:
        inferred = infer_cessation(requests, dur_ms)
        if inferred is not None:
            timeline_source = "inferred"
            state0 = consent_marks[0]["gcs"] if consent_marks else "unknown_granted"
            windows = [
                {"state": state0, "start_ms": 0, "end_ms": inferred},
                {"state": "denied_inferred", "start_ms": inferred, "end_ms": dur_ms},
            ]
        else:
            timeline_source = "single_state"
            st = consent_marks[0]["gcs"] if consent_marks else "unknown"
            windows = [{"state": st, "start_ms": 0, "end_ms": dur_ms}]
    transitions = max(0, len(windows) - 1)

    # --- per-window vendor activity (tracking calls only) ---
    for w in windows:
        acts = {}
        for r in requests:
            if r["kind"] == "track" and w["start_ms"] <= r["ms"] < w["end_ms"]:
                acts.setdefault(r["vendor"], 0)
                acts[r["vendor"]] += 1
        w["tracking_by_vendor"] = acts
        w["pages_loaded"] = sum(1 for p in pages if w["start_ms"] <= p["ms"] < w["end_ms"])

    # --- vendor summary ---
    vend_summary = {}
    for r in requests:
        v = vend_summary.setdefault(r["vendor"], {"first_seen_ms": r["ms"], "first_track_ms": None, "track": 0, "asset": 0, "events": []})
        v["first_seen_ms"] = min(v["first_seen_ms"], r["ms"])
        if r["kind"] == "track":
            v["first_track_ms"] = r["ms"] if v["first_track_ms"] is None else min(v["first_track_ms"], r["ms"])
        v[r["kind"]] += 1
        if r["event"] and len(v["events"]) < 12 and r["event"] not in v["events"]:
            v["events"].append(r["event"])

    # --- validation (stage B checks) ---
    denied_states = {"G100", "G101", "denied", "denied_inferred", "denied_full", "denied_partial"}
    checks = []
    def check(cid, ok, detail):
        checks.append({"id": cid, "ok": bool(ok), "detail": detail})
    check("har_parse", True, f"{len(entries)} entries, {dur_ms/1000:.1f}s window")
    check("consent_signal_present", len(consent_marks) > 0, f"{len(consent_marks)} gcs-bearing requests")
    check("single_consent_transition", transitions <= 1,
          f"{transitions} transitions" + (" (pogo-stick: segment or re-run)" if transitions > 1 else ""))
    check("consent_timeline_source", timeline_source in ("declared", "gcs"),
          f"{timeline_source}" + ("" if timeline_source in ("declared","gcs") else " (declare action times in route meta for reliable segmentation)"))
    last_denied = [w for w in windows if w["state"] in denied_states]
    if last_denied:
        w = last_denied[-1]
        check("post_choice_page_loads", w["pages_loaded"] >= 2 or w is not windows[-1],
              f"{w['pages_loaded']} page loads in final denied window")
    cmp_detected = max(cmp_hits, key=cmp_hits.get) if cmp_hits else None
    check("cmp_detected", cmp_detected is not None, cmp_detected or "no CMP traffic seen")

    # --- first-pass candidate findings (consent + inventory), no intent/config inputs ---
    findings = []
    granted_first = windows and windows[0]["state"] == "G111"
    if granted_first and windows[0]["start_ms"] == 0:
        early = sorted([(v["first_track_ms"], vid) for vid, v in vend_summary.items() if v["first_track_ms"] is not None and v["first_track_ms"] < 10000])
        if early:
            findings.append({
                "module": "consent", "class": "needs_intent_config",
                "headline": "Tracking active from landing under a granted default",
                "observed": f"{len(early)} platforms sent tracking calls in the first 10s; earliest {early[0][1]} at {early[0][0]/1000:.1f}s",
                "note": "Whether this is a configuration gap or intended depends on intake (intent) and CMP config."})
    if len(windows) >= 2:
        denied = [w for w in windows if w["state"] in denied_states]
        for w in denied:
            cont = {v: n for v, n in w["tracking_by_vendor"].items() if n > 0}
            if cont:
                findings.append({
                    "module": "consent", "class": "observed",
                    "headline": "Vendors tracking during a denied-consent window",
                    "observed": f"{w['start_ms']/1000:.1f}s-{w['end_ms']/1000:.1f}s ({w['state']}): " + ", ".join(f"{v}({n})" for v, n in sorted(cont.items())),
                    "note": "Split same-page vs next-page using pages_loaded before classifying."})
    dup_sources = {}
    for r in requests:
        if r["vendor"] == "tiktok" and r["kind"] == "track":
            path = "shopify_pixel" if "shopify_pixel" in r["url_host"] else None
        # duplicate-install detection is registry-driven below
    # duplicate install: same vendor with tracking calls whose URLs indicate two install paths
    tt_paths = set()
    for e2 in requests:
        if e2["vendor"] == "tiktok" and e2["kind"] == "track":
            tt_paths.add("pixel" )
    # generic: vendors with both a sandbox-marked and non-sandbox context is future work; keep TikTok URL-level check
    findings_inventory_note = None

    gtm_loads = [m for m in source_marks if m["source"] == "gtm_container"]
    if gtm_loads:
        findings.append({
            "module": "inventory", "class": "observed",
            "headline": "Tag manager container load points",
            "observed": f"gtm.js loaded {len(gtm_loads)}x at " + ", ".join(f"{g['ms']/1000:.1f}s" for g in gtm_loads[:6]),
            "note": "Multiple loads across contexts can indicate a sandboxed second install."})

    # --- coverage matrix ---
    coverage = [
        {"module": "consent", "status": "partial", "have": "capture", "unlocks": "intent (intake) + CMP config for gap-vs-defect classification"},
        {"module": "inventory", "status": "partial", "have": "capture", "unlocks": "tag manager export for dormant/uninitialized checks"},
        {"module": "events", "status": "partial", "have": "capture", "unlocks": "measurement plan / site-type taxonomy"},
        {"module": "parameters", "status": "partial", "have": "capture", "unlocks": "platform specs already known; deeper with config"},
        {"module": "parity", "status": "not_assessed", "have": None, "unlocks": "orders CSV + platform report CSVs"},
        {"module": "utm", "status": "not_assessed", "have": None, "unlocks": "taxonomy file + GA4 CSV + campaign link crawl"},
    ]

    return {
        "label": label,
        "source_file": os.path.basename(har_path),
        "entries": len(entries),
        "duration_ms": dur_ms,
        "cmp": cmp_detected,
        "vendors": {vid: {"name": next(v["name"] for v in VENDORS if v["id"] == vid), **s}
                    for vid, s in sorted(vend_summary.items(), key=lambda kv: (kv[1]["first_track_ms"] is None, kv[1]["first_track_ms"] or kv[1]["first_seen_ms"]))},
        "consent_timeline": consent_marks[:200],
        "windows": windows,
        "transitions": transitions,
        "timeline_source": timeline_source,
        "pages": pages,
        "source_marks": source_marks,
        "validation": checks,
        "candidate_findings": findings,
        "coverage": coverage,
    }

def summarize(a):
    L = []
    L.append(f"== {a['label']} :: {a['source_file']} ==")
    L.append(f"entries {a['entries']}, window {a['duration_ms']/1000:.1f}s, CMP: {a['cmp']}, timeline: {a['timeline_source']}")
    L.append("")
    L.append("VALIDATION")
    for c in a["validation"]:
        L.append(f"  [{'ok' if c['ok'] else 'FLAG'}] {c['id']}: {c['detail']}")
    L.append("")
    L.append("CONSENT WINDOWS")
    for w in a["windows"]:
        top = ", ".join(f"{v}({n})" for v, n in sorted(w["tracking_by_vendor"].items())[:8]) or "-"
        L.append(f"  {w['state']} {w['start_ms']/1000:.1f}s-{w['end_ms']/1000:.1f}s pages={w['pages_loaded']} tracking: {top}")
    L.append("")
    L.append("VENDORS (first fire)")
    for vid, v in a["vendors"].items():
        ft = f"track@{v['first_track_ms']/1000:.1f}s" if v["first_track_ms"] is not None else "assets only"
        L.append(f"  {v['name']:<22} seen@{v['first_seen_ms']/1000:.1f}s {ft:<14} track={v['track']} asset={v['asset']}" + (f"  ev={v['events'][:4]}" if v["events"] else ""))
    L.append("")
    L.append("CANDIDATE FINDINGS")
    for f in a["candidate_findings"]:
        L.append(f"  [{f['module']}/{f['class']}] {f['headline']}")
        L.append(f"      {f['observed']}")
    L.append("")
    L.append("COVERAGE")
    for c in a["coverage"]:
        L.append(f"  {c['module']:<12} {c['status']:<13} unlocks: {c['unlocks']}")
    return "\n".join(L)

def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    an = sub.add_parser("analyze")
    an.add_argument("har")
    an.add_argument("--label", default=None)
    an.add_argument("--out", default=None)
    an.add_argument("--route-meta", default=None, help="JSON sidecar: {\"actions\":[{\"ms\":11300,\"control\":\"do_not_sell\",\"scope\":\"denied\"}]}")
    args = ap.parse_args()
    label = args.label or os.path.splitext(os.path.basename(args.har))[0]
    out = args.out or os.path.join(HERE, "analysis", label)
    os.makedirs(out, exist_ok=True)
    meta = json.load(open(args.route_meta)) if args.route_meta else {}
    a = analyze(args.har, label, meta)
    json.dump(a, open(os.path.join(out, "analysis.json"), "w"), indent=1)
    s = summarize(a)
    open(os.path.join(out, "summary.txt"), "w").write(s)
    print(s)

if __name__ == "__main__":
    main()
