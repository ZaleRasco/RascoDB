"""Tier 1 duplicate detection, local and free: which files repeat each other, and which bank questions they contain.

Usage: uv run --project _build python -I _build/scripts/dedupe.py <project_root>

Inputs (read-only): _build/data/fulltext.sqlite (from fulltext.py) and Tutoring Library/library.db.
Outputs in _build/data/dedupe/ (build_db.py loads the first two):
  similarity.jsonl        file pairs whose text overlaps   -> document_similarity
  question_matches.jsonl  Mine / College Board questions found in a file -> file_question_matches
  files.jsonl             per-file summary: estimated questions, bank matches, contained-in
  REPORT.md               counts and the estimate of unique questions not yet in a bank

Method
  Text -> lower-case letters-only words (digits are dropped: Mine's owner OCR lost most of them, and
  math/OCR noise lives there) -> overlapping 5-word shingles, hashed.
  Files vs files: shingles sampled by hash (1 in SAMPLE) give unbiased Jaccard/containment estimates
    cheaply; shingles found in > COMMON files (instructions, copyright lines) are ignored.
  Files vs questions: every shingle of every page is looked up in an index of all question shingles; a
    question matches a page when >= Q_MIN of its (non-boilerplate) shingles are on that page.
"""
import hashlib
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict

ROOT = sys.argv[1]
OUT = os.path.join(ROOT, "_build", "data", "dedupe")
os.makedirs(OUT, exist_ok=True)
K = 5
SAMPLE = 8            # keep shingles with hash % SAMPLE == 0 for file-vs-file comparison
MIN_SAMPLED = 25      # files with fewer sampled shingles (~200 words) are too short to compare
COMMON = 40           # a sampled shingle in more files than this is boilerplate
NEAR_DUP = 0.80       # Jaccard
CONTAIN = 0.80        # containment for a_contains_b
OVERLAP = 0.30        # containment worth recording
Q_MIN_SHINGLES = 8
Q_MIN = 0.60
Q_COMMON = 150        # a shingle in more questions than this is boilerplate ("which of the following")
F_COMMON = 15         # ... or in more files than this (generic wording, especially once digits are dropped)
WORD = re.compile(r"[a-z]+")


def h64(s):
    return int.from_bytes(hashlib.blake2b(s.encode(), digest_size=8).digest(), "little")


def shingles(text):
    w = WORD.findall((text or "").lower())
    return {h64(" ".join(w[i:i + K])) for i in range(len(w) - K + 1)}


# ------------------------------------------------------------------ question counting (from estimate_overlap.py)
ITEM = re.compile(r"^\s{0,12}(\d{1,3})\s?[.)]\s+\S", re.M)
LABEL = re.compile(r"(?<![\w])\(?([A-K])\s?[.)](?=\s)")
NEXT = {"A": "B", "B": "C", "C": "D", "D": "E", "F": "G", "G": "H", "H": "J", "J": "K"}


def count_choice_sets(text):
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


def count_items(text):
    total, run_max = 0, 0
    for m in ITEM.finditer(text):
        n = int(m.group(1))
        if n == 1 and run_max >= 3:
            total += run_max
            run_max = 0
        if n == run_max + 1 or (n == 1 and run_max == 0) or (run_max < n <= run_max + 3):
            run_max = n
    return total + (run_max if run_max >= 3 else 0)


def count_questions(text):
    return max(count_choice_sets(text), count_items(text))


# ------------------------------------------------------------------ load
cache = sqlite3.connect(f"file:{os.path.join(ROOT, '_build', 'data', 'fulltext.sqlite')}?mode=ro", uri=True)
lib = sqlite3.connect(f"file:{os.path.join(ROOT, 'Tutoring Library', 'library.db')}?mode=ro", uri=True)
meta = {r[0]: r[1:] for r in lib.execute("""
    SELECT f.file_id, d.document_id, d.kind, d.exam, d.relevance, f.part,
           (SELECT l.path FROM file_locations l WHERE l.file_id=f.file_id ORDER BY l.is_primary DESC LIMIT 1)
    FROM files f LEFT JOIN documents d ON d.document_id = f.document_id""")}

print("indexing bank questions ...", flush=True)
q_sh = {}
for qid, stem in lib.execute("""SELECT question_id, stem FROM question_content
                                         WHERE is_current=1 AND format IN ('owner_ocr','pdf_text_lossy','index_text')"""):
    s = shingles(stem)
    if len(s) >= Q_MIN_SHINGLES:
        q_sh.setdefault(qid, set()).update(s)
df = Counter(x for s in q_sh.values() for x in s)
q_index = defaultdict(list)
q_size = {}
for qid, s in q_sh.items():
    s = {x for x in s if df[x] <= Q_COMMON}
    if len(s) >= Q_MIN_SHINGLES:
        q_size[qid] = len(s)
        for x in s:
            q_index[x].append(qid)
del q_sh, df
print(f"  {len(q_size)} questions indexed", flush=True)

def iter_files():
    cur, pages = None, []
    for fid, page, text in cache.execute("SELECT file_id, page, text FROM pages ORDER BY file_id, page"):
        if fid != cur:
            if cur is not None:
                yield cur, pages
            cur, pages = fid, []
        pages.append((page, text))
    if cur is not None:
        yield cur, pages


def is_ref(fid):   # Mine Index.xlsx etc. hold the bank's own text
    return (meta.get(fid) or (None, None))[1] == "reference"


# pass 1: in how many files does each question shingle occur? Generic wording ("which expression is equivalent
# to") turns up in many unrelated files, especially once digits are dropped, so it is removed from the index.
print("pass 1: shingle frequency across files ...", flush=True)
file_df = Counter()
for fid, pages in iter_files():
    if not is_ref(fid):
        file_df.update({x for _, t in pages for x in shingles(t)} & q_index.keys())
q_members = defaultdict(set)
for x, qs in q_index.items():
    if file_df[x] <= F_COMMON:
        for q in qs:
            q_members[q].add(x)
q_index = defaultdict(list)
q_size = {}
for q, s in q_members.items():
    if len(s) >= Q_MIN_SHINGLES:
        q_size[q] = len(s)
        for x in s:
            q_index[x].append(q)
del q_members, file_df
print(f"  {len(q_size)} questions keep >= {Q_MIN_SHINGLES} distinctive shingles", flush=True)

print("pass 2: scanning file pages ...", flush=True)
file_sample, file_info, matches = {}, {}, []


def finish(fid, pages):
    sample, best = set(), {}
    full = "\n".join(t for _, t in pages)
    ref = is_ref(fid)
    for page, text in pages:
        sh = shingles(text)
        sample.update(x for x in sh if x % SAMPLE == 0)
        if ref:
            continue
        hits = Counter(q for x in sh for q in q_index.get(x, ()))
        for q, n in hits.items():
            sc = n / q_size[q]
            if sc >= Q_MIN and sc > best.get(q, (0, 0))[0]:
                best[q] = (sc, page)
    for q, (sc, page) in best.items():
        matches.append(dict(file_id=fid, question_id=q, page=page, score=round(sc, 3)))
    file_sample[fid] = sample
    file_info[fid] = dict(est_questions=count_questions(full), chars=len(full), bank_matches=len(best),
                          mine_matches=sum(q.startswith("mine:") for q in best), cb_matches=sum(q.startswith("cb:") for q in best))


for fid, pages in iter_files():
    finish(fid, pages)
    if len(file_info) % 500 == 0:
        print(f"  {len(file_info)} files", flush=True)
print(f"  {len(file_info)} files, {len(matches)} question matches", flush=True)

print("comparing files ...", flush=True)
inv = defaultdict(list)
for fid, s in file_sample.items():
    if len(s) >= MIN_SAMPLED:
        for x in s:
            inv[x].append(fid)
shared = Counter()
for x, fids in inv.items():
    if 1 < len(fids) <= COMMON:
        fids.sort()
        for i in range(len(fids)):
            for j in range(i + 1, len(fids)):
                shared[(fids[i], fids[j])] += 1
sizes = {}
for fid, s in file_sample.items():
    sizes[fid] = sum(1 for x in s if 1 <= len(inv.get(x, ())) <= COMMON) if len(s) >= MIN_SAMPLED else 0
pairs = []
for (a, b), n in shared.items():
    if n < 5:
        continue
    ain, bin_ = n / sizes[a], n / sizes[b]
    jac = n / (sizes[a] + sizes[b] - n)
    if jac >= NEAR_DUP:
        rel = "near_duplicate"
    elif ain >= CONTAIN:
        rel = "b_contains_a"
    elif bin_ >= CONTAIN:
        rel = "a_contains_b"
    elif max(ain, bin_) >= OVERLAP:
        rel = "overlap"
    else:
        continue
    pairs.append(dict(file_a=a, file_b=b, jaccard=round(jac, 3), a_in_b=round(ain, 3), b_in_a=round(bin_, 3), relation=rel))
print(f"  {len(pairs)} related pairs", flush=True)

# ------------------------------------------------------------------ redundancy: a file is redundant if a near-duplicate
# with a "better" representative exists, or it is contained in a larger file.
parent = {}


def find(x):
    while parent.get(x, x) != x:
        x = parent[x]
    return x


rank = lambda f: (-(file_info.get(f, {}).get("chars", 0)), f)  # noqa: E731  longest text represents the group
for p in pairs:
    if p["relation"] == "near_duplicate":
        ra, rb = find(p["file_a"]), find(p["file_b"])
        if ra != rb:
            keep, drop = sorted((ra, rb), key=rank)
            parent[drop] = keep
contained_in = {}
for p in pairs:
    if p["relation"] == "b_contains_a":
        contained_in.setdefault(p["file_a"], p["file_b"])
    elif p["relation"] == "a_contains_b":
        contained_in.setdefault(p["file_b"], p["file_a"])

with open(os.path.join(OUT, "similarity.jsonl"), "w") as f:
    for p in pairs:
        f.write(json.dumps(p) + "\n")
with open(os.path.join(OUT, "question_matches.jsonl"), "w") as f:
    for m in matches:
        f.write(json.dumps(m) + "\n")

QUESTION_KINDS = {"practice_test", "worksheet", "quiz", "answer_key", "other"}
summary = []
for fid, inf in file_info.items():
    did, kind, exam, rel, part, path = meta.get(fid, (None,) * 6)
    rep = find(fid)
    summary.append(dict(file_id=fid, path=path, kind=kind, exam=exam, relevance=rel, part=part, **inf,
                        duplicate_of=rep if rep != fid else None, contained_in=contained_in.get(fid)))
with open(os.path.join(OUT, "files.jsonl"), "w") as f:
    for s in summary:
        f.write(json.dumps(s, ensure_ascii=False) + "\n")

# ------------------------------------------------------------------ report
qfiles = [s for s in summary if s["kind"] in ("practice_test", "worksheet", "quiz", "other")
          and s["part"] in ("main", "test", "test_with_key") and s["relevance"] in ("target", "maybe")]
total = sum(s["est_questions"] for s in qfiles)
uniq = [s for s in qfiles if not s["duplicate_of"] and not s["contained_in"]]
dup_q = sum(s["est_questions"] for s in qfiles if s["duplicate_of"] or s["contained_in"])
after_dup = sum(s["est_questions"] for s in uniq)
in_bank = sum(min(s["est_questions"], s["bank_matches"]) for s in uniq)
by_exam = defaultdict(lambda: [0, 0, 0, 0])
for s in qfiles:
    e = by_exam[s["exam"] or "(none)"]
    e[0] += s["est_questions"]
    if not s["duplicate_of"] and not s["contained_in"]:
        e[1] += s["est_questions"]
        e[2] += min(s["est_questions"], s["bank_matches"])
        e[3] += s["est_questions"] - min(s["est_questions"], s["bank_matches"])
rels = Counter(p["relation"] for p in pairs)
matched_q = {m["question_id"] for m in matches}
lines = [
    "# Tier 1 duplicate detection report", "",
    f"Files with text: {len(file_info)}; related file pairs: {dict(rels)}.",
    f"Bank questions indexed: {len(q_size)} (Mine + College Board with >= {Q_MIN_SHINGLES} usable 5-word shingles); "
    f"distinct bank questions found in at least one file: {len(matched_q)} "
    f"(Mine {sum(q.startswith('mine:') for q in matched_q)}, College Board {sum(q.startswith('cb:') for q in matched_q)}).", "",
    "## Question-bearing files (practice tests, worksheets, quizzes, other; target or maybe; answer keys excluded)", "",
    "Question counts are a heuristic: numbered items or A-D / F-J choice sets in the text.", "",
    "| Step | Estimated questions |", "|---|---:|",
    f"| All files ({len(qfiles)}) | {total:,} |",
    f"| minus near-duplicate or contained copies ({len(qfiles) - len(uniq)} files) | -{dup_q:,} |",
    f"| = after removing duplicate files ({len(uniq)} files) | {after_dup:,} |",
    f"| minus questions matched to Mine / College Board | -{in_bank:,} |",
    f"| **= estimated unique questions not yet in a bank** | **{after_dup - in_bank:,}** |", "",
    "Bank matching undercounts for math-heavy questions (few words to match), so the last line is an upper bound.", "",
    "| Exam | all | after dedupe | in a bank | not in a bank |", "|---|---:|---:|---:|---:|",
]
for ex, (a, b, c, d) in sorted(by_exam.items(), key=lambda kv: -kv[1][3]):
    lines.append(f"| {ex} | {a:,} | {b:,} | {c:,} | {d:,} |")
open(os.path.join(OUT, "REPORT.md"), "w").write("\n".join(lines) + "\n")
print("\n".join(lines))
