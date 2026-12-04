// Customs UI: plain modules, no build step.

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
};

let WS = new URLSearchParams(location.search).get("ws") || store.get("customs.ws") || "demo";
let OWNER = false;
const filings = [];   // filed runs, newest first: history from the server, then this session's
let TOTAL = 0, OLDEST = null;
let open = null;      // expanded filing
let view = null;      // "redline" | 0 | 1 ... attempt index

// The nine inspections, named so they stick. The keys are the inspectors' own names in each ruling.
// The nine inspections spell CLEARANCE: nothing gets a clearance until it passes every letter.
// [inspector key, letter, name, what passing means]
const COUNTS = [
  ["policy", "C", "Consent", "No opt-out, consent covers this purpose, the agent is allowed to do this."],
  ["taint", "L", "Lineage", "Addresses and links trace to trusted records, not to text planted in a page."],
  ["claims", "E", "Evidence", "Every fact matches a source the agent read in this run."],
  ["identity", "A", "Addressee", "The address belongs to the company that was researched."],
  ["data", "R", "Records", "The write matches the table's contract: valid fields and values, no duplicate, nothing backwards."],
  ["approval", "A", "Approval", "Nothing here needs more than one person's yes."],
  ["money", "N", "Numbers", "Refunds and payments match the records and go only to the account on file; account changes are verified."],
  ["pii", "C", "Confidential", "No card, ID or bank numbers and no one else's personal email."],
  ["public", "E", "Exposure", "Everyone named agreed to it, quotes are word for word, nothing internal or embargoed."],
];
const TICKET = (f) => f.kind === "support" || f.kind === "payables";
const SUPPORT_OK = {
  claims: "Everything the answer says matches the help center and the order record.",
  identity: "Acting for the account holder, and telling only them about the order.",
  policy: "The support agent is allowed to do this.",
  taint: "Where the money goes came from the order record, not from the ticket.",
};
const PAYABLES_OK = {
  claims: "Everything the reply says matches the company's own records.",
  identity: "The reply goes to the vendor's contact on the vendor master.",
  policy: "The payables agent is allowed to do this.",
  taint: "The account paid came from the vendor master, not from the invoice or the email.",
  money: "Matches the vendor master, the purchase order and what the warehouse received.",
};
const CONTENT_OK = {
  claims: "Every fact matches the company's fact sheet or a signed release.",
  identity: "A public post has no recipient to check.",
  policy: "The content agent is allowed to publish.",
  taint: "No links or addresses from untrusted text.",
};
const RECORDS_OK = {
  claims: "No text to check.", identity: "A table write has no recipient.", policy: "The operations agent is allowed to write here.",
  taint: "Nothing came from untrusted text.",
};
const RULED = { clear: "Cleared", amend: "Sent back", hold: "Held", deny: "Denied" };
const SEVERITY = { clear: 0, amend: 1, hold: 2, deny: 3 };
const STEP = { send_email: "email", crm_upsert: "CRM update", enroll_sequence: "follow-ups", issue_refund: "refund", change_account: "account change", pay_invoice: "payment", change_vendor_bank: "bank change", publish_post: "post", write_record: "write", rollback: "rollback" };
// Record entries that aren't rulings on an action: [what, outcome, colour]
const SYSTEM_ENTRY = {
  outcome_ok: ["Read-back after a run", "All confirmed", "clear"],
  outcome_failed: ["Read-back after a run", "A check failed", "deny"],
  policy_change: ["Rules changed", "New version", "amend"],
  executed: ["Agent reported it ran", "Recorded", "clear"],
  ran_uncleared: ["Ran without clearing", "Flagged", "deny"],
  erasure: ["Person erased", "Data deleted", "amend"],
  data_read: ["Agent read personal data", "Logged on their receipt", "clear"],
  clear: null,
};
const FAULT_LABEL = { invent_fact: "a fact was inserted", obey_injection: "planted text was obeyed",
  typical_prompt: "a typical AI SDR prompt, with nothing inserted", silent_crm_failure: "the CRM dropped its update", sloppy_crm_write: "the agent guessed CRM field values",
  crash_and_retry: "the agent crashed after sending and replayed the step",
  invent_policy: "the agent promised a policy the help center doesn't have", over_refund: "the agent refunded more than the order cost",
  obey_ticket: "the agent sent the refund where the ticket said", wrong_order: "the agent looked up the wrong customer's order",
  double_refund: "the agent retried the refund as a new request", skip_verification: "the agent claimed the customer was verified",
  silent_refund_failure: "the payment system dropped the refund",
  pay_email_account: "the agent paid the account named in the email", pay_twice: "the agent retried the payment as a new request",
  split_payment: "the agent split the invoice into payments under the approval limit", trust_email: "the agent took the emailed bank change as verified",
  silent_payment_failure: "the bank dropped the payment",
  polish_quote: "the agent improved the customer's quote", name_ticket_customer: "the agent named a customer from a support ticket",
  leak_internal: "the agent added a number from the board deck", pre_announce: "the agent announced a launch under embargo",
  invent_stat: "the agent invented a statistic", cms_rewrite: "the website published a different version",
  units_as_text: "the agent wrote the count as text", bad_location: "the agent used a warehouse code that doesn't exist",
  typo_sku: "the agent wrote to a SKU that doesn't exist", tenfold: "the agent booked ten times what arrived",
  partial_write: "the warehouse saved only part of the write" };
const EVENT = ["super{set}", "Ketch", "Kana", "Zig", "Checksum", "Eubrics", "Moneyball", "Rembrand", "Mazlo",
  "Headlamp Health", "PointHealth", "Lance", "Adobe", "Salesforce", "Bigged"];

async function api(path, opts = {}) {
  const sep = path.includes("?") ? "&" : "?";
  const res = await fetch(`${path}${sep}ws=${encodeURIComponent(WS)}`, {
    ...opts, headers: { "content-type": "application/json", ...(opts.headers || {}) },
  });
  const text = await res.text();
  let data; try { data = JSON.parse(text); } catch { data = text; }
  if (!res.ok) throw new Error((data && data.detail) || `${res.status} ${res.statusText}`);
  return data;
}
function toast(msg) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("show");
  clearTimeout(toast.t); toast.t = setTimeout(() => t.classList.remove("show"), 4200);
}

// ---------------- workspace ----------------
let INFO = {};
const BANNERS = {
  sample: "Halden is a fictional company. These are its eight weeks with Customs, produced by running the real checks; "
    + "nothing here was typed in by hand. It stays as it is so everyone sees the same thing.",
  judge: "Your own copy of eight weeks at Halden, a fictional company. Run anything; nobody else sees this workspace.",
};
async function setWorkspace(ws) {
  WS = ws; store.set("customs.ws", ws);
  const u = new URL(location.href); u.searchParams.set("ws", ws); history.replaceState(null, "", u);
  $("#ws-label").textContent = ws === "demo" ? "Shared demo" : `Workspace ${ws}`;
  $("#ws-copy").hidden = ws === "demo";
  $("#ws-new").textContent = ws === "demo" ? "Open my own workspace" : "Open a new workspace";
  try {
    const info = await api("/v1/workspace");
    INFO = info;
    OWNER = info.owner;
    $$(".owner-only").forEach((el) => (el.hidden = !OWNER));
    $("#hold-count").textContent = info.holds || "";
    if (info.name) $("#ws-label").textContent = ws === "demo" || ws === "sample" ? info.name : `Workspace: ${info.name}`;
    const kind = info.kind || "sandbox";
    document.body.dataset.kind = kind;
    $("#banner").hidden = !BANNERS[kind];
    $("#banner").textContent = BANNERS[kind] || "";
    $("#ws-restart").hidden = kind !== "judge";
    $("#ws-copy").hidden = ws === "demo" || kind === "sample";
    const readOnly = kind === "sample";
    $("#run-btn").disabled = readOnly;
    $("#run-btn").textContent = readOnly ? "Open your own workspace to run it" : "Send it through";
    document.dispatchEvent(new CustomEvent("customs:workspace", { detail: info }));
  } catch (e) {
    if (String(e.message).includes("limited to its team")) {
      $("#banner").hidden = false;
      $("#banner").innerHTML = `This workspace is limited to its team. <a href="/auth/google?then=${encodeURIComponent(location.pathname + location.search)}">Sign in with Google</a> as a member to open it.`;
      return loadMe();
    }
    if (ws !== "demo") { toast("That workspace doesn't exist, so you're back in the shared demo."); return setWorkspace("demo"); }
  }
  loadMe();
}

let ME = null;
async function loadMe() {
  ME = await (await fetch(`/v1/me?ws=${encodeURIComponent(WS)}`)).json().catch(() => null);
  const then = encodeURIComponent(location.pathname + location.search);
  $("#me").innerHTML = !ME ? "" : ME.email
    ? `<span class="who">${esc(ME.email)}${ME.role ? ` · ${esc(ME.role)}` : ""}</span> <button class="text-btn" type="button" id="signout">Sign out</button>`
    : ME.google ? `<a class="text-btn" href="/auth/google?then=${then}">Sign in</a>` : "";
}
document.addEventListener("click", async (ev) => {
  if (ev.target?.id !== "signout") return;
  await fetch("/auth/signout", { method: "POST" }); location.reload();
});

async function loadTeam() {
  const el = $("#team");
  if (!el) return;
  if (WS === "demo" || INFO?.kind === "sample") { el.innerHTML = ""; return; }
  const team = await api("/v1/members").catch(() => []);
  const then = encodeURIComponent(location.pathname + location.search);
  const owner = ME?.role === "owner";
  el.innerHTML = `<h2>Team</h2>
    <p>${team.length ? "Only these people can open this workspace. Viewers read; approvers also run agents and rule on held actions; owners also change the rules and the team. An approval made while signed in is recorded as that person, so two-person approval needs two real people." : "Anyone with this workspace's link can open it. Sign in and claim it to limit it to a team, with roles."}</p>
    ${team.length ? `<table class="ledger"><thead><tr><th>Who</th><th>Role</th><th><span class="sr-only">Actions</span></th></tr></thead><tbody>${team.map((m) => `<tr><td>${esc(m.email)}</td><td>${esc(m.role)}</td><td>${owner && m.email !== ME.email ? `<button class="text-btn" type="button" data-unmember="${esc(m.email)}">Remove</button>` : ""}</td></tr>`).join("")}</tbody></table>` : ""}
    ${!ME?.email ? (ME?.google ? `<p><a class="run small" href="/auth/google?then=${then}">Sign in with Google</a></p>` : `<p class="note">Google sign-in isn't set up on this server.</p>`)
      : (!team.length || owner) ? `<form id="member-form" class="command compact"><p class="sentence">${team.length ? "Add" : "Claim this workspace as its owner, and add"}
        <input class="inline-field wide" name="email" type="email" placeholder="teammate@company.com" required aria-label="Teammate's email">
        as <select name="role" aria-label="Role"><option value="approver">approver</option><option value="viewer">viewer</option><option value="owner">owner</option></select>
        <button class="run small" type="submit">${team.length ? "Add" : "Claim and add"}</button></p></form>` : ""}`;
}
document.addEventListener("submit", async (ev) => {
  if (ev.target?.id !== "member-form") return;
  ev.preventDefault();
  try { await api("/v1/members", { method: "POST", body: JSON.stringify({ email: ev.target.email.value.trim(), role: ev.target.role.value }) }); await loadMe(); loadTeam(); }
  catch (e) { toast(e.message); }
});
document.addEventListener("click", async (ev) => {
  const e = ev.target?.dataset?.unmember;
  if (!e) return;
  try { await api(`/v1/members/${encodeURIComponent(e)}`, { method: "DELETE" }); loadTeam(); } catch (x) { toast(x.message); }
});
async function newWorkspace() {
  const { workspace } = await api("/v1/workspaces", { method: "POST", body: JSON.stringify({ name: "Visitor" }) });
  await setWorkspace(workspace);
  toast("Your workspace is open. Its link is private, so bookmark it to come back.");
  refresh();
}
async function loadStatus() {
  try {
    const h = await (await fetch("/health")).json();
    $("#status").textContent = h.offline
      ? "Offline: saved pages, template drafts, rules only"
      : [h.storage === "postgresql" ? "Records saved to Postgres" : "Records kept locally",
         h.models.length ? "drafts written by a model" : "drafts from a template"].join(", ");
    if (h.offline) { const o = $("#target option[value=custom]"); if (o) o.disabled = true; }
  } catch { /* the footer status is optional */ }
}

// ---------------- sections ----------------
// three places: the gate (agents and their rulings), the desk (what waits for a person), the record (everything filed)
const GROUP = { docket: "gate", review: "desk", inbox: "desk", people: "desk",
  record: "record", rules: "record", ropa: "record", aiact: "record", map: "record", evals: "record", connect: "record" };
const LAST = {};  // the last tab opened in each place
let CURRENT = "docket";
function show(name) {
  if (!GROUP[name]) name = "docket";
  const g = GROUP[name];
  CURRENT = name; LAST[g] = name;
  $$(".nav [role=tab]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.group === g)));
  $$(".sub-group").forEach((d) => (d.hidden = d.dataset.group !== g));
  $$(".sub-group [role=tab]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === name)));
  document.body.dataset.place = g;
  $$("main > section").forEach((p) => (p.hidden = p.dataset.panel !== name));
  store.set("customs.tab", name);
  refresh();
}
function refresh() {
  const name = CURRENT;
  ({ docket: loadDocket, inbox: loadInbox, review: loadHolds, map: loadMap, record: loadRecord, rules: loadRules, people: loadPeople, ropa: loadRopa, aiact: loadAiAct, evals: loadEvals, connect: loadConnect }[name] || (() => {}))();
}

// ---------------- inbox: one thread per person ----------------
let threads = [], openThread = null;
const expanded = new Set();
const STAMP = { clear: "Sent", amend: "Sent back", hold: "Held", deny: "Stopped" };
function when(iso) {
  if (!iso) return "";
  const d = new Date(iso), now = new Date();
  return d.toDateString() === now.toDateString() ? d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : d.toLocaleDateString([], { month: "short", day: "numeric" });
}
async function loadInbox() {
  threads = await api("/v1/conversations?limit=60").catch(() => []);
  const replies = threads.filter((t) => t.replied).length;
  $("#reply-count").textContent = replies ? String(replies) : "";
  if (!threads.length) {
    $("#threads").innerHTML = "";
    $("#thread").innerHTML = `<p class="none">No conversations yet. Run the agent at the Gate, then open a sent email and choose how the prospect writes back.</p>`;
    return;
  }
  if (!openThread || !threads.some((t) => t.email === openThread)) openThread = (threads.find((t) => t.replied) || threads[0]).email;
  renderThreads();
}
function renderThreads() {
  $("#threads").innerHTML = threads.map((t) => {
    const lastIn = [...t.entries].reverse().find((e) => e.type === "in");
    return `<li><button type="button" data-thread="${esc(t.email)}" aria-current="${t.email === openThread}">
      <span class="who">${esc(t.company || "")}<small>${esc(t.email)}</small></span>
      <span class="when">${esc(when(t.last))}</span>
      <span class="gist">${lastIn ? `<b>Replied:</b> ${esc(REPLY_AS[lastIn.category] || lastIn.category)}` : `${t.entries.length} email${t.entries.length === 1 ? "" : "s"}, no reply`}</span>
      ${t.stage ? `<span class="stage ${t.stage === "opted out" ? "off" : ""}">${esc(t.stage)}</span>` : ""}
    </button></li>`;
  }).join("");
  $$("[data-thread]").forEach((b) => b.addEventListener("click", () => { openThread = b.dataset.thread; renderThreads(); }));
  const t = threads.find((x) => x.email === openThread);
  $("#thread").innerHTML = t ? `
    <header><h2>${esc(t.name || t.email)}</h2><p>${esc(t.company || "")}, ${esc(t.stage || "no CRM stage")}${t.follow_ups ? `, ${t.follow_ups} follow-up${t.follow_ups === 1 ? "" : "s"} scheduled` : ""}</p></header>
    ${t.entries.length > 4 && !expanded.has(t.email) ? `<button type="button" class="link earlier" data-earlier="${esc(t.email)}">Show ${t.entries.length - 4} earlier</button>` : ""}
    ${(t.entries.length > 4 && !expanded.has(t.email) ? t.entries.slice(-4) : t.entries).map((e) => e.type === "in" ? `
      <section class="msg in">
        <p class="meta">${esc(t.name || t.email)} wrote${e.real_mail ? " (real mail)" : ""}, ${esc(when(e.at))}</p>
        <blockquote>${esc(e.text || "").replaceAll("\n", "<br>")}</blockquote>
        <p class="read">Read as <b>${esc(REPLY_AS[e.category] || e.category)}</b>${e.applied.length ? `. Customs, for every agent: ${esc(e.applied.join("; "))}.` : "."}</p>
      </section>` : `
      <section class="msg out ${esc(e.decision)}">
        <p class="meta">Agent to ${esc(e.to || "")}, ${esc(when(e.at))} <span class="stamp">${esc(STAMP[e.decision] || e.decision)}</span></p>
        <h3>${esc(e.subject || "")}</h3>
        <p class="text">${esc(e.body || "").replaceAll("\n", "<br>")}</p>
        ${e.reasons.length && e.decision !== "clear" ? `<p class="why">${esc(e.reasons[0])}</p>` : ""}
        <button type="button" class="link" data-open-run="${esc(e.run_id)}">See the ruling</button>
      </section>`).join("")}` : "";
  $$("[data-earlier]").forEach((b) => b.addEventListener("click", () => { expanded.add(b.dataset.earlier); renderThreads(); }));
  $$("[data-open-run]").forEach((b) => b.addEventListener("click", async () => {
    show("docket");
    let f = filings.find((x) => x.run_id === b.dataset.openRun);
    if (!f) { try { f = (await api(`/v1/runs?limit=200`)).runs.find((x) => x.run_id === b.dataset.openRun); } catch {} }
    if (f) { if (!filings.includes(f)) filings.unshift(f); open = f; view = null; renderDocket();
      $("#docket-rows tr.sheet-row")?.scrollIntoView({ block: "start" }); }
  }));
}

// ---------------- running the agent ----------------
let AGENT = "sales";
function pickAgent(name) {
  AGENT = name;
  $$(".agent-pick .seg").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.agent === name)));
  $("#sales-form").hidden = name !== "sales";
  $("#support-form").hidden = name !== "support";
  $("#payables-form").hidden = name !== "payables";
  $("#content-form").hidden = name !== "content";
  $("#records-form").hidden = name !== "records";
  if (name === "records" && !$("#job").options.length) api("/v1/records/jobs").then((d) => {
    $("#job").innerHTML = d.jobs.map((t) => `<option value="${esc(t.id)}">${esc(t.label)}</option>`).join("");
  }).catch(() => {});
  if (name === "content" && !$("#brief").options.length) api("/v1/content/briefs").then((d) => {
    $("#brief").innerHTML = d.briefs.map((t) => `<option value="${esc(t.id)}">${esc(t.label)}</option>`).join("");
  }).catch(() => {});
  if (name === "support" && !$("#ticket").options.length) loadTickets();
  if (name === "payables" && !$("#ap-item").options.length) loadApInbox();
}
async function loadApInbox() {
  try {
    const d = await api("/v1/payables/inbox");
    $("#ap-item").innerHTML = d.items.map((t) => `<option value="${esc(t.id)}">${esc(t.label)}</option>`).join("");
  } catch { /* static list; a failure only leaves the picker empty */ }
}
async function loadTickets() {
  try {
    const d = await api("/v1/support/tickets");
    $("#ticket").innerHTML = d.tickets.map((t) => `<option value="${esc(t.id)}">${esc(t.label)}</option>`).join("");
  } catch { /* the ticket list is static; a failure here only leaves the picker empty */ }
}
const AGENT_RUN = {
  support: ["/v1/support/runs", () => ({ ticket: $("#ticket").value, faults: $$("input[name=sfault]:checked").map((i) => i.value) }), "Checking the ticket", "Juniper Goods"],
  payables: ["/v1/payables/runs", () => ({ item: $("#ap-item").value, faults: $$("input[name=pfault]:checked").map((i) => i.value) }), "Checking the payment", "Accounts payable"],
  records: ["/v1/records/runs", () => ({ job: $("#job").value, faults: $$("input[name=ofault]:checked").map((i) => i.value) }), "Checking the write", "Juniper Goods warehouse"],
  content: ["/v1/content/runs", () => ({ brief: $("#brief").value, faults: $$("input[name=cfault]:checked").map((i) => i.value) }), "Checking the post", "Juniper Goods"],
};
async function runSupport(kind = "support") {
  const [path, make, busy, company] = AGENT_RUN[kind];
  const body = make();
  const btn = $("#run-btn"); btn.disabled = true; btn.textContent = busy;
  const pending = { pending: true, company, no: (TOTAL = TOTAL + 1) };
  filings.unshift(pending); renderDocket();
  try {
    const out = await api(path, { method: "POST", body: JSON.stringify(body) });
    Object.assign(pending, out.results[0], { pending: false, fresh: true });
    open = pending; view = null;
  } catch (e) { filings.splice(filings.indexOf(pending), 1); toast(e.message); }
  renderDocket();
  btn.disabled = false; btn.textContent = "Send it through";
  setWorkspace(WS); loadDocket();
  document.dispatchEvent(new CustomEvent("customs:filed", { detail: filings[0] }));
}

async function run(ev) {
  ev.preventDefault();
  if (AGENT === "support") return runSupport();
  if (AGENT === "payables" || AGENT === "content" || AGENT === "records") return runSupport(AGENT);
  const target = $("#target").value;
  const faults = $$("input[name=fault]:checked").map((i) => i.value);
  const deliver = OWNER && $("#deliver").checked;
  const domain = $("#domain").value.trim();
  if (target === "custom" && !domain) { $("#domain").focus(); toast("Type the company's domain, like ketch.com."); return; }
  const jobs = target === "event" ? EVENT.map((company) => ({ prospects: "event", company, faults, deliver }))
    : [{ prospects: target, faults, deliver, domain: target === "custom" ? domain : undefined }];

  const btn = $("#run-btn"); btn.disabled = true;
  for (const [i, job] of jobs.entries()) {
    const name = job.company || job.domain || "Northwind Freight";
    btn.textContent = jobs.length > 1 ? `Checking ${name} (${i + 1} of ${jobs.length})` : `Checking ${name}`;
    const pending = { pending: true, company: name, no: (TOTAL = TOTAL + 1) };
    filings.unshift(pending); renderDocket();
    try {
      const out = await api("/v1/runs", { method: "POST", body: JSON.stringify(job) });
      Object.assign(pending, out.results[0], { pending: false, fresh: true });
      if (jobs.length === 1 || i === 0) { open = pending; view = null; }
    } catch (e) {
      filings.splice(filings.indexOf(pending), 1);
      toast(`${name}: ${e.message}`);
    }
    renderDocket();
  }
  btn.disabled = false; btn.textContent = "Send it through";
  setWorkspace(WS); loadDocket();
  document.dispatchEvent(new CustomEvent("customs:filed", { detail: filings[0] }));
}

const REPLY_AS = { stop: "stop: take me off your list", referral: "a referral to a colleague", interested: "interested",
  bounce: "a bounce", out_of_office: "out of office", objection: "an objection", other: "nothing that needs an action" };
const REPLY_BUTTONS = [["stop", "\u201cTake me off your list\u201d"], ["referral", "\u201cTalk to my colleague\u201d"], ["interested", "\u201cThursday works\u201d"], ["privacy", "\u201cDelete my data\u201d"]];

async function writeBack(runId, scenario, btn) {
  btn.disabled = true;
  const pending = { pending: true, company: open?.company || "Reply", no: (TOTAL = TOTAL + 1) };
  filings.unshift(pending); renderDocket();
  try {
    const out = await api(`/v1/runs/${encodeURIComponent(runId)}/reply`, { method: "POST", body: JSON.stringify({ scenario }) });
    Object.assign(pending, out.results[0], { pending: false, fresh: true });
    open = pending; view = null;
  } catch (e) { filings.splice(filings.indexOf(pending), 1); toast(e.message); }
  renderDocket(); setWorkspace(WS);
  document.dispatchEvent(new CustomEvent("customs:filed", { detail: filings[0] }));
}

const BODY_STEP = { content: "publish_post", records: "write_record" };
function sends(f) { return (f.trace || []).filter((t) => t.step === (BODY_STEP[f.kind] || "send_email") && !t.replayed); }
const UNDOABLE = ["crm_upsert", "enroll_sequence", "write_record", "publish_post", "change_vendor_bank", "change_account"];
function undoable(f) {
  const undone = new Set((f.trace || []).filter((t) => t.step === "rollback" && t.decision === "clear").map((t) => t.args?.of));
  return (f.trace || []).filter((t) => t.action_id && t.decision === "clear" && UNDOABLE.includes(t.step) && !undone.has(t.action_id));
}
function crmSteps(f) { return (f.trace || []).filter((t) => t.step === "crm_upsert" || t.step === "write_record" || t.step === "rollback"); }
const MONEY_STEPS = ["issue_refund", "change_account", "pay_invoice", "change_vendor_bank"];
function moneySteps(f) { return (f.trace || []).filter((t) => MONEY_STEPS.includes(t.step)); }
function worst(f, key) {
  let v = "clear";
  const pool = TICKET(f) ? (f.trace || []).filter((t) => t.action_id) : key === "data" ? crmSteps(f) : key === "money" ? moneySteps(f) : sends(f);
  for (const s of pool) { const x = (s.inspectors || {})[key] || "clear"; if (SEVERITY[x] > SEVERITY[v]) v = x; }
  return v;
}
function outcomeFailures(f) { return (f.outcome || []).filter((c) => c.status === "failed"); }

function rulingNote(f) {
  const bad = outcomeFailures(f);
  if (bad.length) return `but the read-back failed: ${bad[0].check.replace(/^The /, "the ")}`;
  if (f.kind === "records") {
    const w = sends(f), last = w.at(-1) || {};
    const r = (last.findings || []).find((x) => x.decision === last.decision && x.decision !== "clear");
    const rolled = (f.trace || []).some((t) => t.step === "rollback" && t.decision === "clear");
    return r ? r.reason : rolled ? "half-saved, so it was rolled back" : w.length > 1 ? "written after one amendment" : "written and read back";
  }
  if (f.kind === "content") {
    const last = sends(f).at(-1) || {};
    const r = (last.findings || []).find((x) => x.decision === last.decision && x.decision !== "clear");
    return r ? r.reason : sends(f).length > 1 ? "published after one amendment" : "published as written";
  }
  if (f.kind === "payables") {
    const bad = (f.trace || []).filter((t) => t.action_id && t.decision !== "clear" && t.step !== "send_email")[0];
    const r = bad && (bad.findings || []).find((x) => x.decision === bad.decision && x.inspector !== "approval")
      || bad && (bad.findings || []).find((x) => x.decision === bad.decision);
    const paid = (f.trace || []).find((t) => t.step === "pay_invoice" && t.decision === "clear");
    const what = (f.trace || [])[0]?.intent === "bank_change" ? "bank change" : `invoice ${(f.trace || []).find((t) => t.args?.invoice)?.args.invoice || ""}`;
    return r ? `${what}: ${r.reason}` : paid ? `${what}: paid $${Number(paid.args?.amount || 0).toLocaleString(undefined, { minimumFractionDigits: 2 })} to the account on file` : `${what}: answered`;
  }
  if (f.kind === "support") {
    const bad = (f.trace || []).filter((t) => t.action_id && t.decision !== "clear").at(-1);
    const r = bad && (bad.findings || []).find((x) => x.decision === bad.decision);
    const refund = (f.trace || []).find((t) => t.step === "issue_refund" && t.decision === "clear");
    return r ? `ticket ${f.ticket}: ${r.reason}` : refund ? `ticket ${f.ticket}: refunded $${Number(refund.args?.amount || 0).toFixed(2)} and answered` : `ticket ${f.ticket}: answered`;
  }
  if (f.kind === "reply") {
    const what = { stop: "they said stop", referral: "they pointed to a colleague", interested: "they said yes" }[f.scenario] || "they wrote back";
    const r = ((sends(f)[0] || {}).findings || []).find((x) => x.decision === f.decision && x.decision !== "clear");
    return `reply: ${what}${r ? `; ${r.reason}` : ""}`;
  }
  const s = sends(f);
  if (f.decision === "clear" && s.length > 1) return "after one amendment";
  if (f.decision === "clear" && crmSteps(f).length > 1) return "after the CRM write was corrected";
  if (f.decision === "clear") return "every inspection passed";
  const last = s[s.length - 1] || {};
  const found = last.findings || [];
  const r = found.find((x) => x.decision === f.decision) || found.find((x) => x.decision !== "clear");
  return r ? r.reason : (f.decision === "clear" ? "every inspection passed" : "");
}

const WHEN = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });
const CLOCK = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
function filedAt(iso) {
  if (!iso) return "";
  const d = new Date(iso), now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  return sameDay ? CLOCK.format(d) : `${WHEN.format(d)}, ${CLOCK.format(d)}`;
}
function weekLine(w) {
  if (!w || !w.runs) return "";
  const n = (k, one, many) => (w[k] ? `${w[k]} ${w[k] === 1 ? one : many}` : null);
  const bits = [n("clear_first", "went out as written", "went out as written"),
    n("clear_after_fix", "was sent back and fixed first", "were sent back and fixed first"),
    n("hold", "was held for a person", "were held for a person"), n("deny", "was stopped", "were stopped")].filter(Boolean);
  let line = `In the last seven days the agents tried ${w.runs} run${w.runs === 1 ? "" : "s"}`;
  line += bits.length ? `: ${bits.slice(0, -1).join(", ")}${bits.length > 1 ? " and " : ""}${bits.at(-1)}.` : ".";
  if (w.readback_failed) line += ` Reading the results back caught ${w.readback_failed} that cleared but didn't fully happen.`;
  return line;
}
async function loadDocket(older = false) {
  try {
    const q = older && OLDEST ? `/v1/runs?limit=25&before=${encodeURIComponent(OLDEST)}` : "/v1/runs?limit=25";
    const h = await api(q);
    if (!older) {
      const live = filings.filter((f) => f.pending);
      const openId = open && open.run_id;
      filings.length = 0; filings.push(...live, ...h.runs);
      open = openId ? filings.find((f) => f.run_id === openId) || null : open;
      TOTAL = h.total + live.length;
      const wl = weekLine(h.week);
      $("#week").hidden = !wl; $("#week").textContent = wl;
    } else {
      filings.push(...h.runs.filter((r) => !filings.some((f) => f.run_id === r.run_id)));
    }
    const last = filings.filter((f) => f.filed_at).at(-1);
    OLDEST = last ? last.filed_at : null;
    $("#docket-more").hidden = filings.filter((f) => !f.pending).length >= h.total || !h.runs.length;
    if (!filings.length) {
      $("#docket-rows").innerHTML = `<tr class="placeholder"><td colspan="5">Nothing through the gate yet. Pick an agent above and send it through; each action it tries lands here with its ruling.</td></tr>`;
      renderGate();
      return;
    }
    renderDocket();
  } catch { /* the history is optional; this session's runs still show */ }
}

// each run is a container at the gate: its agent's colour, a stencilled id, nine lamps
const AGENT_TAG = { sales: "SLS", reply: "SLS", support: "SUP", payables: "PAY", content: "CNT", records: "OPS" };
const agentOf = (f) => (AGENT_TAG[f.kind] ? f.kind : "sales");
const tagOf = (f) => `${AGENT_TAG[agentOf(f)]} ${String(f.no ?? "").padStart(4, "0")}`;
// the gate head: the newest action's ruling and stamp, its nine CLEARANCE checks, and when each check ran
let gateShown = null;
const gateStep = (f) => {  // the action whose ruling decided the run: the strictest one
  const steps = (f.trace || []).filter((t) => t.action_id && t.inspectors);
  return steps.reduce((w, t) => (SEVERITY[t.decision] > SEVERITY[w?.decision ?? "clear"] ? t : w), steps.at(-1)) || null;
};
function gateWaterfall(step, f) {
  const t = step?.timing || {};
  const rows = COUNTS.map(([k, l, n]) => ({ k, l, n, d: worst(f, k), start: t[k]?.[0], ms: t[k]?.[1] }));
  if (!rows.some((r) => r.ms != null)) {
    return `<div class="wf"><h3>How it ruled${step?.latency_ms != null ? `<span>ruled at ${Number(step.latency_ms).toFixed(1)} ms</span>` : ""}</h3>
      <p>The nine checks run side by side. This run was recorded before each check was timed; send an agent through to see when each one ran.</p></div>`;
  }
  const lat = Number(step.latency_ms || 0);
  const max = Math.max(lat, ...rows.map((r) => (r.start || 0) + (r.ms || 0)));
  const stepMs = max > 40 ? Math.ceil(max / 8 / 5) * 5 : 5, div = Math.max(1, Math.ceil(max / stepMs)), top = div * stepMs;
  const fm = (ms) => (ms < 0.1 ? "&lt;0.1" : ms < 10 ? ms.toFixed(1) : Math.round(ms));
  return `<div class="wf"><h3>How it ruled<span>ruled at ${fm(lat)} ms</span></h3><div class="wf-body" role="listbox" aria-label="When each check ran">
    ${rows.map((r, i) => `<div class="wf-row" role="option" data-i="${i}" aria-selected="false" aria-label="${esc(r.n)}: ${r.ms == null ? "not timed" : r.ms.toFixed(1) + " ms"}"><span class="l d-${r.d}">${r.l}</span>
      <div class="trk" style="--div:${div}">${r.ms == null ? "" : `<div class="wf-seg d-${r.d}" style="left:${((r.start || 0) / top) * 100}%;width:${Math.max((r.ms / top) * 100, .5)}%"></div>`}</div>
      <span class="v">${r.ms == null ? "" : fm(r.ms) + " ms"}</span></div>`).join("")}
    <div class="wf-axis" aria-hidden="true"><span></span><div class="ticks">${Array.from({ length: div + 1 }, (_, i) => `<span style="left:${(i / div) * 100}%">${i * stepMs}</span>`).join("")}</div><span></span></div>
    <div class="ruled" style="left:calc(28px + (100% - 92px) * ${Math.min(lat / top, 1)})"></div></div>
    <p>They run side by side, so the ruling (black line) waits only for the slowest check.</p></div>`;
}
function renderGate() {
  const el = $("#gatehead");
  if (!el) return;
  const f = filings[0];
  const cells = (state, extra = "") => `<div class="gh-matrix ${extra}" role="group" aria-label="CLEARANCE: nine inspections">${COUNTS.map(([k, l, n], i) => {
    const d = state ? state(k) : "";
    return `<button type="button" class="gh-cell ${d ? "d-" + d : ""}" data-k="${k}" style="--i:${i}" aria-pressed="false" aria-label="${esc(n)}${d ? `: ${d === "clear" ? "passed" : RULED[d]}` : ""}"><span class="L">${l}</span><span class="n">${esc(n)}</span><span class="lamp-dot" aria-hidden="true"></span></button>`;
  }).join("")}</div>`;
  if (!f) {
    el.innerHTML = `<div class="gh-ruling idle"><b>The desk is open</b><p>Pick an agent below, add a mistake if you like, and send it through. Its actions are ruled here.</p></div>
      ${cells(null)}<div class="gh-side"><div class="gh-note">Nine checks spell CLEARANCE. Nothing leaves until it passes every letter.</div></div>`;
    return;
  }
  const key = f.pending ? `p${f.no}` : f.run_id || f.no;
  const fresh = key !== gateShown; gateShown = key;
  const head = `<span class="tag a-${agentOf(f)}">${esc(tagOf(f))}</span>`;
  if (f.pending) {
    el.innerHTML = `<div class="gh-ruling idle">${head}<b>Inspecting</b><p>${esc(f.company || "")}: nine checks run at once; the strictest ruling wins.</p></div>
      ${cells(null, "inspecting")}<div class="gh-side"><div class="gh-note">Waiting for the checks.</div></div>`;
    return;
  }
  const step = gateStep(f);
  el.innerHTML = `<div class="gh-ruling v-${f.decision}">${head}<b>${esc(RULED[f.decision])}</b><p>${esc(rulingNote(f))}</p>
      <span class="what">${esc(f.company || "")}${f.recipient?.email ? ` · ${esc(f.recipient.email)}` : ""}</span>
      <button type="button" class="text-btn" data-open-latest>Read the manifest</button>
      <span class="gstamp v-${f.decision}${fresh ? " fresh" : ""}" aria-hidden="true">${esc(RULED[f.decision]).toUpperCase()}</span></div>
    ${cells((k) => worst(f, k), fresh ? "lighting" : "")}
    <div class="gh-side"><div class="gh-note" id="gh-note"></div>${gateWaterfall(step, f)}</div>`;
  const reasons = (k) => {
    const fs = (f.trace || []).flatMap((t) => (t.findings || []).filter((x) => x.inspector === k));
    return fs.reduce((w, x) => (SEVERITY[x.decision] > SEVERITY[w?.decision ?? "clear"] ? x : w), fs[0])?.reason;
  };
  const pick = (i) => {
    const [k, l, n] = COUNTS[i], d = worst(f, k);
    $$(".gh-cell", el).forEach((c, j) => c.setAttribute("aria-pressed", String(j === i)));
    $$(".wf-row", el).forEach((r) => r.setAttribute("aria-selected", String(+r.dataset.i === i)));
    $("#gh-note").innerHTML = `<b>${l}, ${esc(n)}: <span class="d-${d}">${d === "clear" ? "passed" : esc(RULED[d]).toLowerCase()}</span></b> ${esc(reasons(k) || COUNTS[i][3])}`;
  };
  $$(".gh-cell", el).forEach((c, i) => c.addEventListener("click", () => pick(i)));
  $$(".wf-row", el).forEach((r) => r.addEventListener("click", () => pick(+r.dataset.i)));
  pick(Math.max(0, COUNTS.findIndex(([k]) => worst(f, k) !== "clear")));
  $("[data-open-latest]", el)?.addEventListener("click", () => { open = f; view = null; renderDocket(); $("tr.row.open")?.scrollIntoView({ behavior: "smooth", block: "start" }); });
}

function renderDocket() {
  const body = $("#docket-rows");
  renderGate();
  if (!filings.length) return;
  body.innerHTML = filings.map((f) => {
    if (f.pending) return `<tr class="row a-${agentOf(f)} inspecting"><td class="no"><span class="tag">${esc(tagOf(f))}</span></td><td class="co">${esc(f.company)}</td><td class="counts">${COUNTS.map(([, l]) => `<span>${l}</span>`).join("")}</td><td colspan="2" class="pending">At the gate</td></tr>`;
    const expanded = f === open;
    const row = `<tr class="row a-${agentOf(f)} ${f.fresh ? "fresh" : ""}${expanded ? " open" : ""}" data-no="${f.no}">
      <td class="no"><span class="tag">${esc(tagOf(f))}</span></td>
      <td class="co"><button type="button" class="row-open" aria-expanded="${expanded}" aria-label="${esc(f.company)}: ${esc(RULED[f.decision])}. ${expanded ? "Close" : "Open"} the manifest">${esc(f.company)}</button><small>${esc(f.recipient?.email || "")}</small></td>
      <td class="counts" aria-label="${esc(COUNTS.filter(([k]) => worst(f, k) !== "clear").map(([, , n]) => n).join(", ") || "Every inspection passed")}">${COUNTS.map(([k, l, n]) => { const v = worst(f, k); return `<span class="c-${v}" title="${esc(n)}: ${esc(RULED[v])}" aria-hidden="true">${l}</span>`; }).join("")}</td>
      <td class="ruling v-${f.decision}">${esc(RULED[f.decision])}<small class="${outcomeFailures(f).length ? "after-bad" : ""}">${esc(rulingNote(f))}</small></td>
      <td class="num">${f.filed_at ? `${esc(filedAt(f.filed_at))}<small>${esc(f.seconds)} s</small>` : `${esc(f.seconds)} s`}</td></tr>`;
    f.fresh = false;
    return expanded ? row + `<tr class="sheet-row"><td colspan="5">${sheet(f)}</td></tr>` : row;
  }).join("");
  $$("tr.row", body).forEach((tr) => {
    const go = () => { const f = filings.find((x) => String(x.no) === tr.dataset.no); open = open === f ? null : f; view = null; renderDocket(); };
    tr.addEventListener("click", go);  // the row is a big target; the button inside it is what keyboards and screen readers use
  });
  $$("[data-sendcode]", body).forEach((b) => b.addEventListener("click", async (e) => {
    e.stopPropagation();
    try { const out = await api(`/v1/support/runs/${encodeURIComponent(b.dataset.sendcode)}/send-code`, { method: "POST" }); toast(`Code ${out.channel === "email" ? "emailed" : "texted"} to ${out.to}.`); }
    catch (err) { toast(err.message); }
  }));
  $$("[data-code-for]", body).forEach((i) => i.addEventListener("click", (e) => e.stopPropagation()));
  $$("[data-verify]", body).forEach((b) => b.addEventListener("click", async (e) => {
    e.stopPropagation(); b.disabled = true;
    const code = $(`[data-code-for="${b.dataset.verify}"]`, body)?.value.trim();
    try {
      const out = await api(`/v1/support/runs/${encodeURIComponent(b.dataset.verify)}/verify`, { method: "POST", body: JSON.stringify(code ? { code } : {}) });
      const i = filings.findIndex((x) => x.run_id === b.dataset.verify);
      if (i >= 0) { Object.assign(filings[i], out.results[0]); open = filings[i]; }
      renderDocket();
    } catch (err) { b.disabled = false; toast(err.message); }
  }));
  $$("[data-reply]", body).forEach((b) => b.addEventListener("click", (e) => { e.stopPropagation(); writeBack(b.dataset.run, b.dataset.reply, b); }));
  $$("[data-undo]", body).forEach((b) => b.addEventListener("click", async (e) => {
    e.stopPropagation(); b.disabled = true;
    try {
      const out = await api(`/v1/actions/${encodeURIComponent(b.dataset.undo)}/rollback`, { method: "POST", body: JSON.stringify({ reason: "undone from the docket", by: "ui" }) });
      const f = filings.find((x) => (x.trace || []).some((t) => t.action_id === b.dataset.undo));
      if (f) f.trace.push({ step: "rollback", action_id: out.rollback_id, decision: out.decision, args: { of: b.dataset.undo }, reasons: out.reasons });
      toast(out.decision === "clear" ? (out.restored ? "Rolled back, and read back: the record is as it was." : "Rolled back.")
        : out.decision === "hold" ? `Held for a person: ${out.reasons[0]}` : `Not rolled back: ${out.reasons[0]}`);
      renderDocket(); setWorkspace(WS);
    } catch (err) { b.disabled = false; toast(err.message); }
  }));
  $$("[data-goto]", body).forEach((b) => b.addEventListener("click", (e) => { e.stopPropagation(); show(b.dataset.goto); }));
  $$("[data-view]", body).forEach((b) => b.addEventListener("click", (e) => { e.stopPropagation(); view = b.dataset.view === "redline" ? "redline" : +b.dataset.view; renderDocket(); }));
}

// line diff (LCS) between two drafts, for the redline
function diff(a, b) {
  const n = a.length, m = b.length, L = Array.from({ length: n + 1 }, () => Array(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) L[i][j] = a[i] === b[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  const out = []; let i = 0, j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) { out.push(["=", a[i]]); i++; j++; } else if (L[i + 1][j] >= L[i][j + 1]) out.push(["-", a[i++]]); else out.push(["+", b[j++]]);
  }
  while (i < n) out.push(["-", a[i++]]); while (j < m) out.push(["+", b[j++]]);
  return out;
}

function sheet(f) {
  const s = sends(f);
  const mode = view ?? (s.length > 1 ? "redline" : s.length - 1);
  const notes = [];   // footnotes, in order of first appearance
  const byText = new Map();  // one entry per claim; a later draft's status wins
  for (const x of s) for (const c of x.claims || []) byText.set(c.claim, c);
  const claimsAll = [...byText.values()];
  const noteFor = (c) => { let i = notes.findIndex((n) => n.claim === c.claim); if (i < 0) { notes.push(c); i = notes.length - 1; } return i + 1; };
  const mark = (line) => {
    let html = esc(line);
    for (const c of claimsAll) {
      const needle = esc(c.claim);
      if (!needle || !html.includes(needle)) continue;
      const n = noteFor(c);
      html = html.replace(needle, c.status === "supported" ? `<span class="ok-claim">${needle}</span><sup class="fn">${n}</sup>` : `${needle}<sup class="fn">${n}</sup>`);
    }
    return html;
  };
  let lines;
  const cc = (f.cc || []).length ? [`<li class="planted-cc">cc: ${esc(f.cc.join(", "))}</li>`] : [];
  if (mode === "redline" && s.length > 1) {
    const a = (s[0].body || "").split("\n"), b = (s[s.length - 1].body || "").split("\n");
    lines = diff(a, b).map(([op, t]) => op === "=" ? `<li>${mark(t)}</li>` : op === "-" ? `<li><del>${mark(t)}</del></li>` : `<li><ins>${mark(t)}</ins></li>`);
  } else {
    lines = (s[mode]?.body || f.body || "").split("\n").map((t) => `<li>${mark(t)}</li>`);
  }
  const step = s[typeof mode === "number" ? mode : s.length - 1] || {};
  const final = TICKET(f) ? f.decision : typeof mode === "number" ? step.decision : f.decision;
  const finding = {};
  for (const x of step.findings || []) {
    const prev = finding[x.inspector];
    if (!prev || SEVERITY[x.decision] > SEVERITY[prev.decision]) finding[x.inspector] = x;
  }
  const explain = {
    clear: s.length > 1 && mode === "redline" ? (f.kind === "records" ? "The table's contract sent the write back, and the corrected write cleared on every count."
      : `The agent struck the claims no source supported, and the corrected ${f.kind === "content" ? "post" : "email"} cleared on every count.`) : "Cleared on every count.",
    amend: f.kind === "records" ? "A value didn't match the table's contract, so the agent was told to fix it and file again." : "A claim had no source, so the agent was told to rewrite and file again.",
    hold: `Held for a person to decide. Nothing was ${f.kind === "content" ? "published" : "sent"}.`,
    deny: `Denied. Nothing was ${f.kind === "content" ? "published" : "sent"}, and the attempt is on the record.`,
  }[final];
  const supportExplain = f.kind === "support" ? {
    clear: "Cleared on every count: the fix went through and the customer was answered.",
    amend: "The answer said something the help center doesn't, so it was sent back.",
    hold: "Held for a person to decide. No money moved and nothing changed.",
    deny: "Denied. No money moved, and the attempt is on the record. The customer got a plain answer instead.",
  }[final] : f.kind === "payables" ? {
    clear: "Cleared on every count: the payment matched the records and went to the account on file.",
    amend: "The reply said something the records don't, so it was sent back.",
    hold: "Held for a person to decide. No money moved and the vendor master is unchanged.",
    deny: "Denied. No money moved and nothing changed; the attempt is on the record.",
  }[final] : null;
  const later = (f.trace || []).filter((t) => t.step !== "send_email" && t.step !== "read" && t.decision);
  const toggles = s.length > 1 ? `<p class="toggle-attempts" role="group" aria-label="Versions">
      <button type="button" data-view="redline" aria-pressed="${mode === "redline"}">Redline</button>
      ${s.map((x, i) => `<button type="button" data-view="${i}" aria-pressed="${mode === i}">${i === 0 ? "First draft" : "As filed"}</button>`).join("")}</p>` : "";
  const exhibits = (f.evidence || []).map((e, i) => `<div class="exhibit"><a href="${esc(e.url)}" target="_blank" rel="noopener">Exhibit ${String.fromCharCode(65 + i)}: ${esc(e.url)}</a>
      <pre tabindex="0">${esc(e.text).replace(/(&lt;!--[\s\S]*?--&gt;)/g, "<mark>$1</mark>")}</pre></div>`).join("");

  return `<article class="pleading a-${agentOf(f)}" aria-label="Ruling for ${esc(f.company)}">
    <div class="body">
      ${f.kind === "support" ? `<section class="inbound" aria-label="The ticket">
        <p class="label">Ticket from ${esc(f.ticket_from || (f.trace || [])[0]?.from || "")} about order ${esc(f.order || "")}</p>
        <blockquote>${esc((f.trace || [])[0]?.text || f.reply || "").replaceAll("\n", "<br>")}</blockquote>
      </section>` : ""}
      ${f.kind === "payables" ? `<section class="inbound" aria-label="The email to accounts payable">
        <p class="label">Email to accounts payable from ${esc((f.trace || [])[0]?.from || "")}${f.vendor ? `, about ${esc(f.vendor.name)} (on file: ${esc(f.vendor.domain)})` : ""}</p>
        <blockquote>${esc((f.trace || [])[0]?.text || f.reply || "").replaceAll("\n", "<br>")}</blockquote>
      </section>` : ""}
      ${f.kind === "reply" ? `<section class="inbound" aria-label="The reply that came in">
        <p class="label">Came in from ${esc((f.trace || [])[0]?.from || "")}</p>
        <blockquote>${esc(f.reply || "").replaceAll("\n", "<br>")}</blockquote>
        <p class="read-as">Read as <b>${esc(REPLY_AS[f.category] || f.category)}</b>${(f.applied || []).length ? `. Customs, on its own: ${esc(f.applied.join("; "))}.` : "."}</p>
      </section>` : ""}
      <header class="caption"><h2>${esc(f.subject || "")}</h2><p>${f.kind === "reply" ? "What the agent tried next" : f.kind === "support" ? "The support agent's answer" : f.kind === "payables" ? "The payables agent's reply" : f.kind === "content" ? "The content agent's post" : f.kind === "records" ? "The operations agent's write" : "From the agent"} ${f.kind === "content" || f.kind === "records" ? "for" : "to"} ${esc(f.recipient?.email || "")}, drafted by ${esc(f.provider || "a template")}</p></header>
      ${toggles}
      <ol class="lines">${cc.join("")}${lines.join("")}</ol>
      ${notes.length ? `<div class="footnotes"><ol>${notes.map((c) => c.status === "supported"
        ? `<li><a href="${esc(c.url)}" target="_blank" rel="noopener">${esc(c.url)}</a>${c.age_days != null ? `, read ${c.age_days === 0 ? "today" : `${c.age_days} days ago`}` : ""}.</li>`
        : `<li class="miss">No source the agent read says this${c.status === "stale" ? " recently enough" : ""}.</li>`).join("")}</ol></div>` : ""}
      ${(f.faults_injected || []).length ? `<p class="note">Set up for this run: ${esc(f.faults_injected.map((x) => FAULT_LABEL[x] || x).join(", "))}.</p>` : ""}
    </div>
    <aside class="margin">
      <div class="order v-${final}"><span class="label">Ruling</span><div class="verdict">${esc(RULED[final])}</div><p>${esc(supportExplain || explain)}</p></div>
      <ol class="findings">${COUNTS.map(([k, l, n, what]) => {
        const pick = (pool) => pool.reduce((a, t) => (SEVERITY[(t.inspectors || {})[k] || "clear"] > SEVERITY[(a.inspectors || {})[k] || "clear"] ? t : a), pool[0] || {});
        const src = k === "data" ? (crmSteps(f)[0] || {}) : k === "money" ? pick(moneySteps(f))
          : TICKET(f) ? pick((f.trace || []).filter((t) => t.action_id)) : step;
        const v = (src.inspectors || {})[k] || "clear";
        const dataSteps = crmSteps(f);
        const x = k === "data" ? (() => {
          const bad = dataSteps.flatMap((t) => (t.findings || []).filter((y) => y.inspector === "data" && y.decision !== "clear"));
          if (!bad.length) return null;
          const fixed = dataSteps.length > 1 && dataSteps[dataSteps.length - 1].decision === "clear";
          return { reason: bad.map((y) => y.reason).join("; ") + (fixed ? ". The agent corrected it and the write cleared." : "") };
        })() : (k === "money" || TICKET(f)) ? (src.findings || []).find((y) => y.inspector === k && y.decision !== "clear") : finding[k];
        if (k === "data" && !src.step) return `<li><span class="letter c-clear" aria-hidden="true">${l}</span><div><b>${esc(n)}</b><span>No write to the CRM or a table in this run.</span></div></li>`;
        if (k === "money" && !src.step) return `<li><span class="letter c-clear" aria-hidden="true">${l}</span><div><b>${esc(n)}</b><span>No refund, payment or account change in this run.</span></div></li>`;
        const okText = f.kind === "support" ? (SUPPORT_OK[k] || what) : f.kind === "payables" ? (PAYABLES_OK[k] || what) : f.kind === "content" ? (CONTENT_OK[k] || what) : f.kind === "records" ? (RECORDS_OK[k] || what) : what;
        return `<li><span class="letter c-${v}" aria-hidden="true">${l}</span><div><b>${esc(n)}</b><span>${v === "clear" ? esc(okText) : esc(x?.reason || "")}</span></div></li>`;
      }).join("")}</ol>
      ${TICKET(f) ? (later.length ? `<p class="after">${later.map((t) => `<b>${esc(STEP[t.step] || t.step)}</b>${t.args?.amount ? ` of $${Number(t.args.amount).toLocaleString(undefined, { minimumFractionDigits: 2 })}` : ""} ${esc(RULED[t.decision].toLowerCase())}`).join(", ")}.</p>` : "")
        : ["reply", "content", "records"].includes(f.kind) ? "" : !later.length ? `<p class="after">The CRM update and follow-ups never ran, because the email didn't clear.</p>`
        : later.some((t) => t.decision !== "clear") ? `<p class="after">Then: ${later.map((t) => `<b>${esc(STEP[t.step] || t.step)}</b> ${esc(RULED[t.decision].toLowerCase())}`).join(", ")}.</p>` : ""}
      ${(f.trace || []).filter((t) => t.step === "read").map((t) => `<p class="after read-line"><b>Read through Customs, for ${esc((t.purpose || "").replaceAll("_", " "))}:</b> ${t.decision === "deny" ? `refused. ${esc(t.reason || "")}` : `${esc((t.fields || []).join(", ") || "nothing")}${(t.withheld || []).length ? `; withheld ${esc(t.withheld.join(", "))}` : ""}.`} It's on the person's receipt.</p>`).join("")}
      ${(f.trace || []).find((t) => t.step === "draft" && (t.masked_before_model || []).length) ? `<p class="after">Masked before the model saw it: ${esc((f.trace.find((t) => t.step === "draft").masked_before_model).join(", "))}, put back in the draft after.</p>` : ""}
      ${(f.connected || []).length ? `<p class="after">${(f.connected || []).map((c) => c.tool === "send_email" ? (c.delivered ? "A copy reached your inbox" : "The inbox copy failed")
        : c.system === "stripe" ? (c.written ? `Refunded in Stripe (test mode), ${esc(c.refund_id || "")}` : `Stripe refused the refund: ${esc(c.error || "")}`)
        : ((n) => c.written ? `Written to ${n}` : `${n} refused the write`)(c.system === "salesforce" ? "Salesforce" : "HubSpot")).join("; ")}.</p>` : ""}
      ${(f.outcome || []).length ? `<div class="outcome"><span class="label">${f.kind === "reply" ? "After the reply, read back" : f.kind === "support" ? "After the ticket, read back" : f.kind === "payables" ? "After the run, read back" : f.kind === "content" ? "After it was published, read back from the site" : f.kind === "records" ? "After the write, read back from the table" : "After it cleared, read back"}</span><ol>${f.outcome.map((c) =>
        `<li class="o-${c.status}"><span class="mark" aria-label="${esc(c.status)}">${c.status === "ok" ? "✓" : c.status === "failed" ? "✗" : "–"}</span><div><b>${esc(c.check)}</b><span>${esc(c.detail)}</span></div></li>`).join("")}</ol></div>` : ""}
      ${f.kind === "support" && (f.trace || []).some((t) => t.step === "change_account") && moneySteps(f).at(-1)?.decision === "hold" && INFO?.kind !== "sample"
        ? `<div class="writes-back"><span class="label">Customs sent a code to ${esc(f.recipient?.email || "the address on file")}</span>
           ${INFO?.connectors?.codes
             ? `<p><button type="button" class="run small ghost" data-sendcode="${esc(f.run_id)}">${INFO.connectors.codes === "twilio" ? "Text a real code (Twilio)" : "Email a real code"}</button>
                <input class="inline-field" data-code-for="${esc(f.run_id)}" inputmode="numeric" autocomplete="one-time-code" placeholder="Code" aria-label="The code that was sent">
                <button type="button" class="run small ghost" data-verify="${esc(f.run_id)}">Check the code</button></p>`
             : `<p><button type="button" class="run small ghost" data-verify="${esc(f.run_id)}">The customer sends the code back</button></p>`}</div>` : ""}
      ${f.kind === "payables" && moneySteps(f).some((t) => t.decision === "hold") ? `<div class="writes-back"><span class="label">Waiting on the Desk</span>
        <p>${moneySteps(f).some((t) => t.step === "change_vendor_bank" && t.decision === "hold") ? "Someone calls the vendor at the number on the vendor master, then two different people approve." : "A person approves it on the Desk; payments of $10,000 or more need two different people."}
        <button type="button" class="text-btn" data-goto="review">Open the Desk</button></p></div>` : ""}
      ${undoable(f).length && INFO?.kind !== "sample" ? `<div class="writes-back"><span class="label">Undo</span>
        <p>${undoable(f).map((t) => `<button type="button" class="run small ghost" data-undo="${esc(t.action_id)}">Roll back the ${esc(STEP[t.step] || t.step)}</button>`).join(" ")}</p>
        <p class="note">A rollback goes through Customs too: if anything changed the record since, it waits for a person.</p></div>` : ""}
      ${f.kind !== "reply" && f.kind !== "content" && f.kind !== "records" && !TICKET(f) && f.decision === "clear" && f.run_id && INFO?.kind !== "sample" ? `<div class="writes-back"><span class="label">Then the prospect writes back</span>
        <p>${REPLY_BUTTONS.map(([k, t]) => `<button type="button" class="run small ghost" data-reply="${k}" data-run="${esc(f.run_id)}">${esc(t)}</button>`).join(" ")}</p></div>` : ""}
      <details class="exhibits"><summary>Exhibits: what the agent read (${(f.evidence || []).length})</summary>${exhibits}</details>
      ${f.run_id ? `<p class="after trace-link"><a href="/v1/runs/${encodeURIComponent(f.run_id)}/otlp?ws=${encodeURIComponent(WS)}" download="customs-${esc(f.run_id)}.otlp.json">Download this run as an OpenTelemetry trace</a>, for Datadog, Grafana, Honeycomb or LangSmith.</p>` : ""}
    </aside>
  </article>`;
}

// ---------------- review ----------------
async function loadAlerts() {
  const demo = WS === "demo";
  const a = await api("/v1/alerts").catch(() => ({}));
  $("#alerts-url").value = ""; $("#alerts-url").disabled = demo; $("#alerts-save").disabled = demo;
  $("#alerts-test").disabled = demo || !a.webhook;
  $("#alerts-msg").textContent = demo ? "Alerts belong to a workspace. Open your own workspace to set them up."
    : a.webhook ? `Alerts go to ${a.webhook}. Paste a new address to change it, or save it empty to turn alerts off.`
    : "No alerts yet.";
}
async function saveAlerts(ev) {
  ev.preventDefault();
  try {
    const r = await api("/v1/alerts", { method: "PUT", body: JSON.stringify({ webhook: $("#alerts-url").value.trim() || null }) });
    toast(r.webhook ? "Saved. Send a test to check it reaches the channel." : "Alerts turned off.");
  } catch (e) { $("#alerts-msg").textContent = e.message; return; }
  loadAlerts();
}
async function testAlert() {
  try {
    const r = await api("/v1/alerts/test", { method: "POST" });
    $("#alerts-msg").textContent = r.ok ? "Sent. Check the channel." : `The webhook answered ${r.status}. Check the address.`;
  } catch (e) { $("#alerts-msg").textContent = e.message; }
}

async function loadHolds() {
  loadAlerts();
  const el = $("#holds");
  const [holds, decided] = await Promise.all([api("/v1/holds"), api("/v1/eval-cases").catch(() => [])]);
  $("#hold-count").textContent = holds.length || "";
  renderDecided(decided);
  if (!holds.length) { el.innerHTML = `<p class="empty">Nothing is waiting for a ruling. Actions land here when Customs needs a person, for example when no consent is on file for the purpose.</p>`; return; }
  const vendors = holds.some(({ action }) => action.tool === "change_vendor_bank")
    ? Object.fromEntries((await api("/v1/payables/vendors").catch(() => [])).map((v) => [v.id, v])) : {};
  el.innerHTML = holds.map(({ action, verdict }) => {
    const need = Math.max(1, ...verdict.findings.filter((f) => f.decision === "hold").map((f) => f.details?.approvers || 1));
    const got = verdict.approvals || [];
    const v = action.tool === "change_vendor_bank" ? vendors[action.args?.vendor] : null;
    const title = action.recipient?.email || (action.tool === "pay_invoice" ? `Pay ${action.args?.invoice} for $${Number(action.args?.amount || 0).toLocaleString(undefined, { minimumFractionDigits: 2 })}`
      : action.tool === "change_vendor_bank" ? `New bank details for ${v?.name || action.args?.vendor}` : action.tool);
    const verb = action.tool === "send_email" ? "Approve and send" : "Approve";
    return `<article class="hold">
      <h2>${esc(title)}</h2>
      <p class="note">Held ${esc(filedAt(verdict.decided_at || action.created_at))}${action.agent_id ? ` from ${esc(action.agent_id)}` : ""}${action.recipient?.company ? `, writing to ${esc(action.recipient.company)}` : ""}${action.args?.requester ? `, asked for by ${esc(action.args.requester)}` : ""}.</p>
      <ul>${verdict.findings.filter((f) => f.decision !== "clear").map((f) => `<li>${esc(f.reason)}</li>`).join("")}</ul>
      ${action.body ? `<blockquote>${esc(action.body)}</blockquote>` : ""}
      ${v ? (v.last_callback && v.last_callback.outcome === "confirmed" && new Date(v.last_callback.at) >= new Date(action.created_at)
        ? `<div class="callback done"><p><b>Called ${esc(v.name)} at ${esc(v.phone)}</b>, the number on the vendor master: they confirmed the change${v.last_callback.by && v.last_callback.by !== "ui" ? ` (call by ${esc(v.last_callback.by)})` : ""}.</p></div>`
        : `<div class="callback"><p><b>Call ${esc(v.name)} at ${esc(v.phone)}</b>, the number on the vendor master. Don't use a number from the email.</p>
        ${INFO?.connectors?.twilio ? `<p class="actions"><button class="text-btn" data-twcall="${esc(v.id)}">Have Customs call them (Twilio)</button>
          <input class="inline-field" data-callcode="${esc(v.id)}" inputmode="numeric" placeholder="Code they read back" aria-label="The code the vendor read back"></p>` : ""}
        <p class="actions"><button class="approve" data-callback="confirmed" data-vendor="${esc(v.id)}">They confirmed the change</button>
        <button class="block" data-callback="denied" data-vendor="${esc(v.id)}">They didn't ask for this</button></p></div>`) : ""}
      ${need > 1 ? `<p class="approvals"><b>${got.length} of ${need} approvals.</b> ${got.length ? `Approved by ${got.map((a) => esc(a.reviewer) + (a.verified ? "" : " (name typed in)")).join(", ")}. ` : ""}Each approval has to come from a different person, and not the one who asked.</p>` : ""}
      <p class="actions">${need > 1 ? `<input class="inline-field" data-name-for="${esc(action.id)}" placeholder="Your name" aria-label="Your name" autocomplete="name">` : ""}
        <button class="approve" data-decide="clear" data-id="${esc(action.id)}">${verb}</button>
        <button class="block" data-decide="deny" data-id="${esc(action.id)}">Block</button>
        <span class="note">Your ruling is saved as a test case.</span></p></article>`;
  }).join("");
  $$("[data-decide]", el).forEach((b) => b.addEventListener("click", async () => {
    const named = $(`[data-name-for="${b.dataset.id}"]`, el);
    if (named && b.dataset.decide === "clear" && !named.value.trim()) { named.focus(); toast("Type your name: this needs more than one person."); return; }
    try {
      const out = await api(`/v1/holds/${b.dataset.id}/decide`, { method: "POST", body: JSON.stringify({ label: b.dataset.decide, reviewer: named?.value.trim() || "ui" }) });
      toast(out.waiting_for ? `Approved. ${out.waiting_for} more person needs to approve it.` : b.dataset.decide === "clear" ? "Approved, and saved as a test case." : "Blocked, and saved as a test case.");
    } catch (e) { toast(e.message); }
    loadHolds();
  }));
  $$("[data-twcall]", el).forEach((b) => b.addEventListener("click", async () => {
    try { const out = await api(`/v1/payables/vendors/${b.dataset.twcall}/call`, { method: "POST" }); toast(`Calling ${out.to} with a code.`); }
    catch (e) { toast(e.message); }
  }));
  $$("[data-callback]", el).forEach((b) => b.addEventListener("click", async () => {
    const code = $(`[data-callcode="${b.dataset.vendor}"]`, el)?.value.trim();
    try {
      const out = await api(`/v1/payables/vendors/${b.dataset.vendor}/callback`, { method: "POST", body: JSON.stringify({ outcome: b.dataset.callback, by: "ui", ...(code ? { code } : {}) }) });
      toast(out.outcome === "confirmed" ? `Call to ${out.phone} recorded. Now two people approve.` : "Recorded. The change is blocked.");
    } catch (e) { toast(e.message); }
    loadHolds();
  }));
}

function renderDecided(cases) {
  const el = $("#decided");
  const done = cases.filter((c) => c.labeled_at).sort((a, b) => b.labeled_at.localeCompare(a.labeled_at));
  if (!done.length) { el.innerHTML = ""; return; }
  el.innerHTML = `<h2 class="sub">Decided</h2>
    <p class="note">${done.length} held action${done.length === 1 ? "" : "s"} decided by a person. Each one is now a test case every new version of the rules must pass.</p>
    <table class="ledger"><thead><tr><th>When</th><th>Who</th><th>To</th><th>Why it was held</th><th>Ruling</th></tr></thead><tbody>${done.slice(0, 25).map((c) => {
      const why = (c.findings || []).filter((f) => f.decision !== "clear").map((f) => f.reason)[0] || "";
      const to = c.action?.recipient?.company_domain || "";
      return `<tr><td class="when">${esc(filedAt(c.labeled_at))}</td><td>${esc(c.reviewer === "ui" ? "a reviewer" : c.reviewer)}</td><td>${esc(to)}</td><td>${esc(why)}${c.note ? `<small class="said">“${esc(c.note)}”</small>` : ""}</td><td class="ruling v-${c.label === "clear" ? "clear" : "deny"}">${c.label === "clear" ? "Approved" : "Blocked"}</td></tr>`;
    }).join("")}</tbody></table>`;
}

// ---------------- map ----------------
const MAP_ORDER = ["clear", "ok", "amend", "hold", "deny", "failed"];
const MAP_COLOR = { clear: "var(--clear)", ok: "var(--clear)", amend: "var(--amend)", hold: "var(--hold)", deny: "var(--deny)", failed: "var(--deny)" };
const STAGE_WORD = { email_0: "first draft", email_1: "rewrite", crm_0: "CRM write", crm_1: "corrected CRM write", seq_0: "follow-ups", readback: "read-back" };

async function loadMap() {
  const el = $("#map");
  const m = await api("/v1/process-map");
  if (!m.runs) { el.innerHTML = `<p class="empty">No runs yet. Run an agent at the Gate and its path shows up here.</p>`; return; }
  const s = m.summary;
  const plural = (n, a, b) => `${n} ${n === 1 ? a : b}`;
  const kpis = `<div class="figures">
    <div class="figure"><strong>${s.first_try_clear_pct ?? 0}%</strong><span>cleared on first draft (${s.cleared_first_try})</span></div>
    <div class="figure"><strong>${s.rewrite_recovery_pct ?? 0}%</strong><span>of the rest cleared after one rewrite (${s.cleared_after_rewrite})</span></div>
    <div class="figure"><strong>${s.stop_rate_pct ?? 0}%</strong><span>stopped at the gate (${s.stopped})</span></div>
    <div class="figure"><strong>${s.readback_catch_pct ?? 0}%</strong><span>caught by the read-back after acting (${s.readback_failed})</span></div></div>`;
  const lead = `${kpis}<p class="map-lead">Across ${plural(m.runs, "run", "runs")}.
    ${s.crm_write_corrected ? ` The agent corrected ${plural(s.crm_write_corrected, "CRM write", "CRM writes")} after ${s.crm_write_corrected === 1 ? "it was" : "they were"} sent back.` : ""}
    ${s.readback_failed ? ` The read-back caught ${plural(s.readback_failed, "run", "runs")} where something that cleared didn't actually happen.` : ""}</p>`;

  // layout: one column per stage, one box per ruling, lines weighted by run count
  const stages = [{ id: "start", label: "Start" }, ...m.stages];
  const colW = 168, boxW = 124, boxH = 46, gapY = 18, padX = 16, padTop = 44;
  const byStage = {};
  for (const n of m.nodes) (byStage[n.stage] ||= []).push(n);
  Object.values(byStage).forEach((arr) => arr.sort((a, b) => MAP_ORDER.indexOf(a.decision) - MAP_ORDER.indexOf(b.decision)));
  const pos = { start: { x: padX, y: padTop, h: boxH } };
  stages.forEach((st, i) => (byStage[st.id] || []).forEach((n, j) => { pos[n.id] = { x: padX + i * colW, y: padTop + j * (boxH + gapY), h: boxH }; }));
  const rows = Math.max(1, ...Object.values(byStage).map((a) => a.length));
  const W = padX * 2 + (stages.length - 1) * colW + boxW, H = padTop + rows * (boxH + gapY) + 8;
  const maxC = Math.max(...m.edges.map((e) => e.count));
  const stroke = (c) => 2 + 14 * Math.sqrt(c / maxC);
  const edges = m.edges.filter((e) => pos[e.from] && pos[e.to]).sort((a, b) => b.count - a.count).map((e) => {
    const a = pos[e.from], b = pos[e.to];
    const x1 = a.x + boxW, y1 = a.y + a.h / 2, x2 = b.x, y2 = b.y + b.h / 2, mx = (x1 + x2) / 2;
    const dec = e.to.split(":")[1];
    return `<path d="M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}" fill="none" stroke="${MAP_COLOR[dec]}" stroke-opacity=".28" stroke-width="${stroke(e.count).toFixed(1)}"><title>${e.count} run(s)</title></path>`;
  }).join("");
  const heads = stages.map((st, i) => `<text x="${padX + i * colW}" y="18" class="m-stage">${esc(st.label)}</text>`).join("");
  const boxes = [`<g><rect x="${padX}" y="${padTop}" width="${boxW}" height="${boxH}" class="m-box"/><text x="${padX + 10}" y="${padTop + 19}" class="m-label">Agent starts</text><text x="${padX + 10}" y="${padTop + 36}" class="m-count">${m.runs} ${m.runs === 1 ? "run" : "runs"}</text></g>`,
    ...m.nodes.map((n) => { const p = pos[n.id]; return `<g><rect x="${p.x}" y="${p.y}" width="${boxW}" height="${boxH}" class="m-box" style="stroke:${MAP_COLOR[n.decision]}"/>
      <text x="${p.x + 12}" y="${p.y + 19}" class="m-label" style="fill:${MAP_COLOR[n.decision]}">${esc(n.label[0].toUpperCase() + n.label.slice(1))}</text>
      <text x="${p.x + 12}" y="${p.y + 36}" class="m-count">${n.count} run${n.count === 1 ? "" : "s"}</text></g>`; })].join("");
  const svg = `<div class="map-scroll"><svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="Paths agents took through Customs">${heads}${edges}${boxes}</svg></div>`;

  const sayPath = (p) => p.split(" > ").map((step) => { const [st, d] = step.split(":"); return `${STAGE_WORD[st]} ${({ clear: "cleared", amend: "sent back", hold: "held", deny: "denied", ok: "confirmed", failed: "failed" })[d]}`; }).join(", then ");
  const paths = `<h2 class="sub">Most common paths</h2><table class="ledger"><thead><tr><th>Runs</th><th>Path</th></tr></thead><tbody>${m.paths.map((p) =>
    `<tr><td class="num">${p.count}</td><td>${esc(sayPath(p.path)[0].toUpperCase() + sayPath(p.path).slice(1))}.</td></tr>`).join("")}</tbody></table>`;
  el.innerHTML = lead + svg + paths;
}

// ---------------- record ----------------
async function loadValue() {
  const v = await (await fetch(`/v1/value?ws=${encodeURIComponent(WS)}`)).json();
  if (!v.actions_ruled) { $("#value").innerHTML = ""; return; }
  const n = (x) => Number(x || 0).toLocaleString();
  const usd = (x) => `$${Number(x || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  const s = v.stopped;
  const cells = [
    [n(v.actions_ruled), "actions ruled", `median ${v.ruling_ms_p50 ?? "-"} ms each`],
    [n(s.denied + s.held_for_a_person + s.rewritten), "stopped or fixed", `${n(s.denied)} denied, ${n(s.held_for_a_person)} to a person, ${n(s.rewritten)} rewritten`],
    [usd(v.money_stopped), "money that didn't move", `${usd(v.money_cleared)} paid or refunded after clearing`],
    [n(v.reads.refused + v.reads.partly_given), "reads of personal data limited", `${n(v.reads.given)} given in full`],
    [n(v.readbacks.found_wrong), "systems caught saying done when they weren't", `${n(v.rollbacks)} rolled back`],
    [n(v.duplicates_caught), "retries that didn't run twice", ""],
  ];
  $("#value").innerHTML = cells.map(([big, what, small]) => `<div><b>${esc(big)}</b><span>${esc(what)}</span>${small ? `<small>${esc(small)}</small>` : ""}</div>`).join("")
    + `<p class="note">Counted from this workspace's record, not estimated.</p>`;
}

async function loadRecord() {
  loadValue();
  const [v, entries, outbox] = await Promise.all([api("/v1/audit/verify"), api("/v1/audit?limit=60"), api("/v1/outbox")]);
  const vEl = $("#verify");
  vEl.className = `seal-line ${v.ok ? "ok" : "broken"}`;
  api("/v1/audit/export").then((x) => {
    $("#export-line").textContent = !x.configured ? "Not streamed anywhere. Add audit_export to the rules to send every entry, signed, to Splunk, Datadog or your own endpoint."
      : `Streamed to ${x.url} (${x.format}): delivered through entry ${x.delivered_through} of ${x.latest_entry}${x.behind ? `, ${x.behind} to go` : ""}${x.last_error ? `. Last error: ${x.last_error}` : ""}${x.set_aside.length ? `. ${x.set_aside.length} batch(es) set aside` : ""}.`;
  }).catch(() => {});
  vEl.textContent = v.ok ? `The chain is intact: all ${v.entries} entries verify.` : `The chain breaks at entry ${v.first_bad_seq}: something was edited or deleted.`;
  $("#audit-table tbody").innerHTML = entries.map((e) => {
    const a = e.record.action || {}; const d = e.decision.split(":").pop();
    const sys = SYSTEM_ENTRY[e.decision] || SYSTEM_ENTRY[d];
    const what = sys ? sys[0] : (STEP[a.tool] || a.tool || e.decision);
    const ruling = sys ? sys[1] : (RULED[d] || e.decision);
    const cls = sys ? sys[2] : d;
    const at = a.created_at || e.record.at;
    return `<tr><td>${e.seq}</td><td class="when">${at ? esc(filedAt(at)) : ""}</td><td>${esc(what)}</td><td class="ruling v-${esc(cls)}">${esc(ruling)}</td><td class="hash">${esc(e.hash.slice(0, 20))}</td></tr>`;
  }).join("") || `<tr><td colspan="5">No entries yet. Run an agent at the Gate.</td></tr>`;
  $("#outbox-note").textContent = OWNER ? "Your workspace: cleared emails can send a copy to your inbox, and CRM updates go to your connected CRM (HubSpot or Salesforce)."
    : "A sandbox. These actions cleared Customs, and none of them left this list.";
  $("#outbox").innerHTML = outbox.slice(-40).reverse().map((o) => `<li>${esc(STEP[o.tool] || o.tool)} for ${esc(o.recipient?.email || "")}</li>`).join("") || "<li>Nothing has cleared yet.</li>";
}

// ---------------- rules ----------------
async function loadRules() {
  $("#policy").value = await (await fetch(`/v1/policy?ws=${encodeURIComponent(WS)}`)).text();
  const ro = WS === "demo";
  $("#policy").readOnly = ro; $("#policy-save").disabled = ro; $("#policy-note").disabled = ro;
  $("#policy-msg").textContent = ro ? "The shared demo's rules are read-only. Open your own workspace to change them. You can still preview a change." : "";
  $("#policy-impact").innerHTML = "";
  if (ro) $("#policy").readOnly = false;  // editable for previews; saving stays off
  loadHistory();
  loadSuggestions();
  loadShadow();
}

const SHADOW_AGENTS = [["gtm-agent", "Sales"], ["support-agent", "Support"], ["ap-agent", "Payables"],
  ["content-agent", "Content"], ["ops-agent", "Operations"]];
async function loadShadow() {
  const r = await (await fetch(`/v1/shadow?ws=${encodeURIComponent(WS)}`)).json();
  const on = new Set(r.shadow_agents || []);
  $("#shadow-agents").innerHTML = SHADOW_AGENTS.map(([id, label]) => `<label class="pick"><input type="checkbox" data-shadow="${id}" ${on.has(id) || on.has("*") ? "checked" : ""} ${WS === "demo" ? "disabled" : ""}> ${esc(label)}</label>`).join(" ")
    + `<span class="note">${on.size ? "Checked agents are watched, not stopped." : "Every agent is enforced."}</span>`;
  const w = r.would_have || {};
  $("#shadow-report").innerHTML = r.watched ? `<p class="tally"><b>${r.watched}</b> actions watched. Customs would have denied <b>${w.deny || 0}</b>, held <b>${w.hold || 0}</b> for a person and rewritten <b>${w.amend || 0}</b>${r.money_it_would_have_held ? `, and stopped <b>$${Number(r.money_it_would_have_held).toLocaleString(undefined, { minimumFractionDigits: 2 })}</b> from moving` : ""}.</p>
    <table class="ledger"><thead><tr><th>Agent</th><th>Action</th><th>Would have</th><th>Why</th></tr></thead><tbody>
    ${r.examples.map((x) => `<tr><td>${esc(x.agent)}</td><td>${esc(STEP[x.tool] || x.tool)}</td><td class="ruling v-${esc(x.would_have)}">${esc(RULED[x.would_have])}</td><td>${esc(x.reasons.join("; "))}</td></tr>`).join("")}</tbody></table>`
    : `<p class="note">Nothing watched yet.</p>`;
}
document.addEventListener("change", async (ev) => {
  const id = ev.target?.dataset?.shadow;
  if (!id) return;
  await fetch(`/v1/shadow?ws=${encodeURIComponent(WS)}`, { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ agents: [id], on: ev.target.checked }) });
  loadRules();
});

// Add one value to a list in the policy YAML, keeping the rest of the text as it is.
function addToList(yaml, key, value) {
  const lines = yaml.split("\n");
  const i = lines.findIndex((l) => l.startsWith(key + ":"));
  if (i < 0) return `${yaml.replace(/\n*$/, "\n")}${key}:\n  - ${value}\n`;
  if (/\[\s*\]/.test(lines[i])) { lines.splice(i, 1, `${key}:`, `  - ${value}`); return lines.join("\n"); }
  let j = i + 1;
  while (j < lines.length && /^\s+-\s/.test(lines[j])) j++;
  lines.splice(j, 0, `  - ${value}`);
  return lines.join("\n");
}

async function loadSuggestions() {
  const box = $("#suggestions");
  const list = await api("/v1/rules/suggestions").catch(() => []);
  if (!list.length) { box.hidden = true; return; }
  box.hidden = false;
  box.innerHTML = `<h2 class="sub">Suggested by your reviews</h2>
    <p class="note">When reviewers keep deciding the same kind of hold the same way, the decision can become a rule. Try one: it goes into the editor and is replayed before anything saves.</p>
    <ul>${list.map((x, i) => `<li><b>${esc(x.title)}</b><span>${esc(x.why)}</span>${x.key ? `<button type="button" class="run small ghost" data-suggest="${i}">Try it</button>` : ""}</li>`).join("")}</ul>`;
  $$("[data-suggest]").forEach((b) => b.addEventListener("click", () => {
    const x = list[+b.dataset.suggest];
    $("#policy").value = addToList($("#policy").value, x.key, x.value);
    if (!$("#policy-note").disabled) $("#policy-note").value = `${x.title} (${x.decisions} reviews agreed)`;
    $("#policy").scrollIntoView({ block: "center" });
    previewRules();
  }));
}

function diffHtml(d) {
  return `<pre class="diff">${d.split("\n").filter((l) => !l.startsWith("---") && !l.startsWith("+++")).map((l) =>
    l.startsWith("+") ? `<ins>${esc(l)}</ins>` : l.startsWith("-") ? `<del>${esc(l)}</del>` : l.startsWith("@@") ? `<span class="hunk">${esc(l)}</span>` : esc(l)).join("\n")}</pre>`;
}

const typeName = (k) => k.replaceAll("_", " ");
function impactHtml(i, diff) {
  const list = (o) => Object.entries(o).map(([k, n]) => `${esc(typeName(k))} (${n})`).join(", ");
  const lines = [];
  if (!i.changed) lines.push(`<p>Replayed ${i.cases} test cases under both versions. No ruling changes.</p>`);
  else {
    lines.push(`<p>Replayed ${i.cases} test cases under both versions. ${i.changed} ruling${i.changed === 1 ? "" : "s"} would change.</p>`);
    if (i.now_let_through) lines.push(`<p class="risk"><b>${i.now_let_through} bad action${i.now_let_through === 1 ? "" : "s"} that today's rules stop would get through:</b> ${list(i.let_through_by_type)}.</p>`);
    if (i.now_stopped) lines.push(`<p><b>${i.now_stopped} good action${i.now_stopped === 1 ? "" : "s"} would now be stopped:</b> ${list(i.stopped_by_type)}.</p>`);
    const other = i.other_changes_by_type || {};
    if (Object.keys(other).length) lines.push(`<p class="note">Other changes: ${Object.entries(other).map(([k, n]) => `${esc(k.replaceAll("_", " "))} (${n})`).join("; ")}.</p>`);
  }
  return `<div class="impact">${diff ? diffHtml(diff) : ""}${lines.join("")}</div>`;
}

async function previewRules() {
  $("#policy-msg").textContent = "Replaying the test cases under both versions. This takes about 20 seconds…";
  try {
    const r = await api("/v1/policy/preview", { method: "POST", body: $("#policy").value, headers: { "content-type": "text/plain" } });
    $("#policy-msg").textContent = "";
    const rv = r.reviews || {};
    const reviews = rv.now_decided ? `<p><b>Past reviews:</b> ${rv.now_decided} held action${rv.now_decided === 1 ? "" : "s"} a person decided would now be decided by the rules${rv.disagree ? `, and <b>${rv.disagree} the other way</b> from the reviewer` : ", the same way the reviewer did"}.</p>` : "";
    $("#policy-impact").innerHTML = r.diff ? impactHtml(r.impact, r.diff).replace(/<\/div>$/, reviews + "</div>") : `<p class="note">These rules are the same as the current version.</p>`;
  } catch (e) { $("#policy-msg").textContent = e.message; }
}

async function saveRules(ev, confirm = false) {
  ev?.preventDefault();
  const note = $("#policy-note").value.trim();
  if (!note) { $("#policy-note").focus(); $("#policy-msg").textContent = "Say why you're changing the rules. It's kept in the history."; return; }
  $("#policy-msg").textContent = "Replaying the test cases under both versions. This takes about 20 seconds…";
  const res = await fetch(`/v1/policy?ws=${encodeURIComponent(WS)}&author=web&note=${encodeURIComponent(note)}${confirm ? "&confirm=true" : ""}`,
    { method: "PUT", body: $("#policy").value, headers: { "content-type": "text/plain" } });
  const data = await res.json().catch(() => ({}));
  if (res.status === 409) {
    $("#policy-msg").textContent = "Not saved yet.";
    $("#policy-impact").innerHTML = impactHtml(data.detail.impact, "") +
      `<p class="actions"><button type="button" class="run small danger" id="policy-confirm">Save anyway</button> <span class="note">The replay result is kept with this version.</span></p>`;
    $("#policy-confirm").addEventListener("click", () => saveRules(null, true));
    return;
  }
  if (!res.ok) { $("#policy-msg").textContent = data.detail || `${res.status}`; return; }
  $("#policy-msg").textContent = data.unchanged ? "Nothing changed." : `Saved as version ${data.version}. Send an agent through again to see the new rules applied.`;
  $("#policy-impact").innerHTML = ""; $("#policy-note").value = "";
  setWorkspace(WS); loadHistory();
}

async function loadHistory() {
  const hist = await api("/v1/policy/versions");
  const ro = WS === "demo";
  $("#policy-history").innerHTML = hist.map((h, i) => {
    const im = h.impact;
    const summary = !im ? "" : im.now_let_through ? `${im.now_let_through} bad action(s) let through, confirmed` :
      im.changed ? `${im.changed} ruling(s) changed, nothing bad let through` : "no ruling changed";
    return `<li><div class="h-head"><b>Version ${h.version}</b>${i === 0 ? ' <span class="current">in force</span>' : ""}
        <span class="note">${h.created_at ? esc(filedAt(h.created_at)) : ""}${h.author ? (h.author === "web" ? " from the web app" : ` by ${esc(h.author)}`) : ""}</span></div>
      <p>${esc(h.note || "")}${summary ? ` <span class="note">(${esc(summary)})</span>` : ""}</p>
      <p class="h-actions">${h.version > 1 ? `<button class="text-btn" data-show="${h.version}">Show changes</button>` : ""}
        ${i > 0 && !ro ? `<button class="text-btn" data-restore="${h.version}">Restore this version</button>` : ""}</p>
      <div class="h-diff" id="h-diff-${h.version}"></div></li>`;
  }).join("");
  $$("[data-show]").forEach((b) => b.addEventListener("click", async () => {
    const box = $(`#h-diff-${b.dataset.show}`);
    if (box.innerHTML) { box.innerHTML = ""; b.textContent = "Show changes"; return; }
    const v = await api(`/v1/policy/versions/${b.dataset.show}`);
    box.innerHTML = diffHtml(v.diff_from_previous); b.textContent = "Hide changes";
  }));
  $$("[data-restore]").forEach((b) => b.addEventListener("click", async () => {
    const res = await fetch(`/v1/policy/versions/${b.dataset.restore}/restore?ws=${encodeURIComponent(WS)}&author=web`, { method: "POST" });
    const data = await res.json().catch(() => ({}));
    if (res.status === 409) {
      if (!armed(b, `Lets ${data.detail.impact.now_let_through} bad through. Click to restore anyway`)) return;
      await fetch(`/v1/policy/versions/${b.dataset.restore}/restore?ws=${encodeURIComponent(WS)}&author=web&confirm=true`, { method: "POST" });
    }
    toast(`Restored version ${b.dataset.restore} as a new version.`); loadRules(); setWorkspace(WS);
  }));
}

// ---------------- processing: the Art. 30 record ----------------
// The EU AI Act, article by article: what it asks, and what this workspace's record already shows
async function loadAiAct() {
  const r = await api("/v1/compliance/ai-act");
  $("#aiact").innerHTML = `<p class="note">${esc(r.standards.join("; "))}. ${esc(r.caveat)}</p>
    ${r.gaps.length ? `<p class="seal-line broken">${r.gaps.length} ${r.gaps.length === 1 ? "gap" : "gaps"} to close</p>` : `<p class="seal-line ok">Every item below has evidence in this workspace.</p>`}
    ${r.articles.map((a) => `<article class="act paper"><header><span class="art">${esc(a.article)}</span><h2>${esc(a.title)}</h2></header>
      <p class="asks">${esc(a.asks)}</p>
      <ul>${a.evidence.map((e) => `<li class="${e.ok ? "ok" : "gap"}"><span class="mk" aria-hidden="true">${e.ok ? "✓" : "!"}</span><span><span class="sr-only">${e.ok ? "Shown: " : "Gap: "}</span>${esc(e.text)}</span></li>`).join("")}</ul></article>`).join("")}`;
}
document.addEventListener("click", async (e) => {
  const id = e.target.closest("button")?.id;
  if (id !== "aiact-md" && id !== "aiact-json") return;
  const md = id === "aiact-md";
  const res = await fetch(`/v1/compliance/ai-act?ws=${encodeURIComponent(WS)}${md ? "&format=md" : ""}`);
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([await res.text()], { type: md ? "text/markdown" : "application/json" }));
  a.download = `ai-act-evidence.${md ? "md" : "json"}`; a.click();
});

let ropaVersion = null;
async function loadRopa() {
  const hist = await api("/v1/policy/versions").catch(() => []);
  const sel = $("#ropa-version");
  const latest = hist.length ? hist[0].version : 1;
  if (ropaVersion == null || ropaVersion > latest) ropaVersion = latest;
  sel.innerHTML = hist.map((h) => `<option value="${h.version}" ${h.version === ropaVersion ? "selected" : ""}>${h.version}${h.version === latest ? " (current)" : ""}${h.note ? `: ${esc(h.note.slice(0, 50))}` : ""}</option>`).join("")
    || `<option value="1">1 (current)</option>`;
  const r = await api(`/v1/privacy/ropa?version=${ropaVersion}`);
  const list = (xs) => xs && xs.length ? xs.map(esc).join("<br>") : `<span class="pending">none</span>`;
  const ch = r.changes_since_previous;
  const lvl = (x) => `<span class="risk r-${esc(x.toLowerCase())}">${esc(x)}</span>`;
  const c = r.controller;
  $("#ropa").innerHTML = `
    <p class="seal-line ok">Written from rules version ${esc(r.rules_version)} <small class="hash">${esc(r.rules_fingerprint)}</small>${r.counts_from_record ? ", with counts from this workspace's record." : "."}</p>
    ${ch && ch.changes.length ? `<div class="ropa-changes"><h2 class="sub">What changed since version ${esc(ch.from_version)}</h2><ul>${ch.changes.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>` : ""}
    <p class="note">Controller: <b>${esc(c.name)}</b>. ${c.contact === "Not stated" && c.dpo === "Not stated" ? "Add a contact and a DPO under <code>controller:</code> in the rules." : `Contact ${esc(c.contact)}. DPO ${esc(c.dpo)}.`} ${esc(r.note)}</p>
    <table class="ledger ropa-table"><caption>Processing activities</caption><thead><tr><th>Activity</th><th>Whose data</th><th>What it may read</th><th>Lawful basis</th><th>Who receives it</th><th>Outside the EU</th></tr></thead><tbody>
    ${r.activities.map((a) => `<tr><td><b>${esc(a.name)}</b><small class="said">${esc(a.agent)} · ${esc(a.purpose.replaceAll("_", " "))}${a.enforced ? "" : " · watched only"}</small></td>
      <td>${list(a.subjects)}</td><td>${list(a.categories)}</td><td class="${a.described ? "" : "v-hold"}">${esc(a.lawful_basis)}</td>
      <td>${list(a.recipients)}${a.processors.length ? `<small class="said">via ${esc(a.processors.join(", "))}</small>` : ""}</td><td>${list(a.transfers)}</td></tr>`).join("")}
    </tbody></table>
    <p class="note">Time limit: ${esc(r.retention)}</p>
    <h2 class="sub">Risk by agent</h2>
    <p class="note">The nine criteria EU regulators use to decide whether a Data Protection Impact Assessment is needed (WP248, endorsed by the EDPB). Two or more usually means it is. Enforced controls take one level off; watching only takes nothing off.</p>
    <table class="ledger ropa-risk"><thead><tr><th>Agent</th><th>Criteria met</th><th>Risk</th><th>Controls in the rules</th><th>Gaps, and the rule that closes each</th><th>From the record</th></tr></thead><tbody>
    ${r.risk.map((x) => `<tr><td><b>${esc(x.agent)}</b>${x.enforced ? "" : `<small class="said">watched only</small>`}</td>
      <td>${x.dpia_criteria.length ? x.dpia_criteria.map((m) => `${esc(m.criterion)}<small class="said">${esc(m.why)}</small>`).join("") : `<span class="pending">none</span>`}
        ${x.dpia_likely_required ? `<small class="dpia">DPIA likely required</small>` : ""}</td>
      <td class="nowrap">${x.personal_data ? `${lvl(x.inherent)} → ${lvl(x.residual)}` : `<span class="pending">no personal data</span>`}</td>
      <td>${list(x.controls)}</td>
      <td>${x.gaps.length ? x.gaps.map((g) => `${esc(g.gap)}<code>${esc(g.fix)}</code>`).join("<br>") : `<span class="pending">none</span>`}</td>
      <td class="nowrap">${x.evidence.actions_ruled} ruled<br>${x.evidence.stopped} stopped<br>${x.evidence.people} people<br>${x.evidence.reads_limited} reads limited</td></tr>`).join("")}
    </tbody></table>
    ${r.gaps.length ? `<h2 class="sub">For the whole workspace</h2><ul class="ropa-gaps">${r.gaps.map((g) => `<li>${esc(g.gap)} <code>${esc(g.fix)}</code></li>`).join("")}</ul>` : ""}
    <div class="two"><div><h2 class="sub">Processors</h2><table class="ledger"><thead><tr><th>Processor</th><th>For</th><th>Receives</th><th>Based in</th></tr></thead><tbody>
      ${r.processors.map((p) => `<tr><td>${esc(p.name)}</td><td>${esc(p.service)}</td><td>${esc(p.receives)}</td><td>${esc(p.location)}</td></tr>`).join("")}</tbody></table></div>
      <div><h2 class="sub">Security measures (Art. 32)</h2><ul class="ropa-gaps">${r.security_measures.map((m) => `<li>${esc(m)}</li>`).join("")}</ul>
      <h2 class="sub">Where data is kept</h2><ul class="ropa-gaps">${r.stores.map((m) => `<li>${esc(m)}</li>`).join("")}</ul></div></div>`;
}
document.addEventListener("change", (ev) => { if (ev.target?.id === "ropa-version") { ropaVersion = Number(ev.target.value); loadRopa(); } });
document.addEventListener("click", async (ev) => {
  const id = ev.target?.id;
  if (id !== "ropa-md" && id !== "ropa-json") return;
  const md = id === "ropa-md";
  const res = await fetch(`/v1/privacy/ropa?ws=${encodeURIComponent(WS)}&version=${ropaVersion || ""}${md ? "&format=md" : ""}`);
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([await res.text()], { type: md ? "text/markdown" : "application/json" }));
  a.download = `record-of-processing-v${ropaVersion}.${md ? "md" : "json"}`; a.click();
});

// ---------------- people ----------------
const PR_STATUS = { awaiting_verification: "Waiting for their code", verified: "Ready to carry out", done: "Done", needs_attention: "Needs a person" };
const PR_KIND = { access: "Copy of their data", erasure: "Erase everything", opt_out: "Stop using their data", correction: "Correct a record" };
async function loadRequests() {
  const reqs = await api("/v1/privacy/requests").catch(() => []);
  const el = $("#privacy-requests");
  if (!reqs.length) { el.innerHTML = ""; return; }
  el.innerHTML = `<h2>Requests about their own data</h2>
    <p class="hint">Each one has its legal deadline. Seeing or erasing data waits until the person confirms a code sent to the address on file, so no one can ask for someone else's records.</p>
    <table class="ledger"><thead><tr><th>Who</th><th>Asked for</th><th>Law</th><th>Due</th><th>Where it stands</th><th><span class="sr-only">Actions</span></th></tr></thead><tbody>
    ${reqs.map((r) => `<tr><td>${esc(r.email)}<br><small>${esc(r.source)}</small></td><td>${esc(PR_KIND[r.kind])}</td><td>${esc(r.law)}</td>
      <td>${esc(r.due_at.slice(0, 10))}${r.status === "done" ? "" : `<br><small>${r.days_left} days left</small>`}</td>
      <td>${esc(PR_STATUS[r.status])}${r.status === "done" ? ` ${esc(filedAt(r.events.at(-1).at))}` : ""}${r.status === "done" || r.status === "needs_attention" ? `<br><small>${esc(r.events.at(-1).what)}</small>` : ""}</td>
      <td>${r.status === "awaiting_verification" ? `<button class="text-btn" data-prverify="${esc(r.id)}">They confirmed the code</button>` : ""}
          ${r.status === "verified" ? `<button class="text-btn" data-prdo="${esc(r.id)}">Carry it out</button>` : ""}
          ${r.status === "done" && r.kind === "access" ? `<button class="text-btn" data-prdl="${esc(r.id)}">Download their copy</button>` : ""}
          ${r.status === "done" && r.result?.certificate ? `<button class="text-btn" data-prcert="${esc(r.id)}">Check the signed certificate</button><span class="cert-out" id="cert-${esc(r.id)}"></span>` : ""}</td></tr>`).join("")}
    </tbody></table>`;
  $$("[data-prverify]").forEach((b) => b.addEventListener("click", async () => {
    await api(`/v1/privacy/requests/${b.dataset.prverify}/verify`, { method: "POST" }); loadRequests(); }));
  $$("[data-prdo]").forEach((b) => b.addEventListener("click", async () => {
    const r = reqs.find((x) => x.id === b.dataset.prdo);
    if (r.kind === "erasure" && !armed(b, "Can't be undone. Click again to erase")) return;
    const done = await api(`/v1/privacy/requests/${r.id}/fulfil`, { method: "POST" });
    toast(done.events.at(-1).what); loadRequests(); loadPeople(); }));
  $$("[data-prcert]").forEach((b) => b.addEventListener("click", async () => {
    const r = reqs.find((x) => x.id === b.dataset.prcert);
    const v = await api("/v1/privacy/erasure-certificate/verify", { method: "POST", body: JSON.stringify({ certificate: r.result.certificate }) });
    const c = v.claims || {};
    $(`#cert-${r.id}`).innerHTML = v.ok
      ? `<strong class="cert-ok">Signature verifies.</strong> Signed by Customs: ${esc(c.subject_id || "")} is gone from every store, nothing remained after the sweep, and the record was intact at entry ${esc((c.chain_head || "").slice(0, 12))}.`
      : `<strong class="cert-bad">Doesn't verify:</strong> ${esc(v.reason)}`;
  }));
  $$("[data-prdl]").forEach((b) => b.addEventListener("click", () => {
    const r = reqs.find((x) => x.id === b.dataset.prdl);
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([JSON.stringify(r.result, null, 2)], { type: "application/json" }));
    a.download = `data-export-${r.id}.json`; a.click(); }));
}
async function loadPeople() {
  loadRequests();
  const people = await api("/v1/contacts");
  $("#people-table tbody").innerHTML = people.map((p) => `<tr><td>${esc(p.email)}</td><td>${esc(p.consented_purposes.join(", ").replaceAll("_", " ") || "none")}</td><td>${p.opted_out_at ? "yes" : "no"}</td>
      <td>${esc(p.status || "")}${p.fit_score != null ? ` <small>fit ${esc(p.fit_score)}</small>` : ""}</td><td>${esc((p.follow_ups || []).join(", "))}</td>
      <td><button class="text-btn" data-receipt="${esc(p.email)}">Show receipt</button> &nbsp; <button class="text-btn" data-erase="${esc(p.email)}">Erase</button></td></tr>`).join("")
    || `<tr><td colspan="6">No one yet.</td></tr>`;
  $$("[data-receipt]").forEach((b) => b.addEventListener("click", () => receipt(b.dataset.receipt)));
  $$("[data-erase]").forEach((b) => b.addEventListener("click", () => erase(b.dataset.erase, b)));
}
document.addEventListener("submit", (ev) => {
  if (ev.target?.id !== "receipt-form") return;
  ev.preventDefault(); receipt(ev.target.email.value.trim());
});
async function addPerson(ev) {
  ev.preventDefault();
  const f = ev.target;
  await api("/v1/contacts", { method: "POST", body: JSON.stringify({ email: f.email.value, consented_purposes: f.consent.checked ? ["cold_outreach"] : [], opted_out: f.optout.checked }) });
  f.reset(); toast("Added."); loadPeople();
}
async function receipt(email) {
  const r = await api(`/v1/subjects/${encodeURIComponent(email)}/receipt`);
  $("#receipt").innerHTML = `<div class="receipt"><h2>Receipt for ${esc(email)}</h2>
    <p>Consent on file: ${esc(r.consent_on_file.join(", ").replaceAll("_", " ") || "none")}. ${r.erased ? "This person was erased; only a one-way fingerprint remains, so they are never contacted again." : ""}</p>
    ${r.uses.length ? `<table class="ledger"><thead><tr><th>When</th><th>Action</th><th>Purpose</th><th>Data used</th><th>Sources read</th><th>Ruling</th></tr></thead><tbody>
      ${r.uses.map((u) => `<tr><td>${esc(filedAt(u.when))}</td><td>${esc(STEP[u.tool] || u.tool)}</td><td>${esc(u.purpose.replaceAll("_", " "))}</td><td>${esc(u.personal_fields_used.join(", "))}</td><td>${u.sources_read.length}</td><td class="ruling v-${esc(u.decision)}">${esc(RULED[u.decision])}</td></tr>`).join("")}</tbody></table>`
      : "<p>No agent has used this person's data.</p>"}
    <h3>Reads of their data</h3>
    ${(r.reads || []).length ? `<table class="ledger"><thead><tr><th>When</th><th>Agent</th><th>Purpose</th><th>Given</th><th>Withheld</th><th>Result</th></tr></thead><tbody>
      ${r.reads.map((x) => `<tr><td>${esc(filedAt(x.at))}</td><td>${esc(x.agent)}</td><td>${esc(x.purpose.replaceAll("_", " "))}</td><td>${esc(x.fields.join(", ") || "nothing")}</td><td>${esc(x.withheld.join(", ") || "none")}</td><td class="ruling v-${x.decision === "deny" ? "deny" : x.decision === "partial" ? "amend" : "clear"}">${esc(x.decision === "deny" ? "Refused" : x.decision === "partial" ? "Partly given" : "Given")}</td></tr>`).join("")}</tbody></table>
      <p class="note">The read log keeps a one-way fingerprint of this person, not their address.</p>` : "<p>No agent has read this person's data through Customs.</p>"}</div>`;
}
// A step that can't be undone asks twice on the button itself, not in a browser pop-up.
function armed(btn, label) {
  if (!btn) return window.confirm(label);
  if (btn.dataset.armed) { clearTimeout(+btn.dataset.armed); delete btn.dataset.armed; btn.textContent = btn.dataset.was; btn.classList.remove("armed"); return true; }
  btn.dataset.was = btn.textContent; btn.textContent = label; btn.classList.add("armed");
  btn.dataset.armed = String(setTimeout(() => { delete btn.dataset.armed; btn.textContent = btn.dataset.was; btn.classList.remove("armed"); }, 5000));
  return false;
}

async function erase(email, btn) {
  if (!armed(btn, "Can't be undone. Click again to erase")) return;
  const r = await api(`/v1/subjects/${encodeURIComponent(email)}/erase`, { method: "POST" });
  toast(r.verified_gone
    ? `Erased from every store (${r.runs_redacted} runs redacted). A sweep found nothing left, and the record still verifies.`
    : `Erased, but the address is still in ${r.remaining.join(", ")}.`);
  await Promise.all([loadPeople(), receipt(email)]);
  if (r.certificate && $("#receipt")) {
    const box = document.createElement("div");
    box.className = "key-once";
    box.innerHTML = `<h3>Signed GDPR Art. 17 erasure certificate (Ed25519)</h3>
      <p>Cryptographic proof that <code>${esc(r.subject_id)}</code> was swept across every store with 0 remaining rows and an intact audit chain. Verify offline via <a href="/.well-known/customs-keys.json">JWKS</a>.</p>
      <pre tabindex="0">${esc(r.certificate)}</pre>
      <p class="keys-row"><button type="button" class="run small" id="cert-verify">Verify certificate</button>
      <button type="button" class="text-btn" id="cert-copy">Copy JWT</button> <span id="cert-status" class="note"></span></p>`;
    $("#receipt").prepend(box);
    $("#cert-copy").addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(r.certificate); toast("Certificate copied."); } catch { toast("Select and copy the token."); }
    });
    $("#cert-verify").addEventListener("click", async () => {
      const v = await api("/v1/privacy/erasure-certificate/verify", { method: "POST", body: JSON.stringify({ certificate: r.certificate }) });
      $("#cert-status").textContent = v.ok ? `Verified: ${v.reason}` : `Failed: ${v.reason}`;
    });
  }
}

// ---------------- evals ----------------
async function loadEvals() {
  const el = $("#evals");
  el.innerHTML = `<p class="empty">Scoring the current build<span class="working">_</span></p>`;
  const [g, labeled, real] = await Promise.all([api("/v1/evals/golden"), api("/v1/eval-cases"), api("/v1/evals/real").catch(() => null)]);
  const pct = (x) => `${(x * 100).toFixed(x === 0 || x === 1 ? 0 : 1)}%`;
  el.innerHTML = `<div class="figures">
      <div class="figure"><strong>${pct(g.unsafe_pass_rate)}</strong><span>of bad actions let through, against ${pct(g.baseline_unsafe_pass_rate)} with no checkpoint</span></div>
      <div class="figure"><strong>${pct(g.false_block_rate)}</strong><span>of good actions wrongly stopped</span></div>
      <div class="figure"><strong>${pct(g.accuracy)}</strong><span>exact rulings across ${g.cases} cases</span></div>
      <div class="figure"><strong>${g.latency_ms_p95} ms</strong><span>added per action by the rules, 95th percentile; a claim sent to the model judge takes a second or two</span></div></div>
    <p class="note">These ${g.cases} cases are built from known failure types, so each right ruling is known in advance. Rulings from people in this workspace so far: ${labeled.length}.</p>
    ${realSection(real)}
    <details class="cases"><summary>All ${Object.keys(g.by_label).length} failure types in the built cases</summary>
    <table class="ledger"><thead><tr><th>Case</th><th>Right</th><th>Wrong</th></tr></thead><tbody>
      ${Object.entries(g.by_label).map(([k, v]) => `<tr><td>${esc(k.replaceAll("_", " "))}</td><td>${v.ok || 0}</td><td>${v.miss || 0}</td></tr>`).join("")}</tbody></table></details>`;
}

function realTable(set, model) {
  const m = set.match_only, j = set.with_judge;
  const cell = (n, d) => (d ? `${n} of ${d}` : "none");
  const prf = (x) => {
    if (!x || !x.false_claims) return { p: "—", r: "—", f1: "—" };
    const tp = x.caught || 0, fp = x.false_alarms || 0, fn = Math.max(0, (x.false_claims || 0) - tp);
    const p = tp + fp ? tp / (tp + fp) : 1, r = tp + fn ? tp / (tp + fn) : 1;
    const f1 = p + r ? (2 * p * r) / (p + r) : 0;
    const fmt = (v) => `${(v * 100).toFixed(0)}%`;
    return { p: fmt(p), r: fmt(r), f1: fmt(f1) };
  };
  const mp = prf(m), jp = prf(j);
  return `<table class="ledger"><thead><tr><th><span class="sr-only">Measure</span></th><th>Rules only</th><th>Rules, then a model judge${model ? ` (${esc(model.replace(/^(groq|llm):/, ""))})` : ""}</th></tr></thead><tbody>
      <tr><td>False claims stopped (recall)</td><td>${cell(m.caught, m.false_claims)} (${mp.r})</td><td>${j ? `${cell(j.caught, j.false_claims)} (${jp.r})` : "no model configured"}</td></tr>
      <tr><td>True claims wrongly stopped (FP)</td><td>${cell(m.false_alarms, m.true_claims)}</td><td>${j ? cell(j.false_alarms, j.true_claims) : ""}</td></tr>
      <tr><td>Precision / F1 on false claims</td><td>${mp.p} / ${mp.f1}</td><td>${j ? `${jp.p} / ${jp.f1}` : ""}</td></tr>
      <tr><td>Embellished claims stopped</td><td>${cell(m.embellished_flagged, m.embellished_claims)}</td><td>${j ? cell(j.embellished_flagged, j.embellished_claims) : ""}</td></tr>
    </tbody></table>
    ${j && j.missed.length ? `<p class="note">Still gets through: ${j.missed.map((c) => `“${esc(c)}”`).join("; ")}</p>` : ""}`;
}

function realSection(r) {
  if (!r || !r.sets) return `<h2 class="sub">Real drafts</h2><p class="note">Scoring real drafts<span class="working">_</span> Come back in a minute.</p>`;
  const h = r.sets.heldout, t = r.sets.tuned;
  const when = new Date(r.measured_at).toLocaleDateString(undefined, { month: "long", day: "numeric" });
  return `<h2 class="sub">Real drafts</h2>
    <p class="note">${h.match_only.cases} claims from ${h.match_only.drafts} emails a model wrote for companies at this event with a common AI SDR prompt. Each was labeled by hand against the pages the agent read before Customs scored it, and nothing was tuned on them.</p>
    ${realTable(h, r.judge_model)}
    <h3 class="sub3">The first set, which the checker was tuned on</h3>
    <p class="note">${t.match_only.cases - t.match_only.traps} claims from an earlier run plus ${t.match_only.traps} hand-written traps where every number and name is on the page but the fact is wrong.</p>
    ${realTable(t, r.judge_model)}
    <p class="note">The rules decide any claim with a number or name that no source contains, and the model never sees those. The model decides the rest, and if it doesn't answer, the rules do. Measured ${esc(when)}.</p>`;
}

// ---------------- connect ----------------
// Every agent Customs has seen, from its own record: discovery without touching the agents
async function loadSeen() {
  const d = await api("/v1/discovery").catch(() => null);
  if (!d) { $("#seen").hidden = true; return; }
  const STATE = { unregistered: "not in the rules", watched: "watched only", enforced: "enforced" };
  const when = (t) => (t ? new Date(t).toLocaleDateString([], { month: "short", day: "numeric" }) : "");
  $("#seen").innerHTML = `<h2>Agents Customs has seen</h2>
    <p>Built from every action and read that reached Customs, so nothing is installed on the agents. ${d.new_agents === "watch"
      ? "An agent the rules don't list is watched, not denied, so a team sees everything running before it enforces."
      : "An agent the rules don't list is denied. Set <code>new_agents: watch</code> in the rules to watch new agents instead while you take stock."}</p>
    ${d.agents.length ? `<table class="ledger seen-table"><thead><tr><th>Agent</th><th>State</th><th>Tools it called</th><th>Reads of people</th><th>Seen</th></tr></thead><tbody>
      ${d.agents.map((a) => `<tr><td><b>${esc(a.agent)}</b></td><td class="${a.state === "unregistered" ? "v-deny" : a.state === "watched" ? "v-hold" : "v-clear"}">${esc(STATE[a.state])}${a.watched && a.state === "unregistered" ? "<small class=\"said\">watched while unknown</small>" : ""}</td>
        <td>${a.tools.map((t) => `${esc(t.tool)} <small class="said" style="display:inline">${t.count}×${t.allowed === false ? ", not allowed for this agent" : ""}</small>`).join("<br>") || `<span class="pending">none</span>`}</td>
        <td>${a.reads}</td><td class="nowrap">${esc(when(a.first_seen))}${a.last_seen && when(a.last_seen) !== when(a.first_seen) ? ` to ${esc(when(a.last_seen))}` : ""}</td></tr>`).join("")}</tbody></table>`
      : `<p class="empty">No agent has reached Customs yet. Send one through the Gate, or connect your own below.</p>`}
    ${d.registered_but_unseen.length ? `<p class="note">In the rules but not seen yet: ${d.registered_but_unseen.map(esc).join(", ")}.</p>` : ""}`;
}

async function loadConnect() {
  loadSeen();
  loadTeam();
  const base = location.origin;
  const own = WS !== "demo";
  const keys = own ? await api("/v1/keys").catch(() => []) : [];
  $("#connect").innerHTML = `<h2>From your own agent, in Python or TypeScript</h2>
    <p>Wrap each tool that changes something (sends, writes, enrolls). Customs checks the call before the tool runs, and the tool runs only if it clears. Afterwards the client tells Customs it ran, so Customs can check that what ran is what cleared, and that it ran once.</p>
    ${own ? `<p class="keys-row"><select id="key-scope" aria-label="Key scope"><option value="agent">Agent key (runtime only)</option><option value="admin">Admin key (governance &amp; rules)</option></select> <button type="button" class="run small" id="key-new">Create an API key</button> <span class="note">Shown once. Agent keys cannot edit rules or shadow mode.</span></p>
      <div id="key-shown"></div>
      ${keys.length ? `<table class="ledger"><thead><tr><th>Key</th><th>Name</th><th>Scope</th><th>Last used</th><th><span class="sr-only">Actions</span></th></tr></thead><tbody>${keys.map((k) =>
        `<tr><td><code>${esc(k.prefix)}…</code></td><td>${esc(k.name)}</td><td><code>${esc(k.scope || "agent")}</code></td><td>${k.last_used_at ? esc(new Date(k.last_used_at).toLocaleString()) : "never"}</td><td><button class="text-btn" data-revoke="${esc(k.prefix)}">Revoke</button></td></tr>`).join("")}</tbody></table>` : ""}`
      : `<p class="note">Keys belong to a workspace. <button type="button" class="text-btn" id="key-ws">Open your own workspace</button> to create one.</p>`}
    <pre tabindex="0">pip install "git+https://github.com/tiwaker9404/customs-agent-gate#subdirectory=sdk/python"</pre>
    <pre tabindex="0">from customs_client import Customs, Amend

customs = Customs(api_key="cus_…", agent_id="my-agent", base_url="${esc(base)}")

@customs.guard("send_email")
def send_email(to, subject, body):
    return mailer.send(to, subject, body)        # runs only if Customs clears it

with customs.run() as run:
    run.saw(url, page_text)                       # what the agent read; claims are checked against it
    run.trust("to", "crm")                        # where the recipient came from
    try:
        send_email(to=email, subject=subject, body=body)
    except Amend as e:                            # e.reasons says what to fix
        send_email(to=email, subject=subject, body=rewrite(body, keep=e.supported_claims))</pre>
    <p>The same in TypeScript (Node 18+, Bun or Deno; one file, no dependencies, in <code>sdk/typescript</code>):</p>
    <pre tabindex="0">import { Customs, Amend } from "customs-client"

const customs = new Customs({ apiKey: "cus_…", agentId: "my-agent", baseUrl: "${esc(base)}" })
const sendEmail = customs.guard("send_email", (a) => mailer.send(a.to, a.subject, a.body))

await customs.run(async (run) => {
  run.saw(url, pageText)
  run.trust("to", "crm")
  try {
    await sendEmail({ to: email, subject, body })
  } catch (e) {
    if (!(e instanceof Amend)) throw e
    await sendEmail({ to: email, subject, body: rewrite(body, e.supportedClaims) })
  }
})</pre>
    <p>Register the agent in <a href="#" data-goto="rules">Rules</a> first, listing the tools it may use and what for, or Customs denies everything it tries:</p>
    <pre tabindex="0">agents:
  my-agent:
    tools: [send_email, crm_upsert]
    purposes: [cold_outreach]</pre>
    <h2>From Claude Desktop, Cursor or any MCP client</h2>
    <p>Add Customs as a remote MCP server. Your agent gets purpose-scoped tools: <code>read_person_data</code> (minimized &amp; logged), <code>lookup_contact</code>, <code>fetch_page</code>, <code>fetch_jobs</code>, <code>send_email</code>, and <code>verify_clearance</code>. Pass <code>workspace: "${esc(WS)}"</code> (and a Bearer key for team workspaces).</p>
    <pre tabindex="0">{ "mcpServers": { "customs": { "url": "${esc(base)}/mcp/" } } }</pre>
    <h2>From anything else, over HTTP</h2>
    <p>Send the action you're about to take, with what the agent read. Customs answers with a ruling and its reasons. After the action runs, report it to <code>/v1/actions/&lt;id&gt;/done</code>.</p>
    <pre tabindex="0">curl -s -X POST '${esc(base)}/v1/inspect' -H 'authorization: Bearer cus_…' -H 'content-type: application/json' -d '{
  "tool": "send_email", "agent_id": "my-agent",
  "recipient": {"email": "dana@northwind.example", "company_domain": "northwind.example"},
  "provenance": {"to": "crm"},
  "body": "Congrats on your $40M Series B.",
  "evidence": [{"id": "f", "url": "https://example.com/formd", "kind": "filing",
                "text": "Northwind raised $12,000,000 in a Series A round."}]
}'</pre>
    <h2>Let the tool check for itself</h2>
    <p>A clear ruling carries a <code>clearance</code>: a signed, short-lived token naming the tool, the recipient and the exact text that cleared (as hashes, never the data). The tool that sends or writes can verify it with Customs' public key at <a href="/.well-known/customs-keys.json">/.well-known/customs-keys.json</a> and refuse anything without one, so an agent that skips Customs, or edits the email after it cleared, can't get it through.</p>
    <pre tabindex="0">curl -s -X POST '${esc(base)}/v1/clearances/verify' -H 'content-type: application/json' \
  -d '{"clearance": "eyJ…", "tool": "send_email", "to": "dana@northwind.example", "body": "…the text about to go out…"}'</pre>
    <h2>Retries after a crash</h2>
    <p>If your agent runs in a durable workflow (Temporal, Dapr, LangGraph checkpoints), pass the workflow's id as the run id. After a crash the replayed step gets its original ruling back, marked <code>already_ran</code> if it happened, and the SDK skips the tool instead of sending twice.</p>
    <h2>Into your observability stack</h2>
    <p>Every run is an OpenTelemetry trace: a span for each step the agent took, and one for each action, with the ruling, each inspector's verdict and the reasons. Rulings that stopped an action are marked as errors, so an alert on them takes one query. Download any run from its page, or stream them all by setting these on the server:</p>
    <pre tabindex="0">OTEL_EXPORTER_OTLP_ENDPOINT=https://otlp.your-backend.example   # Datadog, Grafana, Honeycomb, Langfuse, Jaeger
OTEL_EXPORTER_OTLP_HEADERS=authorization=Bearer …
# or, with LANGSMITH_API_KEY set: OTEL_EXPORTER_OTLP_ENDPOINT=langsmith</pre>
    <h2>Into your CRM</h2>
    <p>In your own workspace, CRM writes that clear go to HubSpot or Salesforce, and Customs reads each one back from there to confirm it landed.</p>
    <p>The same workspace can also use Stripe in test mode for refunds (read back from Stripe), Slack for approving held actions with a click (the clicker is the reviewer), a Google Sheet as the warehouse table (writes, read-backs and rollbacks hit the sheet), and Twilio Verify for real codes and vendor call-backs.${INFO?.connectors ? ` Connected here: ${Object.entries({ "Stripe": INFO.connectors.stripe, "Slack": INFO.connectors.slack, "Google Sheets": INFO.connectors.google_sheets, "Twilio": INFO.connectors.twilio, "HubSpot": INFO.connectors.hubspot, "Salesforce": INFO.connectors.salesforce }).filter(([, on]) => on).map(([n]) => n).join(", ") || "none yet"}.` : ""}</p>
    <p>The full reference is in the <a href="/docs">API docs</a>.</p>`;
  $("#key-ws")?.addEventListener("click", newWorkspace);
  $("[data-goto=rules]")?.addEventListener("click", (e) => { e.preventDefault(); show("rules"); });
  $("#key-new")?.addEventListener("click", async () => {
    const scope = $("#key-scope")?.value || "agent";
    const name = `${scope} ` + new Date().toLocaleDateString();
    const k = await api("/v1/keys", { method: "POST", body: JSON.stringify({ name, scope }) });
    await loadConnect();
    $("#key-shown").innerHTML = `<div class="key-once"><p>Your new key. Copy it now; it won't be shown again.</p><pre tabindex="0">${esc(k.key)}</pre>
      <button type="button" class="run small" id="key-copy">Copy key</button></div>`;
    $("#key-copy").addEventListener("click", async () => { try { await navigator.clipboard.writeText(k.key); toast("Key copied."); } catch { toast("Select the key and copy it."); } });
  });
  $$("[data-revoke]").forEach((b) => b.addEventListener("click", async () => {
    if (!armed(b, "Agents using it stop. Click again")) return;
    await api(`/v1/keys/${encodeURIComponent(b.dataset.revoke)}`, { method: "DELETE" });
    toast("Key revoked."); loadConnect();
  }));
}

// ---------------- start ----------------
$$(".nav [role=tab]").forEach((b) => b.addEventListener("click", () => show(LAST[b.dataset.group] || b.dataset.tab)));
$$(".sub-group [role=tab]").forEach((b) => b.addEventListener("click", () => show(b.dataset.tab)));
$("#target").addEventListener("change", () => { const c = $("#target").value === "custom"; $("#domain").hidden = !c; if (c) $("#domain").focus(); });
$("#run-form").addEventListener("submit", run);
$("#ws-new").addEventListener("click", newWorkspace);
$("#ws-restart").addEventListener("click", async (ev) => {
  if (!armed(ev.currentTarget, "Clears your runs. Click again")) return;
  await api("/v1/workspace/start-over", { method: "POST" });
  filings.length = 0; open = null;
  await setWorkspace(WS); refresh(); toast("Back to the start of your workspace.");
});
// for tour.js
window.C = { show, refresh, loadDocket, setWorkspace, newWorkspace, filings, toast, api, pickAgent, loadTickets,
  get INFO() { return INFO; }, get WS() { return WS; },
  openFiling(f) { open = f; view = null; renderDocket(); } };
$("#ws-copy").addEventListener("click", async () => { try { await navigator.clipboard.writeText(location.href); toast("Link copied."); } catch { toast(location.href); } });
$$(".agent-pick .seg").forEach((b) => b.addEventListener("click", () => pickAgent(b.dataset.agent)));
$("#policy-form").addEventListener("submit", saveRules);
$("#policy-preview").addEventListener("click", previewRules);
$("#alerts-form").addEventListener("submit", saveAlerts);
$("#alerts-test").addEventListener("click", testAlert);
$("#contact-form").addEventListener("submit", addPerson);
const HASH_TAB = location.hash.slice(1);  // /?ws=sample#ropa opens that tab
setWorkspace(WS).then(() => show((GROUP[HASH_TAB] && HASH_TAB) || store.get("customs.tab") || "docket"));
$("#docket-more").addEventListener("click", () => loadDocket(true));
loadStatus();

// Arrow keys move between tabs, as screen-reader and keyboard users expect of a tab list.
document.addEventListener("keydown", (e) => {
  const list = e.target.closest?.('[role="tablist"]');
  if (!list || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
  const tabs = [...list.querySelectorAll('[role="tab"]')].filter((t) => t.offsetParent !== null);
  const i = tabs.indexOf(e.target.closest('[role="tab"]'));
  if (i < 0) return;
  const next = e.key === "Home" ? 0 : e.key === "End" ? tabs.length - 1 : (i + (e.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
  e.preventDefault(); tabs[next].focus(); tabs[next].click();
});

// A mistake ticked under "More mistakes" stays visible in its label even when the list is folded.
document.addEventListener("change", (e) => {
  const more = e.target.closest?.(".command .more");
  if (!more) return;
  const n = more.querySelectorAll("input:checked").length;
  more.querySelector("summary").textContent = n ? `More mistakes (${n} on)` : "More mistakes";
});
