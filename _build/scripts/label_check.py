"""Cross-check the rule-based document labels (classify.py) against each file's full text. Free, local, read-only.

Usage: uv run --project _build python -I _build/scripts/label_check.py <project_root>

Reads Tutoring Library/library.db (documents, files, file_text). Writes _build/data/label-check/:
  files.jsonl   per file: label, text features, text-based class, agree / disagree, exam signals
  REPORT.md     agreement by label, the main kinds of disagreement, examples

Text classes (from the text only, never from the label or path):
  test           >= 0.4 A-D / F-J choice sets per page (>= 5 in all), or >= 1.5 numbered items per page
  key            dense number->letter pairs ("12. B", "3)C"), explanation phrases or scoring-guideline points
                 ("1 point"), few full choice sets
  (free-response tests count as test: >= 3 "(a)"-style parts, >= 0.5 per page, with task verbs)
  test_with_key  test-like, plus a block of key pairs or explanations
  prose          text, but neither of the above (notes, books, lessons, passages, word lists)
  little_text    < 50 words in the whole file (blank, image-only out of OCR scope, or a cover page)
"""
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

ROOT = sys.argv[1]
OUT = os.path.join(ROOT, "_build", "data", "label-check")
os.makedirs(OUT, exist_ok=True)
lib = sqlite3.connect(f"file:{os.path.join(ROOT, 'Tutoring Library', 'library.db')}?mode=ro", uri=True)

from textclass import EXAMS, FAMILY, features, text_class  # noqa: E402

# what each label should look like in the text (None = label carries no expectation)
EXPECT = {
    "practice_test": {"test", "test_with_key"}, "quiz": {"test", "test_with_key"},
    "worksheet": {"test", "test_with_key"}, "answer_key": {"key", "test_with_key"},
    "notes": {"prose"}, "lesson_plan": {"prose"}, "book": None, "other": None, "reference": None,
    "question_bank_export": None, "question_bank": None,
}

rows = lib.execute("""
    SELECT f.file_id, f.part, f.format, d.document_id, d.kind, d.exam, d.relevance,
           (SELECT l.path FROM file_locations l WHERE l.file_id=f.file_id ORDER BY l.is_primary DESC LIMIT 1)
    FROM files f JOIN documents d ON d.document_id=f.document_id
    WHERE f.file_id NOT IN (SELECT file_id FROM assets WHERE role='question_image')""").fetchall()
texts = defaultdict(list)
for fid, t in lib.execute("SELECT file_id, text FROM file_text ORDER BY file_id, page"):
    texts[fid].append(t)

out = []
for fid, part, fmt, did, kind, exam, rel, path in rows:
    if fmt not in ("pdf", "docx", "doc", "rtf", "txt", "odt", "xlsx", "pptx", "png", "jpg", "jpeg", "heic"):
        continue
    pages = texts.get(fid, [])
    f = features(pages)
    tc = text_class(f) if pages else "little_text"
    label = "answer_key" if part == "key" else "practice_test" if part == "test" else kind
    exp = EXPECT.get(label)
    agree = None if exp is None or tc == "little_text" else tc in exp
    full = "\n".join(pages)
    mentions = {k: len(r.findall(full)) for k, r in EXAMS.items()}
    top = max(mentions, key=mentions.get)
    fam = FAMILY.get(exam)
    exam_flag = None
    if mentions[top] >= 5 and top != fam and (fam is None or mentions.get(fam, 0) == 0):
        exam_flag = f"text mentions {top} x{mentions[top]}; labelled {exam or 'none'}"
    out.append(dict(file_id=fid, document_id=did, path=path, part=part, label=label, exam=exam, relevance=rel,
                    text_class=tc, agree=agree, exam_flag=exam_flag, **{k: f[k] for k in
                    ("pages", "words", "choice_sets", "items", "key_pairs", "key_dense_pages", "expl", "frq_parts", "frq_verbs", "scoring", "sg_pages", "q_pages")}))

with open(os.path.join(OUT, "files.jsonl"), "w", encoding="utf-8") as fh:
    for r in out:
        fh.write(json.dumps(r, ensure_ascii=False) + "\n")

# ------------------------------------------------------------------ report
by_label = defaultdict(Counter)
for r in out:
    by_label[r["label"]][r["text_class"]] += 1
classes = ["test", "test_with_key", "key", "prose", "little_text"]
L = ["# Label cross-check: rule-based kind vs what the text looks like", "",
     f"{len(out)} files (Mine question images excluded). Text classes come from the text only; see label_check.py.", "",
     "| Label (rules) | files | " + " | ".join(classes) + " | agree* |", "|---|---:|" + "---:|" * (len(classes) + 1)]
for lab, c in sorted(by_label.items(), key=lambda kv: -sum(kv[1].values())):
    n = sum(c.values())
    exp = EXPECT.get(lab)
    judged = n - c["little_text"]
    ag = f"{sum(c[x] for x in exp) / judged:.0%}" if exp and judged else "–"
    L.append(f"| {lab} | {n} | " + " | ".join(str(c[x]) for x in classes) + f" | {ag} |")
L += ["", "*agree = share of files with text whose text class fits the label (labels without an expectation: –).",
      "Disagreement is a *candidate* mislabel, not proof: the text heuristics have their own errors (the judged sample measures both).", ""]

tgt = [r for r in out if r["relevance"] == "target"]
other_testy = [r for r in tgt if r["label"] == "other" and r["text_class"] in ("test", "test_with_key", "key")]
test_prose = [r for r in tgt if r["label"] in ("practice_test", "quiz", "worksheet") and r["text_class"] == "prose"]
key_testy = [r for r in tgt if r["label"] == "answer_key" and r["text_class"] == "test"]
exam_flags = [r for r in out if r["exam_flag"]]
L += ["## Main candidate mislabels (target files)", "",
      f"- labelled **other** but the text looks like a test or key: **{len(other_testy)}** "
      f"({Counter(r['text_class'] for r in other_testy)})",
      f"- labelled test/quiz/worksheet but the text is **prose**: **{len(test_prose)}**",
      f"- labelled **answer key** but the text looks like a test without a key: **{len(key_testy)}**",
      f"- exam label contradicted by the text (another exam named >= 5 times, the labelled one never): **{len(exam_flags)}** "
      f"({Counter(r['exam_flag'].split(';')[0] for r in exam_flags).most_common(6)})", ""]


def ex(rs, k=8):
    rs = sorted(rs, key=lambda r: -r["words"])[:k]
    return [f"  - `{r['path']}` ({r['pages']} p; {r['choice_sets']} choice sets, {r['items']} items, "
            f"{r['key_pairs']} key pairs{'; ' + r['exam_flag'] if r['exam_flag'] else ''})" for r in rs]


for title, rs in (("other → looks like test/key", other_testy), ("test → looks like prose", test_prose),
                  ("answer key → looks like a test", key_testy), ("exam contradicted", exam_flags)):
    L += [f"### {title} (largest first)"] + ex(rs) + [""]
open(os.path.join(OUT, "REPORT.md"), "w", encoding="utf-8").write("\n".join(L) + "\n")
print("\n".join(L[:len(by_label) + 12]))
print("\n".join(L[len(by_label) + 12:len(by_label) + 20]))
