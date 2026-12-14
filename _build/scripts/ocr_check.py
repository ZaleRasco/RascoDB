"""Check Tier 1 OCR quality (read-only on library.db and the full-text cache).

Usage: uv run --project _build python -I _build/scripts/ocr_check.py <project_root> [--bench N] [--samples N] [--seed S]

Writes _build/data/ocr-check/ : index.html (page image next to its OCR text), metrics.json, and page images.

1. Benchmark: N random pages from PDFs with a clean digital text layer are rendered and OCR'd exactly as
   fulltext.py would; the OCR words are compared with the text layer (bag of words, so reading order does
   not matter). This is a best case: crisp renders, not scans.
2. Plausibility for every OCR'd page: share of its words (letters only, >= 3 letters) found in the system
   dictionary (/usr/share/dict/words) plus the bank's own vocabulary.
3. Samples: random OCR'd pages plus the lowest-scoring ones, shown side by side for a human to judge.
"""
import html
import importlib.util
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
import tempfile
from collections import Counter

ROOT = sys.argv[1]
args = sys.argv[2:]
opt = lambda k, d: int(args[args.index(k) + 1]) if k in args else d  # noqa: E731
N_BENCH, N_SAMPLES, SEED = opt("--bench", 40), opt("--samples", 16), opt("--seed", 7)
OUT = os.path.join(ROOT, "_build", "data", "ocr-check")
os.makedirs(OUT, exist_ok=True)
rng = random.Random(SEED)

spec = importlib.util.spec_from_file_location("ft", os.path.join(ROOT, "_build", "scripts", "fulltext.py"))
ft = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ft)

cache = sqlite3.connect(f"file:{os.path.join(ROOT, '_build', 'data', 'fulltext.sqlite')}?mode=ro", uri=True)
lib = sqlite3.connect(f"file:{os.path.join(ROOT, 'Tutoring Library', 'library.db')}?mode=ro", uri=True)
meta = {r[0]: r[1:] for r in lib.execute("""
    SELECT f.file_id, d.exam, d.kind, (SELECT l.path FROM file_locations l WHERE l.file_id=f.file_id ORDER BY l.is_primary DESC LIMIT 1)
    FROM files f LEFT JOIN documents d ON d.document_id=f.document_id""")}

TOK = re.compile(r"[a-z0-9]+")
WORD3 = re.compile(r"[a-z]{3,}")
DICT = {w.strip().lower() for w in open("/usr/share/dict/words")}
for (stem,) in lib.execute("SELECT stem FROM question_content WHERE format='pdf_text_lossy'"):
    DICT.update(WORD3.findall((stem or "").lower()))   # College Board text: clean modern vocabulary


def plaus(text):
    w = WORD3.findall(text.lower())
    return (sum(x in DICT for x in w) / len(w), len(w)) if w else (None, 0)


def render(path, page, out_png, dpi):
    base = out_png[:-4]
    subprocess.run([ft.PDFTOPPM, "-q", "-r", str(dpi), "-gray", "-png", "-f", str(page), "-l", str(page),
                    "-singlefile", path, base], capture_output=True, timeout=300)
    return os.path.exists(out_png)


# ------------------------------------------------------------------ 1. benchmark against digital text layers
print(f"benchmark: OCR {N_BENCH} digital-text pages ...", flush=True)
cand = cache.execute("""SELECT p.file_id, p.page, p.text FROM pages p JOIN done d USING(file_id)
                        WHERE d.format='pdf' AND p.method='pdftotext' AND length(p.text) BETWEEN 800 AND 6000""").fetchall()
cand = [c for c in cand if meta.get(c[0], (None, None, None))[1] in ("practice_test", "worksheet", "quiz", "book", "answer_key")]
rng.shuffle(cand)
bench, seen_files = [], set()
with tempfile.TemporaryDirectory() as td:
    for fid, page, ref in cand:
        if len(bench) >= N_BENCH:
            break
        if fid in seen_files:          # one page per file, for variety
            continue
        seen_files.add(fid)
        png = os.path.join(td, "b.png")
        if not render(os.path.join(ROOT, meta[fid][2]), page, png, ft.DPI):
            continue
        ocr = ft.tidy(ft.ocr_image(png)[0])
        r, o = Counter(TOK.findall(ref.lower())), Counter(TOK.findall(ocr.lower()))
        hit = sum((r & o).values())
        bench.append(dict(path=meta[fid][2], page=page, exam=meta[fid][0], ref_words=sum(r.values()),
                          recall=round(hit / max(1, sum(r.values())), 3), precision=round(hit / max(1, sum(o.values())), 3)))
bench.sort(key=lambda b: b["recall"])
tot_ref = sum(b["ref_words"] for b in bench)
w_recall = sum(b["recall"] * b["ref_words"] for b in bench) / max(1, tot_ref)
w_prec = sum(b["precision"] * b["ref_words"] for b in bench) / max(1, tot_ref)
med = sorted(b["recall"] for b in bench)[len(bench) // 2] if bench else None

# ------------------------------------------------------------------ 2. plausibility of every OCR'd page
print("plausibility of all OCR'd pages ...", flush=True)
ocr_pages = cache.execute("SELECT file_id, page, text FROM pages WHERE method='vision_ocr'").fetchall()
scores = []
for fid, page, text in ocr_pages:
    s, n = plaus(text)
    if s is not None and n >= 20:
        scores.append((s, fid, page, n))
scores.sort()
buckets = Counter("<50%" if s < .5 else "50-70%" if s < .7 else "70-85%" if s < .85 else "85-95%" if s < .95 else ">=95%"
                  for s, *_ in scores)
digital = [plaus(t)[0] for _, _, t in cand[:2000] if plaus(t)[1] >= 20]
digital_med = sorted(digital)[len(digital) // 2] if digital else None
scan_med = scores[len(scores) // 2][0] if scores else None

# ------------------------------------------------------------------ 3. side-by-side samples
print("rendering samples ...", flush=True)
rand = rng.sample(scores, min(N_SAMPLES, len(scores)))
worst = scores[:max(4, N_SAMPLES // 4)]
items = [("random", x) for x in sorted(rand, key=lambda x: -x[0])] + [("lowest score", x) for x in worst]
text_of = {(f, p): t for f, p, t in ocr_pages}
cards = []
for i, (why, (s, fid, page, n)) in enumerate(items):
    png = os.path.join(OUT, f"s{i:02d}.png")
    path = meta.get(fid, (None, None, "?"))[2]
    full = os.path.join(ROOT, path)
    if path.lower().endswith(".pdf"):
        ok = render(full, page, png, 110)
    else:
        ok = subprocess.run(["/usr/bin/sips", "-Z", "1400", "-s", "format", "png", full, "--out", png],
                            capture_output=True).returncode == 0
    cards.append(f"""<section><h3>{i + 1}. {html.escape(why)} · plausibility {s:.0%} · {n} words</h3>
<p class=path>{html.escape(path)} · page {page} · {html.escape(str(meta.get(fid, ('',))[0] or ''))}</p>
<div class=row><div class=img>{'<img src="' + os.path.basename(png) + '">' if ok else '(no image)'}</div>
<pre>{html.escape(text_of[(fid, page)])}</pre></div></section>""")

metrics = dict(benchmark_pages=len(bench), benchmark_word_recall=round(w_recall, 3), benchmark_word_precision=round(w_prec, 3),
               benchmark_median_recall=med, benchmark_worst=bench[:5], ocr_pages_scored=len(scores),
               plausibility_buckets=dict(buckets), plausibility_median_ocr=scan_med, plausibility_median_digital_text=digital_med)
json.dump(metrics, open(os.path.join(OUT, "metrics.json"), "w"), indent=1)
bench_rows = "".join(f"<tr><td>{b['recall']:.0%}</td><td>{b['precision']:.0%}</td><td>{b['ref_words']}</td>"
                     f"<td>{html.escape(b['path'])} p{b['page']}</td></tr>" for b in bench)
open(os.path.join(OUT, "index.html"), "w").write(f"""<!doctype html><meta charset=utf-8><title>OCR check</title>
<style>body{{font:14px -apple-system,sans-serif;margin:24px;max-width:1500px}}.row{{display:flex;gap:16px}}
.img{{flex:1}}.img img{{width:100%;border:1px solid #ccc}}pre{{flex:1;white-space:pre-wrap;background:#f6f6f6;padding:8px;
font-size:12px;max-height:1100px;overflow:auto}}.path{{color:#666}}section{{border-top:2px solid #ddd;margin-top:24px}}
td{{padding:2px 8px}}</style>
<h1>Tier 1 OCR check</h1>
<p><b>Benchmark</b> ({len(bench)} digital pages, rendered and OCR'd, compared with their text layer, word order ignored):
word recall <b>{w_recall:.1%}</b>, precision <b>{w_prec:.1%}</b>. Best case: crisp renders, not scans.</p>
<p><b>Plausibility</b> (share of 3+-letter words that are dictionary words) over {len(scores)} OCR'd pages:
median <b>{scan_med:.0%}</b> (digital text layers score {digital_med:.0%} on the same measure). Buckets: {dict(sorted(buckets.items()))}</p>
<details><summary>Benchmark pages</summary><table><tr><th>recall</th><th>precision</th><th>words</th><th>page</th></tr>{bench_rows}</table></details>
{''.join(cards)}""")
print(json.dumps({k: v for k, v in metrics.items() if k != "benchmark_worst"}, indent=1))
print("worst benchmark pages:", json.dumps(bench[:5], indent=0))
print("->", os.path.join(OUT, "index.html"))
