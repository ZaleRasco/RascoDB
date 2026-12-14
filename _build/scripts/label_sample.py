"""Draw a stratified, label-blind sample of target files for judging label accuracy (read-only).

Usage: uv run --project _build python -I _build/scripts/label_sample.py <project_root> [--seed S]
Writes _build/data/label-check/sample_key.jsonl (ids with the hidden labels) and sample_view.txt (what the judge
sees: path, pages, excerpts from the first, a middle and the last page; no label, no text class).
"""
import json, os, random, sqlite3, sys
ROOT = sys.argv[1]
seed = int(sys.argv[sys.argv.index("--seed") + 1]) if "--seed" in sys.argv else 11
D = os.path.join(ROOT, "_build", "data", "label-check")
rows = [json.loads(l) for l in open(os.path.join(D, "files.jsonl"), encoding="utf-8")]
rows = [r for r in rows if r["relevance"] == "target" and r["text_class"] != "little_text"]
QUOTA = {"practice_test": 22, "other": 16, "answer_key": 10, "quiz": 8, "worksheet": 8, "notes": 6, "book": 5, "lesson_plan": 5}
rng = random.Random(seed)
sample = []
for lab, n in QUOTA.items():
    pool = [r for r in rows if r["label"] == lab]
    sample += rng.sample(pool, min(n, len(pool)))
rng.shuffle(sample)
lib = sqlite3.connect(f"file:{os.path.join(ROOT, 'Tutoring Library', 'library.db')}?mode=ro", uri=True)
view = []
with open(os.path.join(D, "sample_key.jsonl"), "w", encoding="utf-8") as fk:
    for i, r in enumerate(sample, 1):
        fk.write(json.dumps(dict(n=i, **{k: r[k] for k in ("file_id", "path", "label", "exam", "text_class", "pages")}),
                            ensure_ascii=False) + "\n")
        pages = [t for (t,) in lib.execute("SELECT text FROM file_text WHERE file_id=? ORDER BY page", (r["file_id"],))]
        pick = sorted({0, len(pages) // 2, len(pages) - 1})
        lim = {0: 650}.get
        ex = " ‖ ".join(f"[p{j + 1}] " + " ".join(pages[j].split())[: (650 if j == 0 else 300)] for j in pick)
        view.append(f"#{i} | {r['path']} | {r['pages']} pages\n{ex}\n")
open(os.path.join(D, "sample_view.txt"), "w", encoding="utf-8").write("\n".join(view))
print(len(sample), "files ->", os.path.join(D, "sample_view.txt"))
