"""Rule-based labels for catalog rows. Imported by build_catalog.py.

Exam/subject: path rules first (all of them), then text rules only if no path rule matched.
Rules that name private folders (people, personal projects) come from local_rules.py.
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import local_rules  # noqa: E402

I = re.I


def rx(p, flags=I):
    return re.compile(p, flags)


# Exam/subject rules on the PATH (lowercased, fullwidth slash normalized). Order = priority.
PATH_EXAM = [
    # folder-structure rules for the AP trees in this backup
    ("AP Physics 1", rx(r"(ap/physics|frqs 1 by 1/physics)/1/|ap\W*physics\W*1\b|physics 1【")),
    ("AP Physics C: Mechanics", rx(r"frqs 1 by 1/physics/m/|physics\s*c\W*mech")),
    ("AP Physics C: E&M", rx(r"frqs 1 by 1/physics/e/|physics\s*c\W*(e\s*&\s*m|e\s*and\s*m|elec)")),
    ("AP Physics C (Mech + E&M)", rx(r"ap/physics/c/|\bap\W*physics\W*c\b")),
    ("AP Physics 2/B", rx(r"(ap/physics|frqs 1 by 1/physics)/(2|b)/|ap\W*physics\W*(2|b)\b")),
    ("AP Calculus BC", rx(r"ap/calc/bc/|calc\w*\W*bc\b|\bbc\W*calc|power series")),
    ("AP Calculus AB", rx(r"ap/calc/ab/|calc\w*\W*ab\b|\bab\W*calc")),
    ("AP Calculus (AB/BC)", rx(r"ap/calc/|ap\W*calc")),
    ("Multivariable Calculus", rx(r"multivariable|multi-variable|calc(ulus)?\s*(iii|3)\b|vector calc")),
    ("HSPT", rx(r"\bhspt\b")),
    ("ISEE", rx(r"\bisee\b")),
    ("SSAT", rx(r"\bssat|pre-high")),
    # "physics cb" / "sat ... physics": SAT Subject Test Physics books and tests (judged sample 2026-11-14)
    ("SAT Subject Test", rx(r"\bsat\s*(ii|2)\b|sat2|sat subject|subject test|physics cb\b|\bsat[\w\s-]{0,15}physics")),
    ("ACT", rx(r"(^|[^a-z])act([^a-z]|$)|actpast|act belt")),
    ("SAT", rx(r"(^|[^a-z])(p?sat|dsat|cbx?)([^a-z]|\d|$)|satpast|new sat|old sat|digital sat|\bqas\b|"
               r"college board sat|sat question bank|\bbluebook\b|"
               r"^2022年/|mine/tests/")),   # 2022 SAT administrations (TestDaily scans); Mine's date-coded old SATs
    ("Vocabulary/Verbal", rx(r"vocab|wordly wise|word list|\bverbal\b")),
    ("Reading (general)", rx(r"readings?\b|reading activities|short stories|literature")),
    ("GRE/GMAT/TOEFL/other exam", rx(r"\b(gre|gmat|mcat|lsat|toefl|ielts)\b|gruber")),
    ("Other AP", rx(r"(^|/)ap\b|ap\W*(tests|frqs|exam)|advanced placement")),
    ("School Physics", rx(r"physics|\bphys\b|kinematics")),
    ("School Math", rx(r"algebra|geometry|pre-?calc|trig|calculus|\bmath\b|arithmetic|statistic")),
]

# TEXT rules (filename + leading text), case-sensitive for acronyms. Only used if no path rule hit.
TEXT_EXAM = [
    ("AP Physics C: E&M", rx(r"Physics C:? ?(Electricity|E\s?&\s?M)", 0)),
    ("AP Physics C: Mechanics", rx(r"Physics C:? ?Mechanics", 0)),
    ("AP Physics 1", rx(r"AP Physics 1\b", 0)),
    ("AP Calculus BC", rx(r"Calculus BC\b", 0)),
    ("AP Calculus AB", rx(r"Calculus AB\b", 0)),
    ("Multivariable Calculus", rx(r"[Mm]ultivariable|[Pp]artial derivatives?|[Dd]ouble integral|[Ll]ine integral", 0)),
    ("HSPT", rx(r"\bHSPT\b", 0)),
    ("ISEE", rx(r"\bISEE\b", 0)),
    ("SSAT", rx(r"\bSSAT\b", 0)),
    ("ACT", rx(r"\bACT\b(?! (of|as|on|like)\b)", 0)),
    ("SAT", rx(r"\b(P?SAT|PSAT/NMSQT)\b", 0)),
    ("School Physics", rx(r"[Pp]hysics|[Kk]inematics|[Nn]ewton's|[Mm]omentum|[Tt]orque|[Ff]ree.body", 0)),
    ("School Math", rx(r"[Aa]lgebra|[Gg]eometry|[Pp]recalculus|[Tt]rigonometr|[Dd]erivative|[Ii]ntegral|[Qq]uadratic", 0)),
    ("Other AP", rx(r"\bAP® |\bAP (Biology|Chemistry|Statistics|Psychology|English|US History|World|Gov|Macro|Micro)", 0)),
]

SECTION_RULES = [
    ("Math", rx(r"math|algebra|geometry|calc|quant|trig|\bno.?calc\b|precalc")),
    ("Science", rx(r"science|physics|\bphys\b|chem|\bbio")),
    ("Reading", rx(r"reading|\brc\b|passage")),
    ("Writing/Grammar", rx(r"writing|grammar|english|\bw&l\b|\brw\b|punctuation")),
    ("Essay", rx(r"essay")),
    ("Vocab/Verbal", rx(r"vocab|verbal|wordly wise|synonym|analog")),
]

# Answer keys are recognised ONLY from the file name or its immediate folder (never from text,
# where "Answer the following..." is common, and never from distant folders like "All Answer Keys").
KEY_NAME = rx(r"answer\s*keys?|answers?\b|[\s_\-(]keys?\b|^keys?\b|solutions?|\bsolns?\b|explanations?|"
              r"[\s_\-]ans\b|scoring guide|rubric|\bkey\b")
KEY_DIR = rx(r"^(?!.*\b(tests?|with)\b)(.*answer ?keys?.*|keys?|answers?|solutions?|ans|.*\bkeys?)$")
EMBED = rx(r"with (our )?(solutions|answers?|keys?|explanations)|tests? and answers?|and (analysis|answers?)|"
           r"answers? and explanations|fulltest|testbook|test book|actual test with key")

KIND_RULES = [
    ("Score report/Results", rx(r"score report|test result|results\b|score sheet")),
    ("Quiz", rx(r"quiz")),
    ("Practice test/Exam", rx(r"practice test|full.?length|\btest\s*\d|\bpt\s*\d|exam|\bform\b|\bfrqs?\b|past|"
                              r"real test|diagnostic|\btest\b")),
    ("Homework/Worksheet", rx(r"\bhw\b|homework|worksheet|problem set|\bpset|practice|drill|exercise|review|probs\b")),
    ("Lesson plan/Curriculum", rx(r"lesson|\blp\b|curriculum|syllab|course|unit plan|cover sheet")),
    ("Notes/Strategies", rx(r"notes|strateg|formula|tips|guide|cheat|summary|reference|index")),
    ("Book/Textbook", rx(r"\bbook\b|edition|textbook|chapter|barron|kaplan|princeton|mcgraw")),
]

UNRELATED = rx(
    r"bobiverse|autocad|beam-columns|floor-foundation|wall-draw|door-window|different levels and views|"
    r"dimension-unites|text-plot|user interface overview|keyboard shortcut|steel design|ence ?\d{3}|abet|"
    + local_rules.alternation("unrelated_personal")   # personal folders in the source account
)
# Student/personal: folders named for a student, results, college applications.
STUDENT = rx(
    r"students' work|student work|student information|test results?\b|'s test results|"
    r"(^|/)[^/]*?-+\s*(\d{1,2}(st|nd|rd|th)(\s*grade)?|12\+)\s*/|\d{9}|"
    r"early action|regular decision|college essay|college supplemental|college - |common app|"
    r"personal statement|personal essay|why (nyu|\w+)\.docx|brainstorm|selected homeworks|"
    + local_rules.alternation("student_folders", prefix=r"(^|/)")   # folders named for individual students
)
TARGETS = {"SAT", "ACT", "SSAT", "ISEE", "HSPT", "AP Calculus AB", "AP Calculus BC", "AP Calculus (AB/BC)",
           "Multivariable Calculus", "AP Physics 1", "AP Physics C: Mechanics", "AP Physics C: E&M",
           "AP Physics C (Mech + E&M)", "School Math", "School Physics", "Vocabulary/Verbal"}
MAYBE = {"Reading (general)", "Other AP", "AP Physics 2/B", "SAT Subject Test", "GRE/GMAT/TOEFL/other exam"}
SCRIPT_EXT = {"js", "vbe", "php", "inf", "rom", "tmp"}
MEDIA_EXT = {"m4a", "mp3", "wma", "mp4", "mov"}


def first(rules, s):
    for label, r in rules:
        if r.search(s):
            return label
    return ""


def strip_ext(n):
    while True:
        m = re.match(r"(.+)\.(pdf|docx?|xlsx?|pptx?|txt|rtf|jpe?g|png|heic|zip)$", n, I)
        if not m:
            return n
        n = m.group(1)


def kind_of(name, p_body, text):
    leaf = p_body.rsplit("/", 2)[-2] if p_body.count("/") >= 1 else ""
    if EMBED.search(name):
        return "Test with answer key"
    if KEY_NAME.search(strip_ext(name)) or KEY_DIR.match(leaf):
        return "Answer key/Solutions"
    return (first(KIND_RULES, name.lower()) or first(KIND_RULES, p_body) or
            first(KIND_RULES, (text or "")[:300].lower()))


def classify(path, ext, text):
    p = path.replace("／", "/").lower()
    # drop the collection prefix so "MyDrive"/"SharedWithMe" never matches anything
    p_body = p.split("/", 1)[1] if "/" in p else p
    name = path.rsplit("/", 1)[-1]
    head = name + " " + (text or "")[:800]
    exam = first(PATH_EXAM, p_body) or first(TEXT_EXAM, head)
    section = first(SECTION_RULES, p_body) or first(SECTION_RULES, (text or "")[:400])
    kind = kind_of(name, p_body, text)
    if p.startswith("sharedwithme/mine/") and p_body.count("/") == 1 and ext in ("js", "php", "txt"):
        rel, kind = "Maybe", "Mine app data/code (read as text only)"
    elif ext in SCRIPT_EXT:
        rel, kind = "Unrelated", "Program/script file (don't open)"
    elif UNRELATED.search(p_body):
        rel = "Unrelated"
    elif STUDENT.search(p_body) or re.search(r"supplemental", name, I):
        rel = "Student/personal"
    elif exam in TARGETS:
        rel = "Target"
    elif exam in MAYBE or ext in MEDIA_EXT:
        rel = "Maybe"
    elif p.startswith("sharedwithme/") and p_body.count("/") == 0:
        rel = "Student/personal (likely)"
    else:
        rel = "Unknown"
    return exam, section, kind, rel
