# customs-client

Put Customs in front of any agent's side-effect tools with one decorator. Python 3.10+, depends only on `httpx`.

```
pip install "git+https://github.com/tiwaker9404/customs-agent-gate#subdirectory=sdk/python"
```

```python
from customs_client import Customs, Amend, Held, Denied

customs = Customs(api_key="cus_...", agent_id="my-agent")   # or set CUSTOMS_API_KEY

@customs.guard("send_email")
def send_email(to, subject, body):
    return mailer.send(to, subject, body)

with customs.run() as run:
    run.saw("https://ketch.com", page_text)   # what the agent read
    run.trust("to", "crm")                    # where the recipient came from
    try:
        send_email(to="hello@ketch.com", subject=subject, body=body)
    except Amend as e:
        send_email(to="hello@ketch.com", subject=subject, body=rewrite(body, keep=e.supported_claims))
```

## What happens on each call

1. The call goes to Customs with what the agent read (`run.saw`) and where its values came from (`run.trust`).
2. Customs rules on it:
   - `clear`: the tool runs.
   - `amend`: it raises `Amend` (fixable; `e.reasons` says what, `e.supported_claims` lists what can stay).
   - `hold`: it raises `Held` (a person decides in the review queue).
   - `deny`: it raises `Denied`.
3. After a cleared tool runs, the client reports it. Customs checks that what ran is what cleared, and that it ran
   once. The result is on `send_email.last_checks`.
4. If Customs can't be reached, the tool doesn't run and `Unavailable` is raised. It fails closed.

Register the agent in your workspace's rules first, or every action it tries is denied:

```yaml
agents:
  my-agent:
    tools: [send_email, crm_upsert]
    purposes: [cold_outreach]
```

Keys come from the Connect page of your workspace. Customs stores only their hash.
