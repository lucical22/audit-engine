# Audit Engine v1

    python3 audit.py start --engagement acme

One command runs the whole engagement in the browser. Everything below is a
stage in that flow, and the modules stay usable on their own.

    Intake         what the site is meant to do, who owns it, what exists
    Discovery      crawl, fingerprint, propose the pages and routes, you confirm
    Captures       run a route here, or run it by hand and upload it
    Evidence lock  approve every capture (stage B)
    Analysis       parse, compare, propose candidate findings
    Findings       accept, reword, downgrade or kill each one (stage D)
    Deliver        sign off, render the scorecard

The server is local only. It binds 127.0.0.1, mints a token at startup and
refuses any request without it, so another page open in your browser cannot
reach it. Captures are parsed on your machine by the same analyzer the findings
come from, and never leave it. State lives in engagements/<label>/ and survives
a restart, so you can stop and pick the engagement back up.

The manual steps are stages, not footnotes. Switching your exit region is a card
you confirm by name before that region's captures unlock. A route the engine
will not automate shows the steps to run it by hand and takes the upload. Client
exports that have not arrived stay ticked off in intake and show up as Not
assessed rows.

## The modules underneath

    discovery.py    crawl a site           ->  discovery.json
    capture.py      drive a route          ->  {region}_{route}_{n}.har + sidecar
    audit_engine.py analyze a capture      ->  analysis.json
    dataset.py      merge into one dataset ->  dataset.json
    render.py       render the teaser      ->  teaser.html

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

## Agent-driven captures (capture.py)

Captures are a human gate in the spec, which also allows an agent-driven browser
to backfill routes. This is that backfill.

    pip install playwright && playwright install chromium

    python3 capture.py list --discovery discovery/acme/discovery.json
    python3 capture.py run  --discovery discovery/acme/discovery.json \
        --route US_banner_do_not_sell --exit-region US

It opens Chrome on a fresh profile, lands, clicks the one consent control the
route names, browses enough pages to satisfy the two-loads rule, reads the
consent state at every step, and writes {region}_{route}_{n}.har next to its
route sidecar. The action time in that sidecar is measured against the capture's
own first request, so the declared timeline is exact rather than typed from
memory. Add --all to run every route for one exit region.

It refuses rather than produce evidence that looks real and is not:

    wrong region      a route for a region this machine does not exit from,
                      unless --proxy supplies one
    purchase          never automated, it needs a real payment method
    unknown control   a consent route whose button text nobody has enumerated
    preferences       the nested controls are unknown until someone opens it
    wrong browser     Chrome only, per the capture rules

--exit-region is mandatory and the system proxy is disabled unless --proxy is
given, because an ambient proxy would silently change the exit region.

Captures still go through the runbook app for stage B approval. Nothing here
skips a gate.

## Runbook app (item 4)

    python3 runbook.py build --discovery discovery/acme/discovery.json --label acme

Writes runbook/acme.html: one self-contained file with the shared registry and
the proposed routes inlined. Open it from disk. No server, no network, no
dependencies.

Four tabs:

    Intake     the standard checklist, with follow-ups that appear based on the
               answers. Regions drive which consent intent questions are asked,
               an ecommerce answer asks about checkout, paid media asks about
               platforms. The ticked input list becomes the coverage matrix
    Routes     one card per proposed route: pre-run gates, numbered actions,
               verification prompts, and the fields that write the route sidecar
               (exact button text, action time, resulting scope)
    Evidence   drop captures in. They are parsed in your browser and never
               uploaded. Each one gets the stage B verdicts and an approval
    Manifest   the lock, plus the export that carries intake, routes, artifacts
               and the lock into the rest of the pipeline

Captures never leave the machine, so this is where real client HARs can be
validated without moving them anywhere.

The lock is the Stage B gate and it is enforced in code on both sides. Every
artifact needs an explicit approval before the set can be locked, the lock
records who and when, and locking freezes the app. On the Python side:

    python3 dataset.py build --manifest datasets/acme_manifest.json \
        --discovery discovery/acme/discovery.json \
        --analysis analysis/EU_banner_reject_all_1/analysis.json

refuses outright if the manifest reports an open evidence set.

The app's JavaScript does detection and validation verdicts only. Findings and
classification stay in the Python analyzer, so a report never has two sources of
truth. Both read vendor_registry.json.

## Coverage matrix and teaser scorecard (item 3)

    python3 dataset.py build --discovery discovery/acme/discovery.json \
        --analysis analysis/us_checkout/analysis.json \
        --have orders_csv,platform_report_csv --out datasets/acme.json

    python3 render.py teaser datasets/acme.json --sign-off "Operator Name" \
        --out renders/acme_teaser.html

dataset.py merges discovery and every capture analysis into the one JSON both
views render from. Each of the six modules declares its required inputs, so the
matrix marks it assessed, partial or not assessed, and every not-assessed row
carries what would complete it in plain language. A prospect scan with nothing
but a crawl still produces a full matrix: two modules partial, four not
assessed, and no invented depth.

Scorecard status comes from coverage plus findings, using the locked vocabulary
and nothing else. Not assessed when the module could not run, Issue when
something was observed, Limitation when the view was partial, Working when the
module ran fully with nothing to report. No severity scores, findings unranked.

render.py enforces two rules rather than trusting them:

    Stage D gate     teaser() raises RenderRefused unless review.signed_off is
                     true. --sign-off records who and when, then renders
    Client language  tooling and automation references, legal determinations,
                     superlatives and em dashes fail the render, named and
                     located. The guard runs on the client view and again on the
                     rendered page, so template copy is covered too

    python3 render.py check datasets/acme.json

reports both without rendering. The teaser renders from a scrubbed client view:
vendor names, timings, provenance and internal field names stay in the dataset.
Output is one printable file, no scripts and no external assets.

## Repo layout

    audit_engine.py         analyzer core (item 1, done)
    discovery.py            discovery crawl (item 2, done)
    dataset.py              coverage matrix + dataset build (item 3, done)
    render.py               teaser scorecard render (item 3, done)
    runbook.html            operator app template (item 4, done)
    runbook.py              app builder, inlines registry + discovery
    capture.py              agent-driven capture runs (needs playwright)
    vendor_registry.json    shared vendor/CMP/source pattern library
    stack_registry.json     shared platform/tag-manager/page-role/consent-control library
    SPEC.md                 v1 spec, source of truth for scope
    CLAUDE.md               working rules for Claude Code sessions
    tests/test_fixtures.py  analyzer acceptance tests (11, need local HARs)
    tests/test_discovery.py discovery tests (31, synthetic pages, no network)
    tests/test_dataset.py   coverage and dataset tests (22, synthetic captures)
    tests/test_render.py    render, gate and language tests (18)
    tests/test_runbook.py   app build, core JS under node, browser end to end (22)
    tests/test_capture.py   capture gates and a real run against a fake site (22)
    tests/synthetic.py      synthetic HAR builder for plumbing tests
    fixtures/               local-only HARs + route sidecars (gitignored)
    examples/               sample output

## Tests

    python3 -m unittest discover -s tests -t .

115 tests, 2 skipped. Everything except test_fixtures.py runs anywhere: injected
fetches over hand-written HTML and hand-built captures, no network and no client
data. test_fixtures.py skips wholesale unless the operator's HARs are present in
fixtures/, so read the skip count before calling a run green. Synthetic captures
exercise plumbing only. The locked seed-engagement numbers live in
test_fixtures.py and nowhere else.

The runbook tests run the app's parsing logic under node and drive the whole app
in Chromium: intake follow-ups, region filtering, dropping a capture, the
approval gate, the lock, and the manifest export. Both layers skip when node or
Chromium is absent. The capture tests drive a real browser against a fake site
served on localhost, so the HAR, the measured action time and the sidecar are
real, and the analyzer is run over what the driver wrote.

## Next (per spec build order)

5. Module analyzers  6. Report shells
