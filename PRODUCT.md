# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users
Primary: judges at a hackathon demo table (super{set}, "Making Agents Reliable in the Enterprise", Privacy track, Dec 4 2026). They look at it on a laptop for two to three minutes, often while someone else drives, and ask "how does it work?" and "would a company use this?".
Secondary: attendees who scan a QR code and try it on a phone for a minute or two; a company's ops, security or privacy lead deciding afterwards whether to pilot it.

## Product Purpose
Customs is the checkpoint every AI agent action passes through before it reaches the real world (an email, a refund, a vendor payment, a CRM or warehouse write, a public post, a read of someone's personal data), plus a read-back after it runs. Success in the first minute: the visitor has watched an agent's action get stopped, with the real reason, in seconds.

## Positioning
Rulings come from deterministic inspectors run in parallel (strictest wins, fails closed), with a model judge only as a second opinion that can never hold an action up. Every ruling lands in a hash-chained, tamper-evident record that holds no personal data, so people can be erased without breaking it. The privacy record (GDPR Art. 30) and per-agent risk are written from the rules themselves.

## Operating Context
A live service on a free Render instance with Supabase Postgres. Visitors get a private sandbox workspace; there is a shared demo, an eight-week fictional sample company (Halden), and one prepared workspace per judge with its own tour. Five agents: sales (cold outreach), support (refunds, account changes), payables (invoices, vendor bank changes), content (public posts), operations (warehouse writes). Each can be made to slip on purpose (faults) to show what Customs catches. A person reviews held actions (two-person approval for big money). Rules are YAML, versioned, replayed against 310 cases before saving (about 24 s on the free instance).

## Capabilities and Constraints
- Nine checks, each a letter: C claims, R recipient, P policy/consent, I planted instructions, D sensitive data, Q data contracts, M money, A approvals, U public content.
- Read-backs after actions run; rollback through Customs; watch-only (shadow) mode; replies read as evidence; privacy requests with legal deadlines; erasure with a sweep; purpose-scoped reads; audit export; MCP and REST APIs; SDKs.
- All companies and people in the demo are fictional; simulated failures must be named as simulated.
- Free tiers only. The owner workspace id is a secret.
- Every existing feature must stay reachable after a redesign; nothing visual from the current app is binding.

## Brand Commitments
Name: Customs. The checkpoint/inspection idea is the product's own vocabulary (rulings: cleared, sent back, held, denied). Voice: plain, specific, no hype. Nothing visual is binding, including the current paper-and-stamp look.

## Evidence on Hand
Real counts from the sample workspace's record (`GET /v1/value?ws=sample`); red-team report `evals/redteam/REPORT.md` (95/95 main set, held-out set, misses published); golden evals 310/310; load numbers `docs/RELIABILITY.md`; demo video `docs/customs-demo.mp4`. No customers, testimonials or pilots exist: never imply any.

## Product Principles
1. The first thing a visitor sees is an agent being stopped, live, not a description of it.
2. Every ruling shows its reason and its source; nothing is a black box.
3. Fewer places to look: anything a judge needs in three minutes is one step away.
4. Say plainly what is simulated.
5. Fail closed, in the product and in the interface: an error never looks like success.

## Accessibility & Inclusion
WCAG 2.1 AA: keyboard reachable, visible focus, reduced motion respected, ruling meaning never carried by color alone.
