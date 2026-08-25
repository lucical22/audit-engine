# Audit Engine v1 - analyzer core

Build item 1 of the v1 spec. Parses HAR captures, attributes requests to vendors,
builds a consent-state timeline, segments consent windows, runs stage-B validation,
and emits first-pass candidate findings plus a coverage matrix.

## Usage

    python3 audit_engine.py analyze capture.har --label us_browse \
        --route-meta route.json

route.json (operator-declared consent actions, written by the runbook app later):

    {"initial_state": "granted_default",
     "actions": [{"ms": 11300, "control": "banner_do_not_sell", "scope": "denied_partial"}]}

Outputs analysis/<label>/analysis.json and summary.txt.

## Consent timeline sources, in preference order

1. declared - operator-supplied action times (route meta)
2. gcs - Google consent-mode flags observed in requests
3. inferred - managed-vendor cessation while unmanaged continue
4. single_state - no transition observable

Validation flags anything below "declared"/"gcs" so the operator declares times.

## Registry

vendor_registry.json is the shared cross-engagement library: vendors (track vs
asset URL patterns), CMP detection, source markers. Grows every engagement.
first_track_ms vs first_seen_ms matters: an asset loading pre-consent and a
tracking call firing pre-consent are different severities.

## Validation checks (stage B)

- har_parse, consent_signal_present
- single_consent_transition (pogo-stick detection)
- consent_timeline_source (declared/gcs required to pass)
- post_choice_page_loads (>=2 after the final denial)
- cmp_detected

## Status

Verified against the Gaia captures: reproduces the seven locked findings,
including the EU pre-consent defect timings, the same-page add-to-cart cluster,
and the unconnected-tool set. stdlib only, no dependencies.

## Repo layout

    audit_engine.py        analyzer core (item 1, done)
    vendor_registry.json   shared vendor/CMP/source pattern library
    SPEC.md                v1 spec, source of truth for scope
    CLAUDE.md              working rules for Claude Code sessions
    tests/test_fixtures.py acceptance tests (11, all green against local fixtures)
    fixtures/              local-only HARs + route sidecars (gitignored)
    examples/              sample analyzer output

## Next (per spec build order)

2. Discovery crawl + stack fingerprint  3. Coverage + teaser scorecard render
4. Runbook app  5. Module analyzers  6. Report shells
