"""Build 'Tutoring Catalog.xlsx' from extract.jsonl + classify.py.

Usage: <python with openpyxl> -I _build/scripts/build_catalog.py _build/data "<project root>"
Also writes <scratch_dir>/expected_summary.json for verifying the Summary formulas.
"""
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

scratch, backup = sys.argv[1], sys.argv[2]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # classify.py lives next to this script
from classify import TARGETS, classify  # noqa: E402
import local_rules  # noqa: E402

FONT = "Arial"
F = Font(name=FONT, size=10)
FB = Font(name=FONT, size=10, bold=True)
FH = Font(name=FONT, size=10, bold=True, color="FFFFFF")
FT = Font(name=FONT, size=14, bold=True)
FLINK = Font(name=FONT, size=10, color="0563C1", underline="single")
HDR = PatternFill("solid", fgColor="305496")
SUB = PatternFill("solid", fgColor="D9E1F2")
THIN = Border(bottom=Side(style="thin", color="BFBFBF"))

REL_ORDER = ["Target", "Maybe", "Student? (check)", "Unknown", "Student/personal (likely)", "Student/personal", "Unrelated"]
REL_FILL = {"Target": "E2EFDA", "Maybe": "FFF2CC", "Student? (check)": "F4B084", "Unknown": "EDEDED",
            "Student/personal (likely)": "FCE4D6", "Student/personal": "F8CBAD", "Unrelated": "D9D9D9"}
EXAM_ORDER = ["SAT", "ACT", "SSAT", "ISEE", "HSPT", "AP Calculus AB", "AP Calculus BC", "AP Calculus (AB/BC)",
              "Multivariable Calculus", "AP Physics 1", "AP Physics C: Mechanics", "AP Physics C: E&M",
              "AP Physics C (Mech + E&M)", "School Math", "School Physics", "Vocabulary/Verbal"]
KIND_ORDER = ["Practice test/Exam", "Answer key/Solutions", "Homework/Worksheet", "Quiz", "Notes/Strategies",
              "Lesson plan/Curriculum", "Book/Textbook", "Score report/Results", ""]


def clean(s):
    return ILLEGAL_CHARACTERS_RE.sub("", s) if isinstance(s, str) else s


def norm_subject(subj):
    """Map a reviewer's free-text subject onto the Summary's exam labels."""
    t = subj.lower()
    if "vocab" in t: return "Vocabulary/Verbal"
    if "calc" in t and "bc" in t and "ab" not in t: return "AP Calculus BC"
    if "calc" in t and "ab" in t and "bc" not in t: return "AP Calculus AB"
    if "calc" in t and ("ap" in t or "bc" in t): return "AP Calculus (AB/BC)"
    if "physics 1" in t: return "AP Physics 1"
    if "physics" in t: return "School Physics"
    if t.startswith(("sat", "psat")) or "sat/" in t: return "SAT"
    if "act" in t: return "ACT"
    if "math" in t or "precalc" in t or "geometry" in t: return "School Math"
    return subj


# ---------- load + label ----------
rows = [json.loads(l) for l in open(os.path.join(scratch, "extract.jsonl"), encoding="utf-8")]
rows = [r for r in rows if os.path.isfile(os.path.join(backup, r["path"]))]  # drop files moved to Trash
dec_path = next((p for p in (os.path.join(scratch, "student-review", "final-decisions.json"),
                             os.path.join(scratch, "review", "final-decisions.json")) if os.path.exists(p)), "")
decisions = {d["path"]: d for d in json.load(open(dec_path, encoding="utf-8"))} if os.path.exists(dec_path) else {}
for r in rows:
    r["exam"], r["section"], r["kind"], r["rel"] = classify(r["path"], r["ext"], r["text"])
    d = decisions.get(r["path"])
    if d and d["decision"] in ("KEEP", "KEEP_OTHER"):
        r["rel"] = "Target" if d["decision"] == "KEEP" else "Maybe"
        if not r["exam"] and d.get("subject") and d["subject"] != "n/a":
            r["exam"] = norm_subject(d["subject"]) if d["decision"] == "KEEP" else d["subject"]
    elif d:
        r["rel"] = "Student? (check)"  # should not happen: those were moved to Trash

# duplicates: keep the copy with the best label, then MyDrive, then shortest path
by_md5 = defaultdict(list)
for r in rows:
    by_md5[r["md5"]].append(r)
for group in by_md5.values():
    group.sort(key=lambda r: (REL_ORDER.index(r["rel"]), not r["path"].startswith("MyDrive/"), len(r["path"]), r["path"]))
    for i, r in enumerate(group):
        r["copies"] = len(group)
        r["extra"] = "Yes" if i > 0 else "No"
        r["main_copy"] = group[0]["path"] if i > 0 else ""

rows.sort(key=lambda r: (REL_ORDER.index(r["rel"]),
                         EXAM_ORDER.index(r["exam"]) if r["exam"] in EXAM_ORDER else 99, r["exam"],
                         r["path"].lower()))

# ---------- Catalog sheet ----------
wb = Workbook()
ws = wb.active
ws.title = "Catalog"
cols = [  # header, width
    ("Relevance", 14), ("Exam / Subject", 22), ("Section", 14), ("Kind", 20), ("File (click to open)", 46),
    ("Folder", 50), ("Collection", 13), ("Type", 7), ("Pages", 7), ("Size (KB)", 10), ("Modified", 11),
    ("Copies", 8), ("Extra copy?", 10), ("Main copy (if extra)", 40), ("Has text?", 9), ("Text preview", 90),
]
for c, (h, w) in enumerate(cols, 1):
    cell = ws.cell(row=1, column=c, value=h)
    cell.font, cell.fill = FH, HDR
    cell.alignment = Alignment(vertical="center", wrap_text=True)
    ws.column_dimensions[get_column_letter(c)].width = w
ws.row_dimensions[1].height = 30

fills = {k: PatternFill("solid", fgColor=v) for k, v in REL_FILL.items()}
for i, r in enumerate(rows, 2):
    coll, _, rest = r["path"].partition("/")
    folder, _, name = rest.rpartition("/")
    has_text = "Yes" if r["text"] and not r["text"].startswith("[extraction error") else (
        "No" if r["ext"] in ("pdf", "docx", "doc", "xlsx", "pptx") else "n/a")
    vals = [r["rel"], r["exam"], r["section"], r["kind"], name, folder or "(top level)",
            "My Drive" if coll == "MyDrive" else "Shared with me", r["ext"], r["pages"],
            round(r["size"] / 1024, 1), datetime.fromtimestamp(r["mtime"]).date(),
            r["copies"], r["extra"], r["main_copy"], has_text, r["text"][:300]]
    for c, v in enumerate(vals, 1):
        cell = ws.cell(row=i, column=c, value=clean(v))
        cell.font = F
    ws.cell(row=i, column=1).fill = fills[r["rel"]]
    link = ws.cell(row=i, column=5)
    link.hyperlink = r["path"]  # relative to this workbook's folder
    link.font = FLINK
    ws.cell(row=i, column=11).number_format = "yyyy-mm-dd"
    ws.cell(row=i, column=10).number_format = "#,##0.0"

# one row standing in for the 30k question images
img_count = sum(len(fs) for _, _, fs in os.walk(os.path.join(backup, "SharedWithMe", "mine", "ximages")))
n = len(rows) + 2
for c, v in enumerate(["Maybe", "SAT", "", "Question images (folder)", "ximages (whole folder)", "mine/ximages",
                       "Shared with me", "png", None, None, None, None, "No", "", "n/a",
                       f"{img_count:,} question images in subfolders by test (ACT, OLDSAT, GRE, BIO, SATWR...). "
                       f"Not catalogued one by one."], 1):
    ws.cell(row=n, column=c, value=v).font = F
ws.cell(row=n, column=1).fill = fills["Maybe"]
ws.cell(row=n, column=5).hyperlink = "SharedWithMe/mine/ximages"
ws.cell(row=n, column=5).font = FLINK
last = n
ws.freeze_panes = "F2"
ws.auto_filter.ref = f"A1:P{last}"
ws["A1"].comment = Comment("Rule-based guess from folder path + file text. See the Notes sheet. "
                           "Edit freely - the Summary sheet recounts from this column.", "Catalog")

# ---------- Summary sheet (formulas over Catalog) ----------
ss = wb.create_sheet("Summary")
ss["A1"] = "Tutoring materials by exam and kind"
ss["A1"].font = FT
ss["A2"] = ("Counts Relevance = Target rows on the Catalog sheet, excluding extra copies of identical files. "
            "Formulas recount if you change labels in the Catalog.")
ss["A2"].font = Font(name=FONT, size=9, italic=True)
hdr_row = 4
kinds_disp = [k if k else "(unlabeled)" for k in KIND_ORDER]
ss.cell(row=hdr_row, column=1, value="Exam / Subject")
for j, k in enumerate(kinds_disp, 2):
    ss.cell(row=hdr_row, column=j, value=k)
tot_col = len(kinds_disp) + 2
ss.cell(row=hdr_row, column=tot_col, value="Total")
for c in range(1, tot_col + 1):
    cell = ss.cell(row=hdr_row, column=c)
    cell.font, cell.fill = FH, HDR
    cell.alignment = Alignment(wrap_text=True, vertical="center")
ss.row_dimensions[hdr_row].height = 32

C = "Catalog!"
rng = lambda col: f"{C}${col}$2:${col}${last}"  # noqa: E731
expected = {}
for i, exam in enumerate(EXAM_ORDER, hdr_row + 1):
    ss.cell(row=i, column=1, value=exam).font = FB
    for j, k in enumerate(KIND_ORDER, 2):
        kcrit = '""' if k == "" else f"{get_column_letter(j)}${hdr_row}"
        f = (f'=COUNTIFS({rng("A")},"Target",{rng("B")},$A{i},{rng("D")},{kcrit},{rng("M")},"No")')
        ss.cell(row=i, column=j, value=f).font = F
        expected[f"{get_column_letter(j)}{i}"] = sum(
            1 for r in rows if r["rel"] == "Target" and r["exam"] == exam and r["kind"] == k and r["extra"] == "No")
    tl = get_column_letter(tot_col - 1)
    ss.cell(row=i, column=tot_col, value=f"=SUM(B{i}:{tl}{i})").font = FB
tot_row = hdr_row + len(EXAM_ORDER) + 1
ss.cell(row=tot_row, column=1, value="Total").font = FB
for c in range(2, tot_col + 1):
    L = get_column_letter(c)
    cell = ss.cell(row=tot_row, column=c, value=f"=SUM({L}{hdr_row + 1}:{L}{tot_row - 1})")
    cell.font, cell.fill = FB, SUB
ss.cell(row=tot_row, column=1).fill = SUB

# relevance overview
r0 = tot_row + 3
ss.cell(row=r0, column=1, value="All files by relevance").font = FT
for c, h in enumerate(["Relevance", "Files", "Unique (no extra copies)"], 1):
    cell = ss.cell(row=r0 + 1, column=c, value=h)
    cell.font, cell.fill = FH, HDR
for i, rel in enumerate(REL_ORDER, r0 + 2):
    ss.cell(row=i, column=1, value=rel).font = FB
    ss.cell(row=i, column=1).fill = fills[rel]
    ss.cell(row=i, column=2, value=f'=COUNTIFS({rng("A")},$A{i})').font = F
    ss.cell(row=i, column=3, value=f'=COUNTIFS({rng("A")},$A{i},{rng("M")},"No")').font = F
    expected[f"B{i}"] = sum(1 for r in rows if r["rel"] == rel) + (1 if rel == "Maybe" else 0)
    expected[f"C{i}"] = sum(1 for r in rows if r["rel"] == rel and r["extra"] == "No") + (1 if rel == "Maybe" else 0)
ss.column_dimensions["A"].width = 28
for c in range(2, tot_col + 1):
    ss.column_dimensions[get_column_letter(c)].width = 13
ss.freeze_panes = f"B{hdr_row + 1}"

# ---------- Notes sheet ----------
ns = wb.create_sheet("Notes")
notes = [
    ("How to use this catalog", FT),
    ("", F),
    ("Catalog sheet: one row per file in the backup (except .DS_Store and the 30,000 question images, which get a single row).", F),
    ("Use the filter arrows in row 1. A good start: Relevance = Target, Extra copy? = No, then pick an Exam / Subject.", F),
    ("Click a file name to open it. Links are relative, so keep this workbook in the backup folder next to MyDrive/ and SharedWithMe/.", F),
    ("", F),
    ("How the labels were assigned", FB),
    ("All labels are automatic guesses from keyword rules, not from reading each file. Expect some mistakes; relabel rows freely.", F),
    ("Exam / Subject: matched on the folder path first (e.g. 'PDF/AP/calc/bc', 'SSAT-UL', 'ACTpast'); only if the path says nothing, on the file name and first ~800 characters of text.", F),
    ("Relevance: Target = matches what you tutor (SAT, ACT, SSAT, ISEE, HSPT, AP Calc AB/BC, Multivariable, AP Physics 1 / C Mech / C E&M, school math & physics, vocabulary).", F),
    ("   Maybe = other AP subjects, AP Physics 2/B, SAT Subject Tests, GRE/GMAT/TOEFL, general reading collections, audio/video, the question-image folder.", F),
    ("   Student/personal = student-named folders, test results, college applications and essays. Contains students' personal information - do not share.", F),
    ("   Student/personal (likely) = loose files at the top of 'Shared with me' with no exam match - mostly essays and papers students shared with the account.", F),
    ("   Student files (essays, applications, score reports, binders, student info) were moved to the Trash folder "
     f"'{local_rules.get('student_trash_folder', 'student files')}'.", F),
    ("   384 borderline files from student folders were reviewed individually from their text: 33 relabeled Target, 65 Maybe, the rest moved to Trash.", F),
    ("   Unrelated = folders clearly outside tutoring "
     f"({local_rules.get('unrelated_examples', 'audiobooks, CAD courses, ...')}), plus program/script files.", F),
    ("   Unknown = nothing matched. Worth a skim - unlabeled materials hide here.", F),
    ("Kind: matched on file name, then folder, then text (practice test, answer key, worksheet, quiz, notes, lesson plan, book, score report).", F),
    ("", F),
    ("Columns", FB),
    ("Copies / Extra copy? / Main copy: files with identical contents (same MD5 checksum). One copy is marked main (best label, prefer My Drive, then shortest path); the rest are 'extra'.", F),
    ("Has text? = No usually means a scanned PDF (an image of pages). Those can only be identified by name or by opening them.", F),
    ("Text preview: first 300 characters of extracted text (PDFs: first 3 pages).", F),
    ("Modified: the file's last-modified date as recorded on Google Drive.", F),
    ("", F),
    ("Caveats", FB),
    ("Files marked 'Program/script file (don't open)' (.vbe, .js, .php, .inf ...) should not be opened; .vbe files are a common malware format. Delete them.", F),
    ("Some materials are commercial or copyrighted (TpT purchases, College Board tests, published prep books). Fine for your own tutoring; check terms before redistributing.", F),
    (f"Built {datetime.now():%Y-%m-%d %H:%M} from the backup in this folder.", Font(name=FONT, size=9, italic=True)),
]
for i, (t, f) in enumerate(notes, 1):
    c = ns.cell(row=i, column=1, value=t)
    c.font = f
    c.alignment = Alignment(wrap_text=True, vertical="top")
ns.column_dimensions["A"].width = 140

wb.calculation.fullCalcOnLoad = True
out = os.path.join(backup, "Tutoring Catalog.xlsx")
wb.save(out)
json.dump({"last_row": last, "expected": expected}, open(os.path.join(scratch, "expected_summary.json"), "w"))
print(f"saved {out}: {last - 1} catalog rows")
print("relevance:", Counter(r["rel"] for r in rows).most_common())
