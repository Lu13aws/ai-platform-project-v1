# 0011. Monitoring as a page of the platform

- **Status:** Accepted
- **Date:** 2026-12-26

## Context

The dashboard counts documents and signals. It does not show whether the chats answer well, what they cost,
or which models are about to be shut down. A BI tool such as Apache Superset would need a permanently running
server with its own metadata database, for a handful of figures.

## Decision

Each chat request leaves one row of technical values in `chat_request_metrics`. `GET /kp/monitoring` turns the
rows into key figures with a traffic light, and the platform UI shows them. Facts that no table can deliver
(model per function, shutdown dates, list prices, last test, open points) are kept in
`apps/knowledge_platform/services/governance.py`, so every change is reviewed and dated in Git.

## Consequences

- No additional infrastructure and no fixed cost.
- The register is maintained by hand: after switching a model or running the test questions, update it and deploy
  `ai-platform-rag-demo`. A test fails if a model in use is missing from it.
- Fewer than 20 requests give a value without a traffic light.
- Costs are estimates from list prices and cover the two chats and the Consulting Accelerator, not the pipelines
  or embeddings.
- The Consulting Accelerator (own repository, same database) writes one row per model call with
  `app = "consulting"` and the step in `source`. The page shows it in its own section without traffic lights: its
  calls have no hits or citations and would distort the figures of the chats. A second monitoring page would have
  duplicated prices, models and limits.
- Requests stopped by the daily limit or by a Lambda timeout leave no row and are not counted.
- Worth revisiting if figures need free exploration or several people build their own reports.
