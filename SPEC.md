# Audit Engine v1 Spec

Unbranded working name. Delivered under Sunny. Functionality only; pricing and positioning deferred.

## Purpose

Repeatable site audit for any company, any codebase. Ecom or not. Six modules run off one evidence set. Prospect scans run with zero client access and degrade gracefully; full engagements add client inputs. Two audiences from one dataset: operator (internal, everything) and client (scrubbed).

## Core principle

Three-way comparison per check: what the intent says (intake), what the configuration says (exports), what actually happened (captures). Findings classify by which pair disagrees:

| Disagreement | Finding type | Example |
|---|---|---|
| Config matches behavior, neither matches intent | Configuration gap | US tracks from landing, opt-out configured, opt-in intended |
| Behavior violates config | Defect | EU fires before consent against opt-in setup |
| Tool outside all control | Ungated | Klaviyo fires everywhere regardless |

## Modules (v1)

1. Consent and privacy
2. Tag inventory and hygiene (duplicates, dormant, uninitialized)
3. Event coverage (per site type: ecom funnel, lead gen, content)
4. Parameter integrity (IDs, values, currency, consent flags, dedup keys)
5. Purchase parity (orders CSV vs platform report CSVs: GA4, Meta, Google Ads; order_id key, date-window plus value tolerance fallback)
6. UTM governance (taxonomy vs live links: crawl side plus GA4 CSV analytics side; taxonomy format from the MCP server)

Even breadth across stacks in v1. No platform adapters. Platform knowledge lives in the shared libraries, not the engine.

## Graceful degradation

Every check declares required inputs. Runs when inputs exist, otherwise reports Not assessed plus what unlocks it. Output always includes a coverage matrix: assessed / partial / not assessed. The not-assessed rows are the upsell path from prospect scan to engagement. Share decision = filtering the internal result.

## Pipeline

| Stage | What happens | Auto / human |
|---|---|---|
| A. Collect | Interactive intake, discovery crawl, guided capture runs, client exports | Intake and crawl auto; captures human with app prompts; manual runs (agent-driven browser or operator) backfill routes like purchase when needed |
| B. Tidy and validate | Parse every artifact, normalize names, build manifest. HAR checks: one consent transition, right region, enough post-choice page loads. Human click-to-approve per artifact. Evidence locked before analysis | Auto checks, human confirms |
| C. First-pass analysis | Three-way comparison per module, auto-classification into candidate findings | Auto |
| D. Findings review | Accept, reword, downgrade, kill. Judgment stays human | Human |
| E. Render | Internal view and client view from one JSON | Auto |

No analysis on unlocked evidence. No client output without D sign-off.

## Discovery crawl

Extends sunny-crawler. Steps:
1. Stack fingerprint: platform, tag managers, CMP, commerce present, site type
2. Crawl-determined page set: engine proposes pages from sitemap and nav using general defaults as seed (landing, listing, detail, cart, checkout entry, content page; non-commerce: landing, key conversion page, content page), operator confirms
3. Vendor inventory per page with source attribution (tag manager, hardcode, embed, platform pixel layer)
4. Consent control enumeration: every banner button and preferences widget found becomes its own route

## Routes

Per region (standard set US, EU, CA; others on request):
- Baseline no interaction
- Accept
- One route per decline control found (partial vs full paths never merge)
- Browse plus add-to-cart (or key conversion) after each choice
- Purchase when client provides test payment; manual runs backfill when needed
- Return visit
- CMP-blocked (fail-open), only when a CMP is detected

Capture rules baked into prompts: one consent action per session, never pogo-stick, fresh profile per run, exact button text recorded, consent state read at every step, minimum two page loads after any choice, Chrome only, HAR named {region}_{route}_{n} at export.

## Runbook app

Single-file HTML, JSON-driven. In v1 it contains:
- Interactive intake: standard checklist of required answers, adapts follow-ups to responses
- Route checklists with pre-run gates, action prompts, verification prompts, capture prompts
- Drop-zone file intake with in-browser HAR parsing and immediate validation verdicts
- Evidence manifest and lock control
- Grows into the internal report shell

## Shared libraries

- Vendor pattern registry: one JSON across all engagements, grows each engagement. Seeded from the Gaia 14 plus majors. Covers the long tail request-inspector extensions miss (Klaviyo, TripleWhale, Octane, Rakuten class)
- CMP rules: detection for anything; deep behavior rules for Consentmo, OneTrust, Cookiebot; generic otherwise
- Event taxonomies: ecom funnel, lead gen, content

## Findings

Status vocabulary: Issue, Limitation, Working, Not assessed. No severity scores. Fixes ordered, findings unranked. Format per finding: headline, what happens, fix. Client language rules: no legal determinations, observational tone, no tooling or automation references in client-facing output.

## Deliverables

- Prospect: teaser scorecard, single printable HTML page, coverage matrix visible, observational language only
- Engagement: interactive HTML report (primary), docx export for counsel-facing copies
- Internal: full view with provenance, timings, notes, re-run history

## Evidence storage

Standardized folder schema plus manifest JSON per engagement, zipped at lock. Long-term location operator's choice.

## Build order (backwards from first outreach)

1. Analyzer core plus vendor registry. HAR parsing, source attribution, consent-state timeline. Fixtures: Gaia captures
2. Discovery crawl plus stack fingerprint plus crawl-proposed page set
3. Coverage matrix plus teaser scorecard render
4. Runbook app with interactive intake
5. Module analyzers: consent deep, inventory, events, params, parity differ, UTM
6. Report shells internal and client

Gate to first outreach: items 1 through 3. Items 4 through 6 finish during or after first engagement; operator is the fallback runbook.

## Division of labor

Maximize agent-side work where quality holds: crawl, parsing, validation checks, classification, rendering, manifest upkeep, fixture testing. Human gates are fixed: capture actions in real browsers with real region exit points, artifact approval at B, findings judgment at D, share decision on prospect scans.

## Locked decisions log

Six modules. Even breadth, no adapters. Interactive intake in v1, hybrid checklist-plus-adaptive. Two human gates (B, D). HTML app runbook. Client CSVs for parity. Crawl plus GA4 CSV for UTM. Fresh prospect pilot, debuts with outreach. Prospect scan runs with missing components, flags what is excluded. Unbranded. Chrome only. US/EU/CA standard. Statuses: Issue, Limitation, Working, Not assessed. Teaser stays observational, never accusatory.
