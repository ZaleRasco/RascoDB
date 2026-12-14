"""Extract metadata + leading text from every document in the backup (read-only).

Usage: python3 -I extract.py <backup_dir> <out.jsonl>
Skips SharedWithMe/mine/ximages (30k question images) and .DS_Store files.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor

backup, out_path = sys.argv[1], sys.argv[2]
SNIPPET = 1500
PDFTOTEXT = "/opt/homebrew/bin/pdftotext"
PDFINFO = "/opt/homebrew/bin/pdfinfo"
WS = re.compile(r"\s+")


def clean(t):
    return WS.sub(" ", t or "").strip()[:SNIPPET]


def run(cmd, timeout=30):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return r.stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return ""


def xml_text(zf, names):
    parts = []
    for n in names:
        try:
            parts.append(re.sub(r"<[^>]+>", " ", zf.read(n).decode("utf-8", "replace")))
        except KeyError:
            pass
        if sum(len(p) for p in parts) > SNIPPET * 3:
            break
    return " ".join(parts)


def text_of(path, ext):
    if ext == "pdf":
        info = run([PDFINFO, path], 15)
        m = re.search(r"^Pages:\s+(\d+)", info, re.M)
        pages = int(m.group(1)) if m else None
        return clean(run([PDFTOTEXT, "-q", "-l", "3", "-enc", "UTF-8", path, "-"])), pages
    if ext in ("docx", "doc", "rtf", "txt", "html", "odt"):
        return clean(run(["/usr/bin/textutil", "-convert", "txt", "-stdout", path])), None
    if ext in ("xlsx", "pptx"):
        try:
            with zipfile.ZipFile(path) as z:
                if ext == "xlsx":
                    return clean(xml_text(z, ["xl/sharedStrings.xml"])), None
                slides = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                                key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[1]).group(1)))
                return clean(xml_text(z, slides)), len(slides)
        except (zipfile.BadZipFile, OSError):
            return "", None
    return "", None


def process(rel):
    path = os.path.join(backup, rel)
    ext = rel.rsplit(".", 1)[-1].lower() if "." in os.path.basename(rel) else ""
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    try:
        text, pages = text_of(path, ext)
    except Exception as e:  # never let one bad file stop the run
        text, pages = f"[extraction error: {type(e).__name__}]", None
    return {"path": rel, "ext": ext, "size": os.path.getsize(path), "md5": h.hexdigest(),
            "mtime": os.path.getmtime(path), "pages": pages, "text": text}


def main():
    rels = []
    for top in ("MyDrive", "SharedWithMe"):
        for root, dirs, files in os.walk(os.path.join(backup, top)):
            relroot = os.path.relpath(root, backup)
            if relroot.startswith(os.path.join("SharedWithMe", "mine", "ximages")):
                dirs[:] = []
                continue
            for fn in files:
                if fn != ".DS_Store":
                    rels.append(os.path.join(relroot, fn))
    print(f"{len(rels)} files", flush=True)
    done = 0
    with open(out_path, "w", encoding="utf-8") as out, ProcessPoolExecutor(max_workers=8) as ex:
        for rec in ex.map(process, rels, chunksize=16):
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            done += 1
            if done % 1000 == 0:
                print(f"{done}/{len(rels)}", flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    main()
