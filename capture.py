#!/usr/bin/env python3
"""Audit Engine v1 - agent-driven capture runs.

Drives a real browser through one route and exports a correctly named HAR plus
the route sidecar, with the consent action time measured rather than typed.

SPEC.md keeps capture a human gate and allows an agent-driven browser to backfill
routes. This is that backfill. It refuses rather than produce evidence that looks
real and is not:

  region mismatch   a route for a region you are not exiting from is refused
                    unless a proxy for that region is supplied
  purchase          never automated, it needs a real payment method
  browser           Chrome by default, because the capture rules say Chrome only
  unknown control   a consent route with no known button text is refused

Requires playwright (pip install playwright). Everything else in this repo is
stdlib.

Usage:
  python3 capture.py list --discovery discovery/acme/discovery.json
  python3 capture.py run  --discovery discovery/acme/discovery.json \
      --route US_banner_do_not_sell --exit-region US
  python3 capture.py run  --discovery discovery/acme/discovery.json \
      --all --exit-region US
"""
import argparse, json, os, re, shutil, sys, tempfile, time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

NEVER_AUTOMATED = {"purchase"}
CONSENT_KINDS = {"accept", "decline"}
STATE_JS = """() => {
  const rx = /consent|cookie|gdpr|ccpa|cpra|osano|onetrust|cookiebot|klaro|termly|didomi/i;
  const cookies = document.cookie.split('; ').map(c => c.split('=')[0]).filter(k => k && rx.test(k));
  let ls = [];
  try { ls = Object.keys(localStorage).filter(k => rx.test(k))
      .map(k => [k, String(localStorage.getItem(k) || '').slice(0, 160)]); } catch (e) {}
  return { cookies: cookies, storage: ls };
}"""


class CaptureRefused(Exception):
    """Raised instead of producing a capture that misrepresents the evidence."""


# --------------------------------------------------------------------------
# route selection and naming
# --------------------------------------------------------------------------

def routes_of(discovery):
    return (discovery or {}).get("proposed_routes") or []


def find_route(discovery, route_id):
    for r in routes_of(discovery):
        if r["id"] == route_id:
            return r
    raise CaptureRefused(f"no route {route_id!r} in this discovery result")


def control_for(discovery, route):
    """The consent control this route clicks, with its exact text."""
    controls = (discovery or {}).get("consent_controls") or []
    by_id = {c["id"]: c for c in controls}
    if route["route"] in by_id:
        return by_id[route["route"]]
    if route.get("kind") == "accept":
        granted = [c for c in controls if c["scope"] == "granted"]
        if granted:
            return granted[0]
    return None


def automatable(route, discovery):
    """(bool, reason). Reason is shown to the operator when it is not."""
    if route["route"] in NEVER_AUTOMATED:
        return False, "needs a real payment method, run this one by hand"
    if route.get("kind") in CONSENT_KINDS and not control_for(discovery, route):
        return False, "no known button text, enumerate the controls on a manual run first"
    if route.get("kind") == "preferences":
        return False, "the nested controls are unknown until someone opens the widget"
    return True, ""


def region_gate(route, exit_region, proxy):
    """A capture from the wrong region is misleading evidence, not a shortcut."""
    want = (route.get("region") or "").upper()
    have = (exit_region or "").upper()
    if not have:
        raise CaptureRefused("--exit-region is required: name the region this machine exits from")
    if want and want != have and not proxy:
        raise CaptureRefused(
            f"route {route['id']} needs a {want} exit point and this machine exits from {have}. "
            f"Supply --proxy for {want}, or run this route by hand from {want}.")


def next_run_number(out_dir, region, route):
    n, prefix = 0, f"{region}_{route}_"
    if os.path.isdir(out_dir):
        for f in os.listdir(out_dir):
            m = re.match(re.escape(prefix) + r"(\d+)\.har$", f)
            if m:
                n = max(n, int(m.group(1)))
    return n + 1


def har_t0(path):
    """Epoch seconds of the first request, so declared times line up with the HAR."""
    with open(path) as f:
        har = json.load(f)
    entries = har["log"]["entries"]
    if not entries:
        raise CaptureRefused("the capture recorded no requests")
    return min(datetime.fromisoformat(e["startedDateTime"].replace("Z", "+00:00")).timestamp()
               for e in entries), len(entries)


def pages_to_visit(discovery, route, limit=3):
    """Enough page loads to satisfy the two-after-any-choice rule."""
    roles = ["listing", "detail", "content", "cart"]
    if route.get("kind") == "browse":
        roles = ["listing", "detail", "cart"]
    by_role = {p["role"]: p for p in (discovery or {}).get("page_set") or []}
    urls = [by_role[r]["url"] for r in roles if r in by_role and not by_role[r].get("robots_disallowed")]
    return urls[:limit]


def start_url(discovery):
    d = discovery or {}
    return d.get("final_url") or d.get("start_url")


# --------------------------------------------------------------------------
# the run
# --------------------------------------------------------------------------

def run_route(discovery, route, exit_region, out_dir, proxy=None, browser="chrome",
              executable_path=None, headed=False, timeout_ms=20000, start=None,
              reuse_profile=None, dwell_ms=2500):
    """Drive one route. Returns the run record. Raises CaptureRefused on a gate."""
    from playwright.sync_api import sync_playwright

    ok, why = automatable(route, discovery)
    if not ok:
        raise CaptureRefused(f"route {route['id']}: {why}")
    region_gate(route, exit_region, proxy)
    if browser != "chrome" and not executable_path:
        raise CaptureRefused(
            "the capture rules say Chrome only. Pass --browser chrome, or --executable-path "
            "to run another build deliberately.")

    url = start or start_url(discovery)
    if not url:
        raise CaptureRefused("no start URL: pass --start or use a discovery result")

    os.makedirs(out_dir, exist_ok=True)
    n = next_run_number(out_dir, route["region"], route["route"])
    name = f"{route['region']}_{route['route']}_{n}"
    har_path = os.path.join(out_dir, name + ".har")

    control = control_for(discovery, route)
    # Fresh profile per run, except a return visit, which is the one route that
    # depends on the previous run's stored choice.
    profile = reuse_profile if (route.get("kind") == "return_visit" and reuse_profile) \
        else tempfile.mkdtemp(prefix="audit-profile-")
    disposable = profile != reuse_profile

    record = {"route": route["id"], "region": route["region"], "har": os.path.basename(har_path),
              "started": datetime.now().astimezone().isoformat(timespec="seconds"),
              "steps": [], "action": None, "notes": []}
    click_wall = None

    with sync_playwright() as p:
        launch = {"user_data_dir": profile, "headless": not headed,
                  "record_har_path": har_path, "record_har_content": "omit",
                  "record_har_mode": "full", "viewport": {"width": 1440, "height": 900},
                  # An ambient system proxy would silently change the exit region,
                  # which is the one thing a capture must not get wrong.
                  "args": [] if proxy else ["--no-proxy-server"]}
        if executable_path:
            launch["executable_path"] = executable_path
        else:
            launch["channel"] = browser
        if proxy:
            launch["proxy"] = {"server": proxy}
        ctx = p.chromium.launch_persistent_context(**launch)
        try:
            if route.get("kind") == "cmp_blocked":
                cmp_id = ((discovery or {}).get("fingerprint") or {}).get("cmp")
                pats = _cmp_patterns(cmp_id)
                if not pats:
                    raise CaptureRefused("no consent platform detected, nothing to block")
                ctx.route("**/*", lambda r: r.abort()
                          if any(rx.search(r.request.url) for rx in pats) else r.continue_())
                record["notes"].append(f"blocked the {cmp_id} host")

            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.set_default_timeout(timeout_ms)
            _goto(page, url, record, "landing", dwell_ms)

            if route.get("kind") in CONSENT_KINDS and control:
                click_wall = _click_control(page, control, record, timeout_ms, dwell_ms)
            elif route.get("kind") == "browse":
                parent = _parent_control(discovery, route)
                if parent:
                    click_wall = _click_control(page, parent, record, timeout_ms, dwell_ms)

            for u in pages_to_visit(discovery, route):
                _goto(page, u, record, "page", dwell_ms)
            if route.get("kind") == "browse":
                record["notes"].append(_add_to_cart(page))

            after = sum(1 for s in record["steps"]
                        if s["kind"] in ("page", "landing") and click_wall
                        and s["wall"] > click_wall)
            if click_wall and after < 2:
                record["notes"].append(
                    f"only {after} page loads after the choice, the rule is two or more")
        finally:
            ctx.close()
            if disposable:
                shutil.rmtree(profile, ignore_errors=True)

    t0, entries = har_t0(har_path)
    record["entries"] = entries
    meta = {"initial_state": _initial_state(route, discovery), "actions": []}
    if click_wall and control:
        ms = max(0, int((click_wall - t0) * 1000))
        record["action"] = {"ms": ms, "control": control["id"], "text": control["text"],
                            "scope": control["scope"]}
        meta["actions"].append({"ms": ms, "control": control["id"], "scope": control["scope"]})
    side = os.path.join(out_dir, name + ".route.json")
    with open(side, "w") as f:
        json.dump(meta, f, indent=1)
    record["sidecar"] = os.path.basename(side)
    record["profile_reused"] = not disposable
    record["profile_dir"] = profile if not disposable else None
    return record


def _cmp_patterns(cmp_id):
    with open(os.path.join(HERE, "vendor_registry.json")) as f:
        reg = json.load(f)
    for c in reg["cmps"]:
        if c["id"] == cmp_id:
            return [re.compile(p, re.I) for p in c["detect"]]
    return []


def _initial_state(route, discovery):
    if route.get("kind") == "return_visit":
        return "unknown"
    site_cmp = ((discovery or {}).get("fingerprint") or {}).get("cmp")
    return "no_consent_banner_showing" if site_cmp else "unknown"


def _goto(page, url, record, kind, dwell_ms=2500):
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(dwell_ms)
    record["steps"].append({"kind": kind, "url": url, "wall": time.time(),
                            "consent_state": page.evaluate(STATE_JS)})


def _click_control(page, control, record, timeout_ms, dwell_ms=2500):
    """One consent action per session. Exactly one click happens here."""
    text = control["text"]
    loc = page.get_by_role("button", name=text, exact=True)
    if loc.count() == 0:
        loc = page.get_by_text(text, exact=True)
    if loc.count() == 0:
        raise CaptureRefused(f"the control {text!r} was not on the page")
    target = loc.first
    target.wait_for(state="visible", timeout=timeout_ms)
    wall = time.time()
    target.click()
    page.wait_for_timeout(dwell_ms)
    record["steps"].append({"kind": "consent_action", "control": control["id"], "text": text,
                            "wall": wall, "consent_state": page.evaluate(STATE_JS)})
    return wall


def _parent_control(discovery, route):
    """A browse route follows a choice: find the control its id points at."""
    m = re.match(r"browse_after_(.+)$", route.get("route", ""))
    if not m:
        return None
    for c in (discovery or {}).get("consent_controls") or []:
        if c["id"] == m.group(1):
            return c
    return None


def _add_to_cart(page):
    loc = page.get_by_role("button", name=re.compile(r"add to (cart|bag|basket)", re.I))
    if loc.count() == 0:
        return "no add to cart control found, this route needs a manual backfill"
    try:
        loc.first.click()
        page.wait_for_timeout(2500)
        return "added to cart"
    except Exception as e:
        return f"add to cart failed ({type(e).__name__}), this route needs a manual backfill"


# --------------------------------------------------------------------------
# cli
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("list", "run"):
        s = sub.add_parser(name)
        s.add_argument("--discovery", required=True)
        if name == "run":
            s.add_argument("--route", default=None)
            s.add_argument("--all", action="store_true")
            s.add_argument("--exit-region", default=None)
            s.add_argument("--proxy", default=None)
            s.add_argument("--out", default=None)
            s.add_argument("--start", default=None)
            s.add_argument("--browser", default="chrome")
            s.add_argument("--executable-path", default=None)
            s.add_argument("--headed", action="store_true")
            s.add_argument("--dwell-ms", type=int, default=2500,
                           help="how long to sit on each page so late tags fire")
    args = ap.parse_args()

    with open(args.discovery) as f:
        discovery = json.load(f)

    if args.cmd == "list":
        for r in routes_of(discovery):
            ok, why = automatable(r, discovery)
            c = control_for(discovery, r)
            print(f"  {r['id']:<48} {'auto' if ok else 'manual':<7} "
                  f"{(chr(39) + c['text'] + chr(39)) if c else ''}{'' if ok else why}")
        return 0

    if not args.route and not args.all:
        ap.error("pass --route ID or --all")
    out = args.out or os.path.join(HERE, "captures", discovery.get("label", "engagement"))
    todo = [find_route(discovery, args.route)] if args.route else [
        r for r in routes_of(discovery)
        if (r.get("region") or "").upper() == (args.exit_region or "").upper()]
    if not todo:
        print(f"no routes for exit region {args.exit_region}", file=sys.stderr)
        return 2

    last_profile, failures = None, 0
    for r in todo:
        try:
            rec = run_route(discovery, r, args.exit_region, out, proxy=args.proxy,
                            browser=args.browser, executable_path=args.executable_path,
                            headed=args.headed, start=args.start, reuse_profile=last_profile,
                            dwell_ms=args.dwell_ms)
        except CaptureRefused as e:
            failures += 1
            print(f"  SKIPPED {r['id']}: {e}")
            continue
        except Exception as e:
            failures += 1
            print(f"  FAILED  {r['id']}: {type(e).__name__}: {e}")
            continue
        last_profile = rec.get("profile_dir") or last_profile
        act = rec["action"]
        print(f"  captured {rec['har']}  {rec['entries']} requests, "
              f"{len(rec['steps'])} steps" + (f", action at {act['ms']}ms ({act['text']!r})" if act else ""))
        for note in rec["notes"]:
            print(f"      note: {note}")
    print(f"\nwrote to {out}")
    if failures:
        print(f"{failures} route(s) not captured, see above")
    print("Review every capture in the runbook app and approve it before analysis.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except CaptureRefused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        sys.exit(2)
