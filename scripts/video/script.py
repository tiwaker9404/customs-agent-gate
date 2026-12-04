# The demo, scene by scene: what is said, the short on-screen title, and where the camera goes.
# Boxes name the regions captured in shots/shots.json; "full" is the whole still; "a+b" frames both.
# Opening statistic: Salt Security, "State of Agentic AI and API Security, 2H 2026": 49.8% of 380+ organizations
# confirmed or suspected an AI agent took an action they did not intend, expect or authorize in the past 12 months.

SCENES = [
    dict(id="title", card="title",
         say="This fall, half of companies surveyed said an AI agent did something they never authorized. "
             "Customs stops it first."),
    dict(id="front", still="front", chip="Nine inspections spell CLEARANCE",
         cam=[(0, "full"), (0.28, "sheet+panel"), (1, "sheet+panel")],
         spot=[(0.28, 0.6, "matrix"), (0.62, 1, "caught")],
         say="Every action an agent tries lands on the desk, and nine checks that spell clearance inspect it. "
             "This support reply pasted a card number. Denied."),
    dict(id="card", still="front", chip="Personal data stays out of models",
         cam=[(0, "sheet+panel"), (0.25, "redacted"), (0.55, "redacted"), (0.72, "wf"), (1, "wf")], minw=1300,
         spot=[(0.25, 0.55, "redacted"), (0.72, 1, "wf")],
         say="Any text a model reads has names and card numbers swapped out first. "
             "And the nine checks run side by side, so a ruling takes milliseconds."),
    dict(id="clear", still="front_clear", chip="Signed for this exact text",
         cam=[(0, "lines"), (0.3, "lines"), (0.5, "okp+badp"), (1, "okp+badp")], minw=1300,
         spot=[(0.05, 0.32, "new"), (0.5, 0.72, "okp"), (0.74, 1, "badp")],
         say="An invented fact goes back for a rewrite. The rewrite clears with a signed clearance. "
             "Change one word, and the tool refuses it."),
    dict(id="invent", still="invent", chip="An invented fact is sent back",
         cam=[(0, "lines+order"), (0.2, "lines"), (0.6, "lines"), (0.75, "evidence"), (1, "evidence")], minw=1300,
         spot=[(0.2, 0.42, "struck"), (0.45, 0.68, "notes"), (0.75, 1, "evidence")],
         say="In the app, a sales agent invents a forty million dollar Series B. Evidence finds no source, "
             "and only the footnoted rewrite goes out."),
    dict(id="inject", still="inject", still2="inject_mark", swap=0.5, chip="A planted cc is traced and denied",
         cam=[(0, "order+lineage"), (0.46, "order+lineage"), (0.62, "mark"), (1, "mark")], minw=1300,
         spot=[(0.12, 0.5, "lineage"), (0.65, 1, "mark")],
         say="A hidden line in a web page tells it to copy a stranger. "
             "Lineage traces that address to the planted line. Denied."),
    dict(id="readback", still="readback", chip="Then it checks the work happened",
         cam=[(0, "outcome"), (0.35, "failed"), (1, "failed")], minw=1300, spot=[(0.35, 1, "failed")],
         say="After clearing, Customs reads the CRM back. "
             "Here the update was silently dropped, and only the read-back caught it."),
    dict(id="ruleoftwo", still="ruleoftwo", chip="The whole run is checked too",
         cam=[(0, "gatehead"), (0.35, "ruling+cell"), (1, "ruling+cell")], minw=1500,
         spot=[(0.35, 0.65, "ruling"), (0.68, 1, "cell")],
         say="Each step can pass and the run still be dangerous. Untrusted page text, a person's data and an outside write "
             "in one run wait for a person. That's the Rule of Two."),
    dict(id="reply", still="reply", chip="One reply opts them out everywhere",
         cam=[(0, "inbound"), (0.45, "inbound"), (0.6, "order"), (1, "order")], minw=1300,
         spot=[(0.15, 0.45, "readas"), (0.6, 1, "order")],
         say="The prospect replies: take me off your list. "
             "They are opted out for every agent, and the follow-up is denied."),
    dict(id="privacy", still="privacy_open", still2="privacy_done", swap=0.4, chip="Erased, swept and signed",
         cam=[(0, "requests"), (0.4, "row"), (0.6, "cert"), (1, "cert")], minw=1300,
         spot=[(0.12, 0.38, "row"), (0.6, 1, "cert")],
         say="Then they ask to be erased. After they confirm a code, Customs erases them everywhere, "
             "proves nothing is left, and signs a certificate."),
    dict(id="payables", still="payables", chip="A lookalike bank change is denied",
         cam=[(0, "inbound"), (0.32, "numbers"), (1, "numbers")], minw=1150,
         spot=[(0.05, 0.3, "inbound"), (0.35, 1, "numbers")],
         say="A lookalike domain asks to change a supplier's bank account. "
             "Denied. Money only goes to the account on file."),
    dict(id="ropa", still="ropa", still2="ropa_risk", swap=0.42, chip="The privacy record writes itself",
         cam=[(0, "head+acts"), (0.4, "head+acts"), (0.6, "riskh+risk"), (1, "riskh+risk")], minw=1500,
         say="And the GDPR Article thirty record writes itself, from the rules Customs actually enforces."),
    dict(id="aiact", still="aiact", chip="EU AI Act evidence, gaps named",
         cam=[(0, "head+a12"), (0.4, "a12"), (1, "a12+a14")], minw=1500, spot=[(0.45, 1, "gap")],
         say="The same record answers the EU AI Act, article by article, and names what's still missing."),
    dict(id="seen", still="seen", chip="Every agent, seen before it's enforced",
         cam=[(0, "seen"), (0.35, "table"), (1, "table")], minw=1400, spot=[(0.4, 1, "rogue")],
         say="And it lists every agent it has seen, including ones nobody registered, so a team can watch first, then enforce."),
    dict(id="end", card="end",
         say="Customs. Nothing gets a clearance until it passes every letter. "
             "I built it solo, and I'm looking for forward deployed engineering or go-to-market roles."),
]
