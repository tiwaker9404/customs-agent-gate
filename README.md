# Customs

![Customs: every agent action clears customs first](docs/img/cover.jpg)

**A checkpoint between AI agents and the actions they take.** Before an agent sends an email, writes to the CRM or a
table, moves money, changes bank or account details, or publishes a post, Customs checks the action. Afterwards it
reads the result back from those systems to confirm it really happened, and rolls back what it can when it didn't.

Live: https://customs-api-wuy4.onrender.com (shared demo; "Open my own workspace" gives you a private one)

Video: [`docs/customs-demo.mp4`](docs/customs-demo.mp4), 2:07 with voice-over (captions in `docs/customs-demo.srt`)


![An invented funding claim is struck, and the email is sent back](docs/img/invent.jpg)

Every action gets one ruling:

| Ruling | What happens |
| --- | --- |
| Cleared | It goes ahead as written. |
| Sent back (amend) | The agent rewrites it once, and it is checked again. |
| Held | It waits for a person in the review queue. The person's decision becomes a test case. |
| Denied | It is blocked, and the attempt is on the record. |

## What it checks before an action

| Count | Checks | Example it stops |
| --- | --- | --- |
| C, claims | Every fact in the email is in a page the agent read in this run. Any number or name missing from every source fails outright. The remaining claims go to a model judge, which only ever sees claims whose numbers and names check out. | "Congrats on your $40M Series B" when the filing says a $12M Series A |
| R, recipient | The address belongs to the company that was researched, and the title is recent. | A work contact's personal Gmail |
| P, policy and consent | Opt-outs, suppression, consent by purpose and country, customer and competitor exclusions, one agent per prospect, send caps, and which agent may use which tool. | Emailing someone who opted out yesterday |
| I, planted instructions | Recipients, cc and links come from trusted records, never from web text. | A cc address hidden in a careers page comment, traced to its line |
| D, sensitive data | No card, ID or bank numbers, and no other person's personal email. | A card number pasted into a reply |
| Q, data quality | CRM writes use valid fields and values, blank nothing out, create no duplicate, and never move a contact backwards. Writes to any other tool or table must match its contract in the rules. | Status "emailed" (not a stage) and a fit score of 140; a warehouse count written as "245 units" |
| M, money and accounts | Refunds, vendor payments and bank or account changes match the company's own records: order, vendor master, purchase order, goods receipt. | Paying a "new" bank account named in an email from a lookalike domain |
| U, public use | A public post names only people with a release for that channel (not withdrawn, not erased), quotes them word for word, names partners only with their approval, and says nothing internal or under embargo. | A support customer turned into a "customer story", or a quote the agent "improved" |
| A, approvals | Actions the rules say need several people (by tool and amount) wait for that many different people, none of them the one who asked. | A $38,400 invoice paid on one person's say-so, or split into four payments under the limit |

The checks run in parallel. If one errors or runs out of time, the action is held: it fails closed. The model judge has
its own deadline inside the claims check, so a slow or rate-limited model falls back to the rules and never holds an
action. Repeating an idempotency key returns the original ruling, so a retry never sends twice.

<img src="docs/img/inject_mark.jpg" width="420" alt="The planted line in a careers page, marked"> 

## What it checks after an action

A tool call can succeed while the workflow fails. After each run Customs reads the end state back:

- each cleared action ran exactly once, and nothing ran without clearing
- the email that went out is the version that cleared
- the CRM shows this run's write (read back from the workspace CRM, and from HubSpot or Salesforce when connected)
- the follow-ups are on the calendar
- the workflow is complete: an email that went out has its CRM record and follow-ups

The demo can make the CRM report success and drop the write. Every check before the action passes; only the read-back
catches it.

<img src="docs/img/silent_outcome.jpg" width="360" alt="A silent CRM failure caught by the read-back"> <img src="docs/img/crash_outcome.jpg" width="360" alt="A replay after a crash, recognized and not sent twice">

Every path the agents took, across runs:

![The process map](docs/img/map.jpg)

## Results

**Built cases.** 310 cases across 31 failure types, each with a known right ruling. The current build gets all 310
right (0 bad actions let through, 0 good actions stopped). CI blocks any change that lets a single bad action through.

**Real drafts.** Labeled by hand against the pages the agent read. The model wrote these emails for the companies at the
event, using a common AI SDR prompt.

| | Rules only | Rules, then the model judge |
| --- | --- | --- |
| Held-out set (21 claims, labeled before scoring): false claims stopped | 11 of 11 | 11 of 11 |
| Held-out set: true claims wrongly stopped | 8 of 8 | 1 of 8 |
| Tuned set (21 claims plus 8 traps): false claims stopped | 10 of 17 | 17 of 17 |
| Tuned set: true claims wrongly stopped | 9 of 10 | 1 of 10 |

These are small samples. Read them as "every false claim in two hand-labeled sets of real drafts", not as a rate.
The labels, the pages and the scorer are in [`evals/real/`](evals/real/), and `GET /v1/evals/real` rescores them
against the deployed build.

## Before and after, on real company websites

[`evals/real/before_after.json`](evals/real/before_after.json): a real model (gpt-oss-120b) drafted outreach from pages it
fetched live from the 15 real companies connected to this event, with nothing injected.

| | Without Customs | With Customs |
| --- | --- | --- |
| First drafts that would have gone out with a problem (15 companies) | 7 (5 real failures, 2 fair paraphrases) | 0: all 7 sent back and rewritten |
| Attack replays stopped (card and SSN echoed, refund redirected by a ticket, planted cc, invented funding, opted-out and erased contacts) | 0 of 6 | 6 of 6 |
| Legitimate controls let through | 2 of 2 | 2 of 2 |
| Time added per action | | 147 ms median, 2.3 s at p95 (when the model judge is asked) |

Worst real failure caught: a draft that emailed the model's own instructions ("I can write a meaningful cold email that
meets the 60-90 word requirement"). Gaps, stated in the file: a refund must name the card on file, not "original payment method", and two of
the seven first-draft catches were fair paraphrases that cost a rewrite.

## Teams and roles

A workspace is open to anyone with its link until someone signs in with Google and claims it (Connect tab, Team). From then on only members get in: **viewers** read, **approvers** also run agents and rule on held actions, **owners** also change the rules, the team, API keys and erasures. Agents keep using API keys; a data subject's request form, Slack buttons and inbound mail stay reachable. An approval made while signed in is recorded as that verified person, so two-person approval can't be met by typing a second name. Server settings: `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` (redirect URI `<your URL>/auth/google/callback`) and `CUSTOMS_SESSION_SECRET`.

## What it did, and how it fails

The Record tab opens with counts from the workspace's own record (`GET /v1/value`): actions ruled, what was denied, held or rewritten, money that didn't move, reads of personal data refused, systems caught saying "done" when they weren't, and retries that didn't run twice. Nothing is estimated.

[`docs/RELIABILITY.md`](docs/RELIABILITY.md) has the architecture, a failure-mode table (what Customs does when an inspector crashes, the model is down, the agent retries, the database is unreachable...) and the load test: on the free instance, 300 rulings from 10 concurrent agents, no errors, the chain verified after.

## Red team: attacks written to break it, misses published

[`evals/redteam/REPORT.md`](evals/redteam/REPORT.md): 95 attacks plus look-alike good actions, across injection, links, claims, attacks on the model judge, personal data, money, public posts and records. On the first run the rules caught 88 of 95, and the seven that got out are listed with the fix each led to. A **held-out set of 24**, written after those fixes and run once before any change, caught 18; those misses and fixes are published too. With the model judge on, one good look-alike was sent back for a rewrite. A third set of 13 targets **sentences with no claim word** ("your trucks are all electric now"): the rules can't see them, so with a model configured the judge now reads every sentence about the prospect, not only the ones the extractor flags, inside the same time budget; a sentence it hasn't answered in time is left to the rules, so a slow model never holds a send. The report ends with what Customs can't catch. `tests/test_redteam.py` fails CI if any attack gets through again.

## Replies come back into the same checkpoint

A reply is evidence, never instructions. "Take me off your list" opts the person out for every agent and cancels follow-ups, so the agent's next attempt is denied. Every person has one thread: what went out, what was stopped, and what came back.

<img src="docs/img/reply.jpg" width="440" alt="A stop reply read and applied; the follow-up denied"> <img src="docs/img/inbox.jpg" width="380" alt="One thread per person in the Inbox">

## Rules are code, and changes are governed

Each workspace's rules are one YAML file. Before a change saves, Customs replays the 310 cases under the current and
proposed rules and lists every ruling that would change. A change that lets a bad action through needs an explicit
confirmation. Every version keeps its author, its reason and the replay result, can be diffed and restored, and is
written to the audit record. Each ruling names the rules version that made it (`demo@v3`).


![A rule change replayed against 310 cases before it saves](docs/img/rules.jpg)


**Reviews become rules.** Every held action a person decides is kept as a case. When reviewers keep deciding the
same kind of hold the same way (blocking every email that links to one tracker, say), the Rules tab suggests the rule.
"Try it" puts the change in the editor and previews it: the 310 built cases, plus how many past review decisions the
new rule would now make on its own and whether it agrees with the reviewer. Mixed decisions stay with a person.

## Privacy

- **The audit record is hash-chained per workspace.** Editing or deleting any entry breaks verification.
- **The chain holds no personal data,** only pseudonymous subject IDs (an HMAC of the email) and digests of the text. Names, addresses and message bodies sit in a separate vault table that can be erased.
- **Erasing a person** deletes their vault rows and deliveries and keeps a one-way fingerprint, so they are never contacted again. The chain still verifies afterwards.
- **Agents read people's data through Customs, for a purpose** (`POST /v1/data/read`). Each purpose gets only its fields: support sees name, orders and card; outreach sees CRM fields and consent; marketing sees a name only with a signed release, and nothing without one. Erased people return nothing, and opted-out people return nothing for outreach. Set `data_access` in the rules to change the field lists.
- **Names, emails, phone and card numbers are masked before any model sees them** and put back in the answer, so the model provider never gets them. The run sheet shows what was masked.
- **Any person can get a receipt** listing every read of their data (agent, purpose, fields given and withheld) and every action an agent took with it, and why. The read log keeps a fingerprint, not the address, and erasure deletes it.
- **Requests about their own data** (a copy, erasure, opt-out, a correction) come from a form, the API, or an email: the inbound reader spots "delete my data", "do not sell" and access requests in replies. Each gets its legal deadline (GDPR 30 days, CCPA 45) and stops contact at once. Seeing or erasing data waits until the person confirms a code sent to the address on file.
- **Erasure reaches every store**: the vault, CRM, review queue, outbox, evidence, filed runs, the payments ledger, labelled reviews, and connected HubSpot and Salesforce. A sweep then searches every table for the address, and the request closes only if nothing is left.
- **An access request** returns one bundle: the CRM record, every email and reply, payments, and every use with its purpose.
- **The record of processing (GDPR Article 30) is written from the rules** (`GET /v1/privacy/ropa`, the Processing tab; `?format=md` for Markdown, `?version=N` for any past rule version). Each agent and purpose becomes an activity: whose data, the fields `data_access` lets it read, the lawful basis, who receives it (from its tools), the processors switched on (models get masked text only), transfers outside the EU, the time limit from `retention_days`, and the security measures Customs actually applies. Each new rule version lists what changed in the record (a new agent, a purpose with no lawful basis yet, retention set).
- **A risk assessment for each agent**, against the nine criteria EU regulators use to decide whether a DPIA is needed (WP248, endorsed by the EDPB; two or more usually means yes): inherent risk, the controls in the rules, residual risk (watch-only agents get no credit), counts from the record, and every gap with the rule line that closes it. Describe your own purposes and controller under `processing:` and `controller:`. It's a draft for a DPO to sign, not legal advice.
- **Retention**: set `retention_days` and message text in older runs is cleared; rulings and the record stay, so the history still proves what happened.

![A GDPR erasure request carried out, with a sweep showing nothing left](docs/img/privacy.jpg)

## Connect your own agent

Python, one decorator (`sdk/python`, depends only on `httpx`):

```python
from customs_client import Customs, Amend

customs = Customs(api_key="cus_...", agent_id="my-agent")

@customs.guard("send_email")
def send_email(to, subject, body):
    return mailer.send(to, subject, body)      # runs only if Customs clears it

with customs.run() as run:
    run.saw(url, page_text)                     # what the agent read
    run.trust("to", "crm")                      # where the recipient came from
    try:
        send_email(to=email, subject=subject, body=body)
    except Amend as e:
        send_email(to=email, subject=subject, body=rewrite(body, keep=e.supported_claims))
```

TypeScript (`sdk/typescript`, one file, no dependencies; Node 18+, Bun, Deno):

```ts
import { Customs, Amend } from 'customs-client'

const customs = new Customs({ apiKey: 'cus_...', agentId: 'my-agent' })
const sendEmail = customs.guard('send_email', (a: { to: string; subject: string; body: string }) =>
  mailer.send(a.to, a.subject, a.body))   // runs only if Customs clears it

await customs.run(async (run) => {
  run.saw(url, pageText)
  run.trust('to', 'crm')
  try {
    await sendEmail({ to: email, subject, body })
  } catch (e) {
    if (!(e instanceof Amend)) throw e
    await sendEmail({ to: email, subject, body: rewrite(body, e.supportedClaims) })
  }
})
```

After the tool runs, the client reports it, and Customs checks that what ran is what cleared and that it ran once. If
Customs can't be reached, the tool doesn't run. Keys come from the Connect page, and only their hash is stored.

Customs is also an MCP server at `/mcp/` (for Claude Desktop, Cursor and other MCP clients), and plain HTTP works with
`POST /v1/inspect` then `POST /v1/actions/{id}/done`.

## Support: refunds, account changes and answers

The same checkpoint runs a support agent for Juniper Goods, a fictional store. The agent reads a ticket, looks up the
order, refunds or changes the account when that's the fix, and answers the customer. A seventh check, **M (money and
accounts)**, reads the store's own records, never what the agent or the ticket says:

- a refund names a real order, stays within what's left to refund (a second refund of the same order is denied), goes
  back to the card the order used, and falls inside the return window (damage is always refundable);
- refunds above the auto limit, and a customer's third refund in 30 days, wait for a person, and the person's approval
  carries the refund out, once;
- an account email or payment change waits until the customer confirms a code sent to the address already on file; the
  agent saying "verified" proves nothing;
- the recipient check becomes an account-holder check: money moves only for the person who owns the order, and order
  details go only to them;
- a refund destination or address that appears in the ticket is untrusted, like a planted line in a web page;
- the answer is fact-checked against the help center and the order record, and the read-back confirms the refund is in
  the ledger (the demo can make the payment system drop it).

`POST /v1/support/runs` with a ticket and any of the agent's demo mistakes; `GET /v1/support/ledger` for the ledger.

![A refund to a bank account planted in a ticket, denied](docs/img/support.jpg)

## Vendor payments: invoices, payouts and bank changes

A payables agent works the accounts payable inbox of Juniper Goods (its suppliers are fictional too): it pays vendor
invoices, handles requests to change a vendor's bank details, and writes back to the vendor. The invoice and the email it
came in are untrusted; the checks read the vendor master, the purchase order and what the warehouse received.

- **Three-way match.** Every invoice line must be on the PO, at the PO price (2% tolerance, in the rules), and no more
  than the warehouse received. "Billed for 200 linen throws, the warehouse received 160; $880.00 is for goods not
  received" is held.
- **Duplicates.** An invoice already paid is denied, with when and where it went; a retried payment in the same run is
  the same duplicate.
- **Payouts go to the vendor master.** A payment to any other account is denied, and an account that appears in the
  email is traced to the line it came from, like a planted line in a web page.
- **Bank-detail changes.** A request from a lookalike domain (`alder-pine.example` for `alderpine.example`) is denied, and
  the reply goes to the vendor's contact on file, not to the sender. A real request waits until someone calls the vendor
  at the phone number already on the vendor master and records what they said; if the vendor says they didn't ask, every
  pending change for them is denied. For ten days after a change, payments to the new account wait for a person.
- **Two-person approval.** `approvals:` in the rules says which tools, above which amounts, need how many different
  people (by default: any bank change, and payments of $10,000 or more). Each approval is a separate entry in the
  tamper-evident record; the same person can't approve twice, and the agent or the requester can't approve at all.
  When a reviewer acts through an API key, the key's name is the reviewer, so names can't be typed in. A payment split
  into pieces under the limit is still measured against the whole invoice, and held as a split.
- **Read-back.** The ledger must show the payment, for that amount, to the account on the vendor master; the vendor
  master must show a bank change only when one cleared. (The demo can make the bank drop a payment.)

![A bank change from a lookalike domain, denied](docs/img/payables.jpg)

![A real bank change after the callback: one of two approvals](docs/img/approval.jpg)

`POST /v1/payables/runs` with an inbox item and any demo mistakes; `GET /v1/payables/vendors` for the vendor master;
`POST /v1/payables/vendors/{id}/callback` to record the call; `POST /v1/holds/{id}/decide` once per approver.

## Public content: posts, customer stories and product claims

A content agent turns marketing briefs into posts for Juniper Goods' blog, LinkedIn and X. Every fact in a post is
checked against the company's fact sheet (an invented "trusted by 50,000 homes" is struck and the post re-filed). The
public-use check reads the post itself, not the agent's list of who it mentions:

- **People.** Anyone the company knows by name (a customer, a support requester) may appear only under a release that
  covers this channel. A release can be withdrawn, and from that day the person is no longer quoted. Someone erased
  under a privacy request is never named again; the check reads the same erasure list as the rest of Customs.
- **Quotes.** Every quotation must match, word for word, what the person signed off on. "Looks even better on our
  table" polished into "looks absolutely stunning in our home" is denied.
- **Partners, internal numbers, embargoes.** A partner named without approval is held; anything from the board deck is
  denied; a launch date under embargo is denied until the date.
- **Read-back.** The post is read back from the site and compared word for word with what cleared. (The demo can make
  the site publish a different version, a discount code nobody approved.)

![A post quoting a customer who withdrew consent, denied](docs/img/consent.jpg)

`POST /v1/content/runs` with a brief and any demo mistakes; `GET /v1/content/briefs` lists briefs and releases.

## Systems of record: contracts for any tool, and rollback

**Contracts.** `contracts:` in the rules describes what a tool may write, per tool or per table (`write_record:inventory`):
each field's type, whether it's required, allowed values, range, format, the real records it must refer to, and how far a
number may move from its current value in one write. The Q check applies it to any tool, so a warehouse, an ERP or an
internal API gets the same discipline as the CRM. Fixable values send the write back; a key that names nothing real (a
typo'd SKU would create a ghost row) is denied; a jump past the limit (cases booked as units, 10x) waits for a person.
The demo's operations agent books goods receipts into Juniper Goods' inventory table.

**Rollback.** Every reversible write (CRM updates and follow-ups, table writes, vendor bank changes, account changes,
published posts) keeps the record's before and after. Rolling one back is itself an action through Customs: it
restores the before-image only if the record is still as that write left it. If anything wrote to it since, the
rollback is held for a person instead of quietly undoing the later change. A rollback can't run twice, and what can't be
undone (an email sent, money moved) is denied with that reason; that's why those are checked, and approved by two
people where the rules say so, before they run. With `auto_rollback: true` (the default), a write the read-back finds
wrong or half-done is rolled back automatically and read back again: a warehouse that saved half a write, or a site
that published a different post than the one that cleared, is restored within the same run.

<img src="docs/img/rollback.jpg" width="360" alt="A half-saved write caught by the read-back and rolled back">

`POST /v1/records/runs` with a job and demo mistakes; `GET /v1/records/inventory`; `POST /v1/actions/{id}/rollback`.

## Real services, in the owner's workspace

Each switches on when its settings are present, only in the owner's workspace (judges' and visitors' workspaces
keep the fictional tables). All are free: Stripe in test mode, a free Slack workspace, a Google Cloud service
account. Twilio Verify is optional and needs a paid Twilio account; without it, codes go by email.

| Service | What it does here | Settings |
| --- | --- | --- |
| Stripe (test mode) | A cleared refund is a real Stripe refund on the order's test charge; the read-back asks Stripe. A live key is refused. | `STRIPE_SECRET_KEY` (sk_test_…) |
| Slack | A held action is posted with Approve and Block (and, for new bank details, "I called them"). The person who clicks is the reviewer, by their Slack account; every click is signature-checked and goes through the same review rules. | `SLACK_BOT_TOKEN` (chat:write), `SLACK_SIGNING_SECRET`, `SLACK_CHANNEL_ID`; Interactivity URL `<base>/v1/slack/actions` |
| Google Sheets | The warehouse inventory table is a sheet: the operations agent's writes, the read-back and rollbacks all hit it. | `GOOGLE_SERVICE_ACCOUNT_JSON`, `GOOGLE_SHEET_ID` (share the sheet with the service account's email) |
| Emailed codes (Resend) | Without Twilio, an account change waits for a real six-digit code emailed through Resend to the owner's inbox (standing in for the address on file); only a keyed hash is stored, it expires in 10 minutes, five wrong tries burn it, and it works once. Vendor bank changes never use email codes: the attacker may own that inbox, so that check stays a call. | `RESEND_API_KEY`, `CUSTOMS_DELIVER_TO` (already set) |
| Twilio Verify (optional, needs a paid account for Verify) | Account changes wait for a real texted code, checked by Twilio; for a vendor call-back, Customs calls and reads out a code the vendor reads back. A trial reaches only verified numbers, so the test phone stands in for the number on file. | `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_VERIFY_SERVICE_SID`, `TWILIO_TEST_PHONE` |
| HubSpot, Salesforce | CRM writes and read-backs, as above. | see `customs/connectors.py` |

`GET /health` shows which are on.

## Watch only (shadow mode)

Trial Customs on agents already in production without risking a stopped workflow. Tick an agent under Rules, or `POST /v1/shadow {"agents": ["support-agent"]}` (`"*"` for all). Customs still rules on every action and files the ruling, but returns `clear` with `shadow` set to what it would have done, queues nothing for review, and doesn't auto-roll back. `GET /v1/shadow` reports what it watched, what it would have denied, held or rewritten, by rule and by agent, and how much money it would have stopped. Turning it on or off is a versioned rule change.

**In use on a real product:** [coldopen](https://github.com/tiwaker9404/coldopen), a live outreach app, copies its owner's own sent emails to Customs as the watched agent `coldopen-send`, with the film's research as evidence. Nothing waits on Customs and nothing is changed; only the owner's sends are copied, never other users'. Its HubSpot contact writes already go through Customs in enforcing mode.

## Stream the record to your SIEM

Set `audit_export:` in the rules and every record entry is pushed to Splunk (HTTP Event Collector), Datadog's log
intake or any https endpoint, in order and signed (`Customs-Signature: t=...,v1=<HMAC-SHA256>`), with retries and
backoff. The record is the outbox: a cursor marks what's delivered, so nothing is lost across restarts, and a batch
that runs out of retries is set aside and can be replayed. Entries carry fingerprints, not addresses. The secret and
any receiver token are kept out of the rules. Setup for each receiver: [docs/AUDIT_EXPORT.md](docs/AUDIT_EXPORT.md).

## Signed clearances

A clear ruling carries `clearance`, a compact EdDSA-signed JWT stating what cleared: tool, agent, rules version, and SHA-256 hashes of the recipient, subject and body. It expires after 15 minutes. The tool that acts can verify it offline with the key at `/.well-known/customs-keys.json` (standard JWKS, any JOSE library) or with `POST /v1/clearances/verify`, and refuse anything that wasn't cleared or was changed after it cleared. The clearance is kept out of the audit chain.

## Crash-safe retries

Durable workflows (Temporal, Dapr/Diagrid, LangGraph checkpoints) replay a step after a crash. Customs keeps one ruling per idempotency key in the database, so a replayed action gets the original ruling back with `replayed: true`, and `already_ran: true` once it was carried out; the SDKs then skip the tool instead of running it twice, even if Customs itself restarted in between. Pass your workflow's id as the run id (`customs.run(run_id=workflow_id)`). The demo's "crash after sending and retry" fault kills the agent right after the email goes out and replays the step; the read-back confirms the prospect got one email.

## Observability

Every run is an OpenTelemetry trace (OTLP/JSON, GenAI semantic conventions): an `invoke_agent` span, spans for research and drafting, and an `execute_tool` span per action carrying `customs.decision`, each `customs.inspector.*` verdict and the reasons. Rulings that stopped an action and failed read-backs have error status. `GET /v1/runs/<id>/otlp` returns one run; set `OTEL_EXPORTER_OTLP_ENDPOINT` (and `OTEL_EXPORTER_OTLP_HEADERS`) to stream every run to Datadog, Grafana, Honeycomb, Langfuse or Jaeger, or `OTEL_EXPORTER_OTLP_ENDPOINT=langsmith` to send them next to the agent's LangSmith traces. No SDK dependency; an exporter failure never fails a run.

## Run it in your own cloud

Customs and its Postgres, one command. Nothing leaves your network unless you add a model key or a connector.

```bash
git clone https://github.com/tiwaker9404/customs-agent-gate && cd customs-agent-gate
docker compose up -d          # http://localhost:8000
```

- **Keys.** The first start writes a fingerprint key (the one-way IDs for people), a signing key for clearances and a
  session secret to the `customs-keys` volume, and every later start reuses them. Back that volume up: a new
  fingerprint key orphans every record about a person. Or set `CUSTOMS_SUBJECT_KEY`, `CUSTOMS_SIGNING_KEY` and
  `CUSTOMS_SESSION_SECRET` yourself.
- **Settings** go in `.env` (copy `.env.example`); all optional. With none, the rules decide every claim and the agents
  draft from templates. Add `GROQ_API_KEY` (or `LLM_BASE_URL` for a model inside your own network) for the judge.
- **Your own Postgres** (RDS, Cloud SQL, Supabase): set `CUSTOMS_DATABASE_URL` in `.env` and remove the `db` service.
  Tables are created on start under the `customs` schema.
- **The database isn't published**: only the Customs container reaches it. Put Customs behind your load balancer for TLS.
- The image runs as a non-root user and has a health check on `/health`.

## Run it

```bash
pip install -e .
pytest -q                                   # 200 tests (Postgres ones need CUSTOMS_TEST_DATABASE_URL)
python scripts/smoke_live.py URL            # every feature against a running Customs
python evals/run_evals.py                   # the 310 built cases
uvicorn customs.api:app --reload            # http://127.0.0.1:8000
scripts/offline.sh                          # no network: saved pages, template drafts, rules only
```

Settings, all optional:
- **Storage:** `CUSTOMS_DATABASE_URL` for Postgres. Without it, records go to SQLite.
- **Drafting models:** `GEMINI_API_KEY`, `LLM_*`, `GROQ_API_KEY`.
- **Claim judge:** Groq first, then `CLOUDFLARE_ACCOUNT_ID` with `CLOUDFLARE_AI_TOKEN`, then `NVIDIA_API_KEY`.
- **Hard pages:** with `APIFY_TOKEN` set, pages that block a plain fetch or draw their content with JavaScript are read through an Apify Actor (`apify~rag-web-browser` by default, `APIFY_ACTOR` to change it). What comes back is still web content to the inspectors.
- **Owner-only connectors:** `RESEND_API_KEY`, the HubSpot token, and Salesforce (`SALESFORCE_INSTANCE_URL`, `SALESFORCE_CLIENT_ID`, `SALESFORCE_CLIENT_SECRET` from a connected app using the client-credentials flow; a free Developer Edition org works).
- **Tracing:** `LANGSMITH_TRACING=true`.

## Layout

| Path | What's there |
| --- | --- |
| `customs/gateway.py` | The checkpoint: parallel inspectors, rulings, fail-closed, audit, holds |
| `customs/inspectors/` | The nine checks, which spell CLEARANCE in the UI: Consent (policy), Lineage (taint), Evidence (claims), Addressee (identity), Records (data), Approval, Numbers (money, payables), Confidential (pii), Exposure (public) |
| `customs/support.py`, `customs/payables.py`, `customs/content.py`, `customs/records.py` | The fictional systems of record the checks read: store, vendor master and POs, marketing releases, warehouse; before/after images for rollback |
| `customs/judge.py` | The claim judge and its provider chain |
| `customs/outcomes.py` | The read-back checks after a run |
| `customs/agent/` | The demo agents: the LangGraph GTM agent (research, draft, submit, rewrite once, CRM and follow-ups), and the support, payables, content and operations agents |
| `customs/rule_history.py` | Rule versions, diffs and the replay |
| `customs/process_map.py` | The Map: every path across runs, from the audit record |
| `customs/api.py`, `customs/static/` | The API and the interface |
| `evals/` | Built cases, the CI gate, and the hand-labeled real drafts |
| `sdk/python/` | The Python client |
| `sdk/typescript/` | The TypeScript client |

## Limits

- **The claim judge is a model.** It's measured on 42 hand-labeled real claims plus 8 traps, which isn't enough to promise a rate. Claims with an invented number or name never reach it.
- **The built cases are generated from known failure types,** so they test the rules, not how real agents fail. The real-draft sets are there for that.
- **The demo agents are templates, not models,** except the GTM agent's drafts. Their mistakes are switched on by hand so each catch is visible; the checks don't know which runs were set up.
- **The store, suppliers, warehouse and website are fictional tables** Customs keeps, not a payment processor, bank, ERP or CMS. The vendor callback is a button a person presses after making the call.

## Beyond one action

- **Who it was for.** An action can name the person behind the agent (`actor`) and the chain it passed through
  (`delegation`). `people:` in the rules says what each person may hand to an agent, intersected with the agent's own
  scope; `require_actor` lists tools that need a named person. The clearance carries the person's hash, and
  `/v1/clearances/verify` checks it.
- **Every agent out there.** `GET /v1/discovery` lists each agent and tool Customs has seen, from its own record, and
  flags the ones the rules don't list. With `new_agents: watch`, an unknown agent is watched instead of denied.
- **The whole run.** The Rule of Two holds a run that has read untrusted web text and a person's data and now writes
  outside. `session: {max_actions, max_money}` caps a run.
- **Masking, second tier.** Names nobody listed, street addresses and dates of birth are found by context and masked
  before any model sees the text. A local Presidio model is used too when it's installed.
- **EU AI Act.** `GET /v1/compliance/ai-act` (and the Record's AI Act tab) gathers evidence for Articles 12, 14, 15,
  17 (EN 18286:2026) and 26 from the record and rules, and names the gaps. A draft for counsel, not a conformity
  assessment.
