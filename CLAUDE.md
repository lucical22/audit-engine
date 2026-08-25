# CLAUDE.md - audit-engine

Site audit engine. Unbranded, delivered under Sunny. SPEC.md is the source of
truth for scope and build order; this file is the working rules.

## What this is

Six-module site audit (consent, tag inventory, event coverage, parameters,
purchase parity, UTM governance) run off one evidence set. Prospect scans run
with zero client access and degrade gracefully (coverage matrix, never fake
depth). Engagements add client inputs. One JSON dataset renders two views:
internal (everything) and client (scrubbed).

## Non-negotiable rules

- Two human gates, never bypassed in code: Stage B (evidence lock: operator
  approves every artifact before analysis) and Stage D (findings review:
  no client-facing render without human sign-off).
- Client-facing output NEVER contains: tooling or automation references,
  legal determinations, superlatives, em dashes. Observational language only.
  Findings format: headline, what happens, fix.
- Status vocabulary: Issue, Limitation, Working, Not assessed. No severity
  scores. Fixes ordered, findings unranked.
- Capture rules (encode in prompts, enforce in validation): one consent action
  per session, fresh profile per run, exact button text recorded, two-plus page
  loads after any choice, HAR named {region}_{route}_{n}.
- Consent timing is multi-signal, preference order: declared > gcs > inferred >
  single_state. Flag anything below gcs. Never trust one signal.
- first_seen_ms vs first_track_ms are different severities. Findings key on
  first_track.
- Vendor registry (vendor_registry.json) is shared across engagements and only
  grows. Track patterns = tracking/api endpoints. Asset patterns = library
  loads. Keep them separate.
- No client data in git. fixtures/ is gitignored. HARs, exports, CSVs stay out.
- Analyzers: Python stdlib preferred. Runbook/report: single-file HTML,
  JSON-driven, parses HARs in-browser at drop time.
- Even breadth across stacks. No platform adapters. Platform knowledge lives in
  the registries (vendor patterns, CMP rules), not the engine.

## Build order (SPEC.md has detail)

1. DONE analyzer core + vendor registry (audit_engine.py)
2. DONE discovery crawl + stack fingerprint + crawl-proposed page set
   (discovery.py, stack_registry.json)
3. DONE coverage matrix + teaser scorecard render  <- gate to first outreach
   (dataset.py, render.py)
4. DONE runbook HTML app (runbook.html + runbook.py builder)
5. Module analyzers (consent deep, inventory, events, params, parity, UTM)
6. Report shells (internal + client from one JSON)

Before shipping analyzer changes: tests/test_fixtures.py green against local
fixtures. It skips wholesale when the HARs are absent, so a clean run proves
nothing on its own. Check the skip count.

Capture driver rules (capture.py, agent-driven backfill):
- SPEC keeps capture a human gate and allows an agent-driven browser to backfill.
  This is the backfill, not a replacement. Every capture still goes through the
  runbook app for stage B approval.
- It refuses rather than produce evidence that looks real and is not: a route for
  a region the machine does not exit from (no --proxy), the purchase route, a
  consent route with no known button text, a preferences route, any browser other
  than Chrome without an explicit executable path. Never soften a refusal into a
  warning.
- The consent action time is measured against the HAR's own first request, not
  wall clock from process start. That number becomes the declared timeline, so it
  has to be right.
- Fresh profile per run, one consent click per session, both by construction. A
  return visit is the one route that reuses the previous profile.
- The system proxy is disabled unless --proxy is given: an ambient proxy would
  silently change the exit region.
- playwright is the one dependency in the repo, and only this module needs it.

Workflow server rules (audit.py + app.html):
- audit.py is the spine. Every stage runs through it, and every gate is enforced
  server-side, not by the UI hiding a button: analysis refuses unlocked evidence,
  deliver refuses while any finding has no decision, capture refuses a region the
  machine is not exiting from. The UI gating is a convenience on top.
- Local only: binds 127.0.0.1, mints a token at startup, checks the token, the
  Host header and Origin on every API call. Another page in the operator's
  browser must never be able to drive an engagement.
- Actions run under the engagement lock and some re-enter it, so it is an RLock.
- Parsing happens server-side through audit_engine, so there is one source of
  truth. Do not reintroduce a second parser in JavaScript.
- Engagement state is a file, not browser storage. It survives a restart and it
  is the thing an operator would hand over.
- Manual work is a stage with its own state, not a warning label. Exit-region
  confirmation records who attested and when, because nothing else can verify it.

Runbook app rules (superseded, kept for the capture rules):
- Single file, opened from disk. No server, no network, no dependencies. Captures
  are read in the operator's browser and never leave the machine.
- The JS does detection and validation verdicts only. Findings, classification
  and anything that reaches a report stay in the Python analyzer, so there is one
  source of truth. Do not port finding logic into the app.
- Both implementations read vendor_registry.json. The one deliberate difference:
  the app counts a page load in the final millisecond of a capture, so a good
  capture is not sent back for a re-run. Python keeps the exclusive window end
  because its windows feed findings and those numbers are locked.
- Stage B is the lock. Every artifact needs an explicit operator approval before
  the set can be locked, the lock records who and when, and locking freezes the
  whole app. dataset.py --manifest refuses an unlocked set. Never add a bypass.
- The route cards write the sidecar. Declared button text, action time and scope
  come from the operator, which is why declared beats every other signal.
- The seed is injected between the markers in runbook.html. Anything inlined must
  have </ escaped or a registry pattern can close the script block.

Render rules (item 3):
- Both human gates are enforced in code, not by convention. render.teaser raises
  RenderRefused unless review.signed_off is true. Never add a flag that skips it.
- Client copy is scanned before it renders: tooling and automation references,
  legal determinations, superlatives and em dashes fail the render. The guard
  runs on the client view and again on the rendered page, so template copy is
  covered too. Widen BANNED rather than working around a hit.
- The teaser renders from client_view only. Vendor names, timings, provenance
  and internal field names stay in the dataset and never reach the page.
- Findings the engine proposes are proposals. Wording is the operator's at
  Stage D. Anything the engine writes must be true of the evidence: check the
  count before the sentence claims a plural or a repeat.
- One dataset, two views. dataset.py merges discovery plus every analysis into
  the single JSON both views render from.

Discovery rules (item 2):
- Static crawl only. Served HTML, response headers, robots.txt, sitemaps.
  Anything a tag manager or platform pixel layer injects at runtime is invisible
  here: report it as partial, never infer it. Captures resolve it.
- robots.txt gates what the crawler fetches, never what it proposes. A
  disallowed checkout page still belongs in the operator's page set.
- Page set and routes are proposals. confirmed stays false and
  operator_confirmation_required stays true. Discovery never locks evidence.
- Consent controls are read from served HTML. When the CMP renders its banner at
  runtime the control list is empty and the choice routes carry
  needs_capture_enumeration. Never invent a control.
- Platform, tag manager, commerce, site type, page role and consent control
  patterns live in stack_registry.json. Adding a stack means adding patterns,
  never a branch in discovery.py.

## Fixtures and acceptance

tests/test_fixtures.py asserts known truths from the seed engagement against
two HARs the operator places locally (never committed):

  fixtures/us_checkout.har   US session: decline ~6.5s, declined purchase, clean checkout
  fixtures/eu_run.har        EU session: pre-consent defect, accept ~48.5s, reject ~65.2s

Tests skip with a clear message when fixtures are absent. If analyzer changes
break an assertion, the analyzer is wrong until proven otherwise; these numbers
were verified by hand.

## Route meta sidecars

Operator-declared consent actions per capture (the runbook app will write these;
hand-written until then):

  {"initial_state": "granted_default",
   "actions": [{"ms": 6500, "control": "banner_do_not_sell", "scope": "denied_partial"}]}

scope values: G111 (granted), denied_partial, denied_full, denied (generic).
initial_state: granted_default (opt-out regions), no_consent_banner_showing
(opt-in regions), unknown.
