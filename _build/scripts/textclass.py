"""Text-only document classifier shared by label_check.py and build_db.py (no labels, no paths).

text_class(features(pages)) -> 'test' | 'test_with_key' | 'key' | 'prose' | 'little_text'
Measured on an 80-file blind sample (2026-11-14): "contains questions" right 89% of the time; see
_build/data/label-check/REPORT.md. Change it only together with a re-run of label_check.py and the sample scoring.
"""
import re
from collections import Counter

ITEM = re.compile(r"^\s{0,12}(\d{1,3})\s?[.)]\s+\S", re.M)
LABEL = re.compile(r"(?<![\w])\(?([A-K])\s?[.)](?=\s)")
NEXT = {"A": "B", "B": "C", "C": "D", "D": "E", "F": "G", "G": "H", "H": "J", "J": "K"}
# "12. B", "12) B", "12.(B)", "12-C" on one line, followed by end of line, the next numbered pair or a separator
# (not "1. A car ...", and not math choices "A) 3 B) 4", where no punctuation follows the number); or a line that is
# only "12 B".
KEYPAIR = re.compile(r"(?<![\d.])(\d{1,3})[ \t]*[.):\-][ \t]*\(?([A-K])\)?(?=[ \t]*(?:$|\d{1,3}[ \t]*[.):\-]|[,;|]))"
                     r"|^[ \t]*(\d{1,3})[ \t]+([A-K])[ \t]*$", re.M)
EXPL = re.compile(r"correct answer|choice \(?[a-k]\)? is (?:correct|incorrect|wrong|best)|\bexplanations?\b|"
                  r"the answer is|\banswer:|rationale|scoring guidelines?", re.I)
WORD = re.compile(r"[A-Za-z]{2,}")
FRQ_PART = re.compile(r"^\s*\(([a-h]|i{1,3}|iv)\)\s", re.M)               # (a) (b) (c) / (i) (ii) parts
FRQ_VERB = re.compile(r"\b(calculate|determine|justify|explain|derive|sketch|show that|find the|write an equation|"
                      r"on the axes|indicate|describe)\b", re.I)
SCORING = re.compile(r"\b[1-9]\s*points?\b|scoring guidelines?|\bpoint for\b|\bearns? (?:the|one|\d)", re.I)
EXAMS = {
    "SAT": re.compile(r"\b(?:P?SAT|PSAT/NMSQT)\b"), "ACT": re.compile(r"\bACT\b(?! (?:of|as|on|like)\b)"),
    "SSAT": re.compile(r"\bSSAT\b"), "ISEE": re.compile(r"\bISEE\b"), "HSPT": re.compile(r"\bHSPT\b"),
    "AP Calculus": re.compile(r"Calculus (?:AB|BC)\b"), "AP Physics": re.compile(r"AP Physics|Physics (?:1|2|B|C)\b"),
}
FAMILY = {"SAT": "SAT", "SAT Subject Test": "SAT", "ACT": "ACT", "SSAT": "SSAT", "ISEE": "ISEE", "HSPT": "HSPT",
          "AP Calculus AB": "AP Calculus", "AP Calculus BC": "AP Calculus", "AP Calculus (AB/BC)": "AP Calculus",
          "AP Physics 1": "AP Physics", "AP Physics 2/B": "AP Physics", "AP Physics C: Mechanics": "AP Physics",
          "AP Physics C: E&M": "AP Physics", "AP Physics C (Mech + E&M)": "AP Physics"}


def choice_sets(text):
    n, want, seen = 0, None, 0
    for m in LABEL.finditer(text):
        L = m.group(1)
        if L in ("A", "F"):
            want, seen = NEXT[L], 1
        elif want and L == want:
            seen += 1
            want = NEXT.get(L)
            if seen == 3:
                n += 1
    return n


def features(pages):
    f = Counter()
    for t in pages:
        f["pages"] += 1
        f["words"] += len(WORD.findall(t))
        f["choice_sets"] += choice_sets(t)
        f["items"] += len(ITEM.findall(t))
        f["key_pairs"] += len(KEYPAIR.findall(t))
        f["expl"] += len(EXPL.findall(t))
        f["frq_parts"] += len(FRQ_PART.findall(t))
        f["frq_verbs"] += len(FRQ_VERB.findall(t))
        sc = len(SCORING.findall(t))
        f["scoring"] += sc
        if sc >= 2 or re.search(r"scoring guidelines?", t[:300], re.I):
            f["sg_pages"] += 1                                     # a scoring-guideline / rubric page
        elif choice_sets(t) >= 1 or (len(FRQ_PART.findall(t)) >= 1 and FRQ_VERB.search(t)):
            f["q_pages"] += 1                                      # a page with questions on it
        kp = len(KEYPAIR.findall(t))
        if kp >= 10:
            f["key_dense_pages"] += 1
    return f


def text_class(f):
    if f["words"] < 50:
        return "little_text"
    p = f["pages"]
    # reading sections average ~1.3 questions per page (passages take space), so choice sets count from 0.4/page
    testy = (f["choice_sets"] >= 5 and f["choice_sets"] / p >= 0.4) or (f["items"] >= 5 and f["items"] / p >= 1.5) or \
            (f["frq_parts"] >= 3 and f["frq_parts"] / p >= 0.5 and f["frq_verbs"] >= 2)        # free response
    if f["sg_pages"] >= 1 and f["sg_pages"] / p >= 0.3:                       # scoring guidelines / rubrics
        return "test_with_key" if f["q_pages"] >= 1 else "key"
    keyy = (f["key_pairs"] >= 10 and f["key_pairs"] >= 1.5 * f["choice_sets"]) or \
           (f["expl"] / p >= 1.5 and f["choice_sets"] / p < 1)
    if testy and (f["key_dense_pages"] >= 1 or f["expl"] / p >= 0.5):
        return "test_with_key"
    if keyy:
        return "key"
    if testy:
        return "test"
    return "prose"
