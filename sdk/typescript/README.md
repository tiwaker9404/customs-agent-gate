# customs-client (TypeScript)

Put Customs in front of any agent's side-effect tools. The tool runs only after Customs clears the call. Node 18+, Bun or Deno; no dependencies.

```
npm install customs-client
```

The client is one file with no dependencies (`src/index.ts`), so you can also copy it into your project.

```ts
import { Customs, Amend, Held, Denied } from 'customs-client'

const customs = new Customs({ apiKey: 'cus_...', agentId: 'my-agent' }) // or set CUSTOMS_API_KEY

const sendEmail = customs.guard('send_email', (a: { to: string; subject: string; body: string }) =>
  mailer.send(a.to, a.subject, a.body),
)

await customs.run(async (run) => {
  run.saw('https://ketch.com', pageText) // what the agent read
  run.trust('to', 'crm')                 // where the recipient came from
  try {
    await sendEmail({ to: 'hello@ketch.com', subject, body })
  } catch (e) {
    if (!(e instanceof Amend)) throw e
    await sendEmail({ to: 'hello@ketch.com', subject, body: rewrite(body, e.supportedClaims) })
  }
})
```

## What happens on each call

1. The call goes to Customs with what the agent read (`run.saw`) and where its values came from (`run.trust`).
2. Customs rules on it:
   - `clear`: the tool runs.
   - `amend`: it throws `Amend` (fixable; `e.reasons` says what, `e.supportedClaims` lists what can stay).
   - `hold`: it throws `Held` (a person decides in the review queue).
   - `deny`: it throws `Denied`.
3. After a cleared tool runs, the client reports it. Customs checks that what ran is what cleared, and that it ran once. The result is on `sendEmail.lastChecks`.
4. If Customs can't be reached or answers with an error, the tool doesn't run and `Unavailable` is thrown. It fails closed.

## Tools that aren't emails

The default reads `to`, `subject` and `body` from the tool's argument and sends everything else as `args`. For anything else, say what Customs should inspect:

```ts
const upsertContact = customs.guard(
  'crm_upsert',
  (c: { email: string; stage: string }) => hubspot.upsert(c),
  { toAction: (c) => ({ recipient: { email: c.email }, args: { fields: { status: c.stage } } }) },
)
```

`customs.inspect(tool, { recipient, subject, body, args })` and `customs.done(actionId, { ... })` are there if you'd rather call Customs yourself.

## Register the agent first

List the agent in your workspace's rules, with the tools it may use and what for, or every action it tries is denied:

```yaml
agents:
  my-agent:
    tools: [send_email, crm_upsert]
    purposes: [cold_outreach]
```

## Development

```
npm install
npm test          # node's test runner, no build step
npm run typecheck
npm run build     # dist/ for publishing
```
