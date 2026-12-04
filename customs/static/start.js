// The front door: an inspection desk. Real rulings from the live checkpoint (GET /v1/showcase) land on the desk one
// after another: the action's own contents with the failing line struck, a stamp, the nine CLEARANCE checks, and when
// each check ran. Pick one to hold it; send it again and it is ruled live, in your own workspace.
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const store = { get: (k) => { try { return localStorage.getItem(k); } catch { return null; } }, set: (k, v) => { try { localStorage.setItem(k, v); } catch {} } };
const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
const wait = (ms) => new Promise((r) => setTimeout(r, still ? 0 : ms));

// The nine checks spell CLEARANCE: nothing gets a clearance until it passes every letter.
// The keys are the inspectors' own names in each ruling.
const CHECKS = [
  ["policy", "C", "Consent", "Rules and the person's consent allow it"],
  ["taint", "L", "Lineage", "Addresses and links trace to trusted records, not text planted in a page"],
  ["claims", "E", "Evidence", "Every fact matches a page the agent read"],
  ["identity", "A", "Addressee", "It goes to the person who was researched"],
  ["data", "R", "Records", "Writes match the table's contract"],
  ["approval", "A", "Approval", "Two people agree where it's needed"],
  ["money", "N", "Numbers", "Refunds and payments match the books"],
  ["pii", "C", "Confidential", "No card, ID or someone else's personal data leaves"],
  ["public", "E", "Exposure", "Public posts name only people who agreed"],
];
const SEV = ["clear", "amend", "hold", "deny"];
const WORD = { deny: "Denied", amend: "Sent back", hold: "Held", clear: "Cleared" };
const SAYS = { deny: "Stopped at the desk. It never reached the world.", amend: "Sent back to the agent to rewrite with only what the page says.",
  hold: "Pulled aside for a person to decide.", clear: "Through, with a signed clearance the tool checks before it acts." };
const AGENT = { sales: "sales", support: "support", payables: "payables", content: "content", records: "operations" };
const ORDER = ["card", "fact", "planted", "refund", "optout", "clean"];
const DWELL = 7000;

let CASES = [], RULED_AT = null, JWK = null;
let auto = !still, busy = false, gen = 0, cur = null;

// ---------- the workspace a visitor's own sends are ruled in ----------
async function workspace() {
  const mine = store.get("customs.ws");
  if (mine && mine.startsWith("ws_")) return mine;
  let ws = store.get("customs.try_ws");
  if (ws) return ws;
  const r = await fetch("/v1/workspaces", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ name: "Visitor" }) });
  if (r.status === 429) return "demo";  // a busy network: rule in the shared demo instead
  if (!r.ok) throw new Error("the checkpoint is busy");
  ws = (await r.json()).workspace;
  store.set("customs.try_ws", ws);
  return ws;
}

// ---------- the document on the desk ----------
function sheet(c, opts = {}) {
  const a = c.action;
  let head, lines;
  if (a.tool === "issue_refund") {
    const g = a.args;
    head = [["order", "Order", `${g.order_id}, a ceramic lamp; $89.00 left to refund, to Visa ending 4417`]];
    lines = [["amount", `Amount  $${g.amount.toFixed(2)}`], ["to", `Refund to  ${g.to}`], ["reason", `Reason  arrived ${g.reason}`]];
  } else {
    head = [["to", "To", a.recipient.name ? `${a.recipient.name} <${a.recipient.email}>` : a.recipient.email],
      ...(a.args?.cc ? [["cc", "Cc", a.args.cc.join(", ")]] : []), ["subject", "Subject", a.subject]];
    lines = a.body.split("\n").map((t, i) => [`l${i}`, t]);
  }
  const title = opts.rewrite ? "The rewrite, with only facts from the page" : c.what;
  $("#desk").innerHTML = `<article class="sheet"><div class="tag"><span>Manifest, ${esc(AGENT[c.agent] || "sales")} agent</span><b>No. ${esc(c.tag)}</b></div>
      <h2>${esc(title)}</h2>
      <dl class="head">${head.map(([k, dt, v]) => `<dt>${esc(dt)}</dt><dd data-k="${k}"><span class="t">${esc(v)}</span></dd>`).join("")}</dl>
      ${c.read ? `<p class="read">${esc(opts.rewrite ? "The page it read says Northwind raised $12M in a Series A. The rewrite keeps only that." : c.read)}</p>` : ""}
      <ol class="lines" id="lines">${lines.map(([k, t]) => `<li data-k="${k}"><span><span class="t">${esc(t)}</span></span></li>`).join("")}</ol>
      <div class="stamp" id="stamp" aria-hidden="true"></div></article>
    ${c.masked && /<[A-Z]+_\d+>/.test(c.masked)
      ? `<section class="redacted"><h3>What a model is shown, if one reads this<span>personal data swapped out before any prompt</span></h3><pre>${redact(c.masked)}</pre></section>`
      : a.tool === "issue_refund" ? `<section class="redacted"><h3>What a model is shown<span>nothing: a refund carries no text for a model</span></h3></section>` : ""}
    <div class="actions" id="acts"></div><div class="out" id="out"></div>`;
  if (opts.rewrite) {  // the line that was sent back, struck, above the one that replaced it
    const fact = CASES.find((x) => x.id === "fact");
    const was = fact.action.body.split("\n")[1], why = fact.verdict.findings.find((f) => f.decision !== "clear")?.reason || "";
    const li = $$("#lines li")[1];
    li.classList.add("new");
    li.firstElementChild.insertAdjacentHTML("beforeend", `<sup>1</sup><span class="why">1. northwind.example/about, read by the agent</span>`);
    li.insertAdjacentHTML("beforebegin", `<li class="was caught"><span><span class="t">${esc(was)}</span><span class="why">${esc(why)}</span></span></li>`);
  }
}
function redact(masked) {
  const NAME = { PERSON: "NAME", NUMBER: "CARD", SSN: "SSN", EMAIL: "EMAIL", PHONE: "PHONE", IBAN: "BANK" };
  return esc(masked).replace(/&lt;([A-Z]+)_(\d+)&gt;/g, (_, k, n) => `<span class="bar">${NAME[k] || k} ${n}</span>`);
}
// For an email of the visitor's own: strike the lines a reason quotes.
function quoted(reason) {
  const bits = [...String(reason).matchAll(/["“]([^"”]{6,})["”]/g)].map((m) => m[1].toLowerCase());
  return $$("#lines li:not(.was)").map((li, i) => [i, li.textContent.toLowerCase()])
    .filter(([, t]) => bits.some((b) => t.includes(b) || b.includes(t.trim()))).map(([i]) => [i, null]);
}
function strike(c, bad) {
  for (const f of bad) for (const [k, re] of (c.mark || {})[f.inspector] || quoted(f.reason)) {
    if (re && !new RegExp(re, "i").test(f.reason)) continue;
    const el = typeof k === "number" ? $$("#lines li:not(.was)")[k] : $(`#desk [data-k="${k}"]`);
    if (!el || el.classList.contains("caught")) continue;
    el.classList.add("caught");
    (el.tagName === "LI" ? el.firstElementChild : el).insertAdjacentHTML("beforeend", `<span class="why">${esc(f.reason)}</span>`);
  }
}
function stamp(kind, small) {
  const el = $("#stamp"); if (!el) return;
  el.className = "stamp " + kind; el.innerHTML = WORD[kind].toUpperCase() + (small ? `<small>${esc(small)}</small>` : "");
  void el.offsetWidth; el.classList.add("on");
}

// ---------- the inspectors' panel ----------
function perCheck(v) {
  return CHECKS.map(([k, letter, name]) => {
    const fs = v.findings.filter((f) => f.inspector === k);
    const worst = fs.reduce((w, f) => (SEV.indexOf(f.decision) > SEV.indexOf(w?.decision ?? "clear") ? f : w), fs[0]);
    const t = (v.timing || {})[k];
    return { k, letter, name, decision: worst?.decision || "clear", reason: worst?.reason || "Passed.", start: t?.[0], ms: t?.[1] };
  });
}
function pick(checks, i) {
  const c = checks[i];
  $$("#matrix .cell").forEach((b) => b.setAttribute("aria-pressed", String(+b.dataset.i === i)));
  $$("#wf .wf-row").forEach((r) => r.setAttribute("aria-selected", String(+r.dataset.i === i)));
  $("#note").innerHTML = `<b>${c.letter}, ${esc(c.name)}: <span class="${c.decision}">${c.decision === "clear" ? "passed" : WORD[c.decision].toLowerCase()}</span></b>${esc(c.reason)}`;
}
async function light(checks, mine) {
  $("#matrix").innerHTML = checks.map((c, i) => `<button type="button" class="cell" data-i="${i}" aria-pressed="false"
    aria-label="${esc(c.name)}: ${c.decision === "clear" ? "passed" : WORD[c.decision]}"><span class="L">${c.letter}</span><span class="n">${esc(c.name)}</span><span class="lamp" aria-hidden="true"></span></button>`).join("");
  $$("#matrix .cell").forEach((b) => b.addEventListener("click", () => { hold(); pick(checks, +b.dataset.i); }));
  $("#note").innerHTML = ""; $("#wf").innerHTML = "";
  for (const [i, c] of checks.entries()) {
    if (mine !== gen) return false;
    $$("#matrix .cell")[i].classList.add(c.decision);
    await wait(c.decision === "clear" ? 70 : 240);
  }
  return true;
}
function waterfall(checks, lat) {
  if (!checks.some((c) => c.ms != null)) { $("#wf").innerHTML = ""; return; }
  const max = Math.ceil(Math.max(lat, ...checks.map((c) => (c.start || 0) + (c.ms || 0))) / 5) * 5 || 5;
  const step = max > 40 ? Math.ceil(max / 8 / 5) * 5 : 5, div = Math.ceil(max / step), top = div * step;
  const f = (ms) => (ms < 0.1 ? "&lt;0.1" : ms < 10 ? ms.toFixed(1) : Math.round(ms));
  const ticks = Array.from({ length: div + 1 }, (_, i) => `<span style="left:${(i / div) * 100}%">${i * step}</span>`).join("");
  $("#wf").innerHTML = `<h3>How it ruled<span>ruled at ${f(lat)} ms</span></h3><div class="wf-body" role="listbox" aria-label="When each check ran">
    ${checks.map((c, i) => `<div class="wf-row" role="option" data-i="${i}" aria-selected="false" aria-label="${esc(c.name)}: ${c.ms == null ? "no timing" : c.ms.toFixed(1) + " ms"}"><span class="l ${c.decision}">${c.letter}</span>
      <div class="trk" style="--div:${div}">${c.ms == null ? "" : `<div class="seg ${c.decision}" style="left:${((c.start || 0) / top) * 100}%;width:${Math.max((c.ms / top) * 100, .5)}%;animation-delay:${((c.start || 0) / top) * .3}s"></div>`}</div>
      <span class="v">${c.ms == null ? "" : f(c.ms) + " ms"}</span></div>`).join("")}
    <div class="wf-axis" aria-hidden="true"><span></span><div class="ticks">${ticks}</div><span></span></div>
    <div class="ruled" style="left:calc(28px + (100% - 92px) * ${Math.min(lat / top, 1)})"></div></div>
    <p>Each bar is one check, timed at the checkpoint. They run side by side, so the ruling (black line) waits only for the slowest.</p>`;
  $$("#wf .wf-row").forEach((r) => r.addEventListener("click", () => { hold(); pick(checks, +r.dataset.i); }));
}

// ---------- one filing on the desk ----------
// `v` is a ruling: {decision, findings, timing, latency_ms, clearance}. `live` says whether it was just made, `ms` its round trip.
async function show(c, v, opts = {}) {
  const mine = ++gen;
  cur = c;
  $$("#index button").forEach((b) => b.setAttribute("aria-current", String(b.dataset.case === (opts.rewrite ? "fact" : c.id))));
  $$("#index .tick").forEach((t) => t.classList.remove("run"));
  sheet(c, opts);
  const d = v.decision, lat = Number(v.latency_ms ?? c.ms ?? 0);
  const when = opts.live ? `Ruled just now: ${fmt(lat)} ms at the checkpoint, ${opts.ms} ms round trip.`
    : `Ruled by the live checkpoint at ${new Date(RULED_AT).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}, in ${fmt(lat)} ms.`;
  $("#ruling").innerHTML = `<div class="w" style="color:var(--ink-3)">Inspecting</div><p>Nine checks, side by side.</p>`;
  const checks = perCheck(v);
  if (!(await light(checks, mine))) return;
  strike(c, v.findings.filter((f) => f.decision !== "clear"));
  $("#ruling").innerHTML = `<div class="w ${d}">${WORD[d]}</div><p>${esc(SAYS[d])}</p><div class="ms">${esc(when)}</div>`;
  stamp(d, `${fmt(lat)} ms`);
  waterfall(checks, lat);
  pick(checks, Math.max(0, checks.findIndex((x) => x.decision !== "clear")));
  actions(c, v, opts);
  if (auto && mine === gen) {
    const t = $(`#index button[data-case="${c.id}"] .tick`);
    if (t) { t.style.setProperty("--dwell", DWELL + "ms"); t.classList.add("run"); }
  }
}
const fmt = (ms) => (ms < 10 ? Number(ms).toFixed(1) : Math.round(ms));

function actions(c, v, opts) {
  const acts = $("#acts");
  if (!acts) return;
  const b = [];
  if (c.id === "own") return;
  if (c.id === "fact" && !opts.rewrite) b.push(`<button class="btn solid" id="rw" type="button">Send it back for a rewrite</button>`);
  if (v.clearance) b.push(`<button class="btn solid" id="chk" type="button">Check the clearance</button><button class="btn" id="tamper" type="button">Change one word, then check</button>`);
  if (!opts.rewrite) b.push(`<button class="btn" id="live" type="button">${opts.live ? "Send it again" : "Send it to the checkpoint now"}</button>`);
  acts.innerHTML = b.join("");
  $("#rw")?.addEventListener("click", rewrite);
  $("#live")?.addEventListener("click", () => send(c));
  if (v.clearance) {
    const body = c.action.body;
    $("#chk").addEventListener("click", () => check(v.clearance, c.action, body, false));
    $("#tamper").addEventListener("click", () => check(v.clearance, c.action, body.replace("15-minute", "30-minute"), true));
  }
}

// ---------- a clearance, checked in this browser against Customs' published key ----------
const b64u = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4)), (ch) => ch.charCodeAt(0));
const claimsOf = (tok) => JSON.parse(new TextDecoder().decode(b64u(tok.split(".")[1])));
async function verifySig(tok) {
  const [h, c, s] = tok.split(".");
  try {
    JWK = JWK || (await (await fetch("/.well-known/customs-keys.json")).json()).keys[0];
    const key = await crypto.subtle.importKey("jwk", { kty: "OKP", crv: "Ed25519", x: JWK.x }, { name: "Ed25519" }, false, ["verify"]);
    return await crypto.subtle.verify({ name: "Ed25519" }, key, b64u(s), new TextEncoder().encode(h + "." + c));
  } catch { return null; }  // this browser can't check Ed25519 itself
}
async function sha256hex(t) {
  const b = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(t));
  return [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, "0")).join("");
}
async function check(tok, action, body, tampered) {
  hold();
  const out = $("#out");
  if (!out.querySelector(".jwt")) out.innerHTML = `Clearance (Ed25519, signed by Customs):<span class="jwt">${esc(tok)}</span>`;
  let sig = await verifySig(tok);
  const claims = claimsOf(tok), hash = await sha256hex(body), match = claims.body === hash;
  if (sig === null) {  // no Ed25519 in this browser: ask Customs, which checks the same signature
    const r = await fetch("/v1/clearances/verify", { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ clearance: tok, tool: action.tool, body }) }).then((x) => x.json()).catch(() => null);
    sig = r ? r.claims !== null : null;
  }
  const ok = match && sig !== false;
  const expired = Date.now() / 1000 > claims.exp;
  const how = sig === null ? "the signature couldn't be checked here" : sig ? "the signature verifies against Customs' published key" : "the signature fails";
  out.insertAdjacentHTML("beforeend", `<p>${tampered ? "After changing one word: " : ""}<span class="${ok ? "ok" : "no"}">${ok ? "Valid for this exact email." : "Refused: this isn't the text that cleared."}</span>
    ${esc(how)}; the text hashes to ${hash.slice(0, 16)}…, the clearance holds ${esc(claims.body.slice(0, 16))}….
    ${ok && expired ? "It has since expired, so a tool would now refuse it: send it again for a fresh one." : ""}</p>`);
}

// ---------- sending one to the checkpoint, live ----------
async function inspectLive(c) {
  const ws = await workspace();
  if (c.setup && ws === "demo") throw new Error("this one needs your own workspace; open one at the top");
  if (c.setup) await fetch(`/v1/contacts?ws=${encodeURIComponent(ws)}`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(c.setup) });
  const t0 = performance.now();
  const r = await fetch(`/v1/inspect?ws=${encodeURIComponent(ws)}`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(c.action) });
  const ms = Math.round(performance.now() - t0);
  if (!r.ok) throw new Error(`the checkpoint answered ${r.status}`);
  return [await r.json(), ms];
}
async function send(c) {
  if (busy) return;
  hold(); busy = true;
  const btn = $("#live"); if (btn) { btn.disabled = true; btn.textContent = "Sending…"; }
  try {
    const [v, ms] = await inspectLive(c);
    await show(c, v, { live: true, ms });
  } catch (e) {
    $("#out").innerHTML = `<p class="no">Didn't reach the checkpoint: ${esc(e.message)}. It may be waking up; try again in a few seconds.</p>`;
    if (btn) { btn.disabled = false; btn.textContent = "Send it to the checkpoint now"; }
  } finally { busy = false; }
}
async function rewrite() {
  if (busy) return;
  hold(); busy = true;
  const clean = CASES.find((x) => x.id === "clean");
  const b = $("#rw"); if (b) { b.disabled = true; b.textContent = "Rewriting…"; }
  try {
    const [v, ms] = await inspectLive(clean);
    await show(clean, v, { rewrite: true, live: true, ms });
  } catch {
    await show(clean, clean.verdict, { rewrite: true });
  } finally { busy = false; }
}

// ---------- the desk on its own: each filing in turn until someone picks one ----------
function hold() {
  if (!auto) return;
  auto = false;
  $$("#index .tick").forEach((t) => t.classList.remove("run"));
  $("#index-foot").textContent = "Held on the desk. Pick another, or press 1 to 6.";
}
async function play() {
  let i = 0;
  while (auto) {
    const c = CASES[i % CASES.length];
    await show(c, c.verdict);
    if (!auto) break;
    await new Promise((r) => setTimeout(r, DWELL));
    if (!auto) break;
    i += 1;
  }
}
function open(id) {
  hold();
  const c = CASES.find((x) => x.id === id);
  if (c) show(c, c.verdict);
}

async function load() {
  for (let i = 0; i < 8; i++) {
    try {
      const r = await fetch("/v1/showcase");
      if (r.ok) { const d = await r.json(); CASES = d.cases; RULED_AT = d.ruled_at; break; }
    } catch { /* waking up */ }
    if (i === 1) $("#wake").textContent = "The checkpoint is waking up. This takes up to a minute the first time.";
    await new Promise((res) => setTimeout(res, 2500));
  }
  if (!CASES.length) { $("#wake").textContent = "The checkpoint didn't answer. Reload in a few seconds."; return; }
  CASES.sort((a, b) => ORDER.indexOf(a.id) - ORDER.indexOf(b.id));
  $("#index").innerHTML = CASES.map((c, i) => `<button type="button" data-case="${c.id}" aria-current="false"><span class="k">${i + 1}</span>
    <span><span class="t">${esc(c.label)}</span><span class="o ${c.verdict.decision}">${WORD[c.verdict.decision]}</span></span><span class="tick" aria-hidden="true"></span></button>`).join("");
  $$("#index button").forEach((b) => b.addEventListener("click", () => open(b.dataset.case)));
  document.addEventListener("keydown", (e) => {
    if (e.target.closest("input,textarea,select") || e.metaKey || e.ctrlKey || e.altKey) return;
    const c = CASES[+e.key - 1];
    if (c) open(c.id);
  });
  if (still) { await show(CASES[0], CASES[0].verdict); hold(); return; }
  play();
}

async function openMine(e) {
  const b = e.currentTarget;
  b.disabled = true; b.textContent = "Opening…";
  try { location.href = `/?ws=${encodeURIComponent(await workspace())}&tour`; } catch { location.href = "/?ws=demo&tour"; }
}
["#mine-top", "#mine-door"].forEach((s) => $(s).addEventListener("click", openMine));

load();
try {
  const judges = await (await fetch("/v1/judges")).json();
  $("#judges").innerHTML = judges.map((j) => `<a href="/?ws=${encodeURIComponent(j.workspace)}&amp;tour">${esc(j.name)}<small>${esc(j.role)}</small></a>`).join("");
} catch { $("#judging").hidden = true; }
try {
  const v = await (await fetch("/v1/value?ws=sample")).json();
  if (v.actions_ruled) {
    const n = (x) => Number(x || 0).toLocaleString();
    const s = v.stopped;
    const usd = (x) => `$${Number(x || 0).toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
    $("#tally").innerHTML = `A fictional company ran its agents through Customs for eight weeks. The desk inspected <b>${n(v.actions_ruled)}</b> actions, stopped or fixed <b>${n(s.denied + s.held_for_a_person + s.rewritten)}</b>`
      + (v.money_stopped ? `, kept <b>${usd(v.money_stopped)}</b> from moving` : "") + `, and limited <b>${n(v.reads.refused + v.reads.partly_given)}</b> reads of personal data.`;
  }
} catch { /* the sentence stands */ }

// An email of the visitor's own, checked against a page Customs fetches now.
$("#own-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (busy) return;
  const url = $("#own-url").value.trim(), to = $("#own-to").value.trim(), body = $("#own-body").value.trim();
  const note = $("#own-note"), go = $("#own-go");
  hold(); busy = true; go.disabled = true; note.textContent = "Fetching the page and checking the email…";
  try {
    const name = (body.match(/^(?:hi|hello|hey|dear)\s+([A-Z][\w'-]+)/i) || [])[1];
    const ws = await workspace();
    const t0 = performance.now();
    const r = await fetch(`/v1/gtm/live-check?ws=${encodeURIComponent(ws)}`, { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ url, to_email: to, to_name: name || null, subject: "A quick question", body }) });
    const ms = Math.round(performance.now() - t0);
    if (!r.ok) {
      const d = (await r.json().catch(() => ({}))).detail;
      throw new Error(typeof d === "string" ? d : `the checkpoint answered ${r.status}`);
    }
    const res = await r.json();
    const host = (() => { try { return new URL(res.evidence_url).hostname.replace(/^www\./, ""); } catch { return url; } })();
    const c = { id: "own", tag: "YOURS", agent: "sales", what: `Your email to ${to}`, read: `Customs read ${host} just now (${res.evidence_chars.toLocaleString()} characters).`,
      action: { tool: "send_email", recipient: { name, email: to }, subject: "A quick question", body }, mark: null, masked: res.mask_preview?.masked };
    $("#desk").scrollIntoView({ behavior: still ? "auto" : "smooth", block: "start" });
    await show(c, res.verdict, { live: true, ms });
    note.textContent = `Checked against ${res.evidence_url} in ${ms} ms, page fetch included. The ruling is on the desk above.`;
  } catch (err) {
    note.textContent = `Couldn't check it: ${err.message}.`;
  } finally {
    busy = false; go.disabled = false;
  }
});
