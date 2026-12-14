"""Build Tutoring Library/library.db from the backup, catalog, College Board exports and Mine data.

Usage (from the project root, with a Python that has openpyxl):
    python -I _build/scripts/build_db.py <project_root>

Read-only on all source files. Writes a fresh library.db (refuses to overwrite unless --force).
Steps: runs/sources -> taxonomies -> documents/files (+ test/key pairing) -> College Board questions
       -> Mine questions/assets/assessments -> issues -> validation report.
"""
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections import Counter, defaultdict

from openpyxl import load_workbook

ROOT = os.path.abspath(sys.argv[1])
FORCE = "--force" in sys.argv
LIB = os.path.join(ROOT, "Tutoring Library")
DB_PATH = os.path.join(LIB, "library.db")
DATA = os.path.join(ROOT, "_build", "data")
SCRIPTS = os.path.join(ROOT, "_build", "scripts")
XIMG = os.path.join(ROOT, "SharedWithMe", "mine", "ximages")
NOW = dt.datetime.now().replace(microsecond=0).isoformat()
TODAY = NOW[:10]
sys.path.insert(0, SCRIPTS)
import local_rules  # noqa: E402  (private source names, excluded publishers, origin flags)
ACCOUNT = local_rules.get("source_account", "source account")
EXCLUDED_PUBLISHERS = local_rules.get("excluded_publishers", [])


def md5_file(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def mdate(p):
    return dt.date.fromtimestamp(os.path.getmtime(p)).isoformat()


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


import html as _html


def clean_text(s):
    """Undo JavaScript string escapes and HTML entities; <br> -> newline."""
    s = re.sub(r"\\(['\"\\/])", r"\1", s or "")
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    return _html.unescape(s).strip()


def answer_key(a):
    """Normalised form for comparing answers: case/space-insensitive, U == union, 3.0 == 3."""
    a = clean_text(a).lower().replace("∪", "u")
    a = re.sub(r"\s+", "", a)
    a = re.sub(r"(?<=\d)\.0+(?!\d)", "", a)
    return a


def natkey(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


if os.path.exists(DB_PATH) and not FORCE:
    sys.exit(f"{DB_PATH} exists; pass --force to rebuild")
DB_BUILD = DB_PATH + ".building"      # built aside and swapped in at the end, so a failed build keeps the old db
if os.path.exists(DB_BUILD):
    os.remove(DB_BUILD)
db = sqlite3.connect(DB_BUILD)
db.execute("PRAGMA foreign_keys = ON")
db.executescript(open(os.path.join(LIB, "schema.sql"), encoding="utf-8").read())
X = db.execute
XM = db.executemany
stats = Counter()

# ------------------------------------------------------------------ runs & sources
RUNS = {
    "rules-catalog-v1": ("rule", "Catalog labels (relevance/exam/section/kind) from keyword rules + reviewed overrides", "classify.py/build_catalog.py"),
    "rules-pairing-v1": ("rule", "Test <-> answer-key pairing by normalized file name and folder relation", "build_db.py"),
    "import-cbqb-2026-11-12": ("import", "College Board Educator Question Bank, full manual PDF export of 2026-11-12 (3,770 SAT questions)", "parse_cbqb.py"),
    "import-cbqb-backup": ("import", "Older College Board question-bank PDF exports found in the Drive backup (dates = file modified dates, approximate)", "parse_cbqb.py"),
    "manual-2026-11-12": ("manual", "Values read by eye from rendered pages", None),
    "import-mine-combined": ("import", "Mine app question data SharedWithMe/mine/combined.js", "build_db.py"),
    "import-mine-index": ("import", "Mine Index.xlsx (older index spreadsheet)", "build_db.py"),
    "import-mine-images": ("import", "Scan of SharedWithMe/mine/ximages image files", "build_db.py"),
    "import-mine-userjs": ("import", "Mine app edit/upload log SharedWithMe/mine/user.js (secondary; history only where combined.js has the question)", "build_db.py"),
    "build-db": ("build", "build_db.py full build", "build_db.py"),
}
for rid, (kind, desc, tool) in RUNS.items():
    X("INSERT INTO runs (run_id,kind,description,tool,started_at) VALUES (?,?,?,?,?)", (rid, kind, desc, tool, NOW))
SOURCES = [
    ("gdrive-mydrive", f"Google Drive backup: My Drive ({ACCOUNT})", "2026-11-12", None),
    ("gdrive-shared", f"Google Drive backup: Shared with me ({ACCOUNT})", "2026-11-12", None),
    ("cb-eqb", "College Board SAT Suite Educator Question Bank exports", "2026-11-12",
     "College Board copyright; own instructional use only"),
    ("mine", "Mine question bank (owner's app data, images and index)", "2026-11-12", None),
]
XM("INSERT INTO sources (source_id,name,acquired_at,default_rights) VALUES (?,?,?,?)", SOURCES)

# ------------------------------------------------------------------ taxonomies
cb_new = [json.loads(l) for l in open(os.path.join(DATA, "cb_question_bank_2026-11-12.jsonl"), encoding="utf-8")]
X("INSERT INTO taxonomies (taxonomy_id,name,exam,edition,version,controlled,source_url,notes) VALUES (?,?,?,?,?,?,?,?)",
  ("cb-dsat-2024", "College Board Digital SAT: tests, domains, skills, difficulty", "SAT", "Digital (2024+)", "as exported 2026-11-12", 1,
   "https://satsuiteeducatorquestionbank.collegeboard.org/", "Terms taken from the question-bank exports themselves"))
TERM = {}


def term(tax, level, label, parent=None):
    tid = f"{tax}:{level}:{slug(label)}"
    if tid not in TERM:
        X("INSERT INTO taxonomy_terms VALUES (?,?,?,?,?)", (tid, tax, level, label, parent))
        TERM[tid] = label
    return tid


for r in cb_new:
    t = term("cb-dsat-2024", "test", r["test"])
    d = term("cb-dsat-2024", "domain", r["domain"], t)
    term("cb-dsat-2024", "skill", r["skill"], d)
for lvl in ("Easy", "Medium", "Hard"):
    term("cb-dsat-2024", "difficulty", lvl)
CB_SKILLS = {r["skill"] for r in cb_new}
CB_DOMAINS = {r["domain"] for r in cb_new}

cat_js = open(os.path.join(ROOT, "SharedWithMe", "mine", "categories.js"), encoding="utf-8", errors="replace").read()
MINE_CATS = re.findall(r'"([^"]+)"', cat_js[cat_js.index("["):])
X("INSERT INTO taxonomies (taxonomy_id,name,version,controlled,notes) VALUES (?,?,?,?,?)",
  ("mine-owner", "Mine owner's tag vocabulary (categories.js) + free-text tags", "2020-01-13", 1,
   "Terms = categories.js list. Tags outside the list are stored as free-text owner_tag with term_id NULL."))
for c in MINE_CATS:
    term("mine-owner", "topic", c)
for lvl in ("easy", "medium", "hard"):
    term("mine-owner", "difficulty", lvl)
stats["taxonomy_terms"] = len(TERM)

# ------------------------------------------------------------------ documents & files from the catalog
extract = {}
for l in open(os.path.join(DATA, "extract.jsonl"), encoding="utf-8"):
    r = json.loads(l)
    extract[r["path"]] = r

ws = load_workbook(os.path.join(ROOT, "Tutoring Catalog.xlsx"), read_only=True)["Catalog"]
cat_rows = []
for r in ws.iter_rows(min_row=2, values_only=True):
    rel, exam, section, kind, name, folder, coll, ext = r[:8]
    if name == "ximages (whole folder)" or rel == "Unrelated":
        continue
    top = "MyDrive" if coll == "My Drive" else "SharedWithMe"
    folder = "" if folder == "(top level)" else folder
    path = "/".join(p for p in (top, folder, name) if p)
    if not os.path.isfile(os.path.join(ROOT, path)):
        stats["catalog_rows_missing_on_disk"] += 1
        continue
    e = extract.get(path)
    if e is None:
        e = {"md5": md5_file(os.path.join(ROOT, path)), "size": os.path.getsize(os.path.join(ROOT, path)),
             "pages": None, "text": "", "mtime": os.path.getmtime(os.path.join(ROOT, path))}
    cat_rows.append(dict(path=path, top=top, folder=folder, name=name, ext=(ext or "").lower(), rel=rel,
                         exam=exam or None, section=section or None, kind=kind or "", md5=e["md5"], size=e["size"],
                         pages=e.get("pages"), text=e.get("text") or "", mtime=e.get("mtime"), extra=r[12]))

KIND_MAP = {"Practice test/Exam": "practice_test", "Answer key/Solutions": "answer_key", "Quiz": "quiz",
            "Homework/Worksheet": "worksheet", "Notes/Strategies": "notes", "Book/Textbook": "book",
            "Lesson plan/Curriculum": "lesson_plan", "Test with answer key": "practice_test",
            "Score report/Results": "other", "Mine app data/code (read as text only)": "reference"}


def edition_of(exam, s):
    s = s.lower()
    if exam == "SAT":
        if re.search(r"digital|dsat|bluebook|\b202[4-9]\b|question bank", s): return "Digital (2024+)"
        if re.search(r"old sat|oldsat|\b(200\d|201[0-5])\b|sat 8 tests|mine/tests/", s): return "Legacy (pre-2016)"
        if re.search(r"new sat|nsat|\b(201[6-9]|202[0-3])\b|\bcbx?\s?\d|college board 2016", s): return "Paper (2016–2023)"
    if exam == "ACT":
        if re.search(r"enhanced|\b202[5-9]\b", s): return "Enhanced (2025+)"
        if re.search(r"\b(19|20)[0-2]\d\b|\d{2}(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b", s): return "Classic"
    m = re.search(r"\b(ssat|isee)[- ]?(ul|ml|ll|upper|middle|lower)", s)
    if exam in ("SSAT", "ISEE") and m:
        return {"ul": "Upper Level", "ml": "Middle Level", "ll": "Lower Level"}.get(m.group(2)[:2], m.group(2).title() + " Level")
    return None


def publisher_of(s):
    s = s.lower()
    for pat, pub in [(r"college ?board|collegeboard|\bcbx?\s?-?\d|\bqas\b|bluebook|sat suite|ap tests \| \(college board\)", "College Board"),
                     (r"actpast|real act|official act|act prep guide", "ACT"),
                     *[(e["pattern"], e["name"]) for e in EXCLUDED_PUBLISHERS],
                     (r"\btpt\b", "Teachers Pay Teachers"), (r"kaplan", "Kaplan"), (r"princeton", "The Princeton Review"),
                     (r"barron", "Barron's"), (r"mcgraw", "McGraw-Hill"), (r"ivy ?global|\bivy\d", "Ivy Global")]:
        if re.search(pat, s):
            return pub
    return None


def rights_of(pub):
    if pub in (None,):
        return None
    for e in EXCLUDED_PUBLISHERS:
        if pub == e["name"]:
            return e["rights"]
    if pub == "Teachers Pay Teachers":
        return "TpT purchase license; own use only"
    return f"{pub} copyright; own instructional use only"


# ---- pairing (keys -> tests) on unique files
KEYW = r"answer\s*keys?|answers?|keys?|solutions?|solns?|explanations?|explained|\bans\b|scoring guide|rubric|with|and analysis"
NOISE = r"copy of|\(\d+\)|\bv\d+(\.\d+)?\b|\bfinal\b|\bupdated\b|\bversion\b|\bdraft\b|\bpractice\b|\btest\s*book\b|\btestbook\b"
KEY_DIR = re.compile(r"^(?!.*\b(tests?|with)\b)(.*answer ?keys?.*|keys?|answers?|solutions?|ans|.*\bkeys?)$", re.I)


def strip_ext(n):
    while True:
        m = re.match(r"(.+)\.(pdf|docx?|xlsx?|pptx?|txt|rtf|jpe?g|png|heic|zip)$", n, re.I)
        if not m:
            return n
        n = m.group(1)


def norm(n):
    s = strip_ext(n).lower().replace("_", " ").replace("-", " ")
    s = re.sub(KEYW, " ", s)
    s = re.sub(NOISE, " ", s)
    return " ".join(re.sub(r"[^\w#.]+", " ", s).split())


def toks(s):
    return {t for t in s.split() if not t.isdigit() and len(t) > 1}


uniq = [c for c in cat_rows if c["extra"] == "No"]
for c in uniq:
    c["dir"] = "/".join(p for p in (c["top"], c["folder"]) if p)
keys = [c for c in uniq if c["kind"] == "Answer key/Solutions"]
docs = [c for c in uniq if c["kind"] != "Answer key/Solutions"]
stem_idx, num_idx = defaultdict(list), defaultdict(list)
for d in docs:
    st = norm(d["name"]); stem_idx[st].append(d); num_idx[tuple(re.findall(r"\d+", st))].append(d)


def relation(k, d):
    kd, dd = k["dir"], d["dir"]
    if kd == dd: return (1, "high", "same folder")
    if kd.rsplit("/", 1)[0] == dd and KEY_DIR.match(kd.rsplit("/", 1)[-1]): return (2, "high", "key subfolder")
    kp, dp = kd.split("/"), dd.split("/")
    common = 0
    for a, b in zip(kp, dp):
        if a != b: break
        common += 1
    if common >= 2 and max(len(kp), len(dp)) - common <= 2: return (3, "medium", "nearby folders")
    return (5, "low", "different trees")


pair_of = {}          # key path -> (test row, confidence, how)
for k in keys:
    st = norm(k["name"]); kn = tuple(re.findall(r"\d+", st)); kt = toks(st)
    cands = list(stem_idx.get(st, [])) if st else []
    if not kt:
        cands = [d for d in cands if d["dir"] in (k["dir"], k["dir"].rsplit("/", 1)[0])]
        if not cands and kn:
            cands = [d for d in docs if d["dir"] == k["dir"] and set(kn) <= set(re.findall(r"\d+", d["name"]))]
    elif not cands:
        cands = [d for d in num_idx.get(kn, []) if toks(norm(d["name"])) and
                 len(kt & toks(norm(d["name"]))) / len(kt | toks(norm(d["name"]))) >= 0.8]
    if cands:
        best = min(cands, key=lambda d: relation(k, d)[0])
        pair_of[k["path"]] = (best, *relation(k, best)[1:])

# ---- write documents / files / locations
doc_of_md5 = {}
path_md5 = {}
issues = []
for c in sorted(uniq, key=lambda c: c["kind"] == "Answer key/Solutions"):   # tests first, keys attach after
    path_md5[c["path"]] = c["md5"]
    is_key = c["kind"] == "Answer key/Solutions"
    pr = pair_of.get(c["path"]) if is_key else None
    if pr and pr[1] in ("high", "medium") and pr[0]["md5"] in doc_of_md5:
        did = doc_of_md5[pr[0]["md5"]]
        part, conf = "key", pr[1]
        X("UPDATE files SET part='test' WHERE file_id=? AND part='main'", (pr[0]["md5"],))
        stats[f"pairs_{pr[1]}"] += 1
    else:
        did = "doc_" + c["md5"][:12]
        part = "test_with_key" if c["kind"] == "Test with answer key" else ("key" if is_key else "main")
        conf = None
        s = c["path"]
        pub = publisher_of(s)
        X("""INSERT OR IGNORE INTO documents (document_id,title,kind,exam,edition,subject,publisher,form_code,relevance,rights,
             source_id,labels_run_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
          (did, strip_ext(c["name"]), "answer_key" if is_key else KIND_MAP.get(c["kind"], "other"), c["exam"],
           edition_of(c["exam"], s), c["section"], pub,
           (re.search(r"\b(cbx?\s?-?\d+|dcb\d+|it\s?#?\d+)", s, re.I) or [None])[0], c["rel"].lower(), rights_of(pub),
           "gdrive-mydrive" if c["top"] == "MyDrive" else "gdrive-shared", "rules-catalog-v1"))
        if is_key:
            reason = ("matched only across distant folders: " + pr[0]["path"]) if pr else "no matching test found by name"
            issues.append(("document", did, "answer key without a linked test", reason, "rules-pairing-v1"))
    doc_of_md5.setdefault(c["md5"], did)
    X("""INSERT OR IGNORE INTO files (file_id,document_id,part,format,bytes,pages,has_text,text_excerpt,pairing_run_id,pairing_confidence)
         VALUES (?,?,?,?,?,?,?,?,?,?)""",
      (c["md5"], did, part, c["ext"] or "none", c["size"], c["pages"] if isinstance(c["pages"], int) else None,
       1 if c["text"] and not c["text"].startswith("[extraction error") else 0, c["text"][:1500] or None,
       "rules-pairing-v1" if conf else None, conf))
for c in cat_rows:
    path_md5[c["path"]] = c["md5"]
    X("INSERT OR IGNORE INTO file_locations VALUES (?,?,?,?)", (c["md5"], "backup", c["path"], 1 if c["extra"] == "No" else 0))
stats["documents_from_catalog"] = X("SELECT COUNT(*) FROM documents").fetchone()[0]

# ---- origin flags (user decision 2026-11-13): document groups kept but marked "origin unknown".
#      Patterns come from local_rules.py; a flag may also list exact paths in a _build/data file.
def _path_list(name):
    p = os.path.join(DATA, name) if name else ""
    return {l.strip() for l in open(p, encoding="utf-8")} if p and os.path.exists(p) else set()


ORIGIN_FLAGS = [(f["pattern"], f["issue"], f.get("note"), _path_list(f.get("path_list")))
                for f in local_rules.get("origin_flags", [])]
flagged = set()
for did, path in X("""SELECT DISTINCT f.document_id, l.path FROM files f JOIN file_locations l ON l.file_id=f.file_id
                      WHERE f.document_id IS NOT NULL""").fetchall():
    for rx_, issue, note, listed in ORIGIN_FLAGS:
        if (did, issue) not in flagged and (re.search(rx_, path.lower()) or path in listed):
            flagged.add((did, issue))
            issues.append(("document", did, issue, path, "build-db"))
            X("UPDATE documents SET notes = COALESCE(notes || '; ', '') || ? WHERE document_id=?", (issue, did))
stats["documents_origin_flagged"] = len(flagged)

# ------------------------------------------------------------------ College Board questions
def add_doc_file(path, title, kind, exam, edition, publisher, rights, source, part="main"):
    full = os.path.join(ROOT, path)
    m = path_md5.get(path) or md5_file(full)
    path_md5[path] = m
    did = doc_of_md5.get(m) or "doc_" + m[:12]
    X("""INSERT OR IGNORE INTO documents (document_id,title,kind,exam,edition,publisher,relevance,rights,source_id,labels_run_id)
         VALUES (?,?,?,?,?,?,?,?,?,?)""", (did, title, kind, exam, edition, publisher, "target", rights, source, "build-db"))
    X("""INSERT OR IGNORE INTO files (file_id,document_id,part,format,bytes,pages,has_text) VALUES (?,?,?,?,?,?,?)""",
      (m, did, part, path.rsplit(".", 1)[-1].lower(), os.path.getsize(full), None, 1))
    X("INSERT OR IGNORE INTO file_locations VALUES (?,?,?,?)", (m, "backup", path, 1))
    doc_of_md5.setdefault(m, did)
    return m, did


CB_RIGHTS = "College Board copyright; own instructional use only"
old_out = os.path.join(DATA, "cbqb-backup-exports.jsonl")
old_pdfs = sorted(c["path"] for c in cat_rows if re.search(r"question bank", c["name"], re.I) and c["ext"] == "pdf")
subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "parse_cbqb.py"), old_out] +
               [os.path.join(ROOT, p) for p in old_pdfs], check=True, capture_output=True)
cb_old = [json.loads(l) for l in open(old_out, encoding="utf-8")]
canon_skill = sorted(CB_SKILLS, key=len, reverse=True)


def canon(s):
    return next((c for c in canon_skill if s and s.lower().startswith(c.lower())), None)


new_ids = {r["qid"] for r in cb_new}
first_seen = {}
for r in cb_old:
    r["file"] = os.path.relpath(r["file"], ROOT) if os.path.isabs(r["file"]) else r["file"]
    r["date"] = mdate(os.path.join(ROOT, r["file"]))
    first_seen[r["qid"]] = min(first_seen.get(r["qid"], "9999"), r["date"])


def ans_format(a):
    return "mc4" if re.fullmatch(r"[A-D]", a or "") else ("numeric" if a else "unknown")


def add_cb_question(r, status, last_seen):
    q = "cb:" + r["qid"]
    X("""INSERT INTO questions (question_id,bank,external_id,exam,edition,test_section,answer_format,calculator,status,rights,
         source_id,first_seen,last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
      (q, "cb_eqb", r["qid"], "SAT", "Digital (2024+)", r["test"], ans_format(r["answer"]),
       "allowed" if r["test"] == "Math" else "not_allowed", status, CB_RIGHTS, "cb-eqb",
       min(first_seen.get(r["qid"], "9999"), last_seen), last_seen))
    return q


exports = defaultdict(list)
issues_resolved = []
for r in cb_new:
    f, did = add_doc_file(r["file"], strip_ext(os.path.basename(r["file"])), "question_bank_export", "SAT", "Digital (2024+)",
                          "College Board", CB_RIGHTS, "cb-eqb", part="test_with_key")
    q = add_cb_question(r, "active", "2026-11-12")
    X("INSERT INTO question_sightings VALUES (?,?,?,?,?,?)", (q, "import-cbqb-2026-11-12", "2026-11-12", f, r["page_start"], r["page_end"]))
    run = "manual-2026-11-12" if r["answer_source"] == "manual_visual_check" else "import-cbqb-2026-11-12"
    acc = [a.strip() for a in re.split(r",\s*(?:or\s+)?|\s+or\s+", r["answer"])] if r["answer_source"] in ("rationale_text_multiple", "manual_visual_check") else None
    X("INSERT INTO answers (question_id,answer,accepted,how,run_id) VALUES (?,?,?,?,?)",
      (q, r["answer"], json.dumps(acc) if acc else None, r["answer_source"], run))
    X("INSERT INTO question_content (question_id,format,stem,choices,rationale,run_id,verification) VALUES (?,?,?,?,?,?,?)",
      (q, "pdf_text_lossy", r.get("stem") or r["stem_text_lossy"] or None,
       json.dumps(r["choices"], ensure_ascii=False) if r.get("choices") else None, r.get("rationale"),
       "manual-2026-11-12" if r.get("choices_source") == "manual_visual_check" else "import-cbqb-2026-11-12", "unverified"))
    if r.get("choices") and any(not v for v in r["choices"].values()):
        stats["cb_choice_sets_with_blank_math_choices"] += 1
    rl = r.get("choice_letter_in_rationale")
    if rl and re.fullmatch("[A-D]", r["answer"] or "") and rl != r["answer"]:
        issues_resolved.append(("question", q, "College Board explanation names a different choice than the answer line",
            f"answer line {r['answer']}, explanation says Choice {rl}", "manual-2026-11-12",
            f"Solved by hand 2026-11-12: answer line ({r['answer']}) is correct; the explanation's letter is a College Board typo."))
    if r.get("choices_source") == "manual_visual_check":
        issues_resolved.append(("question", q, "College Board export rendered the choices incorrectly",
            "choice D printed as a sub-bullet of C, no 'D.' label", "manual-2026-11-12",
            "Choices A-D copied by eye from the page."))
    for tt, val, lvl in (("domain", r["domain"], "domain"), ("skill", r["skill"], "skill"), ("difficulty", r["difficulty"], "difficulty")):
        X("INSERT INTO tags (entity_type,entity_id,tag_type,term_id,value,observed_at,run_id) VALUES ('question',?,?,?,?,?,?)",
          (q, tt, f"cb-dsat-2024:{lvl}:{slug(val)}", val, "2026-11-12", "import-cbqb-2026-11-12"))
    exports[did].append(q)
    stats["cb_questions_latest"] += 1

seen_old = set()
for r in sorted(cb_old, key=lambda r: r["date"]):
    q = "cb:" + r["qid"]
    if r["qid"] not in new_ids and q not in seen_old:
        if not r["test"]:
            stats["cb_old_only_unparsed_header"] += 1
        add_cb_question(r, "not_in_latest_export", r["date"])
        if r["answer"]:
            X("INSERT INTO answers (question_id,answer,how,run_id) VALUES (?,?,?,?)", (q, r["answer"], r["answer_source"], "import-cbqb-backup"))
        stats["cb_questions_only_in_old_exports"] += 1
    f = path_md5.get(r["file"])
    if q not in seen_old:
        X("INSERT OR IGNORE INTO question_sightings VALUES (?,?,?,?,?,?)", (q, "import-cbqb-backup", r["date"], f, r["page_start"], r["page_end"]))
        if r["difficulty"]:
            X("INSERT INTO tags (entity_type,entity_id,tag_type,term_id,value,observed_at,run_id) VALUES ('question',?,?,?,?,?,?)",
              (q, "difficulty", f"cb-dsat-2024:difficulty:{slug(r['difficulty'])}", r["difficulty"], r["date"], "import-cbqb-backup"))
        sk = canon(r["skill"])
        if r["qid"] not in new_ids and sk:
            X("INSERT INTO tags (entity_type,entity_id,tag_type,term_id,value,observed_at,run_id) VALUES ('question',?,?,?,?,?,?)",
              (q, "skill", f"cb-dsat-2024:skill:{slug(sk)}", sk, r["date"], "import-cbqb-backup"))
        if r["qid"] not in new_ids and r["domain"] in CB_DOMAINS:
            X("INSERT INTO tags (entity_type,entity_id,tag_type,term_id,value,observed_at,run_id) VALUES ('question',?,?,?,?,?,?)",
              (q, "domain", f"cb-dsat-2024:domain:{slug(r['domain'])}", r["domain"], r["date"], "import-cbqb-backup"))
    seen_old.add(q)

for did, qs in exports.items():
    aid = "asm_" + did
    title = X("SELECT title FROM documents WHERE document_id=?", (did,)).fetchone()[0]
    X("INSERT INTO assessments (assessment_id,kind,title,document_id,exam,edition,run_id) VALUES (?,?,?,?,?,?,?)",
      (aid, "export", title, did, "SAT", "Digital (2024+)", "import-cbqb-2026-11-12"))
    XM("INSERT INTO assessment_items VALUES (?,?,?,?)", [(aid, i + 1, q, None) for i, q in enumerate(qs)])

# ------------------------------------------------------------------ Mine
folders = {d.lower(): d for d in os.listdir(XIMG) if os.path.isdir(os.path.join(XIMG, d))}


def canon_path(p):
    p = p.strip().strip("/")
    top, _, rest = p.partition("/")
    return f"{folders.get(top.lower(), top)}/{rest}" if rest else p


def mine_exam(path):
    top, _, rest = path.partition("/")
    sub = rest.split("/")[0]
    T = top.upper()
    if T == "PHYSICS":
        for pre, ex in (("AP-one", "AP Physics 1"), ("APmech", "AP Physics C: Mechanics"), ("APem", "AP Physics C: E&M"),
                        ("AP-two", "AP Physics 2"), ("APphysB", "AP Physics B"), ("IBSL", "IB Physics SL")):
            if sub.startswith(pre): return ex, None, "Physics"
        return "SAT Subject Test", "Physics", "Physics"
    if T == "APCALC":
        return ("AP Calculus BC" if sub.startswith("BC") else "AP Calculus AB" if re.match(r"AB\d|AB$", sub) or sub.startswith("AB0") and not sub.startswith("ABC") else "AP Calculus (AB/BC)"), None, "Calculus"
    if T in ("CHEM", "BIO"):
        subj = "Chemistry" if T == "CHEM" else "Biology"
        return (f"AP {subj}", None, subj) if sub.startswith("AP") else ("SAT Subject Test", subj, subj)
    return {"SAT": ("SAT", "Paper (2016–2023)", "Math"), "SATWR": ("SAT", None, "Writing and Language"),
            "OLDSAT": ("SAT", "Legacy (pre-2016)", None), "DSATM": ("SAT", "Digital (2024+)", "Math"),
            "DSATV": ("SAT", "Digital (2024+)", "Reading and Writing"), "ACT": ("ACT", "Classic", "Math"),
            "ACTE": ("ACT", "Classic", "English"), "M1": ("SAT Subject Test", "Math Level 1", "Math"),
            "M2": ("SAT Subject Test", "Math Level 2", "Math"), "STAT": ("AP Statistics", None, "Statistics"),
            "ECON": ("AP Microeconomics" if "micro" in sub.lower() else "AP Macroeconomics", None, "Economics"),
            "GRE": ("GRE", None, None), "AMC8": ("AMC 8", None, "Math"), "AMC12": ("AMC 12", None, "Math"),
            "OTHER": ("Other", None, None)}.get(T, ("Other", None, None))


FIVE_CHOICE_FORMS = set()


def mine_format(path, ans):
    a = (ans or "").strip().upper()
    if not a: return "unknown"
    if "\n" in a or re.match(r"\(?A[):]", a): return "multi_part"
    if re.fullmatch(r"[-\d./, ]+", a): return "numeric"
    if re.fullmatch(r"[A-K]", a):
        return "mc5" if "/".join(path.split("/")[:2]).lower() in FIVE_CHOICE_FORMS else "mc4"
    return "free_response"


# image files
X("""INSERT INTO documents (document_id,title,kind,relevance,source_id,labels_run_id,notes) VALUES
     ('doc_mine_bank','Mine question bank (question images)','question_bank','target','mine','build-db',
      'Images under SharedWithMe/mine/ximages; one file per question image')""")
img_md5 = {}
img_rows, loc_rows = [], []
for root, dirs, fs in os.walk(XIMG):
    for fn in fs:
        if fn == ".DS_Store":
            continue
        full = os.path.join(root, fn)
        rel = os.path.relpath(full, ROOT)
        m = md5_file(full)
        ext = fn.rsplit(".", 1)[-1].lower() if "." in fn else "none"
        if ext in ("png", "jpg", "jpeg"):
            k_ = os.path.relpath(full, XIMG)[: -(len(ext) + 1)]
            img_md5[k_.lower()] = (m, rel, k_)
        img_rows.append((m, "doc_mine_bank", "image" if ext in ("png", "jpg", "jpeg") else "other", ext, os.path.getsize(full)))
        loc_rows.append((m, "backup", rel, 1))
XM("INSERT OR IGNORE INTO files (file_id,document_id,part,format,bytes) VALUES (?,?,?,?,?)", img_rows)
XM("INSERT OR IGNORE INTO file_locations VALUES (?,?,?,?)", loc_rows)
stats["mine_image_files"] = len(img_md5)

STR = re.compile(r'"((?:[^"\\]|\\.)*)"', re.S)
comb_src = open(os.path.join(ROOT, "SharedWithMe", "mine", "combined.js"), encoding="utf-8", errors="replace").read()
combined = {}
for m_ in STR.finditer(comb_src[comb_src.index("["):]):
    parts = m_.group(1).split("_")
    if len(parts) < 3:
        continue
    a, p, text, tags = clean_text(parts[0]), canon_path(parts[1]), clean_text("_".join(parts[2:-1])), clean_text(parts[-1])
    combined[p.lower()] = (p, a, text, tags)
X("UPDATE runs SET notes=? WHERE run_id='import-mine-combined'", (f"combined.js modified {mdate(os.path.join(ROOT,'SharedWithMe','mine','combined.js'))}",))

wb = load_workbook(os.path.join(ROOT, "MyDrive", "Tutor Stuff", "Mine", "Mine Index.xlsx"), read_only=True, data_only=True)
index = {}
for t in wb.sheetnames:
    if t == "OCR":
        continue
    for i, row in enumerate(wb[t].iter_rows(values_only=True), 1):
        if len(row) < 2 or not row[1]:
            continue
        if t == "DSATV":   # text-only rows: column B is the question text itself
            p, text, tags = f"DSATV/row{i:04d}", str(row[1]), ""
        else:
            pid = str(row[1]).strip().strip("/")
            p = canon_path(pid) if pid.split("/")[0].lower() in folders or pid.startswith(("DSATM", "DSATV")) else canon_path(f"{t}/{pid}")
            text, tags = str(row[2] or ""), str(row[3] or "") if len(row) > 3 else ""
        index[p.lower()] = (p, clean_text(str(row[0] or "")), clean_text(text), clean_text(tags))
X("UPDATE runs SET notes=? WHERE run_id='import-mine-index'", (f"Mine Index.xlsx modified {mdate(os.path.join(ROOT,'MyDrive','Tutor Stuff','Mine','Mine Index.xlsx'))}",))

cat_set = set(MINE_CATS)
for src_ in (combined, index):
    for k_, (p_, a_, _, _) in src_.items():
        if a_.strip().upper() in ("E", "K"):
            FIVE_CHOICE_FORMS.add("/".join(p_.split("/")[:2]).lower())
all_keys = sorted(set(combined) | set(index), key=natkey)
q_rows, a_rows, c_rows, t_rows, asset_rows = [], [], [], [], []
by_parent = defaultdict(list)
for k in all_keys:
    src = combined.get(k) or index.get(k)
    p = img_md5[k][2] if k in img_md5 else src[0]     # IDs follow the on-disk spelling when an image exists
    top = p.split("/")[0]
    exam, edition, section = mine_exam(p)
    qid = "mine:" + p
    cm, ix = combined.get(k), index.get(k)
    ans = (cm or ix)[1]
    img = img_md5.get(k)
    q_rows.append((qid, "mine", p, exam, edition, section, mine_format(p, ans), "active", "mine",
                   None if img else "no image in backup"))
    if cm and cm[1]:
        a_rows.append((qid, cm[1], "owner_app_data", "import-mine-combined", 1))
    if ix and ix[1]:
        a_rows.append((qid, ix[1], "owner_index", "import-mine-index", 0 if (cm and cm[1]) else 1))
        if cm and cm[1] and answer_key(cm[1]) != answer_key(ix[1]):
            issues.append(("question", qid, "Mine answer differs between combined.js and Mine Index.xlsx",
                           f"combined.js: {cm[1]} | index: {ix[1]} (combined.js is current)", "import-mine-index"))
    text_src = cm if cm and cm[2].strip() else ix
    if text_src and text_src[2].strip():
        c_rows.append((qid, "owner_ocr" if text_src is cm else "index_text", text_src[2].strip(),
                       "import-mine-combined" if text_src is cm else "import-mine-index", "unverified", 1))
    tag_src, tag_run = (cm, "import-mine-combined") if cm else (ix, "import-mine-index")
    for tok in dict.fromkeys(tag_src[3].split()):
        if tok in ("easy", "medium", "hard"):
            t_rows.append(("question", qid, "difficulty", f"mine-owner:difficulty:{tok}", tok, tag_run))
        else:
            t_rows.append(("question", qid, "owner_tag", f"mine-owner:topic:{slug(tok)}" if tok in cat_set and
                           f"mine-owner:topic:{slug(tok)}" in TERM else None, tok, tag_run))
    if img:
        asset_rows.append(("asset_" + qid, img[0], qid, "question_image", "import-mine-images"))
    elif not p.startswith(("DSATM", "DSATV")):
        issues.append(("question", qid, "Mine record has no image in the backup", None, "import-mine-images"))
    parts = p.split("/")
    if len(parts) >= 3:
        by_parent["/".join(parts[:3]) if len(parts) >= 4 else "/".join(parts[:2])].append((parts[-1], qid))

referenced = set(all_keys)
for k, (m, rel, disk) in img_md5.items():
    if k in referenced:
        continue
    p = disk
    exam, edition, section = mine_exam(p)
    qid = "mine:" + p
    q_rows.append((qid, "mine", p, exam, edition, section, "unknown", "unindexed", "mine", "image with no record in combined.js or Mine Index"))
    asset_rows.append(("asset_" + qid, m, qid, "question_image", "import-mine-images"))
    parts = p.split("/")
    if len(parts) >= 3:
        by_parent["/".join(parts[:3]) if len(parts) >= 4 else "/".join(parts[:2])].append((parts[-1], qid))

XM("""INSERT OR IGNORE INTO questions (question_id,bank,external_id,exam,edition,test_section,answer_format,status,source_id,notes)
      VALUES (?,?,?,?,?,?,?,?,?,?)""", q_rows)
XM("INSERT INTO answers (question_id,answer,how,run_id,is_current) VALUES (?,?,?,?,?)", a_rows)
XM("INSERT INTO question_content (question_id,format,stem,run_id,verification,is_current) VALUES (?,?,?,?,?,?)", c_rows)
XM("INSERT INTO tags (entity_type,entity_id,tag_type,term_id,value,run_id) VALUES (?,?,?,?,?,?)", t_rows)
XM("INSERT OR IGNORE INTO assets (asset_id,file_id,question_id,role,run_id) VALUES (?,?,?,?,?)", asset_rows)

# ---- user.js: the app's edit/upload log (secondary source)
u_src = open(os.path.join(ROOT, "SharedWithMe", "mine", "user.js"), encoding="utf-8", errors="replace").read()
existing = {qid.lower()[5:]: (qid, st) for qid, st in X("SELECT question_id, status FROM questions WHERE bank='mine'")}
ua, ut, uc, uq = [], [], [], []
for m_ in STR.finditer(u_src[u_src.index("["):]):
    parts = m_.group(1).split("_")
    if len(parts) < 3:
        continue
    a, p, text, tags = clean_text(parts[0]), canon_path(parts[1]), clean_text("_".join(parts[2:-1])), clean_text(parts[-1])
    k = p.lower()
    if k in existing:
        qid, st = existing[k]
        if st == "unindexed":          # user.js supplies the only record for this image
            X("UPDATE questions SET status='active', answer_format=?, notes='record from user.js' WHERE question_id=?",
              (mine_format(p, a), qid))
            cur = 1; stats["userjs_records_for_unindexed_images"] += 1
        else:
            cur = 0; stats["userjs_history_rows_for_existing"] += 1
            prev = X("SELECT answer FROM answers WHERE question_id=? AND is_current=1", (qid,)).fetchone()
            if prev and a and answer_key(prev[0]) != answer_key(a):
                issues.append(("question", qid, "Mine answer differs between combined.js and user.js",
                               f"combined.js: {prev[0]} | user.js: {a} (combined.js is current)", "import-mine-userjs"))
    else:
        exam, edition, section = mine_exam(p)
        qid = "mine:" + p
        uq.append((qid, "mine", p, exam, edition, section, mine_format(p, a), "active", "mine",
                   "from user.js; image not in backup (app's images/uploads folder missing)"))
        existing[k] = (qid, "active"); cur = 1; stats["userjs_new_text_only_questions"] += 1
    if a:
        ua.append((qid, a, "owner_app_edit_log", "import-mine-userjs", cur))
    if text.strip():
        uc.append((qid, "owner_ocr", text.strip(), "import-mine-userjs", "unverified", cur))
    for tok in dict.fromkeys(tags.split()):
        lvl = "difficulty" if tok in ("easy", "medium", "hard") else "owner_tag"
        tid = (f"mine-owner:difficulty:{tok}" if lvl == "difficulty" else
               (f"mine-owner:topic:{slug(tok)}" if tok in cat_set and f"mine-owner:topic:{slug(tok)}" in TERM else None))
        ut.append(("question", qid, lvl, tid, tok, "import-mine-userjs", cur))
XM("""INSERT OR IGNORE INTO questions (question_id,bank,external_id,exam,edition,test_section,answer_format,status,source_id,notes)
      VALUES (?,?,?,?,?,?,?,?,?,?)""", uq)
XM("INSERT INTO answers (question_id,answer,how,run_id,is_current) VALUES (?,?,?,?,?)", ua)
XM("INSERT INTO question_content (question_id,format,stem,run_id,verification,is_current) VALUES (?,?,?,?,?,?)", uc)
XM("INSERT INTO tags (entity_type,entity_id,tag_type,term_id,value,run_id,is_current) VALUES (?,?,?,?,?,?,?)", ut)
# user.js is an append-only log: for questions that exist only there, the LAST entry is current.
for tbl, idc in (("answers", "answer_id"), ("question_content", "content_id")):
    X(f"""UPDATE {tbl} SET is_current = CASE WHEN {idc} = (SELECT MAX(t2.{idc}) FROM {tbl} t2
              WHERE t2.question_id = {tbl}.question_id AND t2.run_id = 'import-mine-userjs') THEN 1 ELSE 0 END
          WHERE run_id = 'import-mine-userjs' AND question_id IN
              (SELECT question_id FROM questions WHERE notes LIKE 'from user.js%')""")
X("""UPDATE tags SET is_current = 0 WHERE run_id = 'import-mine-userjs' AND entity_id IN
         (SELECT question_id FROM questions WHERE notes LIKE 'from user.js%') AND tag_id NOT IN
         (SELECT MAX(tag_id) FROM tags WHERE run_id = 'import-mine-userjs' GROUP BY entity_id, tag_type, value)""")

# assessments reconstructed from the Mine folder structure: test form > section
made = set()
for parent, items in sorted(by_parent.items()):
    parts = parent.split("/")
    form = "/".join(parts[:2])
    exam, edition, _ = mine_exam(parent)
    if form not in made:
        X("INSERT INTO assessments (assessment_id,kind,title,exam,edition,run_id) VALUES (?,?,?,?,?,?)",
          ("asm_mine:" + form, "form", f"Mine {form}", exam, edition, "import-mine-images"))
        made.add(form)
    aid = "asm_mine:" + parent
    if parent != form:
        X("INSERT INTO assessments (assessment_id,kind,title,parent_id,position,exam,edition,run_id) VALUES (?,?,?,?,?,?,?,?)",
          (aid, "section", f"Mine {parent}", "asm_mine:" + form, int(re.sub(r"\D", "", parts[2]) or 0) or None, exam, edition, "import-mine-images"))
    XM("INSERT INTO assessment_items VALUES (?,?,?,?)",
       [(aid, i + 1, q, lab) for i, (lab, q) in enumerate(sorted(items, key=lambda x: natkey(x[0])))])

for f in local_rules.get("origin_flag_assessments", []):
    for (aid,) in X("SELECT assessment_id FROM assessments WHERE assessment_id LIKE ? AND kind='form'", (f["like"],)).fetchall():
        issues.append(("assessment", aid, f["issue"], f["detail"], "build-db"))

# ------------------------------------------------------------------ Tier 1: full text, search indexes, duplicates
# Cached by fulltext.py / dedupe.py (keyed by file md5), so a rebuild never repeats OCR. Both are optional.
FT_CACHE = os.path.join(DATA, "fulltext.sqlite")
if os.path.exists(FT_CACHE):
    X("INSERT INTO runs (run_id,kind,description,tool,started_at) VALUES (?,?,?,?,?)",
      ("tier1-fulltext", "parse", "Full text per page: pdftotext / textutil / OOXML, Apple Vision OCR (accurate) for pages "
       "with no text layer", "fulltext.py", NOW))
    known = {r[0] for r in X("SELECT file_id FROM files")}
    ft = sqlite3.connect(f"file:{FT_CACHE}?mode=ro", uri=True)
    XM("INSERT INTO file_text (file_id,page,method,text) VALUES (?,?,?,?)",
       (r for r in ft.execute("SELECT file_id, page, method, text FROM pages ORDER BY file_id, page") if r[0] in known))
    stats["file_text_pages"] = X("SELECT COUNT(*) FROM file_text").fetchone()[0]
    stats["file_text_ocr_pages"] = X("SELECT COUNT(*) FROM file_text WHERE method='vision_ocr'").fetchone()[0]
    stats["fulltext_files_with_errors"] = ft.execute("SELECT COUNT(*) FROM done WHERE error IS NOT NULL").fetchone()[0]
    ft.close()
    X("INSERT INTO fts_file_text(fts_file_text) VALUES ('rebuild')")
X("INSERT INTO fts_questions(fts_questions) VALUES ('rebuild')")

# ---- combined kind labels (user decision 2026-11-14): the keyword rules got the coarse kind right 52% of the time on
#      an 80-file blind sample, rules + text check 76% ("contains questions": 67% -> 90%). See label-check/REPORT.md.
import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("textclass", os.path.join(SCRIPTS, "textclass.py"))
textclass = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(textclass)
if X("SELECT COUNT(*) FROM file_text").fetchone()[0]:
    X("INSERT INTO runs (run_id,kind,description,tool,started_at) VALUES (?,?,?,?,?)",
      ("rules-text-v1", "rule", "Document kind: keyword rules, overridden by the text check (textclass.py) when a non-question "
       "label's text shows questions or a key, or a test/key file's text shows both", "build_db.py + textclass.py", NOW))
    pages_of = defaultdict(list)
    for fid, t in X("SELECT file_id, text FROM file_text ORDER BY file_id, page"):
        pages_of[fid].append(t)
    tc_of = {fid: textclass.text_class(textclass.features(p)) for fid, p in pages_of.items()}
    XM("UPDATE files SET text_class=? WHERE file_id=?", [(tc, fid) for fid, tc in tc_of.items()])
    X("""UPDATE files SET text_class='little_text' WHERE text_class IS NULL
         AND format IN ('pdf','docx','doc','rtf','txt','odt','html','xlsx','pptx','png','jpg','jpeg','heic')
         AND file_id NOT IN (SELECT file_id FROM assets WHERE role='question_image')""")
    COARSE = {"practice_test": "Q", "quiz": "Q", "worksheet": "Q", "answer_key": "K",
              "notes": "O", "book": "O", "lesson_plan": "O", "other": "O"}
    changes = Counter()
    for did, kind, fid, part, tc in X("""SELECT d.document_id, d.kind, f.file_id, f.part, f.text_class FROM documents d
                                         JOIN files f ON f.document_id = d.document_id
                                         WHERE f.part IN ('main','test_with_key')""").fetchall():
        c = COARSE.get(kind)
        t = {"test": "Q", "test_with_key": "QK", "key": "K"}.get(tc)
        if c is None or t is None:
            continue
        new_kind, new_part = kind, part
        if c == "O":
            new_kind = "answer_key" if t == "K" else "practice_test"
            new_part = "test_with_key" if t == "QK" else part
        elif t == "QK" and c in ("Q", "K"):
            new_kind, new_part = ("practice_test" if c == "K" else kind), "test_with_key"
        if (new_kind, new_part) != (kind, part):
            X("UPDATE documents SET kind=?, kind_rules=COALESCE(kind_rules, ?), labels_run_id='rules-text-v1' WHERE document_id=?",
              (new_kind, kind, did))
            X("UPDATE files SET part=? WHERE file_id=?", (new_part, fid))
            changes[f"{kind}/{part} -> {new_kind}/{new_part}"] += 1
    stats["kind_relabelled_by_text"] = sum(changes.values())
    print("=== kind changes from the text check:", dict(changes.most_common()))

DD = os.path.join(DATA, "dedupe")
if os.path.exists(os.path.join(DD, "similarity.jsonl")):
    X("INSERT INTO runs (run_id,kind,description,tool,started_at) VALUES (?,?,?,?,?)",
      ("tier1-dedupe", "rule", "Text similarity (5-word shingles): file vs file, and Mine / College Board questions found in files",
       "dedupe.py", NOW))
    known = {r[0] for r in X("SELECT file_id FROM files")}
    qids = {r[0] for r in X("SELECT question_id FROM questions")}
    sim = [json.loads(l) for l in open(os.path.join(DD, "similarity.jsonl"))]
    XM("INSERT INTO document_similarity VALUES (?,?,?,?,?,?,?)",
       [(p["file_a"], p["file_b"], p["jaccard"], p["a_in_b"], p["b_in_a"], p["relation"], "tier1-dedupe")
        for p in sim if p["file_a"] in known and p["file_b"] in known])
    qm = (json.loads(l) for l in open(os.path.join(DD, "question_matches.jsonl")))
    XM("INSERT INTO file_question_matches VALUES (?,?,?,?,?)",
       [(m["file_id"], m["question_id"], m["page"], m["score"], "tier1-dedupe")
        for m in qm if m["file_id"] in known and m["question_id"] in qids])
    stats["document_similarity"] = X("SELECT COUNT(*) FROM document_similarity").fetchone()[0]
    stats["file_question_matches"] = X("SELECT COUNT(*) FROM file_question_matches").fetchone()[0]

# ------------------------------------------------------------------ LLM transcriptions (Tier 3)
# Loaded only from the files written by consolidate_llm.py after its quality re-check (user approved loading 2026-11-14).
def fig_note(figs):
    return "\n".join(f"{f['location']}: {f['description']}" if f.get("location") else f["description"]
                     for f in figs or [] if f.get("description")) or None


CBC = os.path.join(DATA, "transcription", "cb-consolidated.jsonl")
if os.path.exists(CBC):
    XM("INSERT INTO runs (run_id,kind,description,tool,model,prompt_version,params,started_at) VALUES (?,?,?,?,?,?,?,?)", [
        ("llm-cb-transcribe-2026-11", "llm", "College Board math: page image -> Markdown+LaTeX (question, choices, explanation, "
         "figure descriptions); blind solve from text; check vs official key, disagreements re-checked against the image",
         "transcribe-verify-v2.js / blind-check-only.js", "claude-sonnet (transcribe, blind) + default model (check)",
         "transcribe-verify-v2", json.dumps({"batches": "cb001-cb048, cb110-cb126, cb040a-f, cb042a-f, cb040b1-5"}), "2026-11-13"),
        ("llm-cb-rw-check-2026-11", "verification", "College Board R&W: records from PDF text (the content filter blocks LLM "
         "transcription of passages); blind solve + check; PDF-text errors corrected from the page image",
         "blind-check-only.js", "claude (default)", "blind-check-v1", None, "2026-11-13")])
    n = Counter()
    for l in open(CBC, encoding="utf-8"):
        r = json.loads(l)
        q = r["question_id"]
        ch = json.dumps(r["choices"], ensure_ascii=False) if r.get("choices") else None
        if r["source_method"] == "pdf_text" and not r.get("corrected_by_check"):
            # same text as the imported pdf_text_lossy row: record the check result on it instead of a duplicate
            X("UPDATE question_content SET verification=? WHERE question_id=? AND format='pdf_text_lossy' AND is_current=1",
              (r["verification"], q))
            n["rw_pdf_text_verification_set"] += 1
        else:
            X("""INSERT INTO question_content (question_id,format,stem,choices,rationale,figure_note,run_id,verification)
                 VALUES (?,?,?,?,?,?,?,?)""",
              (q, "markdown_latex", r["stem"], ch, r.get("rationale"), fig_note(r["figures"]),
               "llm-cb-rw-check-2026-11" if r["source_method"] == "pdf_text" else "llm-cb-transcribe-2026-11", r["verification"]))
            n["markdown_latex_rows"] += 1
        run_ = "llm-cb-rw-check-2026-11" if r["source_method"] == "pdf_text" else "llm-cb-transcribe-2026-11"
        if r.get("quality"):
            X("INSERT INTO tags (entity_type,entity_id,tag_type,value,run_id) VALUES ('question',?,?,?,?)",
              (q, "transcription_quality", r["quality"], run_))
        if r.get("check_verdict") and r["check_verdict"] != "none":
            X("INSERT INTO tags (entity_type,entity_id,tag_type,value,run_id) VALUES ('question',?,?,?,?)",
              (q, "transcription_check", r["check_verdict"], run_))
        for p in r["problems"]:
            issues.append(("question", q, "LLM transcription: " + p, r["batch"], run_))
        if r["verification"] == "answer_mismatch":
            issues.append(("question", q, "LLM transcription: blind answer differs from the official answer",
                           f"blind {r.get('blind_answer')}", run_))
    stats.update({f"cb_{k}": v for k, v in n.items()})

CLC = os.path.join(DATA, "cleanup", "cleanup-consolidated.jsonl")
if os.path.exists(CLC):
    XM("INSERT INTO runs (run_id,kind,description,tool,model,prompt_version,params,started_at) VALUES (?,?,?,?,?,?,?,?)", [
        ("llm-cleanup-ocr-2026-11-14", "llm", "High-value OCR pages (math + answer keys of official digital SAT 2023-25, SAT QAS "
         "2019-23, ACT 2021-26): page image + OCR draft -> Markdown+LaTeX questions and key entries; blind solve; "
         "low-confidence questions re-checked against the image", "cleanup-ocr.js", "claude-sonnet (transcribe, blind) + "
         "default model (verify)", "cleanup-ocr-v1", json.dumps({"selection": "cleanup_select.py --max-pages 250 --quota 1:120,2:70,3:60"}),
         "2026-11-14"),
        ("manual-2026-11-14", "manual", "Checked by eye against page images (spot check, key disagreements)", None, None, None, None,
         "2026-11-14")])
    known_files = {r[0] for r in X("SELECT file_id FROM files")}
    n, asm_items = Counter(), defaultdict(list)
    for l in open(CLC, encoding="utf-8"):
        r = json.loads(l)
        if r["file_id"] not in known_files or not r.get("document_id"):
            n["skipped_file_not_in_db"] += 1
            continue
        q = r["question_id"]
        X("""INSERT INTO questions (question_id,bank,external_id,exam,edition,test_section,answer_format,calculator,status,
             rights,source_id,notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
          (q, "document", r["external_id"], r["exam"], r["edition"], "Math", r["answer_format"], r["calculator"], "active",
           r.get("rights"), r.get("source_id"), f"page {r['page']}, printed number {r['number']}"))
        X("INSERT INTO assets (asset_id,file_id,page,question_id,role,run_id) VALUES (?,?,?,?,?,?)",
          (q + ":page", r["file_id"], r["page"], q, "page", "llm-cleanup-ocr-2026-11-14"))
        X("""INSERT INTO question_content (question_id,format,stem,choices,figure_note,run_id,verification)
             VALUES (?,?,?,?,?,?,?)""",
          (q, "markdown_latex", r["stem"], json.dumps(r["choices"], ensure_ascii=False) if r.get("choices") else None,
           fig_note(r["figures"]), "llm-cleanup-ocr-2026-11-14", r["verification"]))
        key_issue = bool(r.get("manual_note")) and "key" in r["manual_note"].lower() and r.get("key_answer") \
            and r.get("blind_answer") and not r["manual_note"].lower().startswith("figure")
        if r.get("key_answer"):
            X("INSERT INTO answers (question_id,answer,how,run_id,is_current) VALUES (?,?,?,?,?)",
              (q, str(r["key_answer"]), "answer_key_page", "llm-cleanup-ocr-2026-11-14", 0 if key_issue else 1))
        if key_issue:     # the file's own key is wrong (checked by eye): the checked answer is current
            X("INSERT INTO answers (question_id,answer,how,run_id,is_current) VALUES (?,?,?,?,1)",
              (q, r["blind_answer"].upper() if len(r["blind_answer"]) == 1 else r["blind_answer"], "manual_visual_check",
               "manual-2026-11-14"))
            issues_resolved.append(("question", q, "answer key in the file is wrong", r["manual_note"], "manual-2026-11-14",
                                    "checked by eye 2026-11-14; corrected answer stored"))
        if r.get("blind_answer"):
            X("INSERT INTO answers (question_id,answer,how,run_id,is_current) VALUES (?,?,?,?,0)",
              (q, r["blind_answer"], "llm_blind_solve", "llm-cleanup-ocr-2026-11-14"))
        if r.get("quality"):
            X("INSERT INTO tags (entity_type,entity_id,tag_type,value,run_id) VALUES ('question',?,?,?,?)",
              (q, "transcription_quality", r["quality"], "llm-cleanup-ocr-2026-11-14"))
        for p in r["problems"]:
            if p != "0 choices":
                issues.append(("question", q, "LLM transcription: " + p, r["file_id"], "llm-cleanup-ocr-2026-11-14"))
        if r["verification"] == "answer_mismatch":
            issues.append(("question", q, "LLM cleanup: blind answer differs from the test's key",
                           f"blind {r.get('blind_answer')} vs key {r.get('key_answer')}", "llm-cleanup-ocr-2026-11-14"))
        asm_items[r["document_id"]].append((r["page"], int(re.match(r"\d+", str(r["number"])).group()) if re.match(r"\d+", str(r["number"])) else 999, q, r["number"]))
        n["questions"] += 1
    for did, items in asm_items.items():       # one ordered set per document: the cleaned math questions of that test
        title = X("SELECT title FROM documents WHERE document_id=?", (did,)).fetchone()[0]
        ex, ed = X("SELECT exam, edition FROM documents WHERE document_id=?", (did,)).fetchone()
        aid = "asm_clean:" + did
        X("INSERT INTO assessments (assessment_id,kind,title,document_id,exam,edition,run_id,notes) VALUES (?,?,?,?,?,?,?,?)",
          (aid, "form", f"{title}: math (cleaned)", did, ex, ed, "llm-cleanup-ocr-2026-11-14",
           "Math questions transcribed by the OCR cleanup; pages already in Mine or College Board were skipped"))
        XM("INSERT INTO assessment_items VALUES (?,?,?,?)",
           [(aid, i + 1, q, str(num)) for i, (_, _, q, num) in enumerate(sorted(items))])
    stats.update({f"cleanup_{k}": v for k, v in n.items()})
    stats["cleanup_assessments"] = len(asm_items)

# ------------------------------------------------------------------ build step 4: Tier 2 split questions
import tier2_load  # noqa: E402
stats.update({f"tier2_{k}": v for k, v in tier2_load.load(X, XM, DATA, issues).items()})
X("INSERT INTO fts_questions(fts_questions) VALUES ('rebuild')")    # again, to index the Tier 2 text

# ------------------------------------------------------------------ issues, finish
XM("INSERT INTO issues (entity_type,entity_id,issue,detail,run_id) VALUES (?,?,?,?,?)", issues)
XM("INSERT INTO issues (entity_type,entity_id,issue,detail,run_id,status,resolved_note) VALUES (?,?,?,?,?,'resolved',?)", issues_resolved)
X("UPDATE runs SET finished_at=?", (dt.datetime.now().replace(microsecond=0).isoformat(),))
db.commit()

# ------------------------------------------------------------------ validation report
Q = lambda s, *a: X(s, a).fetchall()  # noqa: E731
print("=== row counts")
for (t,) in Q("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'fts\\_%' ESCAPE '\\' ORDER BY name"):
    print(f"  {t:20} {X(f'SELECT COUNT(*) FROM {t}').fetchone()[0]:>8}")
print("=== integrity:", Q("PRAGMA integrity_check")[0][0], "| foreign_key_check rows:", len(Q("PRAGMA foreign_key_check")))
orph = Q("SELECT COUNT(*) FROM tags t WHERE entity_type='question' AND NOT EXISTS (SELECT 1 FROM questions q WHERE q.question_id=t.entity_id)")[0][0]
print("  tags pointing at missing questions:", orph)
print("=== questions by bank/status:", Q("SELECT bank, status, COUNT(*) FROM questions GROUP BY 1,2"))
print("=== CB latest by test:", Q("SELECT test_section, COUNT(*) FROM questions WHERE bank='cb_eqb' AND status='active' GROUP BY 1"))
print("=== CB questions with a difficulty change across exports:",
      Q("SELECT COUNT(*) FROM (SELECT question_id FROM v_difficulty_history GROUP BY question_id HAVING COUNT(DISTINCT difficulty)>1)")[0][0])
print("=== Mine by exam:", Q("SELECT exam, COUNT(*) FROM questions WHERE bank='mine' GROUP BY 1 ORDER BY 2 DESC"))
print("=== Mine questions with image / answer / text:",
      Q("SELECT COUNT(DISTINCT question_id) FROM assets WHERE question_id LIKE 'mine:%'")[0][0],
      Q("SELECT COUNT(DISTINCT question_id) FROM answers WHERE question_id LIKE 'mine:%' AND is_current=1")[0][0],
      Q("SELECT COUNT(DISTINCT question_id) FROM question_content WHERE question_id LIKE 'mine:%'")[0][0])
print("=== documents by relevance:", Q("SELECT relevance, COUNT(*) FROM documents GROUP BY 1"))
print("=== documents with >1 file (test+key etc):", Q("SELECT COUNT(*) FROM (SELECT document_id FROM files GROUP BY 1 HAVING COUNT(*)>1)")[0][0],
      "| pairing:", dict(stats.items()) and {k: v for k, v in stats.items() if k.startswith("pairs_")})
print("=== assessments by kind:", Q("SELECT kind, COUNT(*) FROM assessments GROUP BY 1"))
print("=== issues:", Q("SELECT status, issue, COUNT(*) FROM issues GROUP BY 1,2 ORDER BY 1,3 DESC"))
print("=== CB content: with choices / with rationale:", Q("SELECT SUM(choices IS NOT NULL), SUM(rationale IS NOT NULL) FROM question_content WHERE question_id LIKE 'cb:%'"))
print("=== stats:", dict(stats))
print("=== sample: SAT Math / Advanced Math / Hard / numeric (count):",
      Q("SELECT COUNT(*) FROM v_questions WHERE bank='cb_eqb' AND domain='Advanced Math' AND difficulty='Hard' AND answer_format='numeric'")[0][0])
print("=== sample: Mine questions tagged 'discriminant':",
      Q("SELECT COUNT(DISTINCT entity_id) FROM tags WHERE tag_type='owner_tag' AND value='discriminant'")[0][0])
print("=== LLM transcriptions (markdown_latex) by bank and verification:",
      Q("""SELECT q.bank, c.verification, COUNT(*) FROM question_content c JOIN questions q USING(question_id)
           WHERE c.format='markdown_latex' GROUP BY 1,2 ORDER BY 1,3 DESC"""))
print("=== R&W PDF-text rows with a check result:", Q("SELECT verification, COUNT(*) FROM question_content WHERE format='pdf_text_lossy' AND question_id LIKE 'cb:%' GROUP BY 1"))
print("=== sample search: document pages / bank questions matching 'discriminant':",
      Q("SELECT COUNT(*) FROM fts_file_text WHERE fts_file_text MATCH 'discriminant'")[0][0], "/",
      Q("SELECT COUNT(*) FROM fts_questions WHERE fts_questions MATCH 'discriminant'")[0][0])
print("=== Tier 2 split questions by exam / section:", Q("""SELECT q.exam, q.test_section, COUNT(*) FROM questions q JOIN
      question_content c USING(question_id) WHERE c.format='ocr_split' GROUP BY 1,2"""))
db.close()
os.replace(DB_BUILD, DB_PATH)
print("db size:", round(os.path.getsize(DB_PATH) / 1e6, 1), "MB ->", DB_PATH)
