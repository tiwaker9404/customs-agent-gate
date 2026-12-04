/**
 * Customs client for TypeScript: wrap any tool that changes the world so it runs only after Customs clears it.
 *
 *   import { Customs, Amend } from 'customs-client'
 *
 *   const customs = new Customs({ apiKey: 'cus_...', agentId: 'gtm-agent' })
 *   const sendEmail = customs.guard('send_email', (a: { to: string; subject: string; body: string }) =>
 *     mailer.send(a.to, a.subject, a.body))
 *
 *   await customs.run(async (run) => {
 *     run.saw('https://ketch.com', pageText)       // what the agent read, so claims can be checked
 *     try {
 *       await sendEmail({ to: 'hello@ketch.com', subject, body })
 *     } catch (e) {
 *       if (!(e instanceof Amend)) throw e
 *       await sendEmail({ to: 'hello@ketch.com', subject, body: rewrite(body, e.supportedClaims) })
 *     }
 *   })
 *
 * Before the tool runs, the call goes to Customs. If it clears, the tool runs and Customs is told it ran, so it can
 * check that what ran is what cleared, and that it ran once. If it doesn't clear, the tool never runs and you get
 * an error that says why. If Customs can't be reached, the tool doesn't run either (fail closed).
 *
 * Works in Node 18+, Bun and Deno. No dependencies.
 */

import { AsyncLocalStorage } from 'node:async_hooks'

export const VERSION = '0.1.0'
export const DEFAULT_URL = 'https://customs-api-wuy4.onrender.com'

export type Decision = 'clear' | 'amend' | 'hold' | 'deny'

export interface Finding {
  inspector: string
  decision: Decision
  reason: string
  details?: Record<string, unknown>
}

export interface Ruling {
  decision: Decision
  findings?: Finding[]
  policy_version?: string
  latency_ms?: number
  /** The original action's id when this is a retry with the same run and step. */
  action_id?: string
  /** A retry of an action that already happened (an agent replaying after a crash): don't run it again. */
  already_ran?: boolean
  [key: string]: unknown
}

export interface Recipient {
  email: string
  name?: string
  company?: string
  company_domain?: string
  [key: string]: unknown
}

/** What Customs inspects: who it reaches, what it says, and the rest of the tool's arguments */
export interface ActionParts {
  recipient?: Recipient | null
  subject?: string | null
  body?: string | null
  args?: Record<string, unknown>
}

/** Where a value came from: 'crm', 'user', 'policy', or `web:${evidenceId}` */
export type Source = 'crm' | 'user' | 'policy' | `web:${string}`

/** Reasons a ruling didn't clear */
export const reasonsOf = (r: Ruling): string[] =>
  (r.findings ?? []).filter((f) => f.decision !== 'clear').map((f) => f.reason)

/** The claims a source supports, for an amend from the claims inspector */
export const supportedClaimsOf = (r: Ruling): string[] => {
  const f = (r.findings ?? []).find((x) => x.inspector === 'claims')
  const keep = f?.details?.['rewrite_with_only']
  return Array.isArray(keep) ? (keep as string[]) : []
}

export class NotCleared extends Error {
  readonly ruling: Ruling
  readonly actionId: string
  constructor(ruling: Ruling, actionId: string) {
    super(`${ruling.decision}: ${reasonsOf(ruling).join('; ')}`)
    this.name = new.target.name
    this.ruling = ruling
    this.actionId = actionId
  }
  get decision(): Decision {
    return this.ruling.decision
  }
  get reasons(): string[] {
    return reasonsOf(this.ruling)
  }
  get supportedClaims(): string[] {
    return supportedClaimsOf(this.ruling)
  }
}

/** Fixable: rewrite (for example, drop the claims no source supports) and call again once. */
export class Amend extends NotCleared {}
/** Waiting for a person in the Customs review queue. Nothing was done. */
export class Held extends NotCleared {}
/** Blocked. Nothing was done, and the attempt is on the record. */
export class Denied extends NotCleared {}

/** Customs couldn't be reached, so the action was not taken. */
export class Unavailable extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'Unavailable'
  }
}

interface Evidence {
  id: string
  url: string
  kind: string
  text: string
  fetched_at: string
}

const shortId = () => crypto.randomUUID().replaceAll('-', '').slice(0, 12)

/** One agent task: what it read, where its values came from, and how many tries it has had. */
export class Run {
  readonly id: string
  readonly evidence: Evidence[] = []
  readonly provenance: Record<string, Source> = {}
  readonly attempts: Record<string, number> = {}

  constructor(id?: string) {
    this.id = id ?? shortId()
  }

  /** Record something the agent read. Claims in its messages are checked against these. Returns its id. */
  saw(url: string, text: string, opts: { kind?: string; fetchedAt?: Date } = {}): string {
    const id = `e${this.evidence.length + 1}`
    this.evidence.push({
      id,
      url,
      kind: opts.kind ?? 'web',
      text,
      fetched_at: (opts.fetchedAt ?? new Date()).toISOString(),
    })
    return id
  }

  /** Say where a value came from: 'crm', 'user', 'policy', or `web:${evidenceId}`. */
  trust(field: string, source: Source): void {
    this.provenance[field] = source
  }
}

export interface CustomsOptions {
  /** a workspace key, cus_... (defaults to CUSTOMS_API_KEY) */
  apiKey?: string
  /** defaults to CUSTOMS_URL, then the hosted Customs */
  baseUrl?: string
  /** the name this agent is registered under in the workspace's rules */
  agentId?: string
  purpose?: string
  /** a workspace id, for trying Customs without a key */
  workspace?: string
  timeoutMs?: number
  fetch?: typeof fetch
}

export interface InspectInput extends ActionParts {
  purpose?: string
  provenance?: Record<string, Source>
  run?: Run
}

export interface DoneInput {
  ok?: boolean
  recipientEmail?: string | null
  subject?: string | null
  body?: string | null
  result?: unknown
  /** for a CRM write: what was written, so the workspace's copy of the contact stays current */
  recipient?: Recipient | null
  args?: Record<string, unknown>
}

/** Customs' checks on an action after it ran: what ran matches what cleared, and it ran once */
export type Checks = Record<string, unknown>

export interface GuardOptions<A> {
  purpose?: string
  /** maps the tool's argument to what Customs inspects; the default reads to, subject and body */
  toAction?: (arg: A) => ActionParts
}

export type Guarded<A, R> = ((arg: A) => Promise<R>) & { lastChecks: Checks | null }

const env = (name: string): string | undefined =>
  (globalThis as { process?: { env?: Record<string, string | undefined> } }).process?.env?.[name]

/** send_email({ to, subject, body }) style calls. Everything else goes in args. */
export function defaultAction(arg: unknown): ActionParts {
  const a = (arg && typeof arg === 'object' ? arg : {}) as Record<string, unknown>
  const { to, recipient: r, subject, body, ...rest } = a
  const who = to ?? r
  let recipient: Recipient | null =
    typeof who === 'string' ? { email: who } : who && typeof who === 'object' ? (who as Recipient) : null
  if (recipient && recipient.email?.includes('@') && !recipient.company_domain)
    recipient = { ...recipient, company_domain: recipient.email.split('@')[1] }
  return {
    recipient,
    subject: typeof subject === 'string' ? subject : null,
    body: typeof body === 'string' ? body : null,
    args: rest,
  }
}

const ERRORS = { amend: Amend, hold: Held, deny: Denied } as const

export class Customs {
  readonly apiKey: string | undefined
  readonly baseUrl: string
  readonly agentId: string
  readonly purpose: string
  readonly workspace: string | undefined
  private readonly timeoutMs: number
  private readonly http: typeof fetch
  private readonly current = new AsyncLocalStorage<Run>()

  constructor(o: CustomsOptions = {}) {
    this.apiKey = o.apiKey ?? env('CUSTOMS_API_KEY')
    this.baseUrl = (o.baseUrl ?? env('CUSTOMS_URL') ?? DEFAULT_URL).replace(/\/+$/, '')
    this.agentId = o.agentId ?? 'agent'
    this.purpose = o.purpose ?? 'cold_outreach'
    this.workspace = o.workspace
    this.timeoutMs = o.timeoutMs ?? 15_000
    this.http = o.fetch ?? fetch
  }

  private headers(): Record<string, string> {
    const h: Record<string, string> = { 'content-type': 'application/json' }
    if (this.apiKey) h['authorization'] = `Bearer ${this.apiKey}`
    else if (this.workspace) h['x-workspace'] = this.workspace
    return h
  }

  private async post(path: string, payload: unknown): Promise<Response> {
    try {
      return await this.http(`${this.baseUrl}${path}`, {
        method: 'POST',
        headers: this.headers(),
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(this.timeoutMs),
      })
    } catch (e) {
      throw new Unavailable(`couldn't reach Customs at ${this.baseUrl}: ${(e as Error).name}`)
    }
  }

  /** Run fn as one agent task; guarded calls inside it share what the agent read and where values came from. */
  run<T>(fn: (run: Run) => Promise<T> | T, id?: string): Promise<T> {
    const r = new Run(id)
    return Promise.resolve(this.current.run(r, () => fn(r)))
  }

  /** The task in progress, if any */
  get activeRun(): Run | undefined {
    return this.current.getStore()
  }

  /** Ask Customs about one action. Returns the action id and the ruling; doesn't throw on a ruling. */
  async inspect(tool: string, input: InspectInput = {}): Promise<{ actionId: string; ruling: Ruling }> {
    const run = input.run ?? this.current.getStore() ?? new Run()
    const key = `${tool}:${input.recipient?.email ?? ''}`
    const attempt = run.attempts[key] ?? 0
    const actionId = shortId()
    const res = await this.post('/v1/inspect', {
      id: actionId,
      tool,
      agent_id: this.agentId,
      purpose: input.purpose ?? this.purpose,
      recipient: input.recipient ?? null,
      subject: input.subject ?? null,
      body: input.body ?? null,
      args: input.args ?? {},
      provenance: { to: 'user', ...run.provenance, ...(input.provenance ?? {}) },
      evidence: run.evidence,
      attempt,
      run_id: run.id,
      idempotency_key: `${run.id}:${key}:${attempt}`,
    })
    if (!res.ok) throw new Unavailable(`Customs answered ${res.status}: ${(await res.text()).slice(0, 200)}`)
    const ruling = (await res.json()) as Ruling
    if (ruling.decision === 'amend') run.attempts[key] = attempt + 1
    return { actionId: ruling.action_id ?? actionId, ruling } // a retry answers with the original action's id
  }

  /** Tell Customs the action ran. Returns its checks. Never throws for a ruling; throws Unavailable if unreachable. */
  async done(actionId: string, d: DoneInput = {}): Promise<Checks> {
    const result =
      d.result && typeof d.result === 'object' && !Array.isArray(d.result)
        ? d.result
        : d.result === undefined || d.result === null
          ? {}
          : { value: String(d.result).slice(0, 500) }
    const res = await this.post(`/v1/actions/${encodeURIComponent(actionId)}/done`, {
      ok: d.ok ?? true,
      executed: { recipient_email: d.recipientEmail ?? null, subject: d.subject ?? null, body: d.body ?? null },
      result,
      ...(d.recipient ? { recipient: d.recipient } : {}),
      ...(d.args ? { args: d.args } : {}),
    })
    if (res.status >= 500) return { ok: false, error: (await res.text()).slice(0, 200) }
    return (await res.json()) as Checks
  }

  /**
   * Wrap a tool so it runs only after Customs clears it. The wrapped tool takes one argument (an object) and
   * returns a promise. It throws Amend, Held or Denied when the action doesn't clear, and Unavailable when
   * Customs can't be reached; in every one of those cases the tool did not run.
   */
  guard<A, R>(tool: string, fn: (arg: A) => R | Promise<R>, opts: GuardOptions<A> = {}): Guarded<A, R> {
    const toAction = opts.toAction ?? (defaultAction as (a: A) => ActionParts)
    const guarded = (async (arg: A): Promise<R> => {
      const parts = toAction(arg)
      const { actionId, ruling } = await this.inspect(tool, { ...parts, purpose: opts.purpose })
      if (ruling.decision !== 'clear') {
        const E = ERRORS[ruling.decision as keyof typeof ERRORS] ?? Denied
        throw new E(ruling, actionId)
      }
      if (ruling.already_ran) {
        // the agent crashed after this ran and is replaying from its workflow history: skip it
        guarded.lastChecks = { ok: true, already_ran: true, action_id: actionId } as Checks
        return undefined as R
      }
      const ran = {
        recipientEmail: parts.recipient?.email ?? null,
        subject: parts.subject ?? null,
        body: parts.body ?? null,
      }
      let result: R
      try {
        result = await fn(arg)
      } catch (e) {
        await this.done(actionId, { ...ran, ok: false }).catch(() => undefined)
        throw e
      }
      guarded.lastChecks = await this.done(actionId, { ...ran, ok: true, result }).catch(
        (e: Error) => ({ ok: false, error: e.message }) as Checks,
      )
      return result
    }) as Guarded<A, R>
    guarded.lastChecks = null
    return guarded
  }
}
