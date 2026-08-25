# Audit Engine v1 - analyzer core plus discovery crawl

Build items 1 and 2 of the v1 spec.

## Analyzer core (item 1)

Parses HAR captures, attributes requests to vendors,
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

## Discovery crawl (item 2)

    python3 discovery.py crawl https://example.com --label acme --max-pages 12

Static crawl of served HTML, response headers, robots.txt and sitemaps. Four
steps, in the spec's order:

1. Stack fingerprint: platform, tag managers, CMP, commerce presence, site type,
   each with the evidence that matched
2. Crawl-proposed page set: one page per role required by the site type
   (ecom: landing, listing, detail, cart, checkout entry, content; non-commerce:
   landing, key conversion page, content), drawn from sitemap plus nav, with
   alternates. Roles with no candidate are reported as gaps, not guessed
3. Vendor inventory per page, attributed by how the vendor got there:
   hardcode, hardcode_inline, embed, tag_manager, platform_pixel_layer
4. Consent control enumeration: every consent button and preferences widget in
   the served HTML becomes a control, classified granted / denied_full /
   denied_partial / preferences / dismiss, and each becomes its own route

Output is discovery/<label>/discovery.json plus summary.txt. The JSON feeds the
runbook app (item 4).

Routes come out per region (US, EU, CA by default): baseline, accept, one per
decline control found, browse plus add-to-cart or key conversion after each
choice, purchase (conditional on a client test payment method), return visit,
and CMP-blocked only when a CMP is detected. HAR names follow
{region}_{route}_{n}.

What discovery cannot see, it says so. Vendors injected by a tag manager or a
platform pixel layer are not in the served HTML, so the inventory is always
partial until captures land. When the CMP renders its banner at runtime the
control list is empty and the choice routes carry needs_capture_enumeration
rather than inventing controls. robots.txt gates what the crawler fetches, never
what it proposes: a disallowed checkout page stays in the page set for the
operator to capture by hand.

The page set and the routes are proposals. Operator confirmation is a human
gate, and discovery locks nothing.

    --cache DIR    read-through fetch cache, so a crawl re-runs without re-hitting the site
    --offline      serve only from --cache
    --regions      default US,EU,CA
    --ignore-robots

## Repo layout

    audit_engine.py         analyzer core (item 1, done)
    discovery.py            discovery crawl (item 2, done)
    vendor_registry.json    shared vendor/CMP/source pattern library
    stack_registry.json     shared platform/tag-manager/page-role/consent-control library
    SPEC.md                 v1 spec, source of truth for scope
    CLAUDE.md               working rules for Claude Code sessions
    tests/test_fixtures.py  analyzer acceptance tests (11, need local HARs)
    tests/test_discovery.py discovery tests (31, synthetic pages, no network)
    fixtures/               local-only HARs + route sidecars (gitignored)
    examples/               sample output

## Tests

    python3 -m unittest discover -s tests -t .

test_discovery.py runs anywhere: it drives the crawler with an injected fetch
over hand-written HTML, no network and no client data. test_fixtures.py skips
wholesale unless the operator's HARs are present in fixtures/, so read the skip
count before calling a run green.

## Next (per spec build order)

3. Coverage + teaser scorecard render  4. Runbook app  5. Module analyzers
6. Report shells
