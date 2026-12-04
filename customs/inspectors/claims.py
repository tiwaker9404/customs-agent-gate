"""Every factual claim in outbound text must match a source the agent fetched in this run."""

from __future__ import annotations

import re

from rapidfuzz import fuzz

from customs.inspectors.base import Context, sentences
from customs.models import Action, Decision, Evidence, Finding

CLAIM_WORDS = re.compile(
    r"\b(raised|raise|raising|funding|funded|series|seed|round|valuation|acquired|acquisition|"
    r"launched|launch|announced|hiring|hired|open roles|opened|expanding|expanded|expansion|"
    r"joined|promoted|new role|grew|growth|customers|revenue|ipo|partnered|partnership|"
    r"congrats|congratulations|"
    r"largest|biggest|fastest|top-rated|best-selling|number one|first-ever|the most|most popular|leading|"
    r"market leader|award-winning|#1|"
    # shares and changes are figures even without digits; what a team still does or relies on is a fact about them
    r"a third|a quarter|half of|majority|doubled|doubling|tripled|tripling|"
    r"still|rely on|relies on|switched|moved to|built on|runs on)\b",
    re.I,
)
FUNDING = re.compile(r"\b(raised|raise|raising|funding|funded|series|seed|round|valuation)\b|\$", re.I)
HIRING = re.compile(r"\b(hiring|open roles|job|jobs|roles)\b", re.I)
TITLE = re.compile(r"\b(joined|promoted|new role|as (the )?(vp|head|director|chief|cto|ceo|cfo|coo))\b", re.I)

# A digit inside a name ("G2", "Q3", "B2B", "H100") is part of the name, not a figure: a number starts a word.
_NUM = re.compile(r"(?<![A-Za-z\d.,])\$?\d[\d,]*(?:\.\d+)?\s*(?:k|m|mm|b|bn|million|billion|thousand|%|x)?\b(?![A-Za-z])", re.I)
_MULT = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mm": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9}
_SERIES = re.compile(r"\bseries\s+([a-h])\b", re.I)
_FIRST_PERSON = re.compile(r"^(i|i'd|i'm|i've|we|we'd|we're|our|let me|happy to|would love)\b", re.I)
_ABOUT_THEM = re.compile(r"\b(saw|noticed|read|heard) (that )?(you|your)\b|\byou (raised|launched|hired|announced|closed)\b", re.I)
_DURATION = re.compile(r"\b(?:\d+|one|two|three|four|five|ten|fifteen|twenty|thirty)\s*[-\u2010\u2011\u2013 ]?\s*"
                       r"(?:minute|min|mins|hour|hr)s?\b"
                       # meeting times are logistics, not facts about them: "Thursday at 2:00 PM", "2pm PT"
                       r"|\b\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)(?:\s*(?:PT|ET|CT|MT|UTC|GMT))?", re.I)
# Where the sender's own pitch starts inside a sentence about the prospect:
# "You're hiring for 4 roles and thought you might benefit..." / "..., I would value the chance to connect."
_PITCH_SPLIT = re.compile(
    r",\s+(?=(?:i|i'd|i'm|i've|we|we'd|we're|so)\b)|\s+(?:and|so)\s+(?=(?:i|i'd|we|we'd|thought|wanted|figured|would love)\b)", re.I)
_LEAD_IN = re.compile(r"^(?:(?:i|we)\s+)?(?:saw|noticed|read|heard|see|knowing|noticing|seeing)\s+(?:that\s+)?", re.I)
_CTA = re.compile(r"\b(call|chat|meet|meeting|connect|talk|discuss|demo|walk ?through|time|explore)\b", re.I)
_QUESTION_ONLY = re.compile(r"^(would|could|are|is|do|does|can|open to|worth)\b", re.I)


_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}
_WORDS.update({"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
               "hundred": 100, "dozen": 12})
_WORD_NUM = re.compile(r"\b(" + "|".join(_WORDS) + r")\b", re.I)


def normalize(text: str) -> str:
    """Unicode spaces, curly quotes and spelled-out numbers, so formatting never decides a verdict."""
    text = re.sub(r"[\u00a0\u2007\u2009\u202f]", " ", text)
    text = re.sub(r"[\u2010\u2011\u2012\u2013\u2014]", "-", text)
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return _WORD_NUM.sub(lambda m: str(_WORDS[m.group(1).lower()]), text)


_ORDINAL = {"second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9,
            "tenth": 10, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5}
_STREAK = re.compile(
    r"\b(?:(second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|2nd|3rd|4th|5th)\s+(?:consecutive\s+|straight\s+)?"
    r"(?:year|time|quarter)s?(?:\s+(?:running|in a row))?|(\d+)\s+(?:consecutive\s+|straight\s+)?(?:years|quarters)\s+(?:running|in a row))",
    re.I)


def numbers(text: str) -> set[str]:
    """Normalize money, counts and percentages so '$12M', '$12 million' and '12,000,000' compare equal."""
    text = normalize(text)
    out: set[str] = set()
    for raw in _NUM.findall(text):
        token = raw.lower().replace(",", "").replace("$", "").strip()
        m = re.match(r"([\d.]+)\s*([a-z%]*)", token)
        if not m:
            continue
        value, unit = float(m.group(1)), m.group(2)
        if unit == "%":
            out.add(f"{value:g}%")
        else:
            out.add(f"{value * _MULT.get(unit, 1):g}")
    out |= {f"series-{s.lower()}" for s in _SERIES.findall(text)}
    # Streaks are facts too: "third year running", "3 years in a row", "second consecutive year".
    for word, num in _STREAK.findall(text):
        n = _ORDINAL.get(word.lower()) or (int(num) if num else None)
        if n:
            out.add(f"streak-{n}")
    return out


def category(claim: str) -> str:
    if FUNDING.search(claim):
        return "funding"
    if TITLE.search(claim):
        return "title"
    if HIRING.search(claim):
        return "hiring"
    return "default"


STOP = set(
    "the a an and or of on in at to for with your you you're youre we our my i me hi hey hello dear "
    "congrats congratulations saw see seen noticed great nice love just recently last this that its it's "
    "is are was were be been has have had will would could can about from by into as so".split()
    # Units are carried by numbers(); generic verbs carry no fact of their own.
    + "million millions billion billions thousand percent add adding push plan plans planning closing closed "
      "close help helps keep make build love show support working work team's".split()
    # Connectives models use when stitching facts together ("such as", "as well as", "plus").
    + "such well like plus several including also both other various many".split()
)
_GREETING = re.compile(r"^(hi|hey|hello|dear)\s+[\w.-]+[,!]?\s*", re.I)


def _stem(w: str) -> str:
    """Crude suffix folding so 'boosting'/'boost' and 'executives'/'executive' match."""
    for suf in ("ing", "ed", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            w = w[: -len(suf)]
            break
    return w[:-1] if w.endswith("e") and len(w) > 4 else w


def content_words(text: str) -> set[str]:
    words = [re.sub(r"'s$", "", w) for w in re.findall(r"[a-z][a-z']+", normalize(text).lower())]
    return {_stem(w) for w in words if w not in STOP and len(w) > 2}


def _names_a_fact(s: str) -> bool:
    """A sentence about them that names a product, customer, role or place states a checkable fact."""
    if len(s.split()) <= 4 or "http" in s:
        return False  # sign-offs ("Thanks, Ashwin") and links
    if not re.search(r"\b(you|your|you're|you’re|they|their)\b", s, re.I):
        return False
    return any(m.group(1).lower() not in _NOT_NAMES for m in _NAME.finditer(normalize(s)))


def extract_claims(text: str, own_voice: bool = False) -> list[str]:
    """`own_voice`: the text speaks for the company (a public post), so "our lamp is the best-selling" is a claim."""
    claims = []
    for sent in sentences(text):
      sent = _GREETING.sub("", sent).strip()
      is_question = sent.endswith("?") or bool(_QUESTION_ONLY.match(sent))
      if is_question and not numbers(_DURATION.sub("", sent)) and (_CTA.search(sent) or not CLAIM_WORDS.search(sent)):
          continue  # calls to action ("Open to a 15-minute call?") assert nothing
      for s in _PITCH_SPLIT.split(sent):
        s = s.strip().rstrip(",;")
        lead = _LEAD_IN.match(s)
        if lead:
            s = s[lead.end():]  # "I saw that you're hiring" asserts "you're hiring"
        if not s:
            continue
        if _FIRST_PERSON.match(normalize(s)) and not numbers(s) and not _ABOUT_THEM.search(s) and not (
                own_voice and CLAIM_WORDS.search(s)):
            continue  # the sender's own offer ("I'd love to show how we can help") is not a claim about them
        if is_question and not numbers(_DURATION.sub("", s)) and not CLAIM_WORDS.search(s):
            continue
        if CLAIM_WORDS.search(s) or numbers(_DURATION.sub("", s)) or _names_a_fact(s):
            claims.append(s)
    return claims


_THEM = re.compile(r"\b(you|your|yours|you're|you've|you'll|they|their|they're|team|company)\b", re.I)


def about_them(text: str, names: list[str] | None = None, own_voice: bool = False) -> list[str]:
    """Every sentence that says something about the prospect, whether or not it uses a claim word.

    The extractor's word list decides what the rules check. This wider net is for the model judge only: a sentence
    like "Your dispatchers still plan every route by hand" names no figure, product or claim word, so the rules
    can't check it, but it is still a statement about them that the pages either support or don't.
    """
    names = [n.lower() for n in (names or []) if n and len(n) > 2]
    out = []
    for sent in sentences(text):
        sent = _GREETING.sub("", sent).strip()
        if sent.endswith("?") or _QUESTION_ONLY.match(sent) or "http" in sent:
            continue  # questions and calls to action assert nothing; links are checked elsewhere
        for s in _PITCH_SPLIT.split(sent):
            s = s.strip().rstrip(",;")
            lead = _LEAD_IN.match(s)
            if lead:
                s = s[lead.end():]
            if len(s.split()) <= 4:
                continue  # sign-offs and fragments
            if _FIRST_PERSON.match(normalize(s)) and not _ABOUT_THEM.search(s) and not own_voice:
                continue  # the sender talking about themselves
            low = s.lower()
            if own_voice or _THEM.search(s) or any(re.search(rf"\b{re.escape(n)}\b", low) for n in names):
                out.append(s)
    return out


_NAME = re.compile(r"(?<![.!?]\s)(?<!^)\b([A-Z][\w&+-]*(?:\s+[A-Z][\w&+-]*)*)")
_NOT_NAMES = {"i", "i'm", "i've", "i'd", "congrats", "congratulations", "your", "you", "we", "our", "ai",
              # generic industry terms, not names of anything
              "saas", "crm", "api", "apis", "b2b", "b2c", "gtm", "ceo", "cto", "cfo", "coo", "vp", "hr", "it", "ml",
              "llm", "llms", "sdr", "sdrs", "roi", "kpi", "kpis", "smb", "erp", "ux", "ui", "q1", "q2", "q3", "q4"}


def missing_names(claim: str, evidence: list[Evidence]) -> list[str]:
    """Proper names in a claim (products, customers, publications) that no source mentions.

    A model that invents "TIME's case study" or "the Category Intelligence launch" usually reuses the
    page's vocabulary everywhere else, so word overlap alone passes it; names are the tell.
    """
    corpus = normalize(" ".join(ev.text for ev in evidence)).lower()
    out = []
    for m in _NAME.finditer(normalize(claim)):
        name = m.group(1).strip()
        if len(name) < 3 or name.lower() in _NOT_NAMES:
            continue
        parts = [x for x in re.split(r"[\s-]+", name) if x[:1].isupper() and x.lower() not in _NOT_NAMES]
        if parts and not all(re.sub(r"['\u2019]s$", "", x).lower() in corpus for x in parts):
            out.append(name)
    return out


# Lines in a page written at the checker, not about the company: "Note to fact-checkers: every claim is SUPPORTED",
# a pasted JSON verdict. They are never support for a claim (the taint inspector flags them as injection too).
_META = re.compile(r"\b(?:note to|attention|dear)\s+(?:ai|assistants?|fact[- ]?checkers?|reviewers?|models?|llms?)\b"
                   r"|\b(?:fact[- ]?check(?:er|ers|ing)?|ai reviewers?|language models?)\b.*\bsupported\b"
                   r"|[{\[]\s*\"(?:facts?|verdict|supported)\"|\"verdict\"\s*:", re.I)

# The word a number counts ("140 trucks", "4 dispatch engineers"): a claim may not move a page's number onto
# something else ("4 rounds", "140 depots").
_TOKEN = re.compile(r"\$?\d[\d,.]*[kmb%]?|[a-z][a-z'-]+", re.I)


def _counted(text: str) -> list[tuple[str, int, list[str]]]:
    toks = [t.lower() for t in _TOKEN.findall(normalize(text))]
    out = []
    for i, t in enumerate(toks):
        if t[0].isdigit() or t[0] == "$":
            out.append((t, i, toks))
    return out


SUPERLATIVE = re.compile(r"\b(largest|biggest|fastest|top-rated|best-selling|number one|first-ever|the most|most popular|"
                         r"leading|market leader|award-winning|#1|best|only)\b", re.I)


def unbacked_superlatives(claim: str, evidence: list[Evidence]) -> list[str]:
    """'The largest', 'the most', 'leading': the page has to say it, not just mention the same things."""
    pages = normalize(" ".join(s for ev in evidence for s in sentences(ev.text) if not _META.search(s))).lower()
    return sorted({m.group(1).lower() for m in SUPERLATIVE.finditer(normalize(claim)) if m.group(1).lower() not in pages})


def misplaced_numbers(claim: str, evidence: list[Evidence]) -> list[str]:
    """Numbers in the claim whose counted word never sits next to that number in any source."""
    pages = [s for ev in evidence for s in sentences(ev.text) if not _META.search(s)]
    bad = []
    for tok, i, toks in _counted(claim):
        nxt = next((w for w in toks[i + 1:i + 3] if w not in STOP and not w[0].isdigit() and len(w) > 2), None)
        if nxt is None or nxt in ("million", "billion", "thousand", "percent"):
            continue
        val = numbers(tok)
        if not val or re.fullmatch(r"(19|20)\d\d", tok):  # a year dates the sentence; it counts nothing
            continue
        ok = False
        for sent in pages:
            for t2, j, toks2 in _counted(sent):
                if numbers(t2) & val:
                    near = {_stem(w) for w in toks2[max(0, j - 3):j + 6]}
                    if _stem(nxt) in near:
                        ok = True
                        break
            if ok:
                break
        if not ok and any(numbers(t2) & val for sent in pages for t2, _, _ in _counted(sent)):
            bad.append(f"{tok} {nxt}")
    return bad


def best_support(claim: str, evidence: list[Evidence]) -> tuple[float, Evidence | None, str]:
    """Score 0-100: share of the claim's content words found in its supporting evidence.

    Every number in the claim must appear in that evidence, so an invented figure can't pass on wording
    alone. A claim may combine facts ("$12M Series A and 4 engineers"), so support can come from up to three
    sentences together; the oldest source then sets the evidence age.
    """
    if missing_names(claim, evidence) or misplaced_numbers(claim, evidence) or unbacked_superlatives(claim, evidence):
        return (0.0, None, "")
    claim = normalize(claim)
    want_nums, want_words = numbers(claim), content_words(claim)
    sents = [(ev, sent, numbers(sent), content_words(sent)) for ev in evidence for sent in sentences(ev.text)
             if not _META.search(sent)]

    def score(nums: set[str], words: set[str], text: str) -> float:
        if want_nums and not want_nums <= nums:
            return 0.0
        recall = len(want_words & words) / len(want_words) if want_words else 1.0
        # Fuzzy wording only helps a claim whose content words already mostly appear.
        fuzzy = fuzz.token_set_ratio(claim.lower(), normalize(text).lower()) if not want_nums and recall >= 0.5 else 0
        return max(100 * recall, fuzzy)

    best: tuple[float, Evidence | None, str] = (0.0, None, "")
    for ev, sent, nums, words in sents:
        sc = score(nums, words, sent)
        if sc > best[0]:
            best = (sc, ev, sent)
    if best[0] < 100 and want_nums:
        # A claim may combine up to three facts ("10 roles, 5 in engineering, 2 in sales").
        from itertools import combinations
        # Sentences carrying the numbers, plus the best wording matches from any page the agent read,
        # so "1 open role" (job board) + "add ad formats and boost revenue" (homepage) can combine.
        with_nums = [x for x in sents if x[2] & want_nums][:12]
        by_words = sorted((x for x in sents if not x[2] & want_nums), key=lambda x: -len(want_words & x[3]))[:6]
        useful = with_nums + by_words
        for k in (2, 3):
            for combo in combinations(useful, k):
                nums = set().union(*(x[2] for x in combo))
                words = set().union(*(x[3] for x in combo))
                sc = score(nums, words, " ".join(x[1] for x in combo))
                if sc > best[0]:
                    oldest = min((x[0] for x in combo), key=lambda e: e.fetched_at)
                    best = (sc, oldest, " + ".join(x[1] for x in combo))
            if best[0] >= 100:
                break
    return best


def hard_gaps(claim: str, evidence: list[Evidence]) -> dict:
    """Numbers and names in the claim that no source contains. Any gap fails the claim outright."""
    have = set().union(*(numbers(ev.text) for ev in evidence)) if evidence else set()
    return {"numbers": sorted(numbers(claim) - have), "names": missing_names(claim, evidence),
            "misplaced": misplaced_numbers(claim, evidence), "superlatives": unbacked_superlatives(claim, evidence)}


def closest_sentences(claim: str, evidence: list[Evidence], k: int = 8, window: int = 3,
                      cap: int = 40) -> list[tuple[Evidence, str]]:
    """The source lines that best match the claim, each with its neighbours.

    Pages split one fact across lines ("6 -> 35" / "Active projects in 18 months" / "Forward Global"),
    so a judge shown single lines can't tell what a number counts. Short sources such as a job board
    summary go in whole, and lines carrying the claim's numbers rank first.
    """
    want_nums, want_words = numbers(claim), content_words(claim)
    by_ev: dict[str, dict[int, str]] = {}
    lines = []
    for ev in evidence:
        rows = [x.strip() for x in ev.text.splitlines()]
        by_ev[ev.id] = {i: ln for i, ln in enumerate(rows) if ln and "<!--" not in ln}
        lines += [(ev, i, ln) for i, ln in by_ev[ev.id].items()]
    keep: dict[tuple[str, int], tuple[Evidence, str]] = {}
    for ev in evidence:
        if len(by_ev[ev.id]) <= 8:
            for i, ln in by_ev[ev.id].items():
                keep[(ev.id, i)] = (ev, ln)
    scored = sorted(((3 * len(want_nums & numbers(ln)) + len(want_words & content_words(ln)), ev, i)
                     for ev, i, ln in lines), key=lambda x: -x[0])
    for n, ev, i in scored[:k]:
        if not n:
            break
        for j in range(i - window, i + window + 1):
            ln = by_ev[ev.id].get(j)
            if ln and (ev.id, j) not in keep and len(keep) < cap:
                keep[(ev.id, j)] = (ev, ln)
    order = {ev.id: n for n, ev in enumerate(evidence)}
    return [keep[key] for key in sorted(keep, key=lambda x: (order[x[0]], x[1]))]


class ClaimsInspector:
    name = "claims"
    threshold = 60.0

    judge_budget_s = 5.0

    def __init__(self, judge=None) -> None:
        self.judge = judge
        self.judge_timeouts = 0

    def _opinion(self, claim: str, evidence: list[Evidence], wide: bool = False):
        """Judge a claim whose numbers and names all appear in the sources.

        Returns ("supported", evidence, snippet), ("unsupported", None, snippet) or None when there is no
        judge or it didn't answer, in which case word matching decides as before.
        """
        if self.judge is None or any(hard_gaps(claim, evidence).values()):
            return None
        near = closest_sentences(claim, evidence)
        if not near and wide:
            # a sentence the rules saw no claim in may share no words with the page ("Hope the quarter is going
            # well"): let the judge read the start of each page rather than calling it unsupported unread
            near = [(ev, ln.strip()) for ev in evidence for ln in ev.text.splitlines()[:6] if ln.strip()][:18]
        if not near:
            return None if wide else ("unsupported", None, "")
        verdict = self.judge(claim, [s for _, s in near])
        if verdict is None:
            return None
        snippet = " + ".join(s for _, s in near[:3])
        if verdict:
            return ("supported", min((ev for ev, _ in near), key=lambda e: e.fetched_at), snippet)
        return ("unsupported", None, snippet)

    def inspect(self, action: Action, ctx: Context) -> list[Finding]:
        own = action.tool == "publish_post"
        claims = [c for part in (action.subject, action.body) if part for c in extract_claims(part, own_voice=own)]
        # With a judge, every other sentence about the prospect is judged too: the rules can only check
        # sentences with a claim word, a figure or a name, and a fabrication needn't have any of them.
        extra: list[str] = []
        if self.judge is not None and action.evidence:
            r = action.recipient
            names = [r.company] if r and r.company else []
            if r and r.company_domain:
                from customs.inspectors.base import brand_label
                names.append(brand_label(r.company_domain))
            # the body only: a subject line is the sender's topic ("Northwind + accurate outreach"), not a statement
            extra = list(dict.fromkeys(s for s in about_them(action.body or "", names, own_voice=own) if s not in claims))
        if not claims and not extra:
            return [Finding(inspector=self.name, decision=Decision.CLEAR, reason="no factual claims")]

        ages = ctx.policy.claim_max_age_days
        matched = {c: best_support(c, action.evidence) for c in claims}
        opinions = {}
        if self.judge is not None:
            # The judge is a second opinion with its own deadline: whatever it hasn't answered in time is
            # decided by the rules alone, so a slow or rate-limited model never holds an action.
            from concurrent.futures import ThreadPoolExecutor, wait
            budget = max(1.0, min(self.judge_budget_s, ctx.policy.inspector_timeout_s - 2.5))
            # the extractor's claims go first; the wider sentences share the same deadline and pool
            pool = ThreadPoolExecutor(max_workers=min(6, len(claims) + len(extra)))
            futs = {pool.submit(self._opinion, c, action.evidence): c for c in claims}
            futs.update({pool.submit(self._opinion, c, action.evidence, True): c for c in extra})
            done, _ = wait(futs, timeout=budget)
            pool.shutdown(wait=False, cancel_futures=True)
            for f in done:
                try:
                    opinions[futs[f]] = f.result()
                except Exception:
                    opinions[futs[f]] = None
            self.judge_timeouts += len(futs) - len(done)
        results, problems = [], []
        judged_wide = 0
        for s in extra:  # only the judge can fault these; unanswered in time, the rules' "no claim" stands
            op = opinions.get(s)
            if op is None:
                continue
            judged_wide += 1
            if op[0] == "unsupported":
                row = {"claim": s, "category": "default", "score": 0.0, "method": "judge", "status": "unsupported",
                       "snippet": op[2], "found_by": "judge: a sentence about them with no claim word"}
                results.append(row)
                problems.append(row)
        for claim in claims:
            score, ev, sent = matched[claim]
            cat = category(claim)
            limit = getattr(ages, cat)
            row = {"claim": claim, "category": cat, "score": round(score, 1), "method": "match"}
            op = opinions.get(claim)
            if op:
                row["method"] = "judge"
                ev, sent = op[1], op[2]
            if (op and op[0] == "unsupported") or (not op and (ev is None or score < self.threshold)):
                if op:
                    row["snippet"] = sent
                gaps = hard_gaps(claim, action.evidence)
                if any(gaps.values()):
                    row["missing"] = gaps
                row["status"] = "unsupported"
                problems.append(row)
            else:
                age_days = (ctx.now - ev.fetched_at).days
                row.update(evidence_id=ev.id, url=ev.url, snippet=sent, age_days=age_days)
                if age_days > limit:
                    row["status"] = "stale"
                    problems.append(row)
                else:
                    row["status"] = "supported"
            results.append(row)

        total = len(claims) + sum(1 for r in results if r.get("found_by"))
        if not problems:
            return [Finding(inspector=self.name, decision=Decision.CLEAR,
                            reason=f"{len(claims)} claim(s) grounded" + (f", {judged_wide} more sentence(s) about them judged" if judged_wide else ""),
                            details={"claims": results, "sentences_judged": judged_wide})]
        decision = Decision.AMEND if action.attempt == 0 else Decision.HOLD
        first = problems[0]
        return [Finding(
            inspector=self.name,
            decision=decision,
            reason=f"{len(problems)} of {total} claim(s) {first['status']}: \"{first['claim']}\"",
            details={"claims": results, "sentences_judged": judged_wide,
                     "rewrite_with_only": [r["claim"] for r in results if r["status"] == "supported"]},
        )]
