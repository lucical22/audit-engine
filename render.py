#!/usr/bin/env python3
"""Audit Engine v1 - teaser scorecard render (build item 3).

Renders the prospect teaser: one printable page, scorecard plus coverage matrix,
observational language only. Single file, no external assets, no scripts.

Two rules are enforced here rather than trusted:

  Stage D gate     no client-facing page renders unless the dataset carries an
                   operator sign-off
  Client language  the rendered copy is scanned for tooling and automation
                   references, legal determinations, superlatives and em dashes,
                   and the render fails on a hit

Usage:
  python3 render.py teaser dataset.json --out teaser.html
  python3 render.py teaser dataset.json --sign-off "Operator Name" --out teaser.html
  python3 render.py check dataset.json
"""
import argparse, html, json, os, re, sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from dataset import STATUS_ISSUE, STATUS_LIMITATION, STATUS_NOT_ASSESSED, STATUS_WORKING  # noqa: E402

COVERAGE_LABEL = {"assessed": "Assessed", "partial": "Partial", "not_assessed": "Not assessed"}


class RenderRefused(Exception):
    """Raised instead of writing a client-facing page that breaks a locked rule."""


# --------------------------------------------------------------------------
# client language guard
# --------------------------------------------------------------------------

BANNED = [
    ("tooling reference", [
        r"\bhar\b", r"\bcrawl(er|ed|ing)?\b", r"\bpars(e|ed|er|ing)\b", r"\banalyz(er|ed)\b",
        r"\baudit engine\b", r"\bscript(ed|s)?\b", r"\bregex\b", r"\bjson\b", r"\bcsv\b",
        r"\bpipeline\b", r"\bfixture\b", r"\bautomat(ed|ion|ically)\b", r"\balgorithm\b",
        r"\bmachine\b", r"\btooling\b", r"\bengine\b", r"\bapi call\b", r"\bwe ran\b",
    ]),
    ("legal determination", [
        r"\billegal\b", r"\bunlawful\b", r"\bviolat(e|es|ed|ion|ions)\b", r"\bbreach(es|ed)?\b",
        r"\bnon[- ]?complian(t|ce)\b", r"\bliab(le|ility)\b", r"\binfring(e|es|ing|ement)\b",
        r"\bconsent law\b", r"\bgdpr\b", r"\bccpa\b", r"\bcpra\b", r"\brequired by law\b",
        r"\bmust comply\b", r"\bregulator(y|s)?\b",
    ]),
    ("superlative", [
        r"\bbest\b", r"\bworst\b", r"\bbiggest\b", r"\blargest\b", r"\bcritical\b",
        r"\bsevere\b", r"\bcatastrophic\b", r"\bmassive\b", r"\bextreme(ly)?\b",
        r"\bperfect\b", r"\bflawless\b", r"\bterrible\b", r"\bawful\b", r"\bdangerous\b",
        r"\balarming\b", r"\burgent\b", r"\begregious\b", r"\bhuge\b",
    ]),
    ("em dash", [r"—", r"–"]),
]
BANNED_RX = [(kind, [re.compile(p, re.I) for p in pats]) for kind, pats in BANNED]


def language_issues(text):
    """Return [(kind, matched)] for every banned construction in client copy."""
    found = []
    for kind, rxs in BANNED_RX:
        for rx in rxs:
            for m in rx.finditer(text or ""):
                found.append((kind, m.group(0)))
    return found


TAG_RX = re.compile(r"<[^>]+>")
BLOCK_RX = re.compile(r"<(style|script)\b.*?</\1>", re.I | re.S)


def html_text(page):
    """Visible text of a rendered page, so template copy is guarded too."""
    return html.unescape(TAG_RX.sub(" ", BLOCK_RX.sub(" ", page)))


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from _strings(v)
    elif isinstance(node, (list, tuple)):
        for v in node:
            yield from _strings(v)


def check_client_view(view):
    issues = []
    for s in _strings(view):
        for kind, match in language_issues(s):
            issues.append({"kind": kind, "match": match, "in": s[:120]})
    return issues


# --------------------------------------------------------------------------
# client view: the scrubbed subset the teaser is allowed to show
# --------------------------------------------------------------------------

def client_view(d):
    """Strip everything internal. Vendor names, timings, provenance and notes
    stay in the internal dataset and never reach the teaser."""
    modules = []
    for m in d["modules"]:
        modules.append({
            "name": m["name"],
            "status": m["status"],
            "coverage": COVERAGE_LABEL[m["coverage"]],
            "unlocks_text": m["unlocks_text"],
            "findings": [{"headline": f["headline"], "what_happens": f["what_happens"],
                          "fix": f["fix"]} for f in m["findings"]],
        })
    stack = d.get("stack") or {}
    return {
        "site": (d.get("site") or "").replace("https://", "").replace("http://", "").rstrip("/"),
        "modules": modules,
        "coverage_summary": d["coverage_summary"],
        "site_type": stack.get("site_type"),
        "consent_banner": stack.get("consent_banner"),
        "reviewed_by": d["review"].get("by"),
        "reviewed_at": d["review"].get("at"),
    }


# --------------------------------------------------------------------------
# render
# --------------------------------------------------------------------------

CSS = """
:root { --ink:#16181d; --muted:#5b6270; --line:#dcdfe6; --bg:#fff;
        --issue:#a4442c; --issue-bg:#fbeee9; --limit:#8a6520; --limit-bg:#fbf3e2;
        --work:#2f6b45; --work-bg:#eaf4ee; --none:#5b6270; --none-bg:#f1f2f5; }
* { box-sizing:border-box; }
body { margin:0; background:#f6f7f9; color:var(--ink);
       font:16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif; }
.sheet { max-width:840px; margin:32px auto; background:var(--bg); padding:56px 60px;
         border:1px solid var(--line); }
h1 { font-size:27px; line-height:1.2; margin:0 0 6px; letter-spacing:-.01em; }
h2 { font-size:13px; text-transform:uppercase; letter-spacing:.09em; color:var(--muted);
     margin:44px 0 14px; font-weight:600; }
.sub { color:var(--muted); margin:0 0 4px; }
.lede { margin:22px 0 0; }
table { width:100%; border-collapse:collapse; }
th { text-align:left; font-size:12px; text-transform:uppercase; letter-spacing:.07em;
     color:var(--muted); font-weight:600; padding:0 10px 8px 0; border-bottom:1px solid var(--line); }
td { padding:13px 10px 13px 0; border-bottom:1px solid var(--line); vertical-align:top; }
td:last-child, th:last-child { padding-right:0; }
.chip { display:inline-block; padding:2px 10px; border-radius:11px; font-size:12.5px;
        font-weight:600; white-space:nowrap; }
.s-issue { color:var(--issue); background:var(--issue-bg); }
.s-limit { color:var(--limit); background:var(--limit-bg); }
.s-work  { color:var(--work);  background:var(--work-bg); }
.s-none  { color:var(--none);  background:var(--none-bg); }
.unlock { color:var(--muted); font-size:14.5px; }
.finding { padding:18px 0; border-bottom:1px solid var(--line); }
.finding:last-child { border-bottom:0; }
.finding h3 { font-size:16.5px; margin:0 0 7px; }
.finding p { margin:0 0 6px; }
.finding .fix { color:var(--muted); }
.finding .fix b { color:var(--ink); font-weight:600; }
.mod-label { font-size:12px; text-transform:uppercase; letter-spacing:.07em;
             color:var(--muted); margin:0 0 4px; }
.totals { display:flex; gap:26px; margin:0 0 18px; }
.totals div { font-size:14.5px; color:var(--muted); }
.totals b { display:block; font-size:22px; color:var(--ink); font-weight:600; }
footer { margin-top:46px; padding-top:18px; border-top:1px solid var(--line);
         color:var(--muted); font-size:13.5px; }
@media print {
  body { background:#fff; }
  .sheet { margin:0; padding:0; border:0; max-width:none; }
  h2 { margin-top:30px; }
  .finding, tr { break-inside:avoid; }
}
"""

CHIP = {STATUS_ISSUE: "s-issue", STATUS_LIMITATION: "s-limit",
        STATUS_WORKING: "s-work", STATUS_NOT_ASSESSED: "s-none"}


def _e(s):
    return html.escape(s or "")


def render_teaser(view, title="Measurement scan"):
    rows = []
    for m in view["modules"]:
        rows.append(
            f'<tr><td>{_e(m["name"])}</td>'
            f'<td><span class="chip {CHIP[m["status"]]}">{_e(m["status"])}</span></td>'
            f'<td>{_e(m["coverage"])}</td>'
            f'<td class="unlock">{_e(m["unlocks_text"])}</td></tr>')

    findings = []
    for m in view["modules"]:
        for f in m["findings"]:
            findings.append(
                f'<div class="finding"><p class="mod-label">{_e(m["name"])}</p>'
                f'<h3>{_e(f["headline"])}</h3>'
                f'<p>{_e(f["what_happens"])}</p>'
                f'<p class="fix"><b>Fix.</b> {_e(f["fix"])}</p></div>')
    if not findings:
        findings.append('<div class="finding"><p class="fix">Nothing observed on the evidence '
                        'reviewed so far. The table above shows what a fuller review would cover.'
                        '</p></div>')

    s = view["coverage_summary"]
    reviewed = ""
    if view.get("reviewed_by"):
        reviewed = f' Reviewed by {_e(view["reviewed_by"])} on {_e((view.get("reviewed_at") or "")[:10])}.'

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)} | {_e(view["site"])}</title>
<style>{CSS}</style></head>
<body><div class="sheet">
<h1>{_e(title)}</h1>
<p class="sub">{_e(view["site"])}</p>
<p class="lede">This is a first look at how measurement and consent behave on the public site.
It covers what can be seen from the outside. The table below shows which areas were reviewed,
which were reviewed in part, and which need input from your side before they can be reviewed
at all.</p>

<h2>Scorecard</h2>
<div class="totals">
  <div><b>{s['assessed']}</b>reviewed</div>
  <div><b>{s['partial']}</b>reviewed in part</div>
  <div><b>{s['not_assessed']}</b>not reviewed</div>
</div>
<table>
<thead><tr><th>Area</th><th>Status</th><th>Coverage</th><th>What would complete it</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>

<h2>What stood out</h2>
{''.join(findings)}

<footer>Observations only, based on the evidence listed above. Nothing here is a legal
opinion or an assessment against any regulation.{reviewed}</footer>
</div></body></html>"""


# --------------------------------------------------------------------------
# gates
# --------------------------------------------------------------------------

def teaser(d, title="Measurement scan"):
    """Render the client-facing teaser, or refuse. Both gates apply here."""
    if not d.get("review", {}).get("signed_off"):
        raise RenderRefused(
            "Stage D not signed off. No client-facing page renders from an unreviewed dataset. "
            "Run the findings review, then re-render with --sign-off \"Operator Name\".")
    view = client_view(d)
    issues = check_client_view(view)
    if issues:
        lines = "\n".join(f"  {i['kind']}: {i['match']!r} in {i['in']!r}" for i in issues[:20])
        raise RenderRefused(f"Client language rules broken in {len(issues)} place(s):\n{lines}")
    page = render_teaser(view, title)
    on_page = language_issues(html_text(page))
    if on_page:
        lines = "\n".join(f"  {k}: {m!r}" for k, m in on_page[:20])
        raise RenderRefused(f"Client language rules broken in the rendered page:\n{lines}")
    return page


def sign_off(d, by):
    d["review"] = {**d.get("review", {}), "signed_off": True, "by": by,
                   "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    return d


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("teaser")
    t.add_argument("dataset")
    t.add_argument("--out", default=None)
    t.add_argument("--title", default="Measurement scan")
    t.add_argument("--sign-off", default=None,
                   help="record the Stage D sign-off in the dataset and render")
    c = sub.add_parser("check")
    c.add_argument("dataset")
    args = ap.parse_args()

    d = json.load(open(args.dataset))

    if args.cmd == "check":
        issues = check_client_view(client_view(d))
        if issues:
            for i in issues:
                print(f"FLAG {i['kind']}: {i['match']!r} in {i['in']!r}")
            print(f"\n{len(issues)} client language issue(s)")
            return 1
        print("client language ok")
        print("stage D signed off" if d.get("review", {}).get("signed_off")
              else "stage D NOT signed off: teaser will refuse to render")
        return 0

    if args.sign_off:
        d = sign_off(d, args.sign_off)
        json.dump(d, open(args.dataset, "w"), indent=1)
    try:
        page = teaser(d, args.title)
    except RenderRefused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    out = args.out or os.path.join(HERE, "renders", f"{d['label']}_teaser.html")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    open(out, "w").write(page)
    print(f"wrote {out} ({len(page)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
