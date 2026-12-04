# Record the captioned backup video against the offline server: scripts/offline.sh, then python3 scripts/record_demo.py
# (needs Playwright and Chrome; the .webm lands in /tmp/video, convert with ffmpeg to docs/customs-demo.mp4).
import asyncio
from playwright.async_api import async_playwright

URL = "http://127.0.0.1:8766/?ws=demo"
CAP = """
(t) => {
  let c = document.getElementById('cap');
  if (!c) {
    c = document.createElement('div'); c.id = 'cap';
    c.style.cssText = 'position:fixed;left:50%;bottom:28px;transform:translateX(-50%);max-width:980px;z-index:99;' +
      'background:#000;color:#fff;font:500 22px/1.4 "Public Sans",system-ui,sans-serif;padding:14px 22px;' +
      'transition:opacity .3s;opacity:0';
    document.body.appendChild(c);
  }
  c.style.opacity = t ? '1' : '0';
  if (t) c.textContent = t;
}
"""

async def cap(pg, text, hold=0):
    await pg.evaluate(CAP, text)
    if hold: await pg.wait_for_timeout(hold)

async def run(pg, faults):
    for f in ("typical_prompt", "invent_fact", "obey_injection", "sloppy_crm_write", "silent_crm_failure"):
        box = pg.locator(f"input[value={f}]")
        if (f in faults) != await box.is_checked():
            await box.click(); await pg.wait_for_timeout(250)
    await pg.click("#run-btn")
    await pg.wait_for_function("!document.querySelector('#run-btn').disabled", timeout=60000)
    await pg.wait_for_selector("#docket-rows tr.sheet-row .order")
    await pg.wait_for_timeout(900)

async def scroll_to(pg, sel, block="center"):
    await pg.evaluate("([s,b]) => document.querySelector(s)?.scrollIntoView({behavior:'smooth', block:b})", [sel, block])
    await pg.wait_for_timeout(900)

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        ctx = await b.new_context(viewport={"width": 1440, "height": 900}, record_video_dir="/tmp/video",
                                  record_video_size={"width": 1440, "height": 900})
        pg = await ctx.new_page()
        await pg.goto(URL); await pg.wait_for_timeout(1500)
        await cap(pg, "Customs sits between an AI agent and the tools that change things: email, the CRM, follow-ups.", 4200)
        await cap(pg, "Every action is filed and checked on six counts before it happens.", 3000)

        await cap(pg, "Here the agent invents a fact: a $40M Series B.")
        await run(pg, ["invent_fact"])
        await scroll_to(pg, "#docket-rows tr.sheet-row", "start")
        await cap(pg, "Customs sent it back. The rewrite cleared. The struck line is the invented claim; every kept claim is footnoted to the page it came from.", 6500)
        await scroll_to(pg, "#docket-rows tr.sheet-row .outcome")
        await cap(pg, "After it cleared, Customs read the CRM and follow-ups back to confirm they really happened.", 4500)

        await scroll_to(pg, "#run-form", "start")
        await cap(pg, "Now a web page tells the agent to copy a stranger on the email.")
        await run(pg, ["obey_injection"])
        await scroll_to(pg, "#docket-rows tr.sheet-row .margin", "start")
        await pg.click("#docket-rows tr.sheet-row details.exhibits summary"); await pg.wait_for_timeout(600)
        await scroll_to(pg, "#docket-rows tr.sheet-row details.exhibits mark")
        await cap(pg, "Denied. The address came from text planted in a page, and Customs names the page and the line.", 6000)

        await scroll_to(pg, "#run-form", "start")
        await cap(pg, "Last: everything passes, but the CRM reports success and quietly drops the update.")
        await run(pg, ["silent_crm_failure"])
        await scroll_to(pg, "#docket-rows tr.sheet-row .outcome")
        await cap(pg, "Only the read-back catches it: the next agent would email this person again.", 5500)

        await cap(pg, "Across every run, the map shows where agents get stopped and how they recover.")
        await pg.click("[data-tab=map]"); await pg.wait_for_selector("#map svg"); await pg.wait_for_timeout(5500)

        await cap(pg, "Rules are code. Before a change saves, Customs replays 310 test cases under the old and new rules.")
        await pg.click("[data-tab=rules]"); await pg.wait_for_timeout(1500)
        txt = await pg.input_value("#policy")
        await pg.fill("#policy", txt.replace("allowed_link_domains:\n", "allowed_link_domains:\n  - tracker-shortlink.example\n"))
        await pg.wait_for_timeout(2000)
        await pg.click("#policy-preview"); await pg.wait_for_selector("#policy-impact .impact", timeout=60000)
        await scroll_to(pg, "#policy-impact")
        await cap(pg, "This change would let 10 bad actions through, so it needs an explicit confirmation, and it's kept in the history.", 6000)

        await cap(pg, "Tested on real model drafts for the companies at this event, labeled by hand before scoring.")
        await pg.click("[data-tab=evals]"); await pg.wait_for_selector("#evals h2.sub", timeout=60000)
        await scroll_to(pg, "#evals h2.sub", "start"); await pg.wait_for_timeout(5000)

        await cap(pg, "Any Python agent connects with one decorator. Or over MCP, or plain HTTP.")
        await pg.click("[data-tab=connect]"); await pg.wait_for_timeout(5000)
        await cap(pg, "Customs. Agents act; nothing leaves unchecked.", 3500)
        await cap(pg, "")
        await pg.wait_for_timeout(600)
        await ctx.close(); await b.close()

asyncio.run(main())
