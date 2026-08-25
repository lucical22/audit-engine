#!/usr/bin/env python3
"""Audit Engine v1 - runbook app builder (build item 4).

Inlines the shared registry and a discovery result into runbook.html to produce
one self-contained file. No server, no network, no dependencies: the operator
opens it from disk and captures are parsed in the browser at drop time.

Usage:
  python3 runbook.py build --discovery discovery/acme/discovery.json \
      [--label acme] [--out runbook/acme.html]
"""
import argparse, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

TEMPLATE = os.path.join(HERE, "runbook.html")
START = "/*__SEED_START__*/"
END = "/*__SEED_END__*/"


def build_app(discovery=None, label=None, registry=None, template=None):
    """Return the self-contained app as a string."""
    with open(template or TEMPLATE) as f:
        html = f.read()
    if registry is None:
        with open(os.path.join(HERE, "vendor_registry.json")) as f:
            registry = json.load(f)
    seed = {"registry": registry, "discovery": discovery,
            "label": label or (discovery or {}).get("label")}
    i, j = html.find(START), html.find(END)
    if i < 0 or j < 0:
        raise ValueError("runbook.html is missing its seed markers")
    payload = json.dumps(seed, separators=(",", ":"))
    # The seed sits inside a script block, so a literal </script> in any pattern
    # would close it early.
    payload = payload.replace("</", "<\\/")
    return html[:i + len(START)] + payload + html[j:]


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--discovery", default=None)
    b.add_argument("--label", default=None)
    b.add_argument("--out", default=None)
    args = ap.parse_args()

    discovery = None
    if args.discovery:
        with open(args.discovery) as f:
            discovery = json.load(f)
    label = args.label or (discovery or {}).get("label") or "engagement"
    app = build_app(discovery, label)
    out = args.out or os.path.join(HERE, "runbook", f"{label}.html")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w") as f:
        f.write(app)
    routes = len((discovery or {}).get("proposed_routes") or [])
    print(f"wrote {out} ({len(app)} bytes, {routes} routes seeded)")
    if not discovery:
        print("no discovery result seeded: the app falls back to a single baseline route")


if __name__ == "__main__":
    main()
