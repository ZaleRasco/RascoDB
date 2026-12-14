"""Tier 1: full text of every document file, with Apple Vision OCR for pages that have no text layer.

Usage: uv run --project _build python -I _build/scripts/fulltext.py <project_root> [--workers N] [--limit N]
           [--recheck-garbled] [--ocr-all] [--redo --only-md5 X ...]   (--only-md5 must come last)
OCR runs only for the tutored subjects (relevance 'target', AP Physics, SAT Subject Test math/physics);
--ocr-all extends it to everything, including files skipped earlier (done.ocr_skipped > 0).

Reads the file list from `Tutoring Library/library.db` (read-only) and writes a resumable cache,
`_build/data/fulltext.sqlite`, keyed by file md5. Files already in the cache with the current
METHOD_VERSION are skipped, so the run can be stopped (Ctrl-C) and restarted at any time. build_db.py
loads the cache into library.db (tables file_text + fts_file_text), so a rebuild never repeats OCR.

Per format:
  pdf          pdftotext per page. A page with < MIN_ALNUM letters/digits is rendered (pdftoppm, 200 dpi,
               grey, one call per run of pages) and OCR'd with Vision (accurate) if the whole file has no text
               layer, or if the page holds a scan-sized image (pdfimages -list); blank, figure and math-heavy
               pages of text PDFs are left alone. Pages whose text layer is gibberish (broken font encoding: under
               50% dictionary words) are OCR'd too. OCR text replaces the layer only if it has more letters
               (near-empty layer) or reads clearly better (gibberish layer).
  png/jpg/...  Vision OCR (HEIC converted with sips first). Mine question images are skipped: they
               already have the owner's OCR in question_content.
  docx/doc/rtf/txt/html/odt  textutil, one page.
  xlsx         shared strings, one page.   pptx  one page per slide.
"""
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed

METHOD_VERSION = "ft-v1"
MIN_ALNUM = 80
DPI = 200
PDFTOTEXT = "/opt/homebrew/bin/pdftotext"
PDFTOPPM = "/opt/homebrew/bin/pdftoppm"
PDFINFO = "/opt/homebrew/bin/pdfinfo"
PDFIMAGES = "/opt/homebrew/bin/pdfimages"
TEXTUTIL_EXT = {"docx", "doc", "rtf", "txt", "html", "odt"}
IMAGE_EXT = {"png", "jpg", "jpeg", "heic", "tif", "tiff", "gif", "bmp"}
ALNUM = re.compile(r"[^\W_]", re.U)


def alnum(s):
    return len(ALNUM.findall(s or ""))


GARBLED = 0.5   # share of 3+-letter words found in the dictionary below which a text layer counts as gibberish
WORD3 = re.compile(r"[a-z]{3,}")
_dict = None


def plausibility(t):
    """Share of 3+-letter words that are dictionary words; None if fewer than 20 such words."""
    global _dict
    if _dict is None:
        _dict = {w.strip().lower() for w in open("/usr/share/dict/words")}
    w = WORD3.findall((t or "").lower())
    return sum(x in _dict for x in w) / len(w) if len(w) >= 20 else None


def better(ocr, layer):
    """Keep the OCR text if the text layer is near-empty and OCR has more, or if the layer is gibberish and OCR reads better."""
    if alnum(layer) < MIN_ALNUM:
        return alnum(ocr) > alnum(layer)
    po, pl = plausibility(ocr), plausibility(layer)
    return po is not None and pl is not None and po > pl + 0.2


def run(cmd, timeout=120):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return r.stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return ""


def tidy(t):
    t = (t or "").replace("\x00", "")
    t = re.sub(r"[ \t]+", " ", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


# ------------------------------------------------------------------ OCR (runs inside worker processes)
_ocr = None


def ocr_image(path):
    global _ocr
    if _ocr is None:
        from ocrmac import ocrmac  # imported lazily so the parent process never loads Vision
        _ocr = ocrmac
    res = _ocr.OCR(path, recognition_level="accurate", language_preference=["en-US"]).recognize()
    # Vision boxes are normalized with the origin bottom-left; store them top-left (x, y, w, h), the usual
    # convention for cropping a render of the same page.
    lines = [(t, round(c, 3), round(x, 4), round(1 - y - h, 4), round(w, 4), round(h, 4)) for t, c, (x, y, w, h) in res]
    return "\n".join(r[0] for r in res), lines


def pdf_pages(path, allow_ocr=True):
    info = run([PDFINFO, path], 30)
    m = re.search(r"^Pages:\s+(\d+)", info, re.M)
    if not m:
        raise RuntimeError("pdfinfo failed (encrypted or damaged PDF?)")
    n = int(m.group(1))
    raw = run([PDFTOTEXT, "-q", "-enc", "UTF-8", path, "-"], 600)
    texts = raw.split("\f")
    texts = (texts + [""] * n)[:n]
    texts = [tidy(t) for t in texts]
    low = [i for i, t in enumerate(texts, 1) if alnum(t) < MIN_ALNUM]
    todo = low
    if low and len(low) < n:
        # The file has a text layer: low-text pages are usually blank, figure or math-heavy pages, where OCR
        # adds little. OCR only those that carry a large (scan-sized) image.
        big = scanned_pages(path)
        if big is not None:
            todo = [i for i in low if i in big]
    # Broken font encodings give text layers of gibberish ("IPXNBOZ" for "How many"): OCR those pages too.
    garbled = [i for i, t in enumerate(texts, 1) if alnum(t) >= MIN_ALNUM and (plausibility(t) or 1) < GARBLED]
    todo = sorted(set(todo) | set(garbled))
    skipped = 0
    if not allow_ocr:            # outside the tutored subjects: keep the text layer only
        skipped, todo = len(todo), []
    out = [[i, "pdftotext", t] for i, t in enumerate(texts, 1)]
    boxes = {}
    with tempfile.TemporaryDirectory() as td:
        for a, b in runs(todo):
            # one pdftoppm call per run of consecutive pages (re-opening a big PDF per page is slow)
            base = os.path.join(td, f"r{a}")
            subprocess.run([PDFTOPPM, "-q", "-r", str(DPI), "-gray", "-png", "-f", str(a), "-l", str(b), path, base],
                           capture_output=True, timeout=60 + 30 * (b - a + 1))
            for fn in os.listdir(td):
                m = re.fullmatch(rf"r{a}-0*(\d+)\.png", fn)
                if not m:
                    continue
                i = int(m.group(1))
                png = os.path.join(td, fn)
                o, lines = ocr_image(png)
                o = tidy(o)
                os.remove(png)
                if 1 <= i <= n and better(o, out[i - 1][2]):
                    out[i - 1][1:] = ["vision_ocr", o]
                    boxes[i] = lines
    return [tuple(x) for x in out], boxes, skipped


def scanned_pages(path, min_pixels=1_000_000):
    """Pages holding an image of at least min_pixels (a letter page scanned at 150 dpi is ~2.1M). None if unknown."""
    try:
        r = subprocess.run([PDFIMAGES, "-list", path], capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        return None
    if r.returncode != 0:
        return None
    pages = set()
    for line in r.stdout.decode("utf-8", "replace").splitlines()[2:]:
        f = line.split()
        if len(f) > 4 and f[0].isdigit() and f[3].isdigit() and f[4].isdigit() and int(f[3]) * int(f[4]) >= min_pixels:
            pages.add(int(f[0]))
    return pages


def runs(nums):
    nums = sorted(nums)
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1 and j - i < 49:
            j += 1
        yield nums[i], nums[j]
        i = j + 1


def image_pages(path, ext):
    if ext in ("heic", "tif", "tiff", "gif", "bmp"):
        with tempfile.TemporaryDirectory() as td:
            png = os.path.join(td, "i.png")
            subprocess.run(["/usr/bin/sips", "-s", "format", "png", path, "--out", png], capture_output=True, timeout=120)
            if not os.path.exists(png):
                return [], {}
            t, lines = ocr_image(png)
            return [(1, "vision_ocr", tidy(t))], {1: lines}
    t, lines = ocr_image(path)
    return [(1, "vision_ocr", tidy(t))], {1: lines}


def xml_text(z, name):
    return re.sub(r"<[^>]+>", " ", z.read(name).decode("utf-8", "replace"))


def office_pages(path, ext):
    with zipfile.ZipFile(path) as z:
        if ext == "xlsx":
            if "xl/sharedStrings.xml" not in z.namelist():
                return []
            return [(1, "ooxml", tidy(xml_text(z, "xl/sharedStrings.xml")))]
        slides = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                        key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
        return [(i, "ooxml", tidy(xml_text(z, n))) for i, n in enumerate(slides, 1)]


def process(job):
    file_id, path, ext, allow_ocr = (*job, True)[:4]
    t0 = time.time()
    boxes, skipped = {}, 0
    try:
        if ext == "pdf":
            pages, boxes, skipped = pdf_pages(path, allow_ocr)
        elif ext in IMAGE_EXT:
            if allow_ocr:
                pages, boxes = image_pages(path, ext)
            else:
                pages, skipped = [], 1
        elif ext in TEXTUTIL_EXT:
            pages = [(1, "textutil", tidy(run(["/usr/bin/textutil", "-convert", "txt", "-stdout", path])))]
        elif ext in ("xlsx", "pptx"):
            pages = office_pages(path, ext)
        else:
            pages = []
        err = None
    except Exception as e:  # one bad file never stops the run
        pages, boxes, err = [], {}, f"{type(e).__name__}: {e}"[:300]
    return file_id, pages, boxes, skipped, err, round(time.time() - t0, 1)


# ------------------------------------------------------------------ main
CACHE_SCHEMA = """
CREATE TABLE IF NOT EXISTS pages (file_id TEXT NOT NULL, page INTEGER NOT NULL, method TEXT NOT NULL,
                                  text TEXT NOT NULL, PRIMARY KEY (file_id, page));
CREATE TABLE IF NOT EXISTS done (file_id TEXT PRIMARY KEY, version TEXT NOT NULL, path TEXT, format TEXT,
                                 n_pages INTEGER, ocr_pages INTEGER, chars INTEGER, seconds REAL, error TEXT,
                                 finished_at TEXT);
-- One row per Vision OCR line of every page whose text came from OCR (method = 'vision_ocr'), in Vision's
-- order. Box = normalized page coordinates, origin top-left. Pages OCR'd before boxes were kept
-- (2026-11-13, first ~10,500 pages) have no rows here: re-run their files with --redo when needed.
CREATE TABLE IF NOT EXISTS ocr_lines (file_id TEXT NOT NULL, page INTEGER NOT NULL, line_no INTEGER NOT NULL,
                                      text TEXT NOT NULL, conf REAL, x REAL, y REAL, w REAL, h REAL,
                                      PRIMARY KEY (file_id, page, line_no));
"""


def main():
    root = sys.argv[1]
    args = sys.argv[2:]
    workers = int(args[args.index("--workers") + 1]) if "--workers" in args else 4
    limit = int(args[args.index("--limit") + 1]) if "--limit" in args else None
    only = set(args[args.index("--only-md5") + 1:]) if "--only-md5" in args else None
    redo = "--redo" in args                   # ignore the cache for the selected files (e.g. to backfill boxes)

    lib = sqlite3.connect(f"file:{os.path.join(root, 'Tutoring Library', 'library.db')}?mode=ro", uri=True)
    qimg = {r[0] for r in lib.execute("SELECT file_id FROM assets WHERE role = 'question_image'")}
    rows = [r for r in lib.execute("""
        SELECT f.file_id, MIN(l.path), f.format, COALESCE(f.pages, 1)
        FROM files f JOIN file_locations l ON l.file_id = f.file_id AND l.location = 'backup'
        GROUP BY f.file_id""") if r[0] not in qimg]
    ok_ext = {"pdf", "xlsx", "pptx"} | TEXTUTIL_EXT | IMAGE_EXT
    cache_path = os.path.join(root, "_build", "data", "fulltext.sqlite")
    cache = sqlite3.connect(cache_path)
    cache.executescript(CACHE_SCHEMA)
    if "ocr_skipped" not in [c[1] for c in cache.execute("PRAGMA table_info(done)")]:
        cache.execute("ALTER TABLE done ADD COLUMN ocr_skipped INTEGER")   # pages left un-OCR'd by the subject scope
    # OCR scope (user decision 2026-11-13): only the tutored subjects. Everything else keeps its digital text;
    # its scans stay un-OCR'd (done.ocr_skipped > 0) until a run with --ocr-all.
    ocr_all = "--ocr-all" in args
    scope = {r[0] for r in lib.execute("""
        SELECT f.file_id FROM files f JOIN documents d ON d.document_id = f.document_id
        WHERE d.relevance = 'target' OR d.exam LIKE 'AP Physics%'
           OR (d.exam = 'SAT Subject Test' AND EXISTS (SELECT 1 FROM file_locations l WHERE l.file_id = f.file_id
               AND (lower(l.path) LIKE '%math%' OR lower(l.path) LIKE '%level%' OR lower(l.path) LIKE '%/m1/%'
                    OR lower(l.path) LIKE '%/m2/%' OR lower(l.path) LIKE '%phys%')))""")}
    have = {r[0] for r in cache.execute("SELECT file_id FROM done WHERE version = ?", (METHOD_VERSION,))}
    skipped_before = {r[0] for r in cache.execute("SELECT file_id FROM done WHERE ocr_skipped > 0")}
    # files skipped earlier whose (re-)labels now put them in scope are redone; --ocr-all redoes all skipped files
    have -= skipped_before if ocr_all else (skipped_before & scope)
    if "--recheck-garbled" in args:
        # files cached before gibberish detection existed whose text-layer pages read as gibberish
        only = {fid for fid, t in cache.execute("SELECT file_id, text FROM pages WHERE method = 'pdftotext'")
                if alnum(t) >= MIN_ALNUM and (plausibility(t) or 1) < GARBLED and (ocr_all or fid in scope)}
        redo = True
        print(f"--recheck-garbled: {len(only)} files", flush=True)
    if redo and only is not None:
        have -= only
    jobs = [(fid, os.path.join(root, p), fmt, pg) for fid, p, fmt, pg in rows
            if fmt in ok_ext and fid not in have and (only is None or fid in only)
            and os.path.isfile(os.path.join(root, p))]
    jobs.sort(key=lambda j: -j[3])  # big files first so the tail of the run is short
    if limit:
        jobs = jobs[:limit]
    print(f"{len(rows)} files in library.db; {len(have)} already cached; {len(jobs)} to do "
          f"({sum(j[3] for j in jobs if j[2] == 'pdf')} PDF pages; {sum(1 for j in jobs if ocr_all or j[0] in scope)} "
          f"files in OCR scope{' (--ocr-all)' if ocr_all else ''}) with {workers} workers", flush=True)

    t0, done, ocr_total = time.time(), 0, 0
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(process, (*j[:3], ocr_all or j[0] in scope)): j for j in jobs}
        for fut in as_completed(futs):
            fid, pages, boxes, skipped, err, secs = fut.result()
            j = futs[fut]
            n_ocr = sum(1 for p in pages if p[1] == "vision_ocr")
            ocr_total += n_ocr
            cache.execute("DELETE FROM pages WHERE file_id = ?", (fid,))
            cache.executemany("INSERT INTO pages VALUES (?,?,?,?)", [(fid, p, m, t) for p, m, t in pages if t])
            cache.execute("DELETE FROM ocr_lines WHERE file_id = ?", (fid,))
            cache.executemany("INSERT INTO ocr_lines VALUES (?,?,?,?,?,?,?,?,?)",
                              [(fid, p, k, *ln) for p, lines in boxes.items() for k, ln in enumerate(lines, 1)])
            cache.execute("""INSERT OR REPLACE INTO done (file_id, version, path, format, n_pages, ocr_pages, chars,
                             seconds, error, finished_at, ocr_skipped) VALUES (?,?,?,?,?,?,?,?,?,datetime('now'),?)""",
                          (fid, METHOD_VERSION, os.path.relpath(j[1], root), j[2], len(pages), n_ocr,
                           sum(len(t) for _, _, t in pages), secs, err, skipped))
            cache.commit()
            done += 1
            if done % 100 == 0 or done == len(jobs) or secs > 60:
                el = time.time() - t0
                print(f"{done}/{len(jobs)} files, {ocr_total} pages OCR'd, {el / 60:.1f} min"
                      + (f"  [{secs:.0f}s {os.path.basename(j[1])}]" if secs > 60 else ""), flush=True)
    errs = cache.execute("SELECT COUNT(*) FROM done WHERE error IS NOT NULL").fetchone()[0]
    print(f"done in {(time.time() - t0) / 60:.1f} min; files with errors: {errs}", flush=True)


if __name__ == "__main__":
    main()
