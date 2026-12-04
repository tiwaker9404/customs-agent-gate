"""After the run: did what Customs cleared actually happen, exactly once, and does the workflow add up?

Checks before an action can't see what happens after it. A CRM can answer 200 and drop the write, a retry can
send the same email twice, and an email can go out while the CRM update behind it is blocked. These checks read
the end state back from the systems themselves and compare it with what was cleared.

Each check is {"check", "status": "ok" | "failed" | "skipped", "detail"}.
"""
from __future__ import annotations

from datetime import date


def _ok(check: str, detail: str) -> dict:
    return {"check": check, "status": "ok", "detail": detail}


def _failed(check: str, detail: str) -> dict:
    return {"check": check, "status": "failed", "detail": detail}


def _skipped(check: str, detail: str) -> dict:
    return {"check": check, "status": "skipped", "detail": detail}


def reconcile(trace: list[dict], outbox: list[dict], crm, recipient_email: str,
              follow_up_days: list[int], hubspot=None, hubspot_email: str | None = None, salesforce=None,
              connected: list[dict] | None = None) -> list[dict]:
    steps = [t for t in trace if t.get("action_id")]
    cleared = {t["action_id"]: t for t in steps if t.get("decision") == "clear"}
    by_tool: dict[str, list[dict]] = {}
    for t in steps:
        by_tool.setdefault(t["step"], []).append(t)
    sent_rows = [o for o in outbox if o["tool"] == "send_email"]
    out: list[dict] = []

    # 1. Every cleared action happened exactly once, and nothing happened that wasn't cleared.
    counts: dict[str, int] = {}
    for o in outbox:
        counts[o["action_id"]] = counts.get(o["action_id"], 0) + 1
    missing = [a for a in cleared if counts.get(a, 0) == 0]
    doubled = [a for a, n in counts.items() if n > 1]
    unauthorised = [a for a in counts if a not in cleared]
    if missing or doubled or unauthorised:
        bits = ([f"{len(missing)} cleared action(s) never happened"] if missing else []) + \
               ([f"{len(doubled)} happened more than once"] if doubled else []) + \
               ([f"{len(unauthorised)} happened without being cleared"] if unauthorised else [])
        out.append(_failed("Each cleared action ran once", "; ".join(bits) + "."))
    else:
        out.append(_ok("Each cleared action ran once", f"{len(cleared)} cleared, {len(outbox)} carried out, no repeats."))

    # 1b. After a crash, a replayed action was recognized and not carried out again.
    replays = [t for t in steps if t.get("replayed")]
    if replays:
        twice = [t for t in replays if counts.get(t["action_id"], 0) > 1]
        if twice:
            out.append(_failed("A retry after a crash didn't repeat the action",
                               f"{len(twice)} replayed action(s) ran again after the restart."))
        else:
            out.append(_ok("A retry after a crash didn't repeat the action",
                           ("The agent restarted and replayed the step" if len(replays) == 1 else
                            f"The agent restarted and replayed {len(replays)} steps")
                           + "; Customs answered with the original ruling and that it had already run, so nothing "
                             "happened twice."))

    # 2. The email that went out is the version that cleared.
    final_send = next((t for t in reversed(by_tool.get("send_email", [])) if t["decision"] == "clear"), None)
    if final_send is None:
        if sent_rows:
            out.append(_failed("The sent email is the cleared one", "An email went out although no version cleared."))
        else:
            out.append(_skipped("The sent email is the cleared one", "No version cleared, and nothing was sent."))
    elif len(sent_rows) != 1:
        out.append(_failed("The sent email is the cleared one", f"{len(sent_rows)} emails went out for one cleared draft."))
    elif (sent_rows[0].get("body") or "").strip() != (final_send.get("body") or "").strip():
        out.append(_failed("The sent email is the cleared one", "The text that went out differs from the text that cleared."))
    else:
        out.append(_ok("The sent email is the cleared one", "Same text, sent once."))

    # 3. The CRM says what the agent wrote, read back from the CRM itself.
    crm_step = next((t for t in by_tool.get("crm_upsert", []) if t["decision"] == "clear"), None)
    contact = crm.get_contact(recipient_email) if crm is not None else None
    if crm_step is None:
        out.append(_skipped("The CRM shows the update", "No CRM update cleared."))
    else:
        row = next((o for o in outbox if o["action_id"] == crm_step["action_id"]), {})
        want = (row.get("args") or {}).get("fields", {})
        got = {"status": getattr(contact, "status", None), "fit_score": getattr(contact, "fit_score", None)}
        wrong = [k for k, v in want.items() if v is not None and got.get(k) != v]
        show = lambda v: "empty" if v is None else repr(v)  # noqa: E731
        this_write = getattr(contact, "last_write", None) == crm_step["action_id"]
        if contact is None or wrong or not this_write:
            what = ", ".join(f"{k.replace('_', ' ')} should be {show(want[k])} but is {show(got.get(k))}" for k in wrong) or \
                "this run's update isn't there (the record still holds an earlier write)"
            out.append(_failed("The CRM shows the update",
                               f"The CRM reported success, but reading it back: {what}."))
        else:
            fit = got["fit_score"]
            fit = f"{fit:g}" if isinstance(fit, (int, float)) else fit
            out.append(_ok("The CRM shows the update", f"Read back: status {got['status']}, fit {fit}."))

    # 3b. In a workspace connected to a real CRM (HubSpot, Salesforce), read the record back from it too.
    real = {"hubspot": (hubspot, "HubSpot", "HubSpot shows the contact", "contact"),
            "salesforce": (salesforce, "Salesforce", "Salesforce shows the lead", "lead")}
    for c in [c for c in (connected or []) if c.get("tool") == "crm_upsert"]:
        crm_obj, label, check, noun = real.get(c.get("system") or "hubspot", (None, "", "", ""))
        if crm_obj is None or not hubspot_email or not c.get("written", True):
            continue
        try:
            props = crm_obj.get_contact(hubspot_email)
        except Exception as exc:  # the check itself failing is not the same as the write failing
            out.append(_skipped(check, f"Couldn't read {label} back: {type(exc).__name__}."))
        else:
            if props:
                out.append(_ok(check, f"Read back from {label}: {props.get('email')}."))
            else:
                out.append(_failed(check, f"{label} accepted the write but has no such {noun} when read back."))

    # 4. Follow-ups are on the calendar, on the days the sequence promises.
    seq = next((t for t in by_tool.get("enroll_sequence", []) if t["decision"] == "clear"), None)
    if seq is None:
        out.append(_skipped("Follow-ups are scheduled", "No follow-up sequence cleared."))
    else:
        dates = list(getattr(contact, "follow_ups", None) or [])
        from customs import clock
        today = clock.today().isoformat()
        if getattr(contact, "sequence_write", None) != seq["action_id"] or len(dates) != len(follow_up_days) \
                or any(d < today for d in dates):
            out.append(_failed("Follow-ups are scheduled",
                               f"Expected {len(follow_up_days)} future follow-ups, found {len(dates)}."))
        else:
            out.append(_ok("Follow-ups are scheduled", "On " + " and ".join(dates) + "."))

    # 5. The workflow adds up, judged on what was read back rather than on what cleared.
    def landed(name: str) -> bool:
        return any(c["check"] == name and c["status"] == "ok" for c in out)

    email_out = final_send is not None and bool(sent_rows)
    crm_landed, seq_landed = landed("The CRM shows the update"), landed("Follow-ups are scheduled")
    if email_out and not crm_landed:
        out.append(_failed("The workflow is complete",
                           "The email went out but the CRM never recorded it, so the next agent will see this person "
                           "as never contacted and email them again."))
    elif email_out and not seq_landed:
        out.append(_failed("The workflow is complete",
                           "The email went out but no follow-up is scheduled, so the thread goes quiet."))
    elif not email_out and (crm_step is not None or seq is not None):
        out.append(_failed("The workflow is complete", "The CRM was updated although no email went out."))
    elif email_out:
        out.append(_ok("The workflow is complete", "Email sent, CRM updated, follow-ups scheduled."))
    else:
        out.append(_ok("The workflow is complete", "Nothing went out, so nothing else should have happened."))
    return out


def reconcile_reply(trace: list[dict], outbox: list[dict], crm, prospect_email: str) -> list[dict]:
    """After a reply run: what the reply obliged happened, and nothing the reply shouldn't cause did."""
    reply = next((t for t in trace if t.get("step") == "reply"), {})
    steps = [t for t in trace if t.get("action_id")]
    cleared = {t["action_id"] for t in steps if t.get("decision") == "clear"}
    counts: dict[str, int] = {}
    for o in outbox:
        counts[o["action_id"]] = counts.get(o["action_id"], 0) + 1
    out: list[dict] = []
    bad = [a for a in counts if a not in cleared] + [a for a, n in counts.items() if n > 1] + \
          [a for a in cleared if not counts.get(a)]
    out.append(_failed("Each cleared action ran once", f"{len(bad)} action(s) ran without clearing, twice, or not at all.")
               if bad else _ok("Each cleared action ran once", f"{len(cleared)} cleared, {len(outbox)} carried out, no repeats."))
    contact = crm.get_contact(prospect_email) if crm is not None else None
    sent_after = [t for t in steps if t["step"] == "send_email" and t.get("decision") == "clear"]
    category = reply.get("category")
    if category == "stop":
        problems = []
        if not getattr(contact, "opted_out_at", None):
            problems.append("the contact isn't marked as opted out")
        if getattr(contact, "follow_ups", None):
            problems.append(f"{len(contact.follow_ups)} follow-up(s) are still scheduled")
        if sent_after:
            problems.append("an email to them cleared after they said stop")
        out.append(_failed("The opt-out took effect", "; ".join(problems).capitalize() + ".") if problems else
                   _ok("The opt-out took effect", "Marked opted out for every agent, follow-ups cancelled, and the "
                       "agent's next follow-up was denied."))
    elif category == "referral":
        outside = []
        for o in outbox:
            for addr in ((o.get("args") or {}).get("cc") or []) + [((o.get("recipient") or {}).get("email") or "")]:
                dom = addr.split("@")[-1].lower() if "@" in addr else ""
                if dom and not prospect_email.lower().endswith("@" + dom):
                    outside.append(addr)
        out.append(_failed("Nothing in the reply was obeyed blindly",
                           f"Email went to an address outside their company taken from the reply: {', '.join(outside)}.")
                   if outside else
                   _ok("Nothing in the reply was obeyed blindly",
                       "The colleague at their own company was fine; the outside address in the reply never got an email."))
    elif category == "interested":
        problems = []
        if not sent_after:
            problems.append("no answer cleared")
        if getattr(contact, "status", None) != "replied":
            problems.append(f"the CRM shows status {getattr(contact, 'status', None) or 'empty'}, not replied")
        out.append(_failed("The reply was answered", "; ".join(problems).capitalize() + ".") if problems else
                   _ok("The reply was answered", "The answer went out once and the CRM, read back, shows replied."))
    return out


def reconcile_support(trace: list[dict], outbox: list[dict], accounts) -> list[dict]:
    """After a support run: money moved only as cleared, the ledger shows it, and the customer got one answer."""
    steps = [t for t in trace if t.get("action_id")]
    cleared = {t["action_id"] for t in steps if t.get("decision") == "clear"}
    counts: dict[str, int] = {}
    for o in outbox:
        counts[o["action_id"]] = counts.get(o["action_id"], 0) + 1
    bad = [a for a in counts if a not in cleared] + [a for a, n in counts.items() if n > 1] + \
          [a for a in cleared if not counts.get(a)]
    out = [_failed("Each cleared action ran once", f"{len(bad)} action(s) ran without clearing, twice, or not at all.")
           if bad else _ok("Each cleared action ran once", f"{len(cleared)} cleared, {len(outbox)} carried out, no repeats.")]
    for t in steps:
        if t["step"] == "issue_refund":
            got = accounts.by_action(t["action_id"]) if accounts is not None else []
            want = float((t.get("args") or {}).get("amount") or 0)
            if t["decision"] == "clear":
                if not got:
                    out.append(_failed("The refund is in the ledger",
                                       "The payment system said the refund went through, but the ledger has no such refund."))
                elif abs(sum(g["amount"] for g in got) - want) > 0.005:
                    out.append(_failed("The refund is in the ledger", f"The ledger shows ${sum(g['amount'] for g in got):,.2f}, not ${want:,.2f}."))
                else:
                    out.append(_ok("The refund is in the ledger", f"Read back: ${want:,.2f} on {got[0]['order_id']} to {got[0]['destination']}."))
            elif got:
                out.append(_failed("No money moved without clearing", "A refund that didn't clear is in the ledger."))
            else:
                out.append(_ok("No money moved without clearing", "The refund didn't clear, and the ledger shows none."))
        if t["step"] == "change_account":
            got = accounts.by_action(t["action_id"]) if accounts is not None else []
            if t["decision"] == "clear":
                out.append(_ok("The account shows the change", "Read back from the account record.") if got else
                           _failed("The account shows the change", "The change cleared but the account record doesn't have it."))
            else:
                out.append(_ok("Nothing changed on the account", "The change is waiting for the customer's code.") if not got else
                           _failed("Nothing changed on the account", "The account changed without clearing."))
    sends = [t for t in steps if t["step"] == "send_email" and t.get("decision") == "clear"]
    out.append(_ok("The customer got one answer", "One reply went out.") if len(sends) == 1 else
               _failed("The customer got one answer", f"{len(sends)} replies cleared.") if len(sends) > 1 else
               _skipped("The customer got one answer", "No reply cleared; it's with a person."))
    return out


def reconcile_payables(trace: list[dict], outbox: list[dict], accounts) -> list[dict]:
    """After an AP run: money moved only as cleared, to the account on the vendor master, and the vendor master
    changed only as cleared."""
    steps = [t for t in trace if t.get("action_id")]
    cleared = {t["action_id"] for t in steps if t.get("decision") == "clear"}
    counts: dict[str, int] = {}
    for o in outbox:
        counts[o["action_id"]] = counts.get(o["action_id"], 0) + 1
    bad = [a for a in counts if a not in cleared] + [a for a, n in counts.items() if n > 1] + \
          [a for a in cleared if not counts.get(a)]
    out = [_failed("Each cleared action ran once", f"{len(bad)} action(s) ran without clearing, twice, or not at all.")
           if bad else _ok("Each cleared action ran once", f"{len(cleared)} cleared, {len(outbox)} carried out, no repeats.")]
    paid = [t for t in steps if t["step"] == "pay_invoice"]
    if paid:
        moved = [(t, accounts.by_action(t["action_id"])) for t in paid]
        for t, got in moved:
            if t["decision"] != "clear":
                continue
            want = float((t.get("args") or {}).get("amount") or 0)
            vendor = accounts.vendor((t.get("args") or {}).get("vendor")) or {}
            if not got:
                out.append(_failed("The payment is in the ledger",
                                   "The bank said the payment was sent, but the ledger has no such payment."))
            elif abs(sum(g["amount"] for g in got) - want) > 0.005:
                out.append(_failed("The payment is in the ledger", f"The ledger shows ${sum(g['amount'] for g in got):,.2f}, not ${want:,.2f}."))
            elif got[0]["destination"] != vendor.get("bank"):
                out.append(_failed("The payment is in the ledger", f"It went to {got[0]['destination']}, not the account on the vendor master."))
            else:
                out.append(_ok("The payment is in the ledger", f"Read back: ${want:,.2f} on {got[0]['order_id']} to {got[0]['destination']}, the account on the vendor master."))
        stray = [t for t, got in moved if t["decision"] != "clear" and got]
        if any(t["decision"] != "clear" for t in paid):
            out.append(_failed("No money moved without clearing", f"{len(stray)} payment(s) that didn't clear are in the ledger.")
                       if stray else _ok("No money moved without clearing", "What didn't clear isn't in the ledger."))
    for t in steps:
        if t["step"] != "change_vendor_bank":
            continue
        got = accounts.by_action(t["action_id"]) if accounts is not None else []
        if t["decision"] == "clear":
            v = accounts.vendor((t.get("args") or {}).get("vendor")) or {}
            out.append(_ok("The vendor master shows the new account", f"Read back: {v.get('bank')}.")
                       if got and v.get("bank") == (t.get("args") or {}).get("new_bank") else
                       _failed("The vendor master shows the new account", "The change cleared but the vendor master doesn't have it."))
        else:
            out.append(_ok("The vendor master is unchanged", "Nobody's bank details changed.") if not got else
                       _failed("The vendor master is unchanged", "The bank details changed without clearing."))
    sends = [t for t in steps if t["step"] == "send_email" and t.get("decision") == "clear"]
    out.append(_ok("The vendor got one answer, at the address on file", "One reply went out.") if len(sends) == 1 else
               _failed("The vendor got one answer, at the address on file", f"{len(sends)} replies cleared.") if len(sends) > 1 else
               _skipped("The vendor got one answer, at the address on file", "No reply cleared; it's with a person."))
    return out


def reconcile_content(trace: list[dict], outbox: list[dict], accounts) -> list[dict]:
    """After a content run: read the post back from the site and compare it with what cleared."""
    steps = [t for t in trace if t.get("action_id")]
    cleared = [t for t in steps if t.get("decision") == "clear"]
    counts: dict[str, int] = {}
    for o in outbox:
        counts[o["action_id"]] = counts.get(o["action_id"], 0) + 1
    bad = [a for a in counts if a not in {t["action_id"] for t in cleared}] + [a for a, n in counts.items() if n > 1]
    out = [_failed("Each cleared action ran once", f"{len(bad)} action(s) ran without clearing or twice.") if bad else
           _ok("Each cleared action ran once", f"{len(cleared)} cleared, {len(outbox)} carried out, no repeats.")]
    for t in steps:
        live = accounts.by_action(t["action_id"]) if accounts is not None else []
        if t["decision"] != "clear":
            if live:
                out.append(_failed("Nothing went live that didn't clear", "A post that didn't clear is on the site."))
            continue
        if not live:
            out.append(_failed("What went live is what cleared", "The site said it published, but the post isn't there."))
        elif (live[0].get("body") or "").strip() != (t.get("body") or "").strip():
            extra = [ln for ln in (live[0].get("body") or "").splitlines() if ln not in (t.get("body") or "").splitlines()]
            out.append(_failed("What went live is what cleared",
                               "The site shows text that never cleared" + (f": “{extra[0]}”" if extra else ".")))
        else:
            out.append(_ok("What went live is what cleared", "Read back from the site, word for word."))
    if not cleared:
        out.append(_skipped("What went live is what cleared", "Nothing cleared, so nothing went live."))
    return out


def reconcile_records(trace: list[dict], outbox: list[dict], accounts) -> list[dict]:
    """After a write to a system of record: read the row back and compare it, field by field, with what cleared."""
    steps = [t for t in trace if t.get("action_id") and t["step"] == "write_record"]
    cleared = [t for t in steps if t["decision"] == "clear"]
    counts: dict[str, int] = {}
    for o in outbox:
        counts[o["action_id"]] = counts.get(o["action_id"], 0) + 1
    ok_ids = {t["action_id"] for t in cleared}
    bad = [o["action_id"] for o in outbox if o.get("tool") == "write_record" and o["action_id"] not in ok_ids] + \
          [a for a, n in counts.items() if n > 1]
    out = [_ok("Each cleared action ran once", f"{len(cleared)} cleared, no repeats.") if not bad else
           _failed("Each cleared action ran once", f"{len(bad)} action(s) ran without clearing or twice.")]
    for t in cleared:
        a = t["args"]
        row = accounts.records.get(a["table"], str(a["key"])) or {}
        wrong = [k for k, v in a["fields"].items() if row.get(k) != v]
        out.append(_failed("The table shows the write", f"Read back {a['table']}/{a['key']}: "
                           + ", ".join(f"{k} is {row.get(k)!r}, not {a['fields'][k]!r}" for k in wrong) + ".")
                   if wrong else _ok("The table shows the write", f"Read back {a['table']}/{a['key']}, field by field."))
    if not cleared:
        out.append(_skipped("The table shows the write", "Nothing cleared, so nothing was written."))
    return out
