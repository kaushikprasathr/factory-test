---
id: {{YYYY-MM-DD-short-name, same as the file name}}
title: {{one line}}
version: 1
status: ready
author: {{GitHub login of the founder}}
builds_on: [{{only features this one needs in order to work (their docs/features IDs), or none}}]
modules: [{{the areas of the app this touches, e.g. base, identity}}]
---

# {{title}}

<!-- Every section is required.
     If a section is unaffected, say so explicitly, e.g. "No change: same as docs/knowledge/architecture.md".
     Replace every {{...}} placeholder. CI (scripts/check_briefs.py) rejects missing sections or placeholders. -->

## Product intent
{{What this adds and why. What success looks like for the user.}}

## Users & roles
{{Who is affected, and exactly which roles may do what. Say so if an endpoint is public.}}

## Modules
{{Which modules this touches and how. Must match `modules` above.}}

## Requirements
{{Exact behaviour, with concrete examples of input -> result. For a screen: what it shows while loading, when empty, and when something fails.}}

## Tenancy & data
{{New or changed tables, and which tenant owns each row. What is stored or logged, for how long, and where.}}

## Security
{{Controls, what must never be logged or returned, audit needs.}}

## Non-functional requirements
{{Latency, scale, cost limits. "No change" is fine if none.}}

## Stack
{{Default: unchanged, see AGENTS.md. Any new library or service needs a decision record.}}

## Acceptance criteria
<!-- Each line: - **AC-n**: a testable "done" statement. Tests carry the number, so criteria trace to tests. -->
- **AC-1**: {{testable statement}}

## Out of scope
{{Explicit non-goals.}}

## Assumptions
{{Labelled assumptions made while writing the brief, each with why. "None." if none.}}

## Open questions
None.
