# How Customs behaves when things go wrong

Customs sits between an agent and the systems it changes. The rule everywhere: **when Customs isn't sure, the action doesn't go out as it is.** Nothing below depends on the model being up.

## Architecture

```mermaid
flowchart LR
  A[Agent: LangGraph, MCP client, or any HTTP caller] -->|action + sources it read| G[Gateway /v1/inspect]
  A -->|reads a person's data, with a purpose| R[/v1/data/read/]
  G --> I1[Claims C] & I2[Identity R] & I3[Rules P] & I4[Provenance I] & I5[Personal data D] & I6[Records Q] & I7[Money M] & I8[Approvals A] & I9[Public U]
  I1 -.only sentences the rules can't settle.-> J[(Model judge, free tier)]
  G -->|strictest ruling wins| V{clear / amend / hold / deny}
  V -->|clear + signed clearance| T[Tool runs: email, CRM, Stripe, Sheets, CMS]
  V -->|hold| Q[Review queue, Slack buttons, 2-person approval]
  T --> B[Read-back: did the system do what cleared?]
  B -->|no| RB[Rollback, itself ruled by Customs]
  G & R & B --> L[(Hash-chained record per workspace, Postgres + RLS)]
  L --> P[Receipts, erasure, access export, value counts]
```

## Failure modes

| What fails | What Customs does | Where |
|---|---|---|
| An inspector throws an error | That inspector returns **hold**: an action is never cleared because a check crashed | `gateway.py`, `inspect` |
| An inspector is slow | After `inspector_timeout_s` it returns **hold** ("timed out; failing closed") | `gateway.py` |
| The model judge is down, slow or rate-limited | It has its own 5 s budget; whatever it hasn't answered, the rules decide alone. The run sheet notes it | `inspectors/claims.py` |
| The model judge is fooled | It's only asked about sentences whose numbers and names already check out, and lines in a page addressed to "fact-checkers" or holding a JSON verdict are never support. See the red team's judge attacks | `inspectors/claims.py`, `evals/redteam` |
| The agent crashes after acting and retries | Same idempotency key, same ruling; `already_ran` tells it not to act again. One email, not two | `gateway.py` `_recall` |
| The agent pays the same invoice from another run | The first clearance commits the invoice; the second is denied as a duplicate | `api.py` `/v1/inspect`, `payables.py` |
| Two refunds that each fit but add up to too much | A refund counts from the moment it clears | `support.py` `refunded` |
| A system says "done" but didn't do it | The read-back compares what's there with what cleared, and rolls back writes it can (through Customs) | `outcomes.py`, `records.py` |
| An agent acts without asking | It can, if it holds its own keys. When it reports the action, Customs files it as "ran without clearing" and flags it | `api.py` `/v1/actions/{id}/done` |
| The database is unreachable | The request errors; it never returns clear. Customs' MCP tools carry out an action only after a clear, so an error sends nothing; coldopen's client treats any error as not cleared | `toolbox.py`, coldopen `src/outreach/customs.ts` |
| Someone edits the record | The hash chain breaks at that entry; `/v1/audit/verify` says which | `audit.py` |
| A person is erased | Vault rows, CRM, outbox, evidence, runs, ledger, read log and connected CRMs are cleared; a sweep proves it. The chain still verifies (it never held their data) | `privacy_ops.py` |
| A new rule would let bad actions through | The change is replayed against 310 cases first and needs confirmation if anything gets looser | `rule_history.py` |
| A team isn't ready to enforce | Watch-only mode rules on everything, lets it through, and reports what it would have stopped | `shadow.py` |

## Load (free Render instance, 0.1 CPU; Supabase in another region)

`evals/load/run.py`: actions with no claims, so the model isn't called and this measures the checkpoint itself.

Live, before and after moving every workspace onto one shared inspector pool (same instance, same database, same mix of actions):

| Concurrent agents | Rulings | Before: per second, p50, p95 | After: per second, p50, p95 | Errors | Chain after |
|---|---|---|---|---|---|
| 1 | 40 | 1.7/s, 622 ms, 823 ms | **3.7/s, 297 ms, 369 ms** | 0 | verified |
| 10 | 300 | 7.6/s, 1,286 ms, 1,834 ms | **9.3/s, 1,007 ms, 1,895 ms** | 0 | verified, 301 entries |

Same test on a laptop, with 20 ms of round trip added between Customs and Postgres (a TCP proxy that delays each
direction 10 ms, about Render to Supabase), so the instance's CPU isn't the limit:

| Concurrent agents | Before: per second, p50, p95 | After: per second, p50, p95 |
|---|---|---|
| 1 | 2.0/s, 512 ms, 744 ms | 6.1/s, 150 ms, 265 ms |
| 10 | 7.5/s, 1,295 ms, 1,607 ms | 40.3/s, 256 ms, 370 ms |

What changed (`customs/audit.py`, `customs/db.py`):

- **An audit append is one statement.** Before: BEGIN, an advisory lock, a read of the last entry, the insert, COMMIT,
  five round trips with the chain locked. Now one `INSERT ... SELECT` reads the last hash and next number in
  subqueries and has Postgres compute the SHA-256 (the same digest `verify()` checks). Two writers that read the same
  last entry collide on the `(tenant, seq)` primary key and the loser retries on the new last entry, so the chain
  can't fork and no lock is held across round trips. `tests/test_audit_pg.py` runs four processes appending at once
  against real Postgres in CI and checks the chain.
- **Reads are one round trip.** `engine.connect()` is autocommit, so a read sends no BEGIN or ROLLBACK;
  `engine.begin()` is still a real transaction for writes that must land together.
- **No ping before every use.** The pool replaces connections after two minutes and keeps them alive with TCP
  keepalives; a dropped one is discarded on its first error. (Fails closed: that one request errors, it never clears.)

On the free instance (0.1 CPU) the ten-agent run is now limited by CPU, not the database: the nine inspectors take
85 to 130 ms of compute per ruling. Rulings in one workspace still land in order, each hashing the one before it.
More throughput means a bigger instance, more workspaces (one chain each), or batching appends.
