# 0012. NAT instance instead of a gateway, replaced instead of patched

- **Status:** Accepted
- **Date:** 2026-12-29

## Context

The Lambda functions run in private subnets and need a way out for LLM APIs and sources. The NAT gateway was the
largest fixed cost (about 39 USD/month) for a few calls per week. A NAT instance costs about 4 USD/month, but its
operating system, updates and monitoring are our job, not AWS's.

## Decision

A single t4g.nano does the job. It is never patched in place. Once per quarter, and at once after a critical
security bulletin, the workflow `nat-instance.yml` starts a second instance from the newest Amazon Linux image,
moves the route, tests, and terminates the old one last. A failed test moves the route back.
The workflow uses its own role, which can manage only instances with the name of the NAT instance.

Two alarms watch it: one reboots it when the operating system hangs; the other fires when the daily outbound check
of `ai-platform-rag-demo` fails. Both send a mail without needing the NAT instance.

## Consequences

- About 34 USD/month less at list prices, not yet confirmed by a bill.
- No failover: while the instance is down, the functions reach the database but not the internet. Acceptable for
  weekly pipelines and a demo, not for a system with availability commitments.
- Open outbound connections break at the switch, so a replacement runs outside the pipeline times.
- A new T4g has no CPU credits. In standard mode the setup was throttled to 5 % CPU and timed out in the first real
  run, which went back to the old instance as designed. In unlimited mode a replacement takes about 2 minutes.
- A replacement is started by a person. Somebody has to read the security bulletins; nothing in AWS does it for us.
