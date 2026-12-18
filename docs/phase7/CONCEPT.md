# Phase 7 Concept: Intelligence Layer

- **Status:** Draft, 2026-10-27; decisions added 2026-11-19 (section 7)
- **Earliest start:** December 2026
- **Related:** [Vision and Scope](../VISION.md), [ADR 0002](../adr/0002-standard-rag-until-phase-7.md), roadmap in [`CLAUDE.md`](../../CLAUDE.md)

Phases 1 to 6 collect and classify. Phase 7 connects signals across the three domains
(technology, competitors, regulation) into patterns, and every pattern must cite the records behind it.
This document fixes what "done" means before any code is written.

## 1. Users and questions

There is one real user (the owner) and one audience (portfolio visitors looking at the output).
The questions Phase 7 must answer:

1. What changed this month across all three radars, and which changes are related?
2. Which vendors show signals in more than one domain at the same time?
3. What should I watch next month, and why?

## 2. User stories

**US-1 Monthly synthesis.**
As the owner, I want a monthly summary of cross-domain patterns, so that I do not have to read three reports and connect them myself.
- Runs once a month after all three pipelines have completed for that month.
- Each pattern links at least two signals from at least two domains, or it is not a cross-domain pattern.
- Each pattern stores the IDs of the signals it cites; a pattern with no citations is rejected, not stored.
- Output is stored in the database and indexed into the vector store with its own `app_name`.

**US-2 Traceable citations.**
As a reader, I want to click from an insight to the signal that supports it, so that I can check the claim.
- Every cited signal resolves to a database record with date, domain, short text and, where available, the source URL.
- Citations stay readable after the source signal expires (see section 3, retention).
- A validation step checks that every cited ID exists and belongs to the month in question before the output is saved.

**US-3 "What changed this month?"**
As the owner, I want to ask in the AI chat what changed this month and get a grounded answer, so that I can catch up in two minutes.
- The answer cites synthesis outputs and the underlying signals.
- If there is not enough data for the month, the answer says so instead of filling the gap.

**US-4 "What should I watch?"**
As the owner, I want to ask open questions about next month and get an answer with reasons, so that I can decide what to follow up.
- Retrieval may use more than one pass (query rewriting, a relevance check), capped at 3 iterations per question.
- The answer is labelled as AI-generated from limited public data.
- Cost per question is logged; the public daily cap ([ADR 0009](../adr/0009-public-llm-daily-cap.md)) applies if the endpoint is public.

**US-5 Executive brief.**
As the owner, I want a monthly HTML brief by email, so that I get the result without opening the platform.
- Contains at least three cross-domain insights, each with citations.
- Stored in S3 under a stable `latest.html` plus a dated copy; notification through SNS.
- Not regenerated if the synthesis output for the month has not changed (content hash).

**US-6 Honest empty months.**
As a reader, I want the brief to say "no cross-domain pattern found" in a quiet month, so that I can trust the months where it does find one.
- The SynthesisAgent may return zero patterns; that is a valid result, not an error.

## 3. Data readiness (check before building)

A look at the current schema shows gaps that should be closed now, because history cannot be collected retroactively.

| Need | Current state | Gap | Proposal |
|---|---|---|---|
| Radar movement history | `radar_entries` keeps only `category` and `previous_category`; each weekly run overwrites the snapshot | Movement over six months is not queryable from the database. It can only be reconstructed from `radar_signals` or from the JSON reports in S3 | Done: `radar_entry_history` (one row per entry per run), written by the radar pipeline after change detection; past runs rebuilt from the S3 report JSONs with the `backfill_history` action. Retained 24 months |
| Common entity key | Radar uses `vendor`, competitor radar uses `company_name`, regulatory changes have no company at all | Cross-domain joins on vendor names are fragile ("Microsoft" vs "Microsoft Fabric") | A small `entities` mapping table (canonical name + aliases); regulatory changes are linked by topic (AI, Privacy, ...) rather than by company |
| Citations that outlive the source | `competitor_signals` expire after 365 days, `raw_articles` after 30 days | A synthesis from month 1 would cite deleted rows by month 13 | Store a frozen snapshot of each cited signal (domain, ID, date, text, URL) inside the synthesis record |
| Volume threshold | Target is about 200 competitor signals and 100 radar entries with movement history | Actual counts not checked yet | Run a count query in November; if below target, start with US-1 and US-2 only |

## 4. Sequencing

| Step | Content | When |
|---|---|---|
| 0 | Data readiness: history table (done), entity mapping, signal counts | November 2026 |
| 1 | SynthesisAgent with citation validation (US-1, US-2, US-6) | December 2026 |
| 2 | ExecutiveReportAgent (US-5) | after two months of synthesis output |
| 3 | StrategicAdvisorAgent (US-3, US-4) and the first Agentic RAG patterns | after step 2 |

Each step becomes a GitHub milestone with one issue per user story.

## 5. Cost budget

| Component | Expected LLM calls | Limit |
|---|---|---|
| SynthesisAgent | 1 to 3 per month | hard cap 5 per run |
| ExecutiveReportAgent | 1 per month | skipped if the synthesis hash is unchanged |
| StrategicAdvisorAgent | up to 3 per question | iteration cap 3, daily cap applies |

Expected additional LLM cost: well under 1 USD/month at current volumes. No new always-on infrastructure;
the agents run on the existing shared Lambda image ([ADR 0004](../adr/0004-lambda-eventbridge-shared-image.md)).

## 6. Out of scope

- Recommendations or decisions. The output describes patterns; the reader decides.
- New data sources. Phase 7 works on what the three radars already collect.
- Consulting features (BA agent, proposal generator).

## 7. Decisions (2026-11-19)

Based on a data check on 2026-11-19 (1504 competitor signals, 412 radar signals, 4314 rows of radar
history, 10 regulatory changes, mostly minor OWASP page edits):

| Topic | Decision | Reason |
|---|---|---|
| Domains | Start with Technology Radar and Competitor Radar; the Regulatory Radar joins later | Volume and history are met for the two radars; regulatory data is too thin and has no company link |
| Overlap | Only AWS and Anthropic appear in both radars today (Databricks, the largest radar vendor, is not a tracked competitor) | Known limit of version 1; more radar sources for the other competitors would widen it |
| Entity key | Fixed alias table in code (`aiplatform/agents/synthesis_entities.py`), no LLM | AWS alone appears under four vendor spellings in the radar |
| Noise | Radar moves count only if they hold for two runs; competitor signals "pricing page updated" are left out | Radar categories oscillate for some entries; those pricing signals carry no price |
| Display | Public page `/intelligence` on the portfolio website, reading `synthesis/reports/latest.json` | The platform UI is behind a login with self-registration closed |
| Contract | [REPORT_SCHEMA.md](REPORT_SCHEMA.md) with an example JSON | Both repositories build against the same file |
| Verification | 1. deterministic rules (cited IDs exist, period, company, both domains); 2. a verifier agent on a different LLM provider than the generator; 3. the owner approves every report for the first 2 to 3 months, then only insights that fail 1 or 2 | An LLM checking an LLM catches many errors but not all; manual approval first measures whether the verifier agrees with the owner |
| Executive brief | US-5's "at least three insights" is dropped for now; an empty month is valid (US-6) | Two domains with two overlapping companies will often find fewer than three patterns |

Before the agent is built, `scripts/synthesis_backtest.py` replays the existing S3 reports and counts,
per month, the companies with signals in both radars. If that number stays near zero, the agent waits.

**Backtest result (2026-11-19, 36 radar and 32 competitor reports, June to November 2026):**

- AWS and Anthropic have signals in both radars every month, so "both radars active" is always true
  and says nothing on its own. Google, Microsoft and Mistral AI never appear in the technology radar;
  OpenAI twice.
- The technology radar reads only three sources (AWS news, Anthropic news, Databricks blog), and the
  competitor radar reads the same Anthropic news page. Most matches are the same announcement counted
  twice ("Anthropic launched X" and "radar added X"), not two independent observations.
- Confirmed category moves of tracked companies: 8 in five months, and 6 of them are reversals of an
  earlier move (Claude Trial→Adopt→Trial, Fable 5 Trial→Assess→Trial, AWS Builder Center
  Trial→Adopt→Trial). They reflect week-to-week LLM classification, not a change in the market.

Conclusion: with the current sources a two-domain SynthesisAgent would mostly restate vendor
announcements. It becomes meaningful once the technology radar has sources that do not come from the
vendors themselves, and once its categories are stable enough that a move means something.

## 7b. Decisions and first results (2026-12-17)

Re-check after four weekly runs with the new radar sources: 7 sources, 713 radar signals, 559 entries;
Google, OpenAI and Microsoft now appear in both radars (5 companies instead of 2). No category moved
since the fix: 471 of 559 entries hold a single signal, so the radar mostly records one-off news.

| Topic | Decision |
|---|---|
| Pattern (question 1) | Option A: same company, same month, both radars, same product or technology (or one depends on the other). A shared family name ("Claude", "Gemini") is not enough |
| Data first | Radar names normalized (`aiplatform/agents/radar_normalize.py`): one vendor spelling, spelling variants join one entry, generic names ("Artificial Intelligence", "IPO") are not entries. Existing entries are cleaned up with the radar action `normalize_entries` |
| Step 2 | Monthly signal digest without LLM (`synthesis_digest.py`), internal: `synthesis/digest/` |
| Step 3 | SynthesisAgent (`synthesis_agent.py`) writes drafts only (`synthesis/drafts/`); nothing public until the go/no-go below |
| Same news twice | Rules reject a connection when both radars cite the same source domain, when the records share no distinctive topic word, or when the generator itself flags one announcement |
| Go/no-go (Feb 2027) | Publish `/intelligence` only if at least 2 insights per month pass the rules, the verifier and the owner, and are more than one announcement counted twice. Otherwise keep the digest and invest in radar sources |

Local preview on the report JSONs (`scripts/synthesis_preview.py`, run before an Anthropic key was
configured, so gpt-4o stood in for the verifier): November 2026 one insight passed of five proposed
(Gemini 4 Hydrogen); December 2026 none of six. The rules stopped unrelated pairs (a model launch next to
a funding report), a reference the generator invented, and pairs linked only by a product family name.
These numbers predate the production verifier (7c) and are not comparable with later runs.

## 7c. Production setup (2026-12-17)

| Topic | State |
|---|---|
| Lambda | `ai-platform-synthesis-pipeline`, 2nd of every month 09:00 UTC, for the previous month; drafts only (`synthesis/drafts/`) |
| Generator | `LLM_PROVIDER` (OpenAI `gpt-4o-mini`), one call |
| Verifier | Anthropic `claude-sonnet-5-5` (always the provider the generator does not use), one call; chosen over Haiku as the stricter checker, cost a few cents per month |
| Limits | At most 5 LLM calls per run (2 used), timeout 300 s |
| Failure handling | If the verifier is unavailable or fails, every insight is withheld and the run mail says so; nothing passes unchecked |
| Monitoring | SNS mail after every run and on handler failure; CloudWatch alarm for unhandled errors, timeouts and out-of-memory |

First Lambda test runs for November 2026 (no upload): the rules withheld all six drafts, so the
verifier was not called; the generator phrases its drafts differently on each run, so how many reach the
verifier varies. Checked directly, the Sonnet 5.5 verifier rejected an invented claim (price cut after a
fine, in neither record) and a weak link (records sharing only the name "Gemini"), each with a correct
reason. The first scheduled run is on 2027-01-02 for December 2026.

Lesson from the setup: the Anthropic provider sent `temperature`, which Sonnet 5.5 rejects; the first
production attempt therefore withheld everything. Fixed by not sending sampling parameters to Anthropic
and reading all text blocks of the answer (a thinking block can come first).

## 8. Open questions

1. (Decided 2026-12-17, option A, see 7b.) What exactly counts as a pattern: same vendor in two domains within one month, or also topic-level links (for example a pricing move plus a new AI Act obligation)?
2. Should synthesis outputs be visible on the public platform, or only to logged-in users?
3. Does the backfill of radar history from S3 cover enough weeks? Radar reports are kept 24 months, so every weekly run since Phase 2 should be recoverable; the `backfill_history` dry run reports the first and last date.
