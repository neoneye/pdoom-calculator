#!/usr/bin/env python3
"""Prepare chart data for the p(doom) submissions report.

Reads the exported ``pdoom-submissions.json`` and emits the compact JSON blob
the report pages under ``reports/`` render from:

    {
      "rows":      [{"t", "m", "p10", "p90", "f", "fx": [pAI, pDB, pGC], "dw"}, ...],
      "months":    [{"month", "n", "median", "p25", "p75"}, ...],
      "monthsByLevel": [{"month", "all"|level: {"n", "median", "mean", "nMoved", "medianMoved"}}, ...],
      "titles":    [{"id", "label", "seen", "of"}, ...],
      "risks":     [{"id", "label", "seen", "of"}, ...],
      "flows":     {"before": [{"id", "label", "n"}, ...], "since": [...]},
      "expertQ":   [{"id", "label", "kind", "opts", "median", "none"}, ...],
      "experts":   [{"names", "of", "m", "v", "t", "q": {qid: ticked}}, ...],
      "visitors":  {"dupRows", "repeat": [{"n", "levels", "m", "identical", "span"}, ...]},
      "knowledge": {"terms", "real", "decoys", "takers", "pairs": [...], "taker": {...}},
      "sliders":   [{"date", "m", "p10", "p90", "factors", "version"}, ...],
      "dupes":     {"records", "unique", "byLevel": {level: {records, unique, median, medianDedup}}},
      "identity":  {"signed", "valid", "invalid", "unchecked", "unsigned", "visitors",
                    "repeat", "maxPerVisitor", "replays", "mismatched"},
      "gate":      {"attempted", "verified", "overrode", "accepted", "acceptedTo",
                    "medianScore", "scores", "scoresAccepted", "scoresOverrode"},
      "mediumQ":   [{"id", "label", "kind", "rho", "n", "rhoDedup", "nDedup"}, ...],
      "prompts":   [{"label", "n", "median", "values", "dups"}, ...],
      "mediumVuln":[{"known", "of", "m", "dup"}, ...],
      "vulnList":  [{"label", "known", "of"}, ...],
      "beginners": [{"films", "risks", "m", "p10", "p90", "spread", "g", "rg"}, ...],
      "questions": [{"flow", "id", "prompt", "multi", "n", "options": [{"id", "label", "n", "of"}],
                     "people": [{"k", "m", "p10", "p90", "dup", "v", "t"}], "clusters": [...]}, ...],
      "quizScore": {flow: {"people", "clusters", "of", "questions"}},
      "selfRating": [{"rate", "ai", "general", "pi", "m", "mv", "rep", "spread", "dSpread"}, ...],
      "calibration": {"byLevel": {level: {"n", "untouched", "moved", "medianUntouched",
                      "medianMoved", "medianGapMoved"}}, "counts": {...}}
    }

``rows`` is one entry per submission, sorted by timestamp; ``fx`` holds the
midpoints of the three chain factors, ``v`` the expert-check verdict (true,
false or null when the check never ran) and ``rep`` whether the row repeats an
earlier, byte-identical submission from the same signed visitor. ``months``
aggregates the final p(doom) midpoint per calendar month (UTC).

Since 19 Aug 2026 the expert path opens with the knowledge check and every row
carries a signed visitor identity, so two things the earlier report could only
guess at are now measured: whether a self-declared expert cleared the bar, and
whether two identical rows came from one browser. ``flows`` is therefore split
into the era before the check and the era since.

``titles`` and ``beginners`` back the film-exposure section, and need the quiz
option list, which is parsed out of ``index.html``. Each title's ``of`` is the
number of beginners who could actually have ticked it -- options added partway
through (see ``OPTION_ADDED``) get a smaller denominator than the full cohort.
``risks`` does the same for the catastrophe checklist. ``beginners`` buckets each
beginner respondent twice: ``g`` by how many titles they ticked, ``rg`` by how many
risks they recognised.

Usage:
    python3 prepare_report_data.py                      # blob to stdout
    python3 prepare_report_data.py -o data.json         # blob to file
    python3 prepare_report_data.py --inject reports/submissions-2026-09-01.html

A summary (group/era medians, factor correlations) is printed to stderr so the
headline numbers quoted in the report can be re-checked after a data refresh.

Report files are named ``reports/submissions-<YYYY-MM-DD>.html``, where the date is
the ``exported_at`` date of the submissions JSON the report was built from -- not the
day it was written -- so the filename says which data it covers.
"""

import argparse
import base64
import json
import math
import re
import statistics
import sys
from collections import Counter

# Signature verification needs `cryptography` (see requirements.txt). It is
# imported softly so the rest of the report still builds without it -- but the
# absence is reported loudly rather than passing off unchecked rows as fine.
try:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    HAVE_CRYPTO = True
except ImportError:  # pragma: no cover - depends on the local environment
    HAVE_CRYPTO = False

FACTOR_KEYS = ("powerfulAi", "dangerousBehavior", "globalCatastrophe")
QUIZ_LEVELS = ("beginner", "medium", "expert")

# Options added after the quiz launched. A respondent who submitted
# before an option existed never had the chance to tick it, so it is excluded from
# that option's denominator. Refresh after adding a title with:
#   git log --format=%ad --date=short -S'<option-id>' -- index.html | tail -1
# A bare date leaves out the whole of that day, since the edit may have landed after
# the submission. When people did submit that day, give the minute in UTC instead, as
# "2026-11-19T14:57", and only what came before it is left out.
OPTION_ADDED = {
    "entertainment-ironman": "2026-06-17",
    "entertainment-eagle-eye": "2026-08-18",
    "entertainment-dont-look-up": "2026-09-12",
    "entertainment-idiocracy": "2026-09-12",
    "expert-research-organisations-metr": "2026-11-19T14:57",
}


def option_shown(oid, submitted_at):
    """Whether the page listed this option when the row was submitted (see OPTION_ADDED)."""
    added = OPTION_ADDED.get(oid)
    return added is None or submitted_at[:len(added)] > added



# Knowledge-check terms change too. A term added later was never shown to earlier
# takers, and a retired term was shown to them but is no longer on the page, so each
# taker is scored against the list as it stood on their day. Same-day submissions
# are ambiguous and count as having seen the old list. Refresh with:
#   git log --format=%ad --date=short -S'<term-id>' -- index.html | tail -1
TERM_ADDED = {
    "embedding": "2026-09-02",
}
# Which term list each page version showed. "current" is the list in index.html now.
# When the list next changes, add the new commit here under a new name and describe
# that name's differences from current in TERM_LIST_DIFFS, so old rows keep being
# scored against the list they actually saw. A version missing from this table is
# reported by the build and scored by date as a fallback.
TERM_LIST_BY_VERSION = {v: "current" for v in (
    "d1ef5e3", "779da8b", "893e969", "1abbce5", "e3a2aa0", "dc2029b", "b7f88fb",
    "5f2a9bb", "215181a", "5100d1b", "8e4ed0b", "0653992", "3325850", "266e8c0",
    "784ada9", "e93a5e3",
    # 15 Oct - 11 Nov 2026: reports, the beginner "shut down" wording, the midpoint
    # knob and the METR exhibit. None touched the term list (git diff e93a5e3 996bae8).
    "4a39f77", "25e0c03", "1ea27bd", "996bae8",
    # 19 Nov - 6 Dec 2026: slider gestures and visit origin, the METR name, exhibit and
    # slider wording. None touched the term list (git diff 996bae8 837b1fd -- index.html).
    "9ab1d91", "63bea5e", "837b1fd",
)}
# name -> {"added": [ids not in that list], "retired": [(id, label, aiRelated)] present then}
TERM_LIST_DIFFS = {"current": {"added": [], "retired": []}}
# (id, label, aiRelated, retired on)
RETIRED_TERMS = [
    ("mary-shelley", "Mary Shelley", True, "2026-09-02"),
]

# Film-exposure groups: how many entertainment titles a respondent ticked.
GROUP_A_MIN = 12  # A: seen the most
GROUP_B_MIN = 7   # B: middle; C: everything below

# Risk-awareness groups: how many catastrophe types a respondent recognised (of 12).
RISK_A_MIN = 11
RISK_B_MIN = 9

# The quiz-level chooser went live with the level flows; submissions before this
# date predate the chooser entirely and are excluded from the flow breakdown.
QUIZ_LAUNCH = "2026-03-09"

# From this date the expert path opens with the knowledge check, the standalone
# "decide" path and the sliders shortcut are gone, and submissions are signed.
GATE_LAUNCH = "2026-08-19"

FLOW_LABELS = [
    ("decide", "Decide the right level for me"),
    ("beginner", "Beginner quiz"),
    ("medium", "Medium quiz"),
    ("expert", "Expert quiz"),
    ("none", "No quiz (sliders)"),
]

# The chooser since the check: three cards, no shortcut. A row with no level can
# only come from a page loaded before the change, or from outside the page.
FLOW_LABELS_SINCE = [
    ("beginner", "Beginner quiz"),
    ("medium", "Medium quiz"),
    ("expert", "Expert quiz (via the check)"),
    ("none", "No quiz"),
]

# The expert quiz mixes questions answerable by reasoning with questions that only
# someone following the field can answer. Splitting them is the point of the section.
# Every knowledge-check decoy is a keyword collision with a real AI term -- that is
# the mechanism the check tests. The pairing is editorial; the flags come from the page.
DECOY_COLLISIONS = {
    "all-you-need-is-love": "Attention Is All You Need",
    "the-real-slim-shady": "Attention Is All You Need",
    "adhd": "Attention Is All You Need",
    "operation-paperclip": "Paperclip maximizer",
    "agent-orange": "Agent",
    "james-bond": "Agent",
    "standard-model": "Model",
    "wireframe-model": "Model",
    "personal-trainer": "Training data",
    "clinical-supervisor": "Unsupervised learning",
    "reinforced-concrete": "Reinforcement learning",
}

# The medium quiz mixes questions about what the visitor knows or has experienced with
# questions asking what they believe. An opinion about risk correlating with an estimate
# of risk is close to tautological, so the two kinds are reported apart.
MEDIUM_QUESTIONS = [
    ("medium-vulnerabilities", "Vulnerabilities recognised", "knowledge"),
    ("medium-system-prompts", "System-prompt familiarity", "knowledge"),
    ("medium-off-the-rails", "Seen AI go off the rails", "knowledge"),
    ("medium-speed", "Can humans react in time?", "opinion"),
    ("medium-governance", "Can governance keep AI safe?", "opinion"),
    ("medium-competition", "Competition lowers barriers", "opinion"),
]

EXPERT_QUESTIONS = [
    ("expert-continuous-learning", "Ways AI keeps learning", "concept"),
    ("expert-self-improvement", "Ways AI self-improves", "concept"),
    ("expert-self-replication", "Ways AI self-replicates", "concept"),
    ("expert-campaign-organisations", "Campaign organisations", "names"),
    ("expert-research-organisations", "Research organisations", "names"),
    ("expert-commentators", "Commentators", "names"),
    ("expert-content-creators", "Content creators", "names"),
]


# The page does not hand a quiz-taker neutral sliders. It proposes a p(doom) and a
# spread from the answers and sets every factor to the cube root of the proposal
# (computeBeginnerMidpoint, computeMediumMidpoint, computeExpertMidpoint and
# applyMidpointCalibration in index.html). These tables mirror the page's, so the
# proposal can be recomputed for rows that predate the `calibration` column. Every
# constant here must track index.html; the build prints how many untouched rows
# fail to reproduce, which is the check that they do.
CONTROL_BANDS = {"control-easy": (20, 40), "control-medium": (40, 60), "control-impossible": (60, 80)}
MEDIUM_BANDS = {3: (0, 14), 2: (14, 28), 1: (28, 42), 0: (42, 58), -1: (58, 72), -2: (72, 86), -3: (86, 100)}
EXPERT_BANDS = {2: (0, 20), 1: (20, 40), 0: (40, 60), -1: (60, 80), -2: (80, 100)}
SYSTEM_PROMPT_SCORES = {"medium-system-prompts-none": 0, "medium-system-prompts-basic": 0.33,
                        "medium-system-prompts-medium": 0.66, "medium-system-prompts-expert": 1}
OFF_THE_RAILS_SCORES = {"medium-off-the-rails-never": 0, "medium-off-the-rails-low": 0.33,
                        "medium-off-the-rails-high": 0.66, "medium-off-the-rails-bypass": 1}
COMPETITION_SCORES = {"medium-competition-positive": 1, "medium-competition-neutral": 0, "medium-competition-negative": -1}
SPEED_SCORES = {"medium-speed-no-risk": 1, "medium-speed-risk": -1}
GOVERNANCE_SCORES = {"medium-governance-yes": 1, "medium-governance-neutral": 0, "medium-governance-no": -1}
MONEY_SCORES = {"expert-money-alignment-capabilities": 2, "expert-money-accelerating-defensive-technologies": 1,
                "expert-money-spending-about-right": 0, "expert-money-not-spending-enough": -1,
                "expert-money-stop-funding-all-ai-research": -2}
EXPERT_MULTI = ("expert-continuous-learning", "expert-self-improvement", "expert-self-replication",
                "expert-campaign-organisations", "expert-research-organisations", "expert-commentators",
                "expert-content-creators")
FACTOR_COUNT = 3


def _js_fixed1(x):
    """Number(x.toFixed(1)): one decimal, ties away from zero like V8 for these magnitudes."""
    return float(f"{x + 1e-9:.1f}")


def calibration_for(s, options_by_question):
    """What the page proposed for this row, recomputed from its quiz answers.

    ``options_by_question`` maps question id to the option ids on the page today;
    the option count is adjusted for options that did not yet exist on the row's
    day, since the page divided by the list it showed. Returns None for rows
    without a quiz level. The result is in the page's units: percent."""
    flow = s.get("quiz_flow_id")
    if flow not in QUIZ_LEVELS:
        return None
    answers = {a["question_id"]: a for a in s.get("quiz_answers") or []}

    def ratio(qid):
        opts = options_by_question.get(qid, [])
        shown = [o for o in opts if option_shown(o, s["submitted_at"])]
        a = answers.get(qid)
        picked = len(a.get("values") or []) if a else 0
        return picked / len(shown) if shown else 0.0

    def choice(qid, table):
        a = answers.get(qid)
        return table.get(a.get("value"), 0) if a else 0

    if flow == "beginner":
        knowledge = (ratio("beginner-entertainment") + ratio("beginner-catastrophes") + ratio("beginner-capability")) / 3
        a = answers.get("beginner-control")
        low, high = CONTROL_BANDS.get(a.get("value") if a else None, (20, 80))
    elif flow == "medium":
        knowledge = (ratio("medium-vulnerabilities") + choice("medium-system-prompts", SYSTEM_PROMPT_SCORES)
                     + choice("medium-off-the-rails", OFF_THE_RAILS_SCORES)) / 3
        total = choice("medium-competition", COMPETITION_SCORES) + choice("medium-speed", SPEED_SCORES) \
            + choice("medium-governance", GOVERNANCE_SCORES)
        low, high = MEDIUM_BANDS[max(-3, min(3, total))]
    else:
        knowledge = sum(ratio(q) for q in EXPERT_MULTI) / len(EXPERT_MULTI)
        low, high = EXPERT_BANDS[max(-2, min(2, choice("expert-money-alignment", MONEY_SCORES)))]
    knowledge = max(0.0, min(1.0, knowledge))
    midpoint = _js_fixed1(low + knowledge * (high - low))
    midpoint = max(low, min(high, midpoint))
    spread = max(20.0, min(80.0, _js_fixed1(80 - knowledge * 60)))
    per_factor = _js_fixed1((midpoint / 100) ** (1 / FACTOR_COUNT) * 100)
    return {"midpoint": midpoint, "spread": spread, "per_factor": per_factor}


def annotate_calibration(submissions, index_html):
    """Attach ``_cal`` (the proposal), ``_moved`` and ``_gap`` to every quiz row.

    Rows carrying the ``calibration`` column use it. Older rows get the recomputed
    proposal. A row is untouched when every stored factor midpoint equals the
    per-factor value the page set; that is exact, since nothing else produces three
    equal midpoints at precisely that value. Rows with three equal midpoints that
    do not match the recomputed proposal are counted as ``mismatched`` and treated
    as moved. One or two is a visitor who set all three sliders alike by hand (the
    export has one); many means the port has drifted from the page."""
    options_by_question = {q["id"]: [oid for oid, _ in q["options"]] for q in parse_flow_questions(index_html)}
    counts = Counter()
    for s in submissions:
        stored = s.get("calibration")
        cal = None
        computed = calibration_for(s, options_by_question)
        if isinstance(stored, dict) and isinstance(stored.get("per_factor"), (int, float)):
            cal = {"midpoint": float(stored.get("midpoint", 0)), "spread": float(stored.get("spread", 0)),
                   "per_factor": float(stored["per_factor"]), "stored": True}
            counts["stored"] += 1
            # The port of the page's formula is checked on every row that has both.
            # A disagreement here means the tables above have drifted from index.html.
            if computed and abs(computed["midpoint"] - cal["midpoint"]) > 0.15:
                counts["storedMismatch"] += 1
        elif computed:
            cal = dict(computed, stored=False)
            counts["recomputed"] += 1
        s["_cal"] = cal
        if cal is None:
            s["_moved"] = None
            s["_gap"] = None
            s["_spread_changed"] = None
            continue
        mids = [f["midpoint"] for f in s["factors"]]
        untouched = all(abs(m - cal["per_factor"] / 100) < 5e-4 for m in mids)
        equal = max(mids) - min(mids) < 1e-9
        if equal and not untouched:
            counts["mismatched"] += 1
        # "Moved" is about the three midpoints only. The uncertainty band is a separate
        # control, and a visitor can change it without touching a midpoint; that is
        # only knowable on rows that stored the proposed spread.
        s["_moved"] = not untouched
        s["_gap"] = round(s["summary"]["midpoint"] - cal["midpoint"] / 100, 4)
        if cal["stored"]:
            s["_spread_changed"] = any(abs(100 * f["spread"] - cal["spread"]) > 0.15 for f in s["factors"])
            if untouched:
                counts["storedKept"] += 1
                if s["_spread_changed"]:
                    counts["storedKeptSpreadChanged"] += 1
        else:
            s["_spread_changed"] = None
        counts["untouched" if untouched else "moved"] += 1
    return dict(counts)


def calibration_summary(submissions):
    """Per level: how many kept the proposal, and what the two groups registered."""
    out = {}
    for lvl in QUIZ_LEVELS:
        # Identical repeat rows from one browser are left out: one person, one row.
        rows = [s for s in submissions if s.get("quiz_flow_id") == lvl and s.get("_moved") is not None
                and not s.get("_dup")]
        kept = [s["summary"]["midpoint"] for s in rows if not s["_moved"]]
        moved = [s["summary"]["midpoint"] for s in rows if s["_moved"]]
        gaps = [s["_gap"] for s in rows if s["_moved"]]
        out[lvl] = {
            "n": len(rows), "untouched": len(kept), "moved": len(moved),
            "medianUntouched": round(statistics.median(kept), 4) if kept else None,
            "medianMoved": round(statistics.median(moved), 4) if moved else None,
            "medianGapMoved": round(statistics.median(gaps), 4) if gaps else None,
        }
    return out


def load_rows(submissions):
    rows = []
    for s in submissions:
        summary = s["summary"]
        factors = {f["key"]: round(f["midpoint"], 4) for f in s["factors"]}
        rows.append({
            "t": s["submitted_at"][:16],  # minute resolution is enough for the charts
            "m": round(summary["midpoint"], 4),
            "p10": round(summary["p10"], 4),
            "p90": round(summary["p90"], 4),
            "f": s.get("quiz_flow_id") or "untagged",
            "fx": [factors[k] for k in FACTOR_KEYS],
            "v": s.get("expert_verified"),
            "rep": bool(s.get("_dup")),
            # What the quiz proposed (0-1), whether the visitor moved a midpoint, and
            # registered minus proposed. All None for rows without a quiz.
            "cal": round(s["_cal"]["midpoint"] / 100, 4) if s.get("_cal") else None,
            "mv": s.get("_moved"),
            "gap": s.get("_gap"),
            # Seconds between the quiz applying its proposal and the submit press, on
            # rows that stored the proposal (since 12 Sep 2026); None otherwise.
            "dw": dwell_seconds(s),
            # Slider gestures and visit origin, on rows since 19 Nov 2026 only.
            **gesture_fields(s),
            **origin_fields(s),
        })
    rows.sort(key=lambda r: r["t"])
    return rows


def dwell_seconds(s):
    """Time on the sliders: from the proposal being applied to the submission."""
    cal = s.get("calibration")
    if not isinstance(cal, dict) or not cal.get("applied_at"):
        return None
    return round((_parse_ts(s["submitted_at"]) - _parse_ts(cal["applied_at"])).total_seconds(), 1)


def gesture_fields(s):
    """What the visitor did to the sliders after the proposal was set: ``ix`` holds
    [knob, track, keys, spread] counts per link, in FACTOR_KEYS order, and ``ixt`` the
    seconds to the first and the last gesture (None when nothing was touched)."""
    ix = s.get("interaction")
    if not isinstance(ix, dict):
        return {}
    by_key = {f["key"]: f for f in ix["factors"]}
    secs = [None if ix.get(k) is None else round(ix[k] / 1000, 1) for k in ("first_ms", "last_ms")]
    return {"ix": [[by_key[k][g] for g in ("knob", "track", "keys", "spread")] for k in FACTOR_KEYS], "ixt": secs}


SITE_HOST = "neoneye.github.io"  # the referrer of a visitor who clicked through from another page here


def origin_fields(s):
    """Where the visit came from: the link's own tag if it has one, else the referring
    host, else "". When the calculator was reached from another page here, the first
    arrival of the visit is used instead, if the row has one (since 22 Dec 2026).
    Timezone and language stay out of the report's data on purpose: beside a level and
    a number they say more about one visitor than a chart needs."""
    o = s.get("origin")
    if not isinstance(o, dict):
        return {}
    tagged = o.get("cohort") or o.get("utm_source")
    if not tagged and o.get("referrer") == SITE_HOST and isinstance(o.get("first"), dict):
        o = o["first"]
    return {"src": o.get("cohort") or o.get("utm_source") or o.get("referrer") or ""}


def monthly_aggregates(rows):
    by_month = {}
    for r in rows:
        by_month.setdefault(r["t"][:7], []).append(r["m"])
    months = []
    for month in sorted(by_month):
        vals = sorted(by_month[month])
        n = len(vals)
        if n >= 2:
            q = statistics.quantiles(vals, n=4)
            p25, p75 = q[0], q[2]
        else:
            p25 = p75 = vals[0]
        months.append({
            "month": month,
            "n": n,
            "median": round(statistics.median(vals), 4),
            "p25": round(p25, 4),
            "p75": round(p75, 4),
        })
    return months


def monthly_by_level(rows):
    """Per month, the median p(doom) for every row and for each quiz level, pooled and
    for movers alone. Movers are quiz rows whose midpoints left the proposal, with
    identical repeat rows left out; pooled counts every row, as ``months`` does."""
    by_month = {}
    for r in rows:
        by_month.setdefault(r["t"][:7], []).append(r)
    out = []
    for month in sorted(by_month):
        entry = {"month": month}
        for key in ("all",) + QUIZ_LEVELS:
            rs = by_month[month] if key == "all" else [r for r in by_month[month] if r["f"] == key]
            vals = [r["m"] for r in rs]
            moved = [r["m"] for r in rs if r["mv"] is True and not r["rep"]]
            entry[key] = {
                "n": len(vals),
                "median": round(statistics.median(vals), 4) if vals else None,
                "mean": round(statistics.fmean(vals), 4) if vals else None,
                "nMoved": len(moved),
                "medianMoved": round(statistics.median(moved), 4) if moved else None,
            }
        out.append(entry)
    return out


def parse_options(index_html, question_id, next_question_id):
    """Pull one question's options (id, label) out of index.html, in display order."""
    with open(index_html) as f:
        html = f.read()
    try:
        start = html.index(f"id: '{question_id}'")
        end = html.index(f"id: '{next_question_id}'", start)
    except ValueError:
        sys.exit(f"error: could not locate the {question_id} options in {index_html}")
    found = re.findall(r"\{\s*id:\s*'([^']+)',\s*label:\s*'((?:[^'\\]|\\.)*)'", html[start:end])
    return [(oid, label.replace("\\'", "'")) for oid, label in found]


def beginner_answers(submissions, question_id):
    """(submitted_at, set of ticked option ids, submission) per beginner respondent."""
    out = []
    for s in submissions:
        if s.get("quiz_flow_id") != "beginner":
            continue
        for a in s.get("quiz_answers") or []:
            if a["question_id"] == question_id:
                out.append((s["submitted_at"][:10], set(a.get("values") or []), s))
    return out


def option_counts(submissions, options, question_id):
    """Tick-counts per option, with denominators adjusted for options added late."""
    answers = beginner_answers(submissions, question_id)
    titles = []
    for oid, label in options:
        eligible = [a for a in answers if option_shown(oid, a[2]["submitted_at"])]
        titles.append({
            "id": oid,
            "label": label,
            "seen": sum(1 for _, ticked, _ in eligible if oid in ticked),
            "of": len(eligible),
        })
    titles.sort(key=lambda t: (-(t["seen"] / t["of"] if t["of"] else 0), -t["seen"], t["label"]))
    return titles


def beginner_groups(submissions):
    """One record per beginner respondent, bucketed by films seen and by risks known."""
    risk_answers = {id(s): len(ticked) for _, ticked, s in beginner_answers(submissions, "beginner-catastrophes")}
    out = []
    for _, ticked, s in beginner_answers(submissions, "beginner-entertainment"):
        n = len(ticked)
        k = risk_answers.get(id(s), 0)
        summary = s["summary"]
        out.append({
            "films": n,
            "risks": k,
            "m": round(summary["midpoint"], 4),
            "p10": round(summary["p10"], 4),
            "p90": round(summary["p90"], 4),
            "spread": round(statistics.mean(f["spread"] for f in s["factors"]), 4),
            "g": "A" if n >= GROUP_A_MIN else ("B" if n >= GROUP_B_MIN else "C"),
            "rg": "A" if k >= RISK_A_MIN else ("B" if k >= RISK_B_MIN else "C"),
        })
    out.sort(key=lambda r: -r["films"])
    return out


def payload_key(s):
    """Everything a submission says, minus when it was said."""
    return json.dumps({"summary": s["summary"], "factors": s["factors"],
                       "quiz_flow_id": s.get("quiz_flow_id"),
                       "quiz_answers": s.get("quiz_answers")}, sort_keys=True)


def duplicate_audit(submissions):
    """The export has no visitor id, so identical payloads cannot be shown to be
    distinct people. Counting them lets the report state n honestly."""
    by_level = {}
    for lvl in QUIZ_LEVELS:
        rows = [s for s in submissions if s.get("quiz_flow_id") == lvl]
        seen, uniq = set(), []
        for s in rows:
            k = payload_key(s)
            if k not in seen:
                seen.add(k)
                uniq.append(s)
        by_level[lvl] = {
            "records": len(rows),
            "unique": len(uniq),
            # A duplicate sitting at the median position can move it, so both are published.
            "median": round(statistics.median([s["summary"]["midpoint"] for s in rows]), 4),
            "medianDedup": round(statistics.median([s["summary"]["midpoint"] for s in uniq]), 4),
        }
    return {"records": len(submissions),
            "unique": len({payload_key(s) for s in submissions}),
            "byLevel": by_level}


def _parse_ts(value):
    """Postgres writes "+00:00" and a variable number of fractional digits, both of
    which ``fromisoformat`` accepts from Python 3.11 on."""
    from datetime import datetime
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def visitor_duplicates(submissions):
    """Repeat submissions that the signed identity can actually attribute.

    ``duplicate_audit`` counts identical payloads anywhere in the table and has to
    leave open whether they came from one person. Rows carrying a visitor key close
    that question: a second, byte-identical payload from the same key is one browser
    submitting twice, and is flagged ``_dup`` in place so the per-question analyses
    can be run with and without it. Unsigned rows are never flagged -- the earlier
    report's caution still applies to them."""
    seen = set()
    by_visitor = {}
    dup_rows = 0
    for s in submissions:
        key = s.get("visitor_key")
        s["_dup"] = False
        if not key:
            continue
        pair = (key, payload_key(s))
        if pair in seen:
            s["_dup"] = True
            dup_rows += 1
        seen.add(pair)
        by_visitor.setdefault(key, []).append(s)
    repeat = []
    for rows in by_visitor.values():
        if len(rows) < 2:
            continue
        stamps = [_parse_ts(s["submitted_at"]) for s in rows]
        repeat.append({
            "n": len(rows),
            "levels": [s.get("quiz_flow_id") or "none" for s in rows],
            "m": [round(s["summary"]["midpoint"], 4) for s in rows],
            "identical": len({payload_key(s) for s in rows}) == 1,
            "span": round((max(stamps) - min(stamps)).total_seconds()),
        })
    repeat.sort(key=lambda r: -r["n"])
    return {"dupRows": dup_rows, "repeat": repeat}


def _public_key_from_visitor_key(visitor_key):
    """Rebuild the P-256 public key from "p256:" + base64url(x || y)."""
    if not isinstance(visitor_key, str) or not visitor_key.startswith("p256:"):
        return None
    body = visitor_key[5:]
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except (ValueError, TypeError):
        return None
    if len(raw) != 64:
        return None
    numbers = ec.EllipticCurvePublicNumbers(
        int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"), ec.SECP256R1())
    try:
        return numbers.public_key()
    except ValueError:
        return None  # not a point on the curve


def _signed_fields(signed_payload):
    """Parse the canonical string into its key=value fields."""
    parts = signed_payload.split("|")
    if not parts or parts[0] != "pdoom/1":
        return None
    fields = {}
    for part in parts[1:]:
        key, _, value = part.partition("=")
        fields[key] = value
    return fields


def _agrees_with_row(fields, s, tol=1e-6):
    """The signature covers the canonical string, not the jsonb. Check the two
    tell the same story, so a row edited after signing is caught."""
    def close(a, b):
        try:
            return abs(float(a) - float(b)) <= tol
        except (TypeError, ValueError):
            return False

    summary = s.get("summary") or {}
    for field, key in (("m", "midpoint"), ("lo", "lower"), ("hi", "upper"),
                       ("p10", "p10"), ("p90", "p90")):
        if not close(fields.get(field), summary.get(key)):
            return False
    factors = s.get("factors") or []
    pairs = [p for p in (fields.get("f") or "").split(",") if p]
    if len(pairs) != len(factors):
        return False
    for pair, factor in zip(pairs, factors):
        mid, _, spread = pair.partition(":")
        if not close(mid, factor.get("midpoint")) or not close(spread, factor.get("spread")):
            return False
    # The remaining signed fields: identity, counter, timestamp, quiz level, check
    # score. Blank in the string means null in the row. Timestamps are compared as
    # instants, since the page writes "Z" and the database returns "+00:00".
    blank = lambda v: "" if v is None else str(v)
    try:
        same_time = _parse_ts(fields.get("t", "")) == _parse_ts(s.get("submitted_at", ""))
    except (TypeError, ValueError):
        same_time = False
    return (fields.get("k") == (s.get("visitor_key") or "")
            and fields.get("n") == str(s.get("submit_count"))
            and same_time
            and fields.get("q", "") == blank(s.get("quiz_flow_id"))
            and fields.get("g", "") == blank(s.get("gate_score")))


def verify_submissions(submissions):
    """Check every signature against the public key the row itself carries.

    A visitor's browser holds a non-extractable P-256 private key and signs the
    canonical string stored in ``signed_payload``. Anyone with the export can
    repeat this check, which is the point: the "these rows are one person"
    grouping is verifiable rather than asserted.

    What it cannot show is that distinct keys mean distinct people -- keys are
    free to generate. Rows are annotated in place with ``_identity`` and invalid
    ones are flagged, never dropped; silently discarding data would be a worse
    failure than reporting a bad signature."""
    counts = Counter()
    mismatched = 0
    seen_pairs = Counter()
    per_visitor = Counter()
    for s in submissions:
        key, sig, payload = s.get("visitor_key"), s.get("signature"), s.get("signed_payload")
        if not (key and sig and payload):
            s["_identity"] = "unsigned"
            counts["unsigned"] += 1
            continue
        counts["signed"] += 1
        per_visitor[key] += 1
        seen_pairs[(key, s.get("submit_count"))] += 1
        if not HAVE_CRYPTO:
            s["_identity"] = "unchecked"
            counts["unchecked"] += 1
            continue
        verdict = "signed-invalid"
        public_key = _public_key_from_visitor_key(key)
        if public_key is not None:
            try:
                raw_sig = base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4))
            except (ValueError, TypeError):
                raw_sig = b""
            if len(raw_sig) == 64:
                der = encode_dss_signature(int.from_bytes(raw_sig[:32], "big"),
                                           int.from_bytes(raw_sig[32:], "big"))
                try:
                    public_key.verify(der, payload.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
                    verdict = "signed-valid"
                except InvalidSignature:
                    verdict = "signed-invalid"
        if verdict == "signed-valid":
            fields = _signed_fields(payload)
            if fields is None or not _agrees_with_row(fields, s):
                mismatched += 1
        s["_identity"] = verdict
        counts[verdict] += 1
    return {
        "signed": counts["signed"],
        "valid": counts["signed-valid"],
        "invalid": counts["signed-invalid"],
        "unchecked": counts["unchecked"],
        "unsigned": counts["unsigned"],
        "visitors": len(per_visitor),
        "repeat": sum(1 for n in per_visitor.values() if n > 1),
        "maxPerVisitor": max(per_visitor.values(), default=0),
        # A visitor's counter is monotonic, so a repeated (key, count) pair means
        # the same submission reached the table twice.
        "replays": sum(n - 1 for n in seen_pairs.values() if n > 1),
        "mismatched": mismatched,
    }


def flow_counts(submissions):
    """How visitors answered the level chooser, before and since the expert check."""
    def tally(rows, labels):
        seen = Counter(s.get("quiz_flow_id") or "none" for s in rows)
        return [{"id": fid, "label": label, "n": seen.get(fid, 0)} for fid, label in labels]
    before = [s for s in submissions if QUIZ_LAUNCH <= s["submitted_at"][:10] < GATE_LAUNCH]
    since = [s for s in submissions if s["submitted_at"][:10] >= GATE_LAUNCH]
    return {"before": tally(before, FLOW_LABELS), "since": tally(since, FLOW_LABELS_SINCE)}


def parse_question_options(index_html, question_id):
    """Options for one question, matched by walking its own options array."""
    with open(index_html) as f:
        html = f.read()
    start = html.index(f"id: '{question_id}'")
    open_at = html.index("options: [", start)
    depth, i = 0, open_at + len("options: [") - 1
    while True:
        if html[i] == "[":
            depth += 1
        elif html[i] == "]":
            depth -= 1
            if depth == 0:
                break
        i += 1
    found = re.findall(r"\{\s*id:\s*'([^']+)',\s*label:\s*'((?:[^'\\]|\\.)*)'", html[open_at:i])
    return [(oid, label.replace("\\'", "'")) for oid, label in found]


def expert_breakdown(submissions, index_html):
    """Per-question tick rates for expert-quiz takers, plus each taker's name recall."""
    experts = [s for s in submissions if s.get("quiz_flow_id") == "expert"]
    questions, name_ids, name_options = [], [], []
    for qid, label, kind in EXPERT_QUESTIONS:
        options = parse_question_options(index_html, qid)
        if kind == "names":
            name_ids.append(qid)
            name_options.extend(oid for oid, _ in options)
        ticked = [len(a.get("values") or [])
                  for s in experts for a in s.get("quiz_answers") or []
                  if a["question_id"] == qid]
        if not ticked:
            continue
        questions.append({
            "id": qid,
            "label": label,
            "kind": kind,
            "opts": len(options),
            "median": statistics.median(ticked),
            "none": sum(1 for t in ticked if t == 0),
        })
    def names_shown(s):
        """How many names the page listed when this row was submitted."""
        return sum(1 for oid in name_options if option_shown(oid, s["submitted_at"]))

    people = []
    for s in experts:
        ticked = {a["question_id"]: len(a.get("values") or [])
                  for a in s.get("quiz_answers") or []}
        recalled = sum(n for qid, n in ticked.items() if qid in name_ids)
        people.append({"names": recalled, "of": names_shown(s),
                       "m": round(s["summary"]["midpoint"], 4),
                       # True: cleared the check. False: fell short, went on anyway.
                       # None: submitted before the check existed -- self-declared.
                       "v": s.get("expert_verified"),
                       "t": s["submitted_at"][:10],
                       "q": {qid: ticked.get(qid, 0) for qid, _, _ in EXPERT_QUESTIONS}})
    people.sort(key=lambda r: -r["names"])
    return questions, people


def gate_picks(s):
    """Term ids ticked on the expert check, or None if this visitor never took it.

    Two shapes exist. Current rows carry ``gate_answers``, a flat list, and are
    produced by anyone who clicked the expert quiz. Rows from before 19 Aug 2026
    carry the selections inside ``quiz_answers`` under the retired ``decide`` flow.
    An empty set means "took the check and ticked nothing", which is not the same
    as never taking it -- hence None rather than an empty set for the latter."""
    if s.get("gate_answers") is not None:
        return set(s["gate_answers"])
    if s.get("quiz_flow_id") == "decide":
        return {v for a in s.get("quiz_answers") or [] for v in (a.get("values") or [])}
    return None


def gate_journeys(submissions):
    """What became of everyone who asked for the expert quiz.

    ``gate_score`` is non-null exactly when the visitor clicked Expert quiz, because
    the check cannot be reached any other way. What this cannot show is anyone who
    took the check and left without submitting -- they leave no row at all."""
    counts = Counter()
    rerouted_to = Counter()
    scores = []
    # The scores of those who fell short, by what they did next, so the report can
    # list each outcome's scores on its own row.
    short_scores = {"overrode": [], "accepted": []}
    for s in submissions:
        if s.get("gate_score") is None:
            continue
        scores.append(s["gate_score"])
        taken = s.get("quiz_flow_id")
        if s.get("expert_verified"):
            counts["verified"] += 1
        elif taken == "expert":
            counts["overrode"] += 1
            short_scores["overrode"].append(s["gate_score"])
        else:
            counts["accepted"] += 1
            short_scores["accepted"].append(s["gate_score"])
            rerouted_to[taken or "none"] += 1
    attempted = sum(counts.values())
    return {
        "attempted": attempted,
        "verified": counts["verified"],
        "overrode": counts["overrode"],
        "accepted": counts["accepted"],
        "acceptedTo": dict(rerouted_to),
        "medianScore": round(statistics.median(scores), 1) if scores else None,
        "scores": sorted(scores),
        "scoresAccepted": sorted(short_scores["accepted"]),
        "scoresOverrode": sorted(short_scores["overrode"]),
    }


def knowledge_check(submissions, index_html):
    """The decoy instrument, and how the visitors who took it fared against it."""
    with open(index_html) as f:
        html = f.read()
    start = html.index("const knowledgeCheckQuestions")
    open_at = html.index("options: [", start)
    depth, i = 0, open_at + len("options: [") - 1
    while True:
        if html[i] == "[":
            depth += 1
        elif html[i] == "]":
            depth -= 1
            if depth == 0:
                break
        i += 1
    terms = []
    for chunk in re.split(r"\n\s{10}\{", html[open_at:i]):
        oid = re.search(r"id: '([^']+)'", chunk)
        text = re.search(r"""text: (?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")""", chunk)
        flag = re.search(r"aiRelated: (true|false)", chunk)
        if oid and flag:
            terms.append({
                "id": oid.group(1),
                "label": (((text.group(1) or text.group(2)).replace("\\'", "'"))
                          if text else oid.group(1)),
                "ai": flag.group(1) == "true",
            })
    real_ids = {t["id"] for t in terms if t["ai"]}
    decoys = [t for t in terms if not t["ai"]]
    pairs = [{"decoy": t["label"], "collides": DECOY_COLLISIONS.get(t["id"])} for t in decoys]
    pairs.sort(key=lambda p: (p["collides"] is None, p["collides"] or "", p["decoy"]))

    def shown_on(s):
        """The term list as this taker saw it: by page version when the row carries
        one the table knows, otherwise by date."""
        version = (s.get("page_version") or "")[:7]
        if version:
            name = TERM_LIST_BY_VERSION.get(version)
            if name is not None:
                diff = TERM_LIST_DIFFS[name]
                return ([t for t in terms if t["id"] not in diff["added"]]
                        + [{"id": tid, "label": label, "ai": ai} for tid, label, ai in diff["retired"]])
        date = s["submitted_at"][:10]
        current = [t for t in terms if TERM_ADDED.get(t["id"]) is None or date > TERM_ADDED[t["id"]]]
        retired = [{"id": tid, "label": label, "ai": ai}
                   for tid, label, ai, gone in RETIRED_TERMS if date <= gone]
        return current + retired

    takers = []
    for s in submissions:
        picked = gate_picks(s)
        if picked is None:
            continue
        shown = shown_on(s)
        real_then = {t["id"] for t in shown if t["ai"]}
        decoys_then = sum(1 for t in shown if not t["ai"])
        hits = len(picked & real_then)
        tripped = len(picked - real_then)
        avoided = decoys_then - tripped
        correct = hits + avoided
        # The page stored its own score on gate rows; the recomputation must agree.
        stored_score = s.get("gate_score")
        takers.append({
            "storedScore": stored_score,
            "scoreAgrees": (stored_score == correct) if isinstance(stored_score, int) else None,
            # "gate": reached through the expert path since 19 Aug 2026;
            # "decide": the retired standalone knowledge-check path.
            "era": "gate" if s.get("gate_answers") is not None else "decide",
            "hits": hits, "tripped": tripped, "avoided": avoided,
            "correct": correct, "of": len(shown),
            "routed": ("beginner" if correct <= 20 else "medium" if correct <= 25 else "expert"),
            "calibrated": max(0, hits - tripped),
            "m": round(s["summary"]["midpoint"], 4),
            "p10": round(s["summary"]["p10"], 4),
            "p90": round(s["summary"]["p90"], 4),
            # For the Dunning-Kruger section: when, which quiz followed, the band the
            # visitor registered and how it differs from the band the quiz proposed.
            "t": s["submitted_at"][:10],
            "lvl": s.get("quiz_flow_id"),
            "mv": s.get("_moved"), "gap": s.get("_gap"),
            "rep": bool(s.get("_dup")),
            **band_fields(s),
        })
    # How each individual term fared, which the score alone cannot show. Counted
    # separately for the expert-path takers and the retired standalone path.
    seen = Counter()
    seen_gate = Counter()
    for s in submissions:
        picked = gate_picks(s)
        if picked is None:
            continue
        for tid in picked:
            seen[tid] += 1
            if s.get("gate_answers") is not None:
                seen_gate[tid] += 1
    # A term's denominator is the takers who were actually shown it.
    def shown_count(tid, gate_only):
        return sum(1 for s in submissions
                   if gate_picks(s) is not None
                   and (not gate_only or s.get("gate_answers") is not None)
                   and any(t["id"] == tid for t in shown_on(s)))
    per_term = [{
        "id": t["id"],
        "label": t["label"],
        "ai": t["ai"],
        # For a real term this is how many spotted it; for a decoy, how many fell for it.
        "picked": seen.get(t["id"], 0),
        "of": shown_count(t["id"], False),
        "pickedGate": seen_gate.get(t["id"], 0),
        "ofGate": shown_count(t["id"], True),
    } for t in terms]
    per_term.sort(key=lambda t: (t["ai"], -t["pickedGate"], -t["picked"], t["label"]))

    return {
        "terms": len(terms),
        "real": len(real_ids),
        "decoys": len(decoys),
        "scoreMismatches": sum(1 for t in takers if t["scoreAgrees"] is False),
        # Stamped rows whose version the table above does not know, counted once each.
        "unknownVersions": dict(Counter((s.get("page_version") or "")[:7] for s in submissions
                                        if gate_picks(s) is not None and s.get("page_version")
                                        and (s.get("page_version") or "")[:7] not in TERM_LIST_BY_VERSION)),
        "takers": takers,
        "pairs": pairs,
        "perTerm": per_term,
    }


def band_fields(s):
    """The uncertainty band a visitor registered, as the mean of the three factors'
    +/- spread in points, and its change from the spread the quiz proposed (None on
    rows from before the proposal was stored). Negative change means narrowed: the
    visitor claimed more certainty than the page had set."""
    spread = statistics.fmean(f["spread"] for f in s["factors"]) * 100
    cal = s.get("calibration")
    proposed = cal.get("spread") if isinstance(cal, dict) else None
    return {"spread": round(spread, 1),
            "dSpread": round(spread - proposed, 1) if isinstance(proposed, (int, float)) else None}


# Which entries on the medium quiz's vulnerability list are specific to AI systems,
# as opposed to general computer security. Editorial, like DECOY_COLLISIONS.
AI_VULNERABILITIES = (
    "medium-vulnerabilities-prompt-injection", "medium-vulnerabilities-sleeper-agent",
    "medium-vulnerabilities-data-poisoning", "medium-vulnerabilities-adversarial",
    "medium-vulnerabilities-model-stealing",
)
SYSTEM_PROMPT_RATINGS = ("medium-system-prompts-none", "medium-system-prompts-basic",
                         "medium-system-prompts-medium", "medium-system-prompts-expert")


def medium_self_rating(submissions):
    """The medium quiz asks visitors to rate their own skill with system prompts, and
    separately which vulnerabilities they know. One row per medium submission, repeats
    flagged: the self-rating (0-3), how many of the five AI-specific vulnerabilities
    were ticked, whether prompt injection was, and the band registered."""
    out = []
    for s in submissions:
        if s.get("quiz_flow_id") != "medium":
            continue
        answers = {a["question_id"]: a for a in s.get("quiz_answers") or []}
        rating = (answers.get("medium-system-prompts") or {}).get("value")
        vulns = set((answers.get("medium-vulnerabilities") or {}).get("values") or [])
        out.append({
            "rate": SYSTEM_PROMPT_RATINGS.index(rating) if rating in SYSTEM_PROMPT_RATINGS else None,
            "ai": len(vulns & set(AI_VULNERABILITIES)),
            "general": len(vulns - set(AI_VULNERABILITIES)),
            "pi": "medium-vulnerabilities-prompt-injection" in vulns,
            "m": round(s["summary"]["midpoint"], 4),
            "mv": s.get("_moved"),
            "rep": bool(s.get("_dup")),
            **band_fields(s),
        })
    return out


def slider_submissions(submissions):
    """Post-launch submissions that bypassed the quiz entirely."""
    out = []
    for s in submissions:
        if s["submitted_at"][:10] < QUIZ_LAUNCH or s.get("quiz_flow_id"):
            continue
        out.append({
            "date": s["submitted_at"][:10],
            "m": round(s["summary"]["midpoint"], 4),
            "p10": round(s["summary"]["p10"], 4),
            "p90": round(s["summary"]["p90"], 4),
            "factors": [{"lower": f["lower"], "mid": f["midpoint"], "upper": f["upper"]}
                        for f in s["factors"]],
            # The commit the page was built from, once rows started carrying it.
            # A level-less row with a current version is a page bug; one with an
            # old version, or none, is a stale tab or something outside the page.
            "version": s.get("page_version"),
        })
    return out


def ranks(values):
    """Average ranks, so tied answers do not fabricate an ordering."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    out = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return out


def spearman(xs, ys):
    return pearson(ranks(xs), ranks(ys))


def medium_breakdown(submissions, index_html):
    """Each medium question's rank correlation with p(doom), plus two questions in full."""
    meds = [s for s in submissions if s.get("quiz_flow_id") == "medium"]
    questions, prompts, vulns, vuln_list = [], [], [], []
    for qid, label, kind in MEDIUM_QUESTIONS:
        options = [oid for oid, _ in parse_question_options(index_html, qid)]
        xs, ys, dups, mvs = [], [], [], []
        for s in meds:
            for a in s.get("quiz_answers") or []:
                if a["question_id"] != qid:
                    continue
                if a["type"] == "multi-select":
                    xs.append(len(a.get("values") or []))
                elif a.get("value") in options:
                    xs.append(options.index(a["value"]))  # display order is the ordinal scale
                else:
                    continue
                ys.append(s["summary"]["midpoint"])
                dups.append(bool(s.get("_dup")))
                mvs.append(bool(s.get("_moved")))
        if len(xs) < 3:
            continue
        # One browser submitting the same answers five times is five identical points,
        # which a rank correlation happily counts five times over. Both are published.
        keep = [i for i, d in enumerate(dups) if not d]
        # The quiz sets the starting number from these same answers, so on rows where
        # the visitor never moved a slider the correlation is the page's own formula.
        mvd = [i for i, m in enumerate(mvs) if m and not dups[i]]
        questions.append({"id": qid, "label": label, "kind": kind,
                          "rho": round(spearman(xs, ys), 3), "n": len(xs),
                          "rhoDedup": round(spearman([xs[i] for i in keep], [ys[i] for i in keep]), 3),
                          "nDedup": len(keep),
                          "rhoMoved": round(spearman([xs[i] for i in mvd], [ys[i] for i in mvd]), 3) if len(mvd) >= 3 else None,
                          "nMoved": len(mvd)})
        if qid == "medium-system-prompts":
            labels = [lab for _, lab in parse_question_options(index_html, qid)]
            for level, lab in enumerate(labels):
                pts = sorted((round(y, 4), d) for x, y, d in zip(xs, ys, dups) if x == level)
                vals = [v for v, _ in pts]
                fresh = [v for v, d in pts if not d]
                prompts.append({"label": lab, "n": len(vals),
                                "median": round(statistics.median(vals), 4) if vals else None,
                                "medianDedup": round(statistics.median(fresh), 4) if fresh else None,
                                "nDedup": len(fresh),
                                "values": vals, "dups": [d for _, d in pts]})
        if qid == "medium-vulnerabilities":
            of = len(options)
            vulns = [{"known": x, "of": of, "m": round(y, 4), "dup": d} for x, y, d in zip(xs, ys, dups)]
            picked = Counter(v for s in meds for a in s.get("quiz_answers") or []
                             if a["question_id"] == qid for v in (a.get("values") or []))
            for oid, lab in parse_question_options(index_html, qid):
                vuln_list.append({"label": lab, "known": picked.get(oid, 0), "of": len(meds)})
            vuln_list.sort(key=lambda v: (-v["known"], v["label"]))
    questions.sort(key=lambda q: -q["rho"])
    return questions, prompts, vulns, vuln_list


def parse_flow_questions(index_html):
    """Every question of every self-selected quiz, as the page defines it.

    Returns [{"flow", "id", "prompt", "multi", "options": [(id, label), ...]}, ...] in
    display order. A question without ``type: 'multi-select'`` is single-choice; the
    page stores those answers under ``value`` rather than ``values``."""
    with open(index_html) as f:
        html = f.read()
    start = html.index("const quizFlows = [")
    questions = []
    for flow in QUIZ_LEVELS:
        flow_at = html.index(f"id: '{flow}',", start)
        open_at = html.index("questions: [", flow_at)
        depth, i = 0, open_at + len("questions: [") - 1
        while True:
            if html[i] == "[":
                depth += 1
            elif html[i] == "]":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        body = html[open_at:i]
        # A question object opens at 8 or 10 spaces of indent with its id on the next
        # line at 12; option objects sit deeper, so the split lands on questions only.
        for chunk in re.split(r"\n {8,10}\{\n {12}id: '", body)[1:]:
            qid = chunk[:chunk.index("'")]
            prompt = re.search(r"prompt: '((?:[^'\\]|\\.)*)'", chunk)
            questions.append({
                "flow": flow,
                "id": qid,
                "prompt": prompt.group(1).replace("\\'", "'") if prompt else qid,
                "multi": "type: 'multi-select'" in chunk,
                "options": parse_question_options(index_html, qid),
            })
    return questions


def tertile_clusters(people):
    """Split respondents into three contiguous bands of ``k``: most, middle, least.

    Cut points are the 33rd and 67th percentiles of ``k``. Ties are kept together,
    so a band can be empty (every expert ticking all four answers leaves nobody
    above or below the middle). Empty bands are dropped rather than faked."""
    ks = sorted(p["k"] for p in people)
    n = len(ks)
    if not n:
        return []
    lo, hi = ks[n // 3], ks[(2 * n) // 3]
    if lo == hi:
        band = lambda k: "most" if k > hi else "least" if k < lo else "mid"
    else:
        band = lambda k: "most" if k >= hi else "least" if k < lo else "mid"
    bands = _cluster_stats(people, [("most", "Ticked most"), ("mid", "Middle"), ("least", "Ticked fewest")],
                           lambda p: band(p["k"]))
    # When ties empty an outer band, the middle one is the top or bottom and says so.
    present = {b["g"] for b in bands}
    for b in bands:
        if b["g"] == "mid" and len(present) == 1:
            b["label"] = "Everyone"
        elif b["g"] == "mid" and "most" not in present:
            b["g"], b["label"] = "most", "Ticked most"
        elif b["g"] == "mid" and "least" not in present:
            b["g"], b["label"] = "least", "Ticked fewest"
    return bands


def _cluster_stats(people, groups, which):
    out = []
    for gid, label in groups:
        members = [p for p in people if which(p) == gid]
        if not members:
            continue
        fresh = [p for p in members if not p["dup"]]
        # Rows where the visitor moved a slider, with identical repeat rows from one
        # browser left out: five copies of one answer are one person, not five.
        moved = [p for p in fresh if p.get("mv")]
        vals = [p["m"] for p in members]
        out.append({
            "g": gid, "label": label,
            "lo": min(p["k"] for p in members), "hi": max(p["k"] for p in members),
            "n": len(members), "median": round(statistics.median(vals), 4),
            "nDedup": len(fresh),
            "medianDedup": round(statistics.median(p["m"] for p in fresh), 4) if fresh else None,
            "nMoved": len(moved),
            "medianMoved": round(statistics.median(p["m"] for p in moved), 4) if moved else None,
        })
    return out


def question_breakdown(submissions, index_html):
    """Tick counts per option for every quiz question, and who ticked how many.

    For a multi-select question each respondent's ``k`` is how many options they
    ticked, and ``clusters`` splits them into thirds by that count. For a
    single-choice question ``k`` is the option's index in display order and the
    clusters are simply the options. ``quizScore`` does the same per quiz on the
    sum of every multi-select answer, so "most informed" can be read across a whole
    quiz rather than one question at a time."""
    questions = parse_flow_questions(index_html)
    by_flow = {flow: [s for s in submissions if s.get("quiz_flow_id") == flow] for flow in QUIZ_LEVELS}

    def person(s, k):
        return {"k": k, "m": round(s["summary"]["midpoint"], 4),
                "p10": round(s["summary"]["p10"], 4), "p90": round(s["summary"]["p90"], 4),
                "dup": bool(s.get("_dup")), "v": s.get("expert_verified"), "t": s["submitted_at"][:10],
                "mv": s.get("_moved"), "gap": s.get("_gap")}

    out = []
    totals = {flow: {} for flow in QUIZ_LEVELS}  # id(s) -> [ticked, of]
    for q in questions:
        rows = by_flow[q["flow"]]
        answers = []
        for s in rows:
            for a in s.get("quiz_answers") or []:
                if a["question_id"] == q["id"]:
                    answers.append((s, a))
        people = []
        option_ids = [oid for oid, _ in q["options"]]
        if q["multi"]:
            for s, a in answers:
                ticked = set(a.get("values") or [])
                people.append(person(s, len(ticked)))
                tot = totals[q["flow"]].setdefault(id(s), [0, 0])
                tot[0] += len(ticked)
                tot[1] += sum(1 for oid in option_ids
                              if option_shown(oid, s["submitted_at"]))
            options = []
            for oid, label in q["options"]:
                eligible = [(s, a) for s, a in answers if option_shown(oid, s["submitted_at"])]
                options.append({"id": oid, "label": label,
                                "n": sum(1 for _, a in eligible if oid in (a.get("values") or [])),
                                "of": len(eligible)})
            clusters = tertile_clusters(people)
        else:
            for s, a in answers:
                if a.get("value") in option_ids:
                    people.append(person(s, option_ids.index(a["value"])))
            options = [{"id": oid, "label": label,
                        "n": sum(1 for p in people if p["k"] == i), "of": len(people)}
                       for i, (oid, label) in enumerate(q["options"])]
            clusters = _cluster_stats(people, [(i, label) for i, (_, label) in enumerate(q["options"])],
                                      lambda p: p["k"])
        out.append({
            "flow": q["flow"], "id": q["id"], "prompt": q["prompt"], "multi": q["multi"],
            "n": len(people), "options": options, "people": people, "clusters": clusters,
        })

    scores = {}
    for flow in QUIZ_LEVELS:
        people = []
        for s in by_flow[flow]:
            tot = totals[flow].get(id(s))
            if tot and tot[1]:
                p = person(s, tot[0])
                p["of"] = tot[1]
                people.append(p)
        if people:
            scores[flow] = {"people": people, "clusters": tertile_clusters(people),
                            "of": max(p["of"] for p in people),
                            "questions": sum(1 for q in questions if q["flow"] == flow and q["multi"])}
    return {"questions": out, "quizScore": scores}


def print_calibration_summary(cal, out=sys.stderr):
    print("\n-- the quiz's proposed starting point --", file=out)
    c = cal["counts"]
    print(f"proposals: {c.get('stored', 0)} stored, {c.get('recomputed', 0)} recomputed from answers; "
          f"{c.get('untouched', 0)} untouched, {c.get('moved', 0)} moved", file=out)
    if c.get("stored"):
        print(f"stored proposal vs recomputed: {c.get('storedMismatch', 0)} of {c['stored']} disagree by more than 0.15 pts"
              + ("" if not c.get("storedMismatch") else "  <-- the port has drifted from index.html"), file=out)
        print(f"kept rows with a stored spread: {c.get('storedKept', 0)}, of which "
              f"{c.get('storedKeptSpreadChanged', 0)} changed the uncertainty band without moving a midpoint", file=out)
    if c.get("mismatched"):
        # One or two of these is a visitor who dragged all three sliders to the same
        # spot. More than a handful means the tables above no longer match index.html.
        print(f"note: {c['mismatched']} row(s) have three equal midpoints at a value the recomputed "
              f"proposal does not explain; counted as moved", file=out)
    for lvl, b in cal["byLevel"].items():
        ku = f"{b['medianUntouched']:.2f}" if b["medianUntouched"] is not None else "--"
        km = f"{b['medianMoved']:.2f}" if b["medianMoved"] is not None else "--"
        kg = f"{b['medianGapMoved']:+.2f}" if b["medianGapMoved"] is not None else "--"
        share = 100 * b["untouched"] / b["n"] if b["n"] else 0
        print(f"  {lvl:9s} n={b['n']:3d}  untouched={b['untouched']:3d} ({share:.0f}%)  "
              f"median untouched={ku}  moved={km}  median gap when moved={kg}", file=out)


def print_question_summary(qb, out=sys.stderr):
    print("\n-- every question --", file=out)
    for flow, sc in qb["quizScore"].items():
        print(f"{flow}: ticks across {sc['questions']} multi-select questions, of {sc['of']} options", file=out)
        for c in sc["clusters"]:
            print(f"    {c['label']:15s} {c['lo']:>2}-{c['hi']:<2} ticked  n={c['n']:>2}  median p(doom)={c['median']:.2f}"
                  f"  (n={c['nDedup']} median={c['medianDedup']:.2f} dedup)" if c['medianDedup'] is not None else
                  f"    {c['label']:15s} {c['lo']:>2}-{c['hi']:<2} ticked  n={c['n']:>2}  median p(doom)={c['median']:.2f}", file=out)
    for q in qb["questions"]:
        kind = "multi" if q["multi"] else "single"
        print(f"  [{q['flow']}] {q['id']} ({kind}, n={q['n']}): {q['prompt'][:70]}", file=out)
        for o in sorted(q["options"], key=lambda o: -o["n"])[:4]:
            print(f"      {o['n']:>3}/{o['of']:<3} {o['label'][:50]}", file=out)
        for c in q["clusters"]:
            rng = f"{c['lo']}-{c['hi']}" if q["multi"] else ""
            print(f"      {str(c['label'])[:32]:34s} {rng:6s} n={c['n']:>2}  median={c['median']:.2f}", file=out)


def pearson(xs, ys):
    mx, my = statistics.mean(xs), statistics.mean(ys)
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = math.sqrt(sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys))
    return cov / den if den else float("nan")


def print_summary(rows, out=sys.stderr):
    med = statistics.median
    group = lambda r: r["f"] if r["f"] in QUIZ_LEVELS else "untagged"

    print(f"submissions: {len(rows)}  ({rows[0]['t'][:10]} .. {rows[-1]['t'][:10]})", file=out)
    early = [r["m"] for r in rows if r["t"] < "2026-01"]
    late = [r["m"] for r in rows if r["t"] >= "2026-06"]
    print(f"median p(doom): first 3 months {med(early):.3f} (n={len(early)}), "
          f"last 3 months {med(late):.3f} (n={len(late)})", file=out)
    for g in QUIZ_LEVELS + ("untagged",):
        vals = [r["m"] for r in rows if group(r) == g]
        if vals:
            print(f"  {g:9s} n={len(vals):3d}  median={med(vals):.3f}", file=out)
    for i, key in enumerate(FACTOR_KEYS):
        r = pearson([r["fx"][i] for r in rows], [r["m"] for r in rows])
        print(f"  r({key} vs final) = {r:.2f}", file=out)


def print_level_month_summary(mbl, out=sys.stderr):
    print("monthly median by level, pooled (movers, repeats excluded):", file=out)
    fmt = lambda v: f"{v * 100:5.1f}" if v is not None else "    -"
    for e in mbl:
        cells = "  ".join(f"{k[:3]} {e[k]['n']:3d} {fmt(e[k]['median'])} ({e[k]['nMoved']:2d} {fmt(e[k]['medianMoved'])})"
                          for k in ("all",) + QUIZ_LEVELS)
        print(f"  {e['month']}  {cells}", file=out)


def print_dwell_summary(rows, out=sys.stderr):
    """Time on the sliders against keeping the proposal, in thirds by time."""
    rs = sorted((r for r in rows if r["dw"] is not None and not r["rep"]), key=lambda r: r["dw"])
    if not rs:
        return
    kept = [r["dw"] for r in rs if r["mv"] is False]
    moved = [r["dw"] for r in rs if r["mv"] is True]
    print(f"time on the sliders: {len(rs)} rows; median {statistics.median(kept):.0f}s kept (n={len(kept)}), "
          f"{statistics.median(moved):.0f}s moved (n={len(moved)})", file=out)
    n = len(rs)
    for name, part in (("fastest third", rs[:n // 3]), ("middle third", rs[n // 3:2 * n // 3]), ("slowest third", rs[2 * n // 3:])):
        k = sum(r["mv"] is False for r in part)
        mv = [r["m"] for r in part if r["mv"] is True]
        print(f"  {name:14s} {part[0]['dw']:4.0f}-{part[-1]['dw']:4.0f}s  n={len(part)}  kept {k} ({k / len(part):.0%})  "
              f"median movers {statistics.median(mv) * 100:.0f}%", file=out)


def print_gesture_summary(rows, out=sys.stderr):
    watched = [r for r in rows if r.get("ix") and r["mv"] is not None and not r["rep"]]
    if not watched:
        return
    curve = lambda r: sum(sum(link[:3]) for link in r["ix"])
    band = lambda r: sum(link[3] for link in r["ix"])
    kept = [r for r in watched if r["mv"] is False]
    print(f"slider gestures: {len(watched)} rows; {len(kept)} kept, of which "
          f"{sum(not curve(r) and not band(r) for r in kept)} touched nothing, "
          f"{sum(not curve(r) and band(r) > 0 for r in kept)} only the band, "
          f"{sum(curve(r) > 0 for r in kept)} moved a curve and put it back", file=out)
    print(f"  curve moved, per link: {[sum(sum(r['ix'][i][:3]) > 0 for r in watched) for i in range(3)]}", file=out)
    sources = {}
    for r in rows:
        if "src" in r:
            sources[r["src"] or "(none)"] = sources.get(r["src"] or "(none)", 0) + 1
    print(f"visit origin: {dict(sorted(sources.items(), key=lambda kv: -kv[1]))}", file=out)


def print_film_summary(titles, beginners, out=sys.stderr):
    med = statistics.median
    if not beginners:
        return
    print(f"film exposure: {len(beginners)} beginner respondents, "
          f"median {med([b['films'] for b in beginners]):.0f} of {len(titles)} titles ticked", file=out)
    never = [t["label"] for t in titles if t["seen"] == 0 and t["of"] > 0]
    if never:
        print(f"  never ticked: {', '.join(never)}", file=out)
    for g in ("A", "B", "C"):
        vals = [b for b in beginners if b["g"] == g]
        if vals:
            print(f"  group {g}: n={len(vals):2d}  films {min(b['films'] for b in vals)}-{max(b['films'] for b in vals)}"
                  f"  median p(doom)={med([b['m'] for b in vals]):.2f}"
                  f"  median range-width={med([b['spread'] for b in vals]):.2f}", file=out)
    r = pearson([b["films"] for b in beginners], [b["m"] for b in beginners])
    print(f"  r(films seen vs p(doom)) = {r:+.2f}", file=out)


def print_risk_summary(beginners, out=sys.stderr):
    med = statistics.median
    if not beginners:
        return
    print(f"risk awareness: median {med([b['risks'] for b in beginners]):.0f} of 12 recognised", file=out)
    for g in ("A", "B", "C"):
        vals = [b for b in beginners if b["rg"] == g]
        if vals:
            print(f"  group {g}: n={len(vals):2d}  risks {min(b['risks'] for b in vals)}-{max(b['risks'] for b in vals)}"
                  f"  median p(doom)={med([b['m'] for b in vals]):.2f}"
                  f"  median range-width={med([b['spread'] for b in vals]):.2f}"
                  f"  min p(doom)={min(b['m'] for b in vals):.2f}", file=out)
    ks = [b["risks"] for b in beginners]
    print(f"  r(risks known vs p(doom))      = {pearson(ks, [b['m'] for b in beginners]):+.2f}", file=out)
    print(f"  r(risks known vs range-width)  = {pearson(ks, [b['spread'] for b in beginners]):+.2f}", file=out)


def print_flow_summary(flows, expert_q, experts, out=sys.stderr):
    for era, label in (("before", f"{QUIZ_LAUNCH} to the day before the check"),
                       ("since", f"{GATE_LAUNCH} onward")):
        total = sum(f["n"] for f in flows[era])
        if not total:
            continue
        print(f"level chooser, {label} ({total} submissions):", file=out)
        for f in flows[era]:
            print(f"  {f['label']:32s} {f['n']:>3}  {100 * f['n'] / total:>4.0f}%", file=out)
    if not experts:
        return
    med = statistics.median
    for verdict, title in ((None, "self-declared, before the check"), (True, "cleared the check"),
                           (False, "fell short, went on anyway")):
        vals = [e["m"] for e in experts if e["v"] is verdict]
        if vals:
            print(f"  expert quiz, {title}: n={len(vals)} median p(doom)={med(vals):.3f}", file=out)
    for kind, title in (("concept", "reasoning questions"), ("names", "name-recognition questions")):
        qs = [q for q in expert_q if q["kind"] == kind]
        if qs:
            share = med([q["median"] / q["opts"] for q in qs])
            print(f"  expert quiz, {title}: median {100 * share:.0f}% of options ticked", file=out)
    recalled = [e["names"] for e in experts]
    of = experts[0]["of"]
    print(f"  expert name recall: median {med(recalled):.0f} of {of}"
          f"; {sum(1 for r in recalled if r <= 2)} of {len(experts)} recalled 2 or fewer", file=out)


def print_medium_summary(medium_q, prompts, out=sys.stderr):
    if not medium_q:
        return
    print(f"medium quiz (n={medium_q[0]['n']}, {medium_q[0]['nDedup']} without visitor repeats), "
          f"rank correlation with p(doom):", file=out)
    for q in medium_q:
        print(f"  {q['rho']:+.2f} ({q['rhoDedup']:+.2f} dedup)  {q['label']:30s} [{q['kind']}]", file=out)
    for p in prompts:
        shown = f"{p['median']:.2f}" if p["median"] is not None else "--"
        dd = f"{p['medianDedup']:.2f}" if p["medianDedup"] is not None else "--"
        print(f"    system prompts: {p['label'][:38]:40s} n={p['n']:>2}  median={shown}"
              f"  (n={p['nDedup']} median={dd} dedup)", file=out)


def print_gate_summary(gate, out=sys.stderr):
    print("\n-- expert check --", file=out)
    if not gate["attempted"]:
        print("nobody has taken the check yet", file=out)
        return
    print(f"asked for the expert quiz {gate['attempted']}, "
          f"cleared the bar {gate['verified']}, "
          f"fell short and took expert anyway {gate['overrode']}, "
          f"fell short and accepted a lower level {gate['accepted']} {gate['acceptedTo']}", file=out)
    print(f"median score {gate['medianScore']} of 30", file=out)


def print_identity_summary(identity, visitors, out=sys.stderr):
    print("\n-- visitor identity --", file=out)
    if identity["signed"] and not HAVE_CRYPTO:
        print(f"WARNING: {identity['signed']} signed rows NOT verified -- "
              f"`cryptography` is not installed (see requirements.txt)", file=out)
    print(f"signed {identity['signed']} (valid {identity['valid']}, "
          f"invalid {identity['invalid']}, unchecked {identity['unchecked']}), "
          f"unsigned {identity['unsigned']}", file=out)
    print(f"distinct visitors {identity['visitors']}, "
          f"submitted more than once {identity['repeat']}, "
          f"most from one visitor {identity['maxPerVisitor']}", file=out)
    if identity["replays"]:
        print(f"replayed (key, count) pairs: {identity['replays']}", file=out)
    if identity["mismatched"]:
        print(f"signed rows whose numbers disagree with the signed string: "
              f"{identity['mismatched']}", file=out)
    versions = Counter((s.get("page_version") or "none")[:7] for s in identity["_submissions"]
                       if s["submitted_at"][:10] >= "2026-09-02")
    if versions:
        print(f"page versions since 2 Sep 2026: {dict(versions)}", file=out)
    print(f"identical repeats from one signed browser: {visitors['dupRows']} rows", file=out)
    for r in visitors["repeat"]:
        print(f"  {r['n']}x {'identical' if r['identical'] else 'different'} "
              f"within {r['span']}s: levels {r['levels']} p(doom) {r['m']}", file=out)


def inject(report_path, blob):
    with open(report_path) as f:
        html = f.read()
    new_html, count = re.subn(
        r"const DATA = \{.*?\};\n",
        lambda _: f"const DATA = {blob};\n",
        html, count=1, flags=re.S,
    )
    if count != 1:
        sys.exit(f"error: no `const DATA = {{...}};` statement found in {report_path}")
    with open(report_path, "w") as f:
        f.write(new_html)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("input", nargs="?", default="pdoom-submissions.json",
                    help="exported submissions JSON (default: %(default)s)")
    ap.add_argument("-o", "--output", help="write the data blob to this file instead of stdout")
    ap.add_argument("--inject", metavar="REPORT_HTML",
                    help="rewrite the `const DATA = ...;` statement inside the report page")
    ap.add_argument("--quiz-source", default="index.html", metavar="INDEX_HTML",
                    help="page holding the quiz option labels (default: %(default)s)")
    ap.add_argument("-q", "--quiet", action="store_true", help="skip the stderr summary")
    ap.add_argument("--allow-mismatch", action="store_true",
                    help="write output even when an integrity check fails (the failures are still printed)")
    args = ap.parse_args()

    with open(args.input) as f:
        submissions = json.load(f)["submissions"]
    visitors = visitor_duplicates(submissions)  # flags _dup, which load_rows reads
    calibration_counts = annotate_calibration(submissions, args.quiz_source)  # flags _moved, _gap
    rows = load_rows(submissions)
    titles = option_counts(
        submissions,
        parse_options(args.quiz_source, "beginner-entertainment", "beginner-catastrophes"),
        "beginner-entertainment")
    risks = option_counts(
        submissions,
        parse_options(args.quiz_source, "beginner-catastrophes", "beginner-capability"),
        "beginner-catastrophes")
    beginners = beginner_groups(submissions)
    expert_q, experts = expert_breakdown(submissions, args.quiz_source)
    medium_q, prompts, vulns, vuln_list = medium_breakdown(submissions, args.quiz_source)
    identity = verify_submissions(submissions)
    identity_summary = dict(identity, _submissions=submissions)
    gate = gate_journeys(submissions)
    question_data = question_breakdown(submissions, args.quiz_source)
    data = {
        "rows": rows,
        "months": monthly_aggregates(rows),
        "monthsByLevel": monthly_by_level(rows),
        "titles": titles,
        "risks": risks,
        "beginners": beginners,
        "flows": flow_counts(submissions),
        "knowledge": knowledge_check(submissions, args.quiz_source),
        "mediumQ": medium_q,
        "prompts": prompts,
        "mediumVuln": vulns,
        "vulnList": vuln_list,
        "sliders": slider_submissions(submissions),
        "dupes": duplicate_audit(submissions),
        "identity": identity,
        "gate": gate,
        "expertQ": expert_q,
        "experts": experts,
        "visitors": visitors,
        "questions": question_data["questions"],
        "quizScore": question_data["quizScore"],
        "calibration": {"byLevel": calibration_summary(submissions), "counts": calibration_counts},
        "selfRating": medium_self_rating(submissions),
    }
    blob = json.dumps(data, separators=(",", ":"))

    # Integrity checks. Each one means the data and the code disagree about the same
    # row, and a report built on that would be wrong somewhere it cannot see. They are
    # printed whatever the verbosity, and they stop the build unless overridden.
    problems = []
    if calibration_counts.get("storedMismatch"):
        problems.append(f"{calibration_counts['storedMismatch']} row(s) where the stored proposal disagrees with the "
                        "recomputed one: the calibration tables no longer match index.html")
    if data["knowledge"]["scoreMismatches"]:
        problems.append(f"{data['knowledge']['scoreMismatches']} row(s) where the recomputed check score disagrees with "
                        "the stored score: the term-list history no longer matches the rows")
    if data["knowledge"]["unknownVersions"]:
        problems.append("page version(s) not in TERM_LIST_BY_VERSION, scored by date as a fallback: "
                        + ", ".join(f"{v} ({n} rows)" for v, n in sorted(data["knowledge"]["unknownVersions"].items())))
    if identity["unchecked"]:
        problems.append(f"{identity['unchecked']} signature(s) were not checked because the cryptography package is "
                        "not installed; a report built from this would claim verification it did not do")
    if identity["invalid"]:
        problems.append(f"{identity['invalid']} signature(s) do not verify")
    if identity["mismatched"]:
        problems.append(f"{identity['mismatched']} signed row(s) whose signed fields disagree with the row")
    for problem in problems:
        print("integrity: " + problem, file=sys.stderr)
    if problems and not args.allow_mismatch:
        sys.exit("error: integrity check failed; fix the cause or rerun with --allow-mismatch")

    if not args.quiet:
        print_summary(rows)
        print_level_month_summary(data["monthsByLevel"])
        print_dwell_summary(rows)
        print_gesture_summary(rows)
        print_film_summary(titles, beginners)
        print_risk_summary(beginners)
        print_flow_summary(data["flows"], expert_q, experts)
        print_medium_summary(medium_q, prompts)
        print_gate_summary(gate)
        print(f"expert check: recomputed score agrees with the stored score on every row", file=sys.stderr)
        print_identity_summary(identity_summary, visitors)
        print_calibration_summary(data["calibration"])
        print_question_summary(question_data)
    if args.inject:
        inject(args.inject, blob)
        print(f"injected {len(blob) // 1024} KB into {args.inject}", file=sys.stderr)
    elif args.output:
        with open(args.output, "w") as f:
            f.write(blob)
    else:
        print(blob)


if __name__ == "__main__":
    main()
