"""Synthetic HAR builder for plumbing tests.

These captures are hand-built and prove nothing about real sessions. The locked
truths live in test_fixtures.py against the operator's own HARs. This exists so
the dataset and render layers can be tested end to end without client data.
"""
import json

T0 = "2026-01-01T00:00:00.000000+00:00"


def _iso(ms):
    s, rem = divmod(ms, 1000)
    m, s = divmod(s, 60)
    return f"2026-01-01T00:{m:02d}:{s:02d}.{rem:03d}000+00:00"


def entry(ms, url, mime="application/javascript", method="GET", body=None):
    e = {"startedDateTime": _iso(ms),
         "request": {"url": url, "method": method},
         "response": {"content": {"mimeType": mime}}}
    if body is not None:
        e["request"]["postData"] = {"text": json.dumps(body)}
    return e


def page(ms, url):
    return entry(ms, url, mime="text/html")


def har(entries):
    return {"log": {"version": "1.2", "entries": entries}}


def write(path, entries):
    json.dump(har(entries), open(path, "w"))
    return path
