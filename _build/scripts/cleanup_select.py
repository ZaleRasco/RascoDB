"""Pick high-value OCR'd tests for LLM cleanup (math + answer keys), render their pages, write batch manifests.

Usage: uv run --project _build python -I _build/scripts/cleanup_select.py <project_root> [--max-pages N] [--quota 1:120,2:70,3:60]
Read-only on library.db and the full-text cache. Writes _build/data/cleanup/:
  selection.json            documents in priority order, with the pages chosen and why
  manifests/<batch>.json    3 pages per batch: file_id, page, page_type, image path, existing text (OCR or text layer)
  pages/<file_id>/p<NNN>.png  page images, 130 dpi grey

Priority (user request 2026-11-14: recent, relevant, official or strong material that lasts):
  1 official digital SAT (2024+)  2 official paper SAT 2019-2023  3 official ACT 2018+  4 AP Calculus / AP Physics
  released exams (College Board)  5 other official paper SAT / ACT.  One copy per duplicate group (dedupe/files.jsonl).
Pages: math pages and answer-key pages only. Reading / writing / English / science passages are left out: LLM
transcription of published passages tripped the API content filter on College Board R&W. A math page is skipped
when >= 2 of its questions are already in Mine or the College Board bank (file_question_matches).
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections import Counter, defaultdict

ROOT = sys.argv[1]
MAX_PAGES = int(sys.argv[sys.argv.index("--max-pages") + 1]) if "--max-pages" in sys.argv else 1200
OUT = os.path.join(ROOT, "_build", "data", "cleanup")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from textclass import KEYPAIR  # noqa: E402

lib = sqlite3.connect(f"file:{os.path.join(ROOT, 'Tutoring Library', 'library.db')}?mode=ro", uri=True)
dd = {}
p_dd = os.path.join(ROOT, "_build", "data", "dedupe", "files.jsonl")
if os.path.exists(p_dd):
    for l in open(p_dd, encoding="utf-8"):
        r = json.loads(l)
        dd[r["file_id"]] = r

MATH_HDR = re.compile(r"math(ematics)? test|math module|module \d math|\bmath\b.{0,20}module|do your figuring here|"
                      r"student-produced response|no calculator|calculator (is )?permitted|section [34]\b.{0,40}math", re.I)
VERBAL_HDR = re.compile(r"reading test|writing and language|english test|reading and writing|verbal module|"
                        r"science (reasoning )?test|reading comprehension|passage [ivx]+\b", re.I)
KEY_HDR = re.compile(r"answer key|correct answers?|scoring key|answer explanations", re.I)


def page_types(path, pages):
    """Label each page math / verbal / key / other, carrying the current section forward."""
    name = path.lower().rsplit("/", 1)[-1]
    cur = "math" if re.search(r"math|-[34]m|[-_]2\.pdf$|m1|m2", name) and not re.search(r"reading|writing|verbal|english|sci", name) \
        else "verbal" if re.search(r"reading|writing|verbal|english|science", name) else "other"
    out = []
    for pg, t in pages:
        head = t[:400]
        if len(KEYPAIR.findall(t)) >= 10 or (KEY_HDR.search(head) and len(KEYPAIR.findall(t)) >= 4):
            out.append((pg, "key"))
            continue
        if MATH_HDR.search(head):
            cur = "math"
        elif VERBAL_HDR.search(head):
            cur = "verbal"
        out.append((pg, cur))
    return out


def priority(exam, edition, publisher, path):
    p = path.lower()
    official = publisher in ("College Board", "ACT") or re.search(r"2022年|/actpast|qas|/satpast/|custom digital sat", p)
    years = [int(y) for y in re.findall(r"(?<!\d)(20[12]\d)(?!\d)", p)] + \
            [2000 + int(y) for y in re.findall(r"actpast(\d\d)", p)] + \
            [2020 + int(y) for y in re.findall(r"/cb([3-9])\.\w", p)]          # Custom Digital SAT "CB4.8A3" = 2024
    yr = max(years) if years else None
    if exam == "SAT" and edition == "Digital (2024+)" and official:
        return 1, yr
    if exam == "SAT" and official and (yr or 0) >= 2019:
        return 2, yr
    if exam == "ACT" and official and (yr or 0) >= 2018:
        return 3, yr
    if (exam or "").startswith(("AP Calculus", "AP Physics")) and publisher == "College Board":
        return 4, yr
    if exam in ("SAT", "ACT") and official and edition != "Legacy (pre-2016)":
        return 5, yr
    return None, yr


docs = lib.execute("""
    SELECT f.file_id, d.document_id, d.exam, d.edition, d.publisher, d.kind, f.part,
           (SELECT l.path FROM file_locations l WHERE l.file_id=f.file_id ORDER BY l.is_primary DESC LIMIT 1)
    FROM files f JOIN documents d ON d.document_id=f.document_id
    WHERE d.relevance IN ('target','maybe') AND f.format='pdf'
      AND d.kind IN ('practice_test','answer_key') AND f.part IN ('main','test','test_with_key','key')""").fetchall()
CB_IDS = {q[3:] for (q,) in lib.execute("SELECT question_id FROM questions WHERE bank='cb_eqb'")}
QB_ID = re.compile(r"College Board, ID: ?([0-9a-f]{8})\b")
matched = defaultdict(Counter)
for fid, page in lib.execute("SELECT file_id, page FROM file_question_matches"):
    matched[fid][page] += 1

cands = []
for fid, did, exam, edition, pub, kind, part, path in docs:
    pr, yr = priority(exam, edition, pub, path or "")
    if pr is None:
        continue
    d = dd.get(fid, {})
    if d.get("duplicate_of") or d.get("contained_in"):
        continue
    pages = lib.execute("SELECT page, text FROM file_text WHERE file_id=? ORDER BY page", (fid,)).fetchall()
    if not pages:
        continue
    chosen, skipped_bank = [], 0
    text_of = dict(pages)
    for pg, typ in page_types(path, pages):
        ids = QB_ID.findall(text_of[pg])
        if ids and sum(i in CB_IDS for i in ids) >= max(1, len(ids) // 2):
            skipped_bank += 1                     # question-bank export page: already in the College Board bank
            continue
        if typ == "key":
            chosen.append((pg, "key"))
        elif typ == "math":
            if matched[fid][pg] >= 2:
                skipped_bank += 1
            else:
                chosen.append((pg, "math"))
    if not any(t == "math" for _, t in chosen):
        continue
    cands.append(dict(file_id=fid, document_id=did, path=path, exam=exam, edition=edition, publisher=pub, priority=pr,
                      year=yr, pages=chosen, skipped_in_bank=skipped_bank))

# per-priority page quotas, e.g. --quota 1:120,2:70,3:60 (default: MAX_PAGES in strict priority order)
QUOTA = {int(k): int(v) for k, v in (x.split(":") for x in sys.argv[sys.argv.index("--quota") + 1].split(","))} \
    if "--quota" in sys.argv else None
cands.sort(key=lambda c: (c["priority"], -(c["year"] or 0), c["path"]))
sel, total, used = [], 0, Counter()
for c in cands:
    n = len(c["pages"])
    if total + n > MAX_PAGES or (QUOTA is not None and used[c["priority"]] + n > QUOTA.get(c["priority"], 0)):
        continue
    sel.append(c)
    total += n
    used[c["priority"]] += n
# run order: interleave the priority groups so an early stop still leaves a mix
groups = defaultdict(list)
for c in sel:
    groups[c["priority"]].append(c)
order = []
while any(groups.values()):
    for k in sorted(groups):
        if groups[k]:
            order.append(groups[k].pop(0))
sel = order
os.makedirs(os.path.join(OUT, "manifests"), exist_ok=True)
for c in sel:
    pdir = os.path.join(OUT, "pages", c["file_id"])
    os.makedirs(pdir, exist_ok=True)
    full = os.path.join(ROOT, c["path"])
    texts = dict(lib.execute("SELECT page, text FROM file_text WHERE file_id=?", (c["file_id"],)).fetchall())
    items = []
    for pg, typ in c["pages"]:
        png = os.path.join(pdir, f"p{pg:03d}.png")
        if not os.path.exists(png):
            subprocess.run(["/opt/homebrew/bin/pdftoppm", "-q", "-r", "130", "-gray", "-png", "-f", str(pg), "-l", str(pg),
                            "-singlefile", full, png[:-4]], capture_output=True, timeout=300)
        items.append(dict(file_id=c["file_id"], page=pg, page_type=typ, image=png, existing_text=texts.get(pg, "")))
    c["batches"] = []
    for i in range(0, len(items), 3):
        b = f"{c['file_id'][:10]}-{i // 3 + 1:02d}"
        json.dump(dict(document=c["path"], exam=c["exam"], edition=c["edition"], items=items[i:i + 3]),
                  open(os.path.join(OUT, "manifests", f"{b}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        c["batches"].append(b)
json.dump(sel, open(os.path.join(OUT, "selection.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(f"{len(cands)} candidate files; selected {len(sel)} ({total} pages, cap {MAX_PAGES}) -> {OUT}/selection.json")
by = Counter(c["priority"] for c in sel)
print("by priority:", dict(sorted(by.items())), "| math pages:", sum(t == "math" for c in sel for _, t in c["pages"]),
      "| key pages:", sum(t == "key" for c in sel for _, t in c["pages"]),
      "| math pages skipped as already in a bank:", sum(c["skipped_in_bank"] for c in sel))
for c in sel[:15]:
    print(f"  P{c['priority']} {c['year']} {len(c['pages']):>3}p  {c['path'][-80:]}")
