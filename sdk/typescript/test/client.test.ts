import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Amend, Customs, Denied, Held, Unavailable, defaultAction } from '../src/index.ts'

type Call = { url: string; body: Record<string, unknown>; headers: Record<string, string> }

function fakeFetch(decision: string, findings: unknown[] = []) {
  const calls: Call[] = []
  const f = (async (url: string, init: RequestInit) => {
    calls.push({ url, body: JSON.parse(String(init.body)), headers: init.headers as Record<string, string> })
    const payload = url.endsWith('/v1/inspect') ? { decision, findings } : { ok: true, matches_cleared: true }
    return new Response(JSON.stringify(payload), { status: 200 })
  }) as unknown as typeof fetch
  return { f, calls }
}

const mail = (a: { to: string; subject: string; body: string }) => `sent to ${a.to}`

test('a cleared call runs the tool and reports it ran', async () => {
  const { f, calls } = fakeFetch('clear')
  const c = new Customs({ apiKey: 'cus_test', agentId: 'gtm', fetch: f, baseUrl: 'http://x' })
  const send = c.guard('send_email', mail)
  const out = await c.run(async (run) => {
    run.saw('https://ketch.com', 'Ketch raised a Series B.')
    run.trust('to', 'crm')
    return send({ to: 'hello@ketch.com', subject: 'hi', body: 'Saw your Series B.' })
  })
  assert.equal(out, 'sent to hello@ketch.com')
  assert.equal(calls.length, 2)
  const [inspect, done] = calls
  assert.equal(inspect!.url, 'http://x/v1/inspect')
  assert.equal(inspect!.headers['authorization'], 'Bearer cus_test')
  assert.equal(inspect!.body['agent_id'], 'gtm')
  assert.deepEqual(inspect!.body['recipient'], { email: 'hello@ketch.com', company_domain: 'ketch.com' })
  assert.equal((inspect!.body['evidence'] as unknown[]).length, 1)
  assert.equal((inspect!.body['provenance'] as Record<string, string>)['to'], 'crm')
  assert.match(done!.url, new RegExp(`/v1/actions/${String(inspect!.body['id'])}/done$`))
  assert.equal((done!.body['executed'] as Record<string, string>)['recipient_email'], 'hello@ketch.com')
  assert.deepEqual(send.lastChecks, { ok: true, matches_cleared: true })
})

test('amend, hold and deny throw and the tool never runs', async () => {
  for (const [decision, E] of [['amend', Amend], ['hold', Held], ['deny', Denied]] as const) {
    let ran = false
    const { f, calls } = fakeFetch(decision, [
      { inspector: 'claims', decision, reason: 'Series C is in no source', details: { rewrite_with_only: ['Series B'] } },
    ])
    const send = new Customs({ fetch: f, apiKey: 'k' }).guard('send_email', () => {
      ran = true
    })
    await assert.rejects(send({ to: 'a@b.com', subject: 's', body: 'b' }), (e: unknown) => {
      assert.ok(e instanceof E)
      assert.deepEqual((e as Amend).reasons, ['Series C is in no source'])
      assert.deepEqual((e as Amend).supportedClaims, ['Series B'])
      return true
    })
    assert.equal(ran, false)
    assert.equal(calls.length, 1)
  }
})

test('an amend counts as an attempt within the run', async () => {
  const { f, calls } = fakeFetch('amend')
  const c = new Customs({ fetch: f, apiKey: 'k' })
  const send = c.guard('send_email', mail)
  await c.run(async () => {
    await send({ to: 'a@b.com', subject: 's', body: 'b' }).catch(() => undefined)
    await send({ to: 'a@b.com', subject: 's', body: 'b2' }).catch(() => undefined)
  })
  assert.deepEqual(calls.map((x) => x.body['attempt']), [0, 1])
  assert.equal(calls[0]!.body['run_id'], calls[1]!.body['run_id'])
})

test('unreachable Customs fails closed', async () => {
  let ran = false
  const f = (async () => {
    throw new TypeError('fetch failed')
  }) as unknown as typeof fetch
  const send = new Customs({ fetch: f, apiKey: 'k' }).guard('send_email', () => {
    ran = true
  })
  await assert.rejects(send({ to: 'a@b.com', subject: 's', body: 'b' }), Unavailable)
  assert.equal(ran, false)
})

test('a server error on inspect fails closed', async () => {
  const f = (async () => new Response('boom', { status: 502 })) as unknown as typeof fetch
  const send = new Customs({ fetch: f, apiKey: 'k' }).guard('send_email', mail)
  await assert.rejects(send({ to: 'a@b.com', subject: 's', body: 'b' }), Unavailable)
})

test('a tool that throws is reported as not ok, and the error comes through', async () => {
  const { f, calls } = fakeFetch('clear')
  const send = new Customs({ fetch: f, apiKey: 'k' }).guard('send_email', () => {
    throw new Error('smtp down')
  })
  await assert.rejects(send({ to: 'a@b.com', subject: 's', body: 'b' }), /smtp down/)
  assert.equal(calls[1]!.body['ok'], false)
})

test('a custom mapping for a CRM write', async () => {
  const { f, calls } = fakeFetch('clear')
  const upsert = new Customs({ fetch: f, apiKey: 'k' }).guard(
    'crm_upsert',
    (c: { email: string; stage: string }) => c.stage,
    { toAction: (c) => ({ recipient: { email: c.email }, args: { fields: { status: c.stage } } }) },
  )
  await upsert({ email: 'aj@langchain.com', stage: 'contacted' })
  assert.deepEqual(calls[0]!.body['args'], { fields: { status: 'contacted' } })
})

test('without a key, a workspace id is sent instead', async () => {
  const { f, calls } = fakeFetch('clear')
  const c = new Customs({ fetch: f, workspace: 'ws_demo' })
  if (c.apiKey) return // CUSTOMS_API_KEY set in this shell
  await c.inspect('send_email', { recipient: { email: 'a@b.com' } })
  assert.equal(calls[0]!.headers['x-workspace'], 'ws_demo')
})

test('defaultAction reads to/subject/body and keeps the rest as args', () => {
  assert.deepEqual(defaultAction({ to: 'x@y.io', subject: 's', body: 'b', cc: 'z' }), {
    recipient: { email: 'x@y.io', company_domain: 'y.io' },
    subject: 's',
    body: 'b',
    args: { cc: 'z' },
  })
})

test('a replayed step that already ran is skipped, and done is not reported again', async () => {
  const calls: string[] = []
  const f = (async (url: string) => {
    calls.push(url)
    return new Response(JSON.stringify({ decision: 'clear', findings: [], action_id: 'orig', replayed: true, already_ran: true }), { status: 200 })
  }) as unknown as typeof fetch
  const c = new Customs({ apiKey: 'k', agentId: 'gtm', fetch: f, baseUrl: 'http://x' })
  let ran = 0
  const send = c.guard('send_email', () => { ran++; return 'sent' })
  const out = await c.run(async () => send({ to: 'a@b.com', subject: 's', body: 'b' }), 'workflow-42')
  assert.equal(ran, 0)
  assert.equal(out, undefined)
  assert.deepEqual(calls, ['http://x/v1/inspect'])
  assert.equal((send.lastChecks as Record<string, unknown>)['action_id'], 'orig')
})
