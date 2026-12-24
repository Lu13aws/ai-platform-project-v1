# 0010. AI Chat reads dated facts from the pipeline tables

- **Status:** Accepted
- **Date:** 2026-12-24

## Context

The AI Chat searched only the indexed text. In a test with ten questions on 2026-12-24, six answers were
outdated or empty. "Latest report" returned 9 November instead of 21 December, because weekly reports look
alike to a similarity search. "Which technologies are on Adopt" and "what does Claude Opus cost" found
nothing, although `radar_entries` and `token_price_snapshots` hold the answers.

## Decision

The call that translated the question into a search query now returns a small plan: source (news, radar,
prices, regulatory, documents), names, start date, category. For the first four sources, fixed queries read
dated rows from the pipeline tables. Documents, and questions without matching rows, use the vector search.
The model never writes SQL; unusable plans fall back to the document search.

The AI Chat uses `gpt-6-luna`: OpenAI shuts down `gpt-4o-mini` on 2027-01-14 and names it as the replacement.

## Consequences

- Still single-pass ([0002](0002-standard-rag-until-phase-7.md)) with two LLM calls per question, as before.
- Answers carry dates, and the newest data counts as soon as a pipeline has run.
- Rows read from tables have no similarity score; the API returns `score: null` for them.
- The choice of source depends on the model. A wrong choice gives a worse answer, never access to other data:
  the tables read here hold public information only.
