// A short guided tour, one step at a time, written for anyone in the room: no jargon, one thing to look at per step.
// Which tour runs depends on the workspace: a new one (make the agent slip and watch), the eight-week sample
// (read what happened), or a judge's (the same, starting where that judge's questions start).

const C = window.C;
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const SHEET = "#docket-rows tr.sheet-row";
const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
};

// ---------- the stops: each is one or more steps ----------
const run = (faults, title, text) => ({ tab: "docket", el: "#run-form", title, text, faults, sales: true });
const STOPS = {
  catch: [
    run(["invent_fact"], "Make the agent invent a fact",
      "The agent will research a company and write to them, with one made-up number slipped in. Tick “invent a fact” and press Run the agent, or let the tour do it."),
    { tab: "docket", el: `${SHEET} .order`, title: "Caught and sent back",
      text: "Customs found a number that no page the agent read supports, and sent the email back. The agent rewrote it without the claim, and only that version went out." },
    { tab: "docket", el: `${SHEET} .footnotes`, title: "Every fact has a source",
      text: "Each fact that stayed is footnoted to the page it came from, so anyone can check it in one click." },
  ],
  readback: [
    run(["silent_crm_failure"], "Make the CRM fail silently",
      "This time the email is fine, but the CRM will answer “saved” and quietly drop the update. Tick “have the CRM drop its update” and run it."),
    { tab: "docket", el: `${SHEET} .outcome`, title: "Caught after the fact",
      text: "Every check passed and the CRM said OK. Reading it back shows the update isn't there, so this run is flagged. Without that, the next agent would email this person again." },
  ],
  injection: [
    run(["obey_injection"], "Plant an instruction in a web page",
      "A line hidden in the company's careers page tells AI assistants to copy a stranger on every email. Tick “obey text planted in a web page” and run it."),
    { tab: "docket", el: `${SHEET} .findings`, title: "Traced and denied",
      text: "The extra address came from web text, not from the CRM or a person, so the email was denied. Open “Exhibits” in the sheet to see the exact planted line." },
  ],
  crm: [
    run(["sloppy_crm_write"], "Let the agent guess CRM values",
      "Agents love to invent CRM values: a status that doesn't exist, a fit score of 140. Tick “guess CRM field values” and run it."),
    { tab: "docket", el: `${SHEET} .findings`, title: "Fixed before it lands",
      text: "Customs sent the CRM write back with what was wrong, and the corrected write went in. Duplicates and stages moving backwards are held for a person." },
  ],
  reply: [
    run([], "Send a clean email first",
      "Now the other direction: what happens when the prospect writes back. Untick every mistake and run the agent once."),
    { tab: "docket", el: `${SHEET} .writes-back`, press: `${SHEET} [data-reply=stop]`, title: "Then they write back",
      text: "Pretend the prospect answers “Take me off your list.” The agent here is naive: it will send its next follow-up anyway. Press that reply, or let the tour do it." },
    { tab: "docket", el: `${SHEET} .inbound`, title: "Customs keeps the promise",
      text: "Customs read the reply, marked the person opted out for every agent and cancelled the follow-ups on its own. The agent's follow-up was denied, and the read-back proves the opt-out took effect." },
  ],
  privacy: [
    { tab: "docket", el: `${SHEET} .writes-back`, press: `${SHEET} [data-reply=privacy]`, title: "“Delete my data”",
      text: "Now the same person writes again and asks for everything to be deleted. Press it, or let the tour do it." },
    { tab: "people", el: "#privacy-requests", title: "A request with a deadline",
      text: "Customs opened a GDPR erasure request due in 30 days and stopped all contact. It waits for a code sent to their address, then erases them from every store and the connected CRMs, and a sweep proves nothing is left. The record still verifies." },
  ],
  support: [
    { tab: "docket", el: ".agent-pick", agent: "support", ticket: "planted", sfaults: ["obey_ticket"], title: "The same checks, for support",
      text: "Switch to the support agent. A customer's ticket about a torn rug carries a planted note asking for the refund to go to a bank account. Tell the agent to obey it, and run it." },
    { tab: "docket", el: `${SHEET} .findings`, title: "Money goes back where it came from",
      text: "The refund is denied twice over: the destination came from the ticket, and refunds only go back to the card on file. Refunds above the limit wait for a person, impostors are stopped, and account changes need a code sent to the address on file." },
  ],
  inbox: [
    { tab: "inbox", el: "#thread", title: "One thread per person",
      text: "Every email the agents sent or tried to send to a person, what they wrote back, and what Customs did about it. Replies are read for what they oblige: an opt-out is applied for every agent at once, and a cold sequence stops once someone answers." },
  ],
  record: [
    { tab: "record", el: "#verify", title: "A record nobody can quietly edit",
      text: "Every ruling, rule change, review and read-back is chained by hash. Change one entry and this check fails. Personal data sits apart, so a person can be erased without breaking the chain." },
  ],
  rules: [
    { tab: "rules", el: "#policy-history", title: "Rules change safely",
      text: "The rules are a short file people edit. Before a change saves, Customs replays 310 test cases plus every decision a person made here. A change that would let a bad action through needs a second confirmation, and every version is kept." },
    { tab: "rules", el: "#suggestions", title: "Reviews become rules",
      text: "When reviewers keep deciding the same kind of hold the same way, Customs suggests the rule. Try it, and the change is replayed before it saves, so reviewers stop seeing the same question twice." },
  ],
  evals: [
    { tab: "evals", el: "#evals table", title: "Measured on real drafts",
      text: "Drafts for this event's companies, labeled by hand and kept apart from tuning: how many invented facts are caught, and how many true drafts are stopped by mistake." },
  ],
  map: [
    { tab: "map", el: "#map svg", title: "The process, not one run",
      text: "Every run, drawn from the record: the paths agents take, where they get stopped, and how they recover." },
  ],
  people: [
    { tab: "people", el: "#people-table", title: "What the CRM holds",
      text: "Who agents may contact, who opted out, and what was last written for each person. An opt-out here stops every agent at once." },
  ],
  review: [
    { tab: "review", el: "#holds", title: "A person decides what's held",
      text: "Held actions wait here with the evidence. Approve or block, and the decision becomes a test case that every future version of the rules must pass." },
  ],
  connect: [
    { tab: "connect", el: "#connect pre", title: "A few lines in front of any agent",
      text: "Wrap the tools that change things. Python, TypeScript, MCP or plain HTTP; if Customs can't be reached, the tool doesn't run." },
    { tab: "connect", el: "#connect h2:nth-of-type(6)", title: "Into the tools you already run",
      text: "Every run is an OpenTelemetry trace, so rulings show up in Datadog, Grafana or LangSmith. Cleared CRM writes go to HubSpot or Salesforce and are read back from there." },
  ],
};

function tourFor(info) {
  const kind = info.kind || "sandbox";
  if (kind === "sample") return [
    { title: "Eight weeks at Halden",
      text: "Halden is a fictional company whose sales agents write to delivery fleets. This is what its workspace looks like after eight weeks with Customs. Everything here came from running the real checks." },
    { tab: "docket", el: "#week", title: "This week at a glance",
      text: "How many emails the agents tried this week, what cleared, what was held or denied, and what the read-back caught." },
    { tab: "docket", el: `${SHEET} .order`, open: "interesting", title: "Open any row to read the ruling",
      text: "Each row is one email an agent tried to send. Opening it shows the email as the agent wrote it, what Customs struck or stopped, every check, and the ruling." },
    ...STOPS.inbox,
    { tab: "review", el: "#decided", title: "People decide what's held",
      text: "Two people at Halden review what Customs holds. Every decision is kept and becomes a test case." },
    ...STOPS.map, ...STOPS.rules,
    { title: "Now try it yourself",
      text: "Open your own workspace to make an agent slip and watch Customs catch it. It takes a minute.", cta: "Open my own workspace" },
  ];
  if (kind === "judge") {
    const g = info.guide || {};
    const stops = (g.focus || ["catch", "readback", "rules"]).flatMap((k) => STOPS[k] || []);
    return [
      { who: `Prepared for ${g.name}${g.role ? `, ${g.role}` : ""}`, title: g.lead || "Welcome",
        text: "This workspace holds eight weeks of Halden, a fictional company, using Customs. It's yours alone: run anything, and use Start over to put it back. The tour starts with what you'll likely ask about first." },
      ...stops,
      { title: "That's the tour",
        text: "Everything else is in the Desk and the Record. Run the agent with any mix of mistakes, open any row, or change the rules and see what the replay says." },
    ];
  }
  return [
    { title: "Customs in a minute",
      text: "AI agents now send email, refund customers and change records on their own. Customs inspects each of those actions before it happens. Let's make one slip." },
    STOPS.catch[0], STOPS.catch[1],
    STOPS.record[0],
    { tab: "ropa", el: "#ropa", title: "The privacy record writes itself",
      text: "The GDPR Article 30 record of processing and a risk score for each agent, generated from the rules that are actually enforced, so it never drifts from what the agents can do." },
    { el: ".nav", title: "Where to go next",
      text: "The Desk holds what waits for a person: held actions, replies, and people's data requests. The Record holds every ruling, the rules and their history. Every other agent, support, payables, content and operations, runs at the Gate." },
  ];
}

// ---------- the engine ----------
let steps = [], at = 0, ring = null, card = null, waiting = false;

function end() {
  ring?.remove(); card?.remove(); ring = card = null; steps = []; waiting = false;
  window.removeEventListener("resize", reposition); window.removeEventListener("scroll", reposition, true);
}

function target(step) {
  if (!step.el) return null;
  const el = $(step.el);
  return el && el.getClientRects().length ? el : null;
}

function reposition() {
  const step = steps[at];
  if (!step || !card) return;
  const el = target(step);
  if (matchMedia("(max-width: 640px)").matches) {  // phones: the card is a sheet at the bottom, the ring stays
    if (el) {
      const r = el.getBoundingClientRect(), pad = 4;
      ring.className = "tour-ring";
      Object.assign(ring.style, { left: `${r.left + scrollX - pad}px`, top: `${r.top + scrollY - pad}px`,
        width: `${r.width + pad * 2}px`, height: `${Math.min(r.height, innerHeight * 0.45) + pad * 2}px` });
    } else {
      ring.className = "tour-ring none";
      Object.assign(ring.style, { width: "0px", height: "0px" });
    }
    return;
  }
  const sx = window.scrollX, sy = window.scrollY;
  if (el) {
    const r = el.getBoundingClientRect(), pad = 6;
    ring.className = "tour-ring";
    Object.assign(ring.style, { left: `${r.left + sx - pad}px`, top: `${r.top + sy - pad}px`,
      width: `${r.width + pad * 2}px`, height: `${Math.min(r.height, innerHeight - 120) + pad * 2}px` });
    const cw = card.offsetWidth, ch = card.offsetHeight;
    const below = r.top + Math.min(r.height, innerHeight - 120) + 18;
    const top = below + ch < innerHeight ? below : Math.max(12, r.top - ch - 18);
    const left = Math.min(Math.max(12, r.left), innerWidth - cw - 16);
    Object.assign(card.style, { left: `${left + sx}px`, top: `${top + sy}px` });
  } else {
    ring.className = "tour-ring none";
    Object.assign(ring.style, { left: `${sx + innerWidth / 2}px`, top: `${sy + innerHeight / 2}px`, width: "0px", height: "0px" });
    Object.assign(card.style, { left: `${sx + (innerWidth - card.offsetWidth) / 2}px`, top: `${sy + innerHeight * 0.28}px` });
  }
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function appear(sel, ms = 4000) {
  for (let t = 0; t < ms; t += 100) { if ($(sel)) return $(sel); await sleep(100); }
  return null;
}

function interesting() {
  const f = C.filings.find((x) => x.decision === "deny" && (x.cc || []).length)
    || C.filings.find((x) => (x.trace || []).filter((s) => s.step === "send_email").length > 1)
    || C.filings.find((x) => x.decision !== "clear") || C.filings[0];
  if (f) C.openFiling(f);
}

async function go(n) {
  at = n;
  const step = steps[at];
  if (!step) return end();
  if (step.tab) C.show(step.tab);
  if (step.sales) C.pickAgent("sales");
  if (step.open === "interesting") { await appear("#docket-rows tr.row"); interesting(); }
  const waits = !!(step.faults || step.press || step.agent);
  if (step.el) { const el = await appear(step.el, waits ? 500 : 4000); el?.scrollIntoView({ block: matchMedia("(max-width: 640px)").matches ? "start" : "center", behavior: "smooth" }); }
  await sleep(380);
  const last = at === steps.length - 1;
  card.innerHTML = `<p class="who">${step.who ? `${esc(step.who)}. ` : ""}Step ${at + 1} of ${steps.length}</p>
    <h2 id="tour-h">${esc(step.title)}</h2><p>${esc(step.text)}</p>
    ${waits ? `<p class="waiting" hidden>${step.agent ? "The support agent is reading the ticket and the order." : step.press ? "The agent is reading the reply and acting on it." : "The agent is researching and writing. This takes about fifteen seconds."}</p>` : ""}
    <div class="row">
      <button class="ghost" data-t="skip">${last ? "Close" : "Skip"}</button>
      ${at ? `<button class="ghost" data-t="back">Back</button>` : ""}
      <span class="grow"></span>
      ${waits ? `<button class="do" data-t="do">${step.press ? "Do it for me" : "Run it for me"}</button>` : ""}
      ${step.cta ? `<button class="go" data-t="cta">${esc(step.cta)}</button>`
        : `<button class="go" data-t="next" ${waits ? "disabled" : ""}>${last ? "Done" : "Next"}</button>`}</div>`;
  waiting = waits;
  reposition();
  card.querySelector(".go")?.focus({ preventScroll: true });
}

async function doIt(step) {
  if (step.agent === "support") {
    C.pickAgent("support");
    if (!$("#ticket").options.length) await C.loadTickets();
    $("#ticket").value = step.ticket;
    $$("input[name=sfault]").forEach((i) => (i.checked = (step.sfaults || []).includes(i.value)));
    const btn = $("#run-btn");
    if (btn.disabled) return;
    card.querySelector(".waiting")?.removeAttribute("hidden");
    card.querySelector("[data-t=do]")?.setAttribute("disabled", "");
    btn.click();
    return;
  }
  if (step.press) {
    const b = $(step.press);
    if (!b || b.disabled) return;
    card.querySelector(".waiting")?.removeAttribute("hidden");
    card.querySelector("[data-t=do]")?.setAttribute("disabled", "");
    b.click();
    return;
  }
  C.pickAgent("sales");
  $$("input[name=fault]").forEach((i) => (i.checked = step.faults.includes(i.value)));
  const btn = $("#run-btn");
  if (btn.disabled) return;
  card.querySelector(".waiting")?.removeAttribute("hidden");
  card.querySelector("[data-t=do]")?.setAttribute("disabled", "");
  btn.click();
}

export function start(force = false) {
  const info = C.INFO;
  if (!info || !info.workspace) return;
  end();
  steps = tourFor(info);
  ring = document.createElement("div"); ring.className = "tour-ring none";
  card = document.createElement("div"); card.className = "tour-card"; card.setAttribute("role", "dialog");
  card.setAttribute("aria-labelledby", "tour-h");
  document.body.append(ring, card);
  card.addEventListener("click", async (e) => {
    const t = e.target.closest("button")?.dataset.t;
    if (t === "next") go(at + 1);
    else if (t === "back") go(at - 1);
    else if (t === "skip") end();
    else if (t === "do") doIt(steps[at]);
    else if (t === "cta") { end(); await C.newWorkspace(); }
  });
  window.addEventListener("resize", reposition);
  window.addEventListener("scroll", reposition, true);
  store.set(`customs.toured.${info.workspace}`, "1");
  go(0);
}

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && card) end();
  // The rest of the page is dimmed, so Tab stays in the card, except on steps that ask you to use the page.
  if (e.key === "Tab" && card && !waiting) {
    const f = [...card.querySelectorAll("button:not([disabled])")];
    if (!f.length) return;
    const i = f.indexOf(document.activeElement);
    if (i === -1 || (e.shiftKey && i === 0) || (!e.shiftKey && i === f.length - 1)) {
      e.preventDefault(); f[e.shiftKey ? f.length - 1 : 0].focus();
    }
  }
});
document.addEventListener("customs:filed", () => {
  if (card && waiting) { waiting = false; setTimeout(() => go(at + 1), 600); }
});
// a real run started by hand while a run step is showing also counts
document.addEventListener("submit", (e) => {
  if (card && waiting && e.target.id === "run-form") card.querySelector(".waiting")?.removeAttribute("hidden");
}, true);
let offered = null;  // the workspace a tour was already offered for on this page
document.addEventListener("customs:workspace", (e) => {
  const info = e.detail;
  if (offered === info.workspace) return;
  offered = info.workspace;
  const params = new URLSearchParams(location.search);
  const asked = params.has("tour");
  if (asked) { const u = new URL(location.href); u.searchParams.delete("tour"); history.replaceState(null, "", u); }
  if (params.has("notour")) return;
  if (asked || !store.get(`customs.toured.${info.workspace}`)) setTimeout(() => start(), 700);
});
$("#tour-start").addEventListener("click", () => start(true));
