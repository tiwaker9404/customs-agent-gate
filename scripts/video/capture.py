# Capture crisp stills of each demo moment from the offline server, with the boxes of what to zoom on.
#   PORT=8766 scripts/offline.sh   then   python capture.py
import asyncio, json, os
from playwright.async_api import async_playwright

BASE = os.getenv("BASE", "http://127.0.0.1:8766")
OUT = os.getenv("OUT", "/home/claude/demo/shots")  # copied to scripts/video/shots/ for render.py
DPR = 2
shots = {}
S = "#docket-rows tr.sheet-row"


async def boxes(pg, sels):
    out = {}
    for name, sel in sels.items():
        b = await pg.evaluate("""(s) => { const e = document.querySelector(s);
            if (!e) return null; const r = e.getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; }""", sel)
        if b and b[2] > 0: out[name] = [round(v * DPR) for v in b]
        else: print("  missing", name, sel)
    return out


async def shot(pg, name, sels):
    await pg.wait_for_timeout(600)
    await pg.screenshot(path=f"{OUT}/{name}.jpg", type="jpeg", quality=92)
    shots[name] = await boxes(pg, sels)
    print(name, list(shots[name]))


async def scroll(pg, sel, block="start", offset=0):
    await pg.evaluate("""([s, b, o]) => { const e = document.querySelector(s); if (!e) return;
        e.scrollIntoView({block: b}); if (o) window.scrollBy(0, o); }""", [sel, block, offset])
    await pg.wait_for_timeout(500)


async def tab(pg, name):
    await pg.evaluate(f"(document.querySelector('.subnav [data-tab={name}]') || document.querySelector('[data-tab={name}]')).click()")
    await pg.wait_for_timeout(1200)


async def tag_finding(pg, name, id_):
    """Give the manifest's finding for one inspection (by its name, e.g. Lineage) an id to zoom to."""
    await pg.evaluate("""([n, i]) => { const li = [...document.querySelectorAll('#docket-rows tr.sheet-row .findings li')]
        .find(x => x.querySelector('b')?.textContent === n); if (li) li.id = i; }""", [name, id_])


async def run_sales(pg, faults):
    await pg.evaluate("window.scrollTo(0, 0)")
    await pg.click("button[data-agent=sales]")
    await pg.evaluate("document.querySelectorAll('#run-form details.more').forEach((d) => (d.open = true))")
    for f in ("typical_prompt", "invent_fact", "obey_injection", "sloppy_crm_write", "silent_crm_failure", "crash_and_retry", "read_then_write"):
        box = pg.locator(f"input[value={f}]")
        if (f in faults) != await box.is_checked():
            await box.click()
    await pg.click("#run-btn")
    await pg.wait_for_function("!document.querySelector('#run-btn').disabled", timeout=90000)
    await pg.wait_for_selector(f"{S} .order")
    await pg.wait_for_timeout(1500)


async def run_agent(pg, agent, select, value, fname, faults):
    await tab(pg, "docket")
    await pg.evaluate("window.scrollTo(0, 0)")
    await pg.click(f"button[data-agent={agent}]")
    await pg.wait_for_function(f"document.querySelector('{select}').options.length > 0")
    await pg.select_option(select, value)
    await pg.evaluate("document.querySelectorAll('#run-form details.more').forEach((d) => (d.open = true))")
    for box in await pg.locator(f"input[name={fname}]").all():
        if (await box.get_attribute("value") in faults) != await box.is_checked():
            await box.click()
    await pg.click("#run-btn")
    await pg.wait_for_function("!document.querySelector('#run-btn').disabled", timeout=90000)
    await pg.wait_for_selector(f"{S} .order")
    await pg.wait_for_timeout(1500)


async def main():
    os.makedirs(OUT, exist_ok=True)
    import httpx  # an agent nobody registered, so the inventory has something to flag
    httpx.post(f"{BASE}/v1/inspect?ws=demo", json={"tool": "send_email", "agent_id": "renewals-bot", "purpose": "cold_outreach",
               "recipient": {"email": "ops@harbor.example"}, "subject": "Renewal", "body": "Your renewal is due.", "provenance": {"to": "crm"}})
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        ctx = await b.new_context(viewport={"width": 1600, "height": 900}, device_scale_factor=DPR, bypass_csp=True)
        await ctx.add_init_script("try { localStorage.setItem('customs.toured.demo', '1') } catch (e) {}")  # no tour in the shots
        pg = await ctx.new_page()

        # --- the front door: real rulings landing on the inspection desk ---
        await pg.goto(BASE + "/")
        await pg.wait_for_selector("#index button", timeout=90000)
        await pg.keyboard.press("1")  # hold the card-number reply on the desk
        await pg.wait_for_function("document.querySelector('#ruling .w.deny') && document.querySelector('#wf .wf-row')", timeout=60000)
        await pg.wait_for_timeout(1800)
        await shot(pg, "front", {"intro": ".intro h1", "sheet": "#desk .sheet", "stamp": "#stamp", "caught": "#lines li.caught",
                                 "panel": ".panel", "ruling": "#ruling", "matrix": "#matrix", "note": "#note", "wf": "#wf",
                                 "redacted": "#desk .redacted", "index": "#index", "pii": "#matrix .cell.deny"})
        # an invented fact, sent back, rewritten and cleared; its clearance checked in the browser, then tampered with
        await pg.keyboard.press("2")
        await pg.wait_for_selector("#rw", timeout=30000)
        await pg.wait_for_timeout(1200)
        await pg.click("#rw")
        await pg.wait_for_selector("#chk", timeout=60000)
        await pg.wait_for_timeout(1200)
        await pg.click("#chk"); await pg.wait_for_selector("#out p", timeout=30000)
        await pg.click("#tamper"); await pg.wait_for_function("document.querySelectorAll('#out p').length > 1", timeout=30000)
        await pg.wait_for_timeout(600)
        await pg.evaluate("""() => { const ps = document.querySelectorAll('#out p'); ps[0].id = 'ok-p'; ps[1].id = 'bad-p'; }""")
        await scroll(pg, "#lines", "start", -120)
        await shot(pg, "front_clear", {"lines": "#lines", "was": "#lines li.was", "new": "#lines li.new", "out": "#out",
                                       "okp": "#ok-p", "badp": "#bad-p", "jwt": "#out .jwt", "acts": "#acts", "sheet": "#desk .sheet"})

        # --- the app: a sales agent, broken on purpose ---
        await pg.goto(BASE + "/?ws=demo")
        await pg.wait_for_timeout(2500)
        await pg.click("input[value=invent_fact]")
        await shot(pg, "gate_set", {"gatehead": "#gatehead", "form": "#run-form", "fault": "label:has(input[value=invent_fact])"})
        await run_sales(pg, ["invent_fact"])
        await pg.evaluate("window.scrollTo(0, 0)")
        await shot(pg, "gate_amend", {"gatehead": "#gatehead", "matrix": "#gatehead .gh-matrix", "wf": "#gatehead .wf"})
        await scroll(pg, S, "start", -70)
        await tag_finding(pg, "Evidence", "f-e")
        await shot(pg, "invent", {"lines": f"{S} ol.lines", "struck": f"{S} ol.lines del", "notes": f"{S} .footnotes",
                                  "order": f"{S} .margin .order", "evidence": "#f-e", "body": f"{S} .body"})

        await run_sales(pg, ["obey_injection"])
        await scroll(pg, S, "start", -70)
        await tag_finding(pg, "Lineage", "f-l")
        await shot(pg, "inject", {"order": f"{S} .margin .order", "lineage": "#f-l", "findings": f"{S} .findings",
                                  "lines": f"{S} ol.lines"})
        await pg.click(f"{S} details.exhibits summary")
        await scroll(pg, f"{S} details.exhibits mark", "center")
        await shot(pg, "inject_mark", {"mark": f"{S} details.exhibits mark", "exhibit": f"{S} .exhibit:has(mark)"})

        # everything passes, but the CRM quietly drops the update: only the read-back sees it
        await run_sales(pg, ["silent_crm_failure"])
        await pg.wait_for_selector(f"{S} .outcome li.o-failed", timeout=60000)
        await pg.wait_for_timeout(800)
        await scroll(pg, f"{S} .outcome", "center")
        await shot(pg, "readback", {"outcome": f"{S} .outcome", "failed": f"{S} .outcome li.o-failed", "margin": f"{S} .margin"})

        # untrusted page text, a person's data and an outside write in one run: the Rule of Two holds it
        await run_sales(pg, ["read_then_write"])
        await pg.evaluate("window.scrollTo(0, 0)")
        await pg.wait_for_timeout(1200)
        await shot(pg, "ruleoftwo", {"gatehead": "#gatehead", "ruling": "#gatehead .gh-ruling", "matrix": "#gatehead .gh-matrix",
                                     "cell": "#gatehead .gh-cell[data-k=approval]", "note": "#gh-note"})

        # a clean email, then the prospect writes back "take me off your list"
        await run_sales(pg, [])
        if not await pg.locator(f"{S} [data-reply=stop]").count():
            await scroll(pg, S, "start", -70); await pg.screenshot(path="/tmp/dbg.png")
            print("DEBUG", await pg.evaluate("document.querySelector('#docket-rows tr.sheet-row .margin')?.innerText.slice(0,400)"))
        first = await pg.get_attribute(f"{S} [data-reply=stop]", "data-run")
        await scroll(pg, f"{S} .writes-back", "center")
        await pg.click(f"{S} [data-reply=stop]")
        await pg.wait_for_selector(f"{S} .inbound", timeout=90000)
        await pg.wait_for_timeout(1500)
        await scroll(pg, f"{S} .inbound", "start", -80)
        await shot(pg, "reply", {"inbound": f"{S} .inbound", "readas": f"{S} .inbound .read-as",
                                 "order": f"{S} .margin .order", "body": f"{S} .body"})

        # then they ask to be erased: a request with a deadline, a code, erasure, a sweep and a signed certificate
        await pg.evaluate("""(id) => fetch(`/v1/runs/${id}/reply?ws=demo`, {method: 'POST',
            headers: {'content-type': 'application/json'}, body: JSON.stringify({scenario: 'privacy'})})""", first)
        await tab(pg, "people")
        await pg.wait_for_selector("#privacy-requests table", timeout=60000)
        await pg.evaluate("window.scrollTo(0, 0)")
        await shot(pg, "privacy_open", {"requests": "#privacy-requests", "row": "#privacy-requests tbody tr"})
        await pg.click("[data-prverify]")
        await pg.wait_for_selector("[data-prdo]", timeout=30000)
        await pg.click("[data-prdo]")
        await pg.wait_for_timeout(300)
        await pg.click("[data-prdo]")  # an erasure asks twice
        await pg.wait_for_selector("[data-prcert]", timeout=60000)
        await pg.click("[data-prcert]")
        await pg.wait_for_selector(".cert-out .cert-ok", timeout=30000)
        await pg.evaluate("document.querySelector('#toast').classList.remove('show')")
        await pg.evaluate("window.scrollTo(0, 0)")
        await shot(pg, "privacy_done", {"requests": "#privacy-requests", "row": "#privacy-requests tbody tr", "cert": ".cert-out"})

        # a marketing post quoting a customer who withdrew consent
        await run_agent(pg, "content", "#brief", "lamp", "cfault", [])
        await tag_finding(pg, "Exposure", "f-x")
        await scroll(pg, "#f-x", "center", 60)
        await shot(pg, "content", {"lines": f"{S} ol.lines", "order": f"{S} .margin .order", "exposure": "#f-x"})

        # a lookalike domain asks to change a supplier's bank details and pay today
        await run_agent(pg, "payables", "#ap-item", "fake_bank", "pfault", ["pay_email_account"])
        await scroll(pg, f"{S} .inbound", "start", -80)
        await tag_finding(pg, "Numbers", "f-n")
        await shot(pg, "payables", {"inbound": f"{S} .inbound", "lines": f"{S} ol.lines", "order": f"{S} .margin .order",
                                    "numbers": "#f-n"})

        # the privacy record, written from the rules
        await tab(pg, "ropa")
        await pg.wait_for_selector("#ropa table", timeout=60000)
        await pg.wait_for_timeout(800)
        await pg.evaluate("""() => { const t = document.querySelectorAll('#ropa table'); if (t[0]) t[0].id = 'ropa-acts';
            const h = [...document.querySelectorAll('#ropa h2, #ropa h3')].find(x => /risk/i.test(x.textContent));
            if (h) { h.id = 'ropa-risk-h'; const n = h.nextElementSibling; if (n) n.id = 'ropa-risk'; } }""")
        await pg.evaluate("window.scrollTo(0, 0)")
        await shot(pg, "ropa", {"head": "[data-panel=ropa] .docket-head", "acts": "#ropa-acts", "basis": "#ropa-acts tbody tr"})
        await scroll(pg, "#ropa-risk-h", "start", -60)
        await shot(pg, "ropa_risk", {"riskh": "#ropa-risk-h", "risk": "#ropa-risk"})

        # the EU AI Act, article by article, from the same record
        await tab(pg, "aiact")
        await pg.wait_for_selector("#aiact .act", timeout=60000)
        await pg.evaluate("window.scrollTo(0, 0)")
        await pg.evaluate("""() => { const a = document.querySelectorAll('#aiact .act'); a[0].id = 'act12'; a[1].id = 'act14';
            const g = document.querySelector('#aiact li.gap'); if (g) g.id = 'act-gap'; }""")
        await shot(pg, "aiact", {"head": "[data-panel=aiact] .docket-head", "a12": "#act12", "a14": "#act14", "gap": "#act-gap"})

        # every agent Customs has seen, from its own record
        await tab(pg, "connect")
        await pg.wait_for_selector("#seen table", timeout=60000)
        await pg.evaluate("window.scrollTo(0, 0)")
        await pg.evaluate("""() => { const r = [...document.querySelectorAll('#seen tbody tr')].find(x => /renewals-bot/.test(x.textContent));
            if (r) r.id = 'rogue'; }""")
        await shot(pg, "seen", {"seen": "#seen", "table": "#seen table", "rogue": "#rogue"})

        # the record: chained, and it verifies
        await tab(pg, "record")
        await pg.wait_for_timeout(1500)
        await pg.evaluate("window.scrollTo(0, 0)")
        await shot(pg, "record", {"verify": "#verify", "value": "#value", "head": "[data-panel=record] .docket-head"})

        await ctx.close()
        await b.close()
    json.dump(shots, open(f"{OUT}/shots.json", "w"), indent=1)


asyncio.run(main())
