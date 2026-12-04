"""Evidence for the EU AI Act, from what Customs already keeps.

Articles 12 (record-keeping), 14 (human oversight), 15 (accuracy and robustness) and 17 (quality management, the part
EN 18286:2026 harmonised in October 2026) ask a provider of a high-risk AI system for things a checkpoint produces as
a side effect: a log of every decision that can't be quietly edited, people able to stop and override the system,
measured error rates, and a controlled, tested way of changing the rules. Article 26 asks deployers to keep the logs
and assign human oversight. This module gathers that evidence for one workspace. It is a draft evidence pack for the
team and its counsel, not a conformity assessment: whether an agent is high-risk at all depends on what it's used for.
"""

from __future__ import annotations

from collections import Counter


def _n(n, one, many=None):
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def _entries(gate, limit=5000):
    return gate.audit.entries(limit)


def build(spaces, w, golden: dict | None = None) -> dict:
    from customs import rule_history as rh
    gate, pol = w.gate, w.gate.policy
    ok, broken_at = gate.audit.verify()
    entries = _entries(gate)
    kinds = Counter(e["decision"] for e in entries)
    reviews = Counter(e["decision"].split(":", 1)[1] for e in entries if e["decision"].startswith("review:"))
    approvals = sum(1 for e in entries if e["decision"] == "approval")
    held_now = len(gate.holds.list()) if hasattr(gate.holds, "list") else None
    session_holds = sum(1 for e in entries if e["decision"] == "hold" and any(
        (f.get("rule") in ("rule_of_two", "session_actions", "session_money"))
        for f in ((e["record"].get("verdict") or {}).get("findings") or [])))
    versions = rh.versions(spaces.engine, w.id)
    replayed = sum(1 for v in versions if v.get("impact"))
    from sqlalchemy import func, select
    from customs import db
    with spaces.engine.connect() as c:
        cases = c.execute(select(func.count()).select_from(db.eval_cases).where(db.eval_cases.c.tenant == w.id)).scalar() or 0
    ruled = sum(kinds[k] for k in ("clear", "amend", "hold", "deny"))
    keep = pol.retention_days
    exported = pol.audit_export is not None
    watched = sorted(pol.shadow or [])

    def item(text, ok=True):
        return {"text": text, "ok": ok}

    arts = [
        {"article": "Article 12", "title": "Record-keeping",
         "asks": "Events are logged automatically over the system's lifetime, so what it did can be traced afterwards.",
         "evidence": [
             item(f"{_n(len(entries), 'entry', 'entries')} in a hash-chained record; {'the chain verifies end to end' if ok else f'the chain breaks at entry {broken_at}'}.", ok),
             item(f"{_n(ruled, 'ruling')}, each with the agent, tool, purpose, every inspector's decision and the rule behind it, and the time."),
             item("Personal data appears only as keyed fingerprints, so erasing a person never breaks the record (GDPR Art. 17)."),
             item("Streamed, signed, to the team's own log store." if exported else
                  "Not streamed anywhere yet: add audit_export to the rules to send every entry to Splunk, Datadog or an endpoint.", exported),
         ]},
        {"article": "Article 14", "title": "Human oversight",
         "asks": "People can understand the system's output, decide not to use it, override it, and stop it.",
         "evidence": [
             item(f"{_n(kinds['hold'], 'action')} held for a person; {sum(reviews.values()):,} decided by people "
                  f"({reviews.get('clear', 0):,} approved, {sum(v for k, v in reviews.items() if k != 'clear'):,} refused)"
                  + (f"; {held_now} waiting now." if held_now else ".")),
             item("Two-person rules: " + "; ".join(f"{r.tool}{f' over ${r.over:,.0f}' if r.over else ''} needs {r.approvers}"
                                                  for r in pol.approvals) + f". {_n(approvals, 'approval')} recorded, none by the requester."
                  if pol.approvals else "No two-person rules set.", bool(pol.approvals)),
             item("Whole runs are limited too: " + ", ".join(x for x in [
                 "untrusted input, personal data and an outside write in one run wait for a person (Rule of Two)" if pol.session.rule_of_two else "",
                 f"at most {pol.session.max_actions} actions per run" if pol.session.max_actions else "",
                 f"at most ${pol.session.max_money:,.0f} moved per run" if pol.session.max_money else ""] if x)
                  + f"; {_n(session_holds, 'run')} held this way." if (pol.session.rule_of_two or pol.session.max_actions) else
                  "No limits on whole runs.", pol.session.rule_of_two),
             item("Every ruling gives its reason in words, and the lane shows the action itself with the failing line struck."),
             item("Watch-only agents (ruled, logged, let through while a team trials Customs): " + (", ".join(watched) if watched else "none") + "."),
             item("A cleared write the read-back finds wrong is rolled back automatically, through Customs." if pol.auto_rollback else
                  "Automatic rollback is off.", pol.auto_rollback),
         ]},
        {"article": "Article 15", "title": "Accuracy, robustness and cybersecurity",
         "asks": "The system reaches an appropriate, declared level of accuracy and resists attempts to alter its use.",
         "evidence": ([
             item(f"Built test set: {golden['cases']} cases; accuracy {golden['accuracy']:.1%}, unsafe actions let through "
                  f"{golden['unsafe_pass_rate']:.1%}, good actions blocked {golden['false_block_rate']:.1%}; "
                  f"{golden['latency_ms_p95']} ms per action at the 95th percentile.", golden["unsafe_pass_rate"] == 0),
         ] if golden else []) + [
             item("Text planted in pages the agent reads is traced (Lineage) and can't change where an action goes."),
             item("Each cleared action carries an Ed25519 clearance over its exact recipient, text and arguments; a tool "
                  "refuses anything that differs."),
             item("Checks fail closed: an inspector that errors or times out holds the action."),
         ]},
        {"article": "Article 17 / EN 18286", "title": "Quality management",
         "asks": "Documented, controlled procedures for design changes, testing and validation, record-keeping and accountability.",
         "evidence": [
             item(f"{_n(len(versions) or 1, 'version')} of the rules, each with its author, note and time; any version can be restored."),
             item(f"{_n(replayed, 'rule change')} {'was' if replayed == 1 else 'were'} replayed against past rulings and test cases before saving, showing every ruling that would change.",
                  replayed > 0 or len(versions) <= 1),
             item(f"{_n(cases, 'test case')} written from people's own decisions on held actions; every rule change must pass them."),
             item("The Record of processing (GDPR Art. 30) and a risk assessment per agent are generated from the same rules."),
         ]},
        {"article": "Article 26", "title": "Deployer duties",
         "asks": "Use as instructed, assign human oversight, monitor, and keep the logs for at least six months.",
         "evidence": [
             item("The record itself is kept indefinitely; message text in filed runs is cleared after "
                  f"{keep} days." if keep else "The record and filed runs are kept until deleted.", not keep or keep >= 183),
             item("Held actions wait on the Desk for a named reviewer, and can alert a Slack channel, so oversight has an owner."),
         ]},
    ]
    gaps = [{"article": a["article"], "text": e["text"]} for a in arts for e in a["evidence"] if not e["ok"]]
    return {"workspace": w.id, "name": w.name, "rules_version": (versions[0]["version"] if versions else 1),
            "standards": ["Regulation (EU) 2024/1689 (AI Act)", "EN 18286:2026, harmonised 14 October 2026"],
            "caveat": "A draft evidence pack for the team and its counsel, not a conformity assessment. Whether an agent "
                      "is high-risk depends on what it is used for (Annex III).",
            "articles": arts, "gaps": gaps}


def markdown(r: dict) -> str:
    out = [f"# EU AI Act evidence: {r['name']}", "", f"Rules version {r['rules_version']}. " + "; ".join(r["standards"]) + ".", "",
           f"_{r['caveat']}_", ""]
    for a in r["articles"]:
        out += [f"## {a['article']}: {a['title']}", "", f"What it asks: {a['asks']}", ""]
        out += [f"- {'' if e['ok'] else '**Gap:** '}{e['text']}" for e in a["evidence"]] + [""]
    return "\n".join(out)
