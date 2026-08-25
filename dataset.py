#!/usr/bin/env python3
"""Audit Engine v1 - coverage matrix and dataset build (build item 3).

Merges discovery output and any number of capture analyses into the single
dataset that both views render from. Declares required inputs per module, marks
every module assessed / partial / not assessed, and proposes the scorecard
status plus candidate teaser findings.

Judgment stays human. Everything this produces is a proposal carried into the
Stage D findings review, and nothing here is client-facing until an operator
signs off (see render.py).

Usage:
  python3 dataset.py build --discovery discovery/acme/discovery.json \
      --analysis analysis/us_checkout/analysis.json \
      [--have orders_csv,ga4_csv] [--label acme] [--out dataset.json]
"""
import argparse, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from audit_engine import VENDORS  # noqa: E402

TAG_MANAGER_IDS = {v["id"] for v in VENDORS if v["category"] == "tag_manager"}

class EvidenceNotLocked(Exception):
    """Stage B. No analysis runs on an evidence set the operator has not locked."""


STATUS_ISSUE = "Issue"
STATUS_LIMITATION = "Limitation"
STATUS_WORKING = "Working"
STATUS_NOT_ASSESSED = "Not assessed"

DENIED_STATES = {"G100", "G101", "denied", "denied_inferred", "denied_full", "denied_partial"}
PRE_CHOICE_STATES = {"no_consent_banner_showing", "unknown"}

# Every check declares its required inputs. core missing means the module cannot
# run at all; full missing means it runs on what is there and says what is left.
MODULES = [
    {"id": "consent", "name": "Consent and privacy",
     "core": ["captures"], "full": ["intake_intent", "cmp_config"],
     "partial_from": ["discovery"]},
    {"id": "inventory", "name": "Tag inventory and hygiene",
     "core": ["captures"], "full": ["tag_manager_export"],
     "partial_from": ["discovery"]},
    {"id": "events", "name": "Event coverage",
     "core": ["captures"], "full": ["measurement_plan"], "partial_from": []},
    {"id": "parameters", "name": "Parameter integrity",
     "core": ["captures"], "full": ["platform_specs"], "partial_from": []},
    {"id": "parity", "name": "Purchase parity",
     "core": ["orders_csv", "platform_report_csv"], "full": [], "partial_from": []},
    {"id": "utm", "name": "UTM governance",
     "core": ["utm_taxonomy", "ga4_csv"], "full": ["campaign_link_crawl"], "partial_from": []},
]

# Plain-language names for client-facing output. No tooling or automation words.
INPUT_NAMES = {
    "captures": "a set of guided browsing sessions on the live site",
    "discovery": "a review of the public site",
    "intake_intent": "your intended consent policy",
    "cmp_config": "the consent banner configuration",
    "tag_manager_export": "an export of the tag manager container",
    "measurement_plan": "your measurement plan",
    "platform_specs": "the platform event specifications",
    "orders_csv": "an order export for the period",
    "platform_report_csv": "the advertising and analytics reports for the same period",
    "utm_taxonomy": "your campaign naming standard",
    "ga4_csv": "an analytics export of campaign traffic",
    "campaign_link_crawl": "a review of live campaign links",
}


def count(n, noun="tool"):
    """Client copy never says '1 tools'."""
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def phrase(inputs):
    names = [INPUT_NAMES.get(i, i) for i in inputs]
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


# --------------------------------------------------------------------------
# coverage
# --------------------------------------------------------------------------

def module_coverage(mod, have):
    """assessed / partial / not_assessed plus what is present and what unlocks."""
    missing_core = [i for i in mod["core"] if i not in have]
    missing_full = [i for i in mod["full"] if i not in have]
    partial_evidence = [i for i in mod["partial_from"] if i in have]

    if missing_core:
        if partial_evidence:
            status = "partial"
            present = partial_evidence
        else:
            return {"coverage": "not_assessed", "have": [], "missing": missing_core,
                    "unlocks": missing_core}
    else:
        present = [i for i in mod["core"] if i in have] + partial_evidence
        status = "partial" if missing_full else "assessed"
    return {"coverage": status, "have": present,
            "missing": missing_core + missing_full,
            "unlocks": missing_core + missing_full}


# --------------------------------------------------------------------------
# candidate teaser findings, per module, from the evidence that exists
# --------------------------------------------------------------------------

def _tracking_vendors(window):
    return {v: n for v, n in (window.get("tracking_by_vendor") or {}).items() if n > 0}


def consent_findings(analyses):
    """Observational only. Never asserts intent and never names a rule."""
    out = []
    pre_choice, pre_choice_opt_in = set(), False
    after_decline, ungated = set(), set()

    for a in analyses:
        windows = a.get("windows") or []
        if not windows:
            continue
        first = windows[0]
        if first["state"] in PRE_CHOICE_STATES or first["state"] == "granted_default":
            firing = _tracking_vendors(first)
            if firing:
                pre_choice |= set(firing)
                if first["state"] in PRE_CHOICE_STATES:
                    pre_choice_opt_in = True
        denied = [w for w in windows if w["state"] in DENIED_STATES]
        if denied:
            after_decline |= set(_tracking_vendors(denied[-1]))
        if len(windows) > 1:
            everywhere = set(_tracking_vendors(windows[0]))
            for w in windows[1:]:
                everywhere &= set(_tracking_vendors(w))
            ungated |= everywhere

    if pre_choice:
        out.append({
            "id": "consent_before_choice",
            "status": STATUS_ISSUE if pre_choice_opt_in else STATUS_LIMITATION,
            "headline": "Data collection starts before a choice is recorded",
            "what_happens": f"On the sessions reviewed, {count(len(pre_choice))} sent data during "
                            "the first page view, before any consent choice was recorded.",
            "fix": "Confirm which of these should wait for a choice, then hold those tools "
                   "until one is recorded.",
            "evidence": sorted(pre_choice),
        })
    if after_decline:
        out.append({
            "id": "consent_after_decline",
            "status": STATUS_ISSUE,
            "headline": "Some tools keep sending data after a decline",
            "what_happens": f"After the decline was recorded, {count(len(after_decline))} continued "
                            "to send data for the rest of the session.",
            "fix": "Bring these tools under the consent control so a decline stops them.",
            "evidence": sorted(after_decline),
        })
    if ungated:
        out.append({
            "id": "consent_ungated",
            "status": STATUS_ISSUE,
            "headline": "Some tools sit outside the consent control",
            "what_happens": f"{count(len(ungated))} sent data in every part of the session, "
                            "whatever choice was made.",
            "fix": "Connect these tools to the consent control, or confirm they should stay outside it.",
            "evidence": sorted(ungated),
        })
    return out


def inventory_findings(analyses, discovery):
    out = []
    load_points = max(
        [len([m for m in (a.get("source_marks") or []) if m["source"] == "gtm_container"])
         for a in analyses] or [0])
    if load_points > 1:
        out.append({
            "id": "inventory_load_points",
            "status": STATUS_LIMITATION,
            "headline": "The tag manager loads from more than one place",
            "what_happens": "The container was loaded more than once in a single session, which "
                            "usually means a second install is present alongside the first.",
            "fix": "Confirm which install is the intended one and remove the other.",
            "evidence": [],
        })
    if discovery:
        tools = set()
        for row in discovery.get("vendor_inventory") or []:
            for v in row.get("vendors") or []:
                if v["id"] not in TAG_MANAGER_IDS:
                    tools.add(v["id"])
        if tools:
            out.append({
                "id": "inventory_visible_tools",
                "status": STATUS_LIMITATION,
                "headline": "Marketing and analytics tools are spread across the site",
                "what_happens": f"{count(len(tools))} " + ("is" if len(tools) == 1 else "are") +
                                " visible in the pages reviewed, loaded from a mix of places "
                                "rather than one managed layer.",
                "fix": "Bring the set into one managed layer so every tool has one owner and one "
                       "on and off switch.",
                "evidence": sorted(tools),
            })
    return out


FINDING_BUILDERS = {
    "consent": lambda analyses, discovery: consent_findings(analyses),
    "inventory": inventory_findings,
}


def module_status(coverage, findings):
    if coverage == "not_assessed":
        return STATUS_NOT_ASSESSED
    if any(f["status"] == STATUS_ISSUE for f in findings):
        return STATUS_ISSUE
    if coverage == "partial" or any(f["status"] == STATUS_LIMITATION for f in findings):
        return STATUS_LIMITATION
    return STATUS_WORKING


# --------------------------------------------------------------------------
# dataset
# --------------------------------------------------------------------------

def build_dataset(discovery=None, analyses=None, have=None, label=None, site=None):
    analyses = analyses or []
    have = set(have or [])
    if discovery:
        have.add("discovery")
    if analyses:
        have.add("captures")

    site = site or (discovery or {}).get("final_url") or (discovery or {}).get("start_url")
    label = label or (discovery or {}).get("label") or (analyses[0]["label"] if analyses else "engagement")

    modules = []
    for mod in MODULES:
        cov = module_coverage(mod, have)
        builder = FINDING_BUILDERS.get(mod["id"])
        findings = builder(analyses, discovery) if (builder and cov["coverage"] != "not_assessed") else []
        modules.append({
            "id": mod["id"], "name": mod["name"],
            "coverage": cov["coverage"],
            "status": module_status(cov["coverage"], findings),
            "have": cov["have"], "missing": cov["missing"],
            "unlocks": cov["unlocks"],
            "unlocks_text": phrase(cov["unlocks"]),
            "findings": findings,
        })

    summary = {"assessed": 0, "partial": 0, "not_assessed": 0}
    for m in modules:
        summary[m["coverage"]] += 1

    stack = (discovery or {}).get("fingerprint") or {}
    return {
        "label": label,
        "site": site,
        "scope": "prospect_scan" if not analyses else "engagement",
        "evidence": {
            "discovery": bool(discovery),
            "captures": [a["label"] for a in analyses],
            "client_inputs": sorted(i for i in have if i not in ("discovery", "captures")),
        },
        "stack": {
            "platform": stack.get("platform_name"),
            "tag_managers": [t["name"] for t in stack.get("tag_managers") or []],
            "consent_banner": bool(stack.get("cmp")),
            "site_type": stack.get("site_type"),
        },
        "modules": modules,
        "coverage_summary": summary,
        "review": {
            "signed_off": False, "by": None, "at": None,
            "note": "Stage D. An operator accepts, rewords, downgrades or kills every "
                    "finding before anything reaches a client.",
        },
    }


def read_manifest(path):
    """Load a runbook manifest. Refuses an unlocked evidence set."""
    with open(path) as f:
        m = json.load(f)
    if not (m.get("lock") or {}).get("locked"):
        raise EvidenceNotLocked(
            f"{path} reports an open evidence set. Approve every capture and lock the set in "
            "the runbook app before analysis.")
    return m


def summarize(d):
    L = [f"== dataset :: {d['label']} :: {d['site']} ==",
         f"scope {d['scope']}, evidence: discovery={d['evidence']['discovery']} "
         f"captures={len(d['evidence']['captures'])} client inputs={len(d['evidence']['client_inputs'])}",
         ""]
    L.append("COVERAGE AND SCORECARD")
    for m in d["modules"]:
        L.append(f"  {m['name']:<28} {m['coverage']:<13} {m['status']:<13} "
                 f"{'unlocks: ' + ', '.join(m['unlocks']) if m['unlocks'] else ''}".rstrip())
    s = d["coverage_summary"]
    L.append(f"  totals: assessed {s['assessed']}, partial {s['partial']}, not assessed {s['not_assessed']}")
    L.append("")
    L.append("CANDIDATE TEASER FINDINGS (proposals, Stage D decides)")
    any_f = False
    for m in d["modules"]:
        for f in m["findings"]:
            any_f = True
            L.append(f"  [{m['id']}/{f['status']}] {f['headline']}")
            L.append(f"      {f['what_happens']}")
            L.append(f"      fix: {f['fix']}")
    if not any_f:
        L.append("  none proposed from the evidence present")
    L.append("")
    L.append(f"REVIEW: signed off {d['review']['signed_off']}")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--discovery", default=None)
    b.add_argument("--analysis", action="append", default=[])
    b.add_argument("--have", default="", help="comma-separated client inputs present, "
                                              "e.g. orders_csv,platform_report_csv")
    b.add_argument("--manifest", default=None,
                   help="runbook manifest: carries intake, the input list and the evidence lock")
    b.add_argument("--label", default=None)
    b.add_argument("--out", default=None)
    args = ap.parse_args()

    discovery = json.load(open(args.discovery)) if args.discovery else None
    analyses = [json.load(open(p)) for p in args.analysis]
    have = [h.strip() for h in args.have.split(",") if h.strip()]
    label, site = args.label, None
    if args.manifest:
        try:
            m = read_manifest(args.manifest)
        except EvidenceNotLocked as e:
            print(f"REFUSED: {e}", file=sys.stderr)
            return 2
        have += [h for h in m.get("have") or [] if h not in have]
        label = label or m.get("label")
        site = m.get("site") or None
    d = build_dataset(discovery, analyses, have, label, site)
    out = args.out or os.path.join(HERE, "datasets", f"{d['label']}.json")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    json.dump(d, open(out, "w"), indent=1)
    print(summarize(d))
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
