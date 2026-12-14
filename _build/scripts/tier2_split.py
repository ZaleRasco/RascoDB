"""Tier 2: split test files into questions from line boxes, attach answer keys, and run rule checks. No LLM.

Usage: _build/.venv/bin/python -I _build/scripts/tier2_split.py <project_root> --group ssat-isee [--only CODE ...]
       (--group selects the file set; see GROUPS)

Input:  `_build/data/fulltext.sqlite` (ocr_lines boxes for OCR'd pages); digital pages get line boxes from
        `pdftotext -bbox-layout`. Pages OCR'd before boxes existed are reported as `no_boxes` (backfill them
        with fulltext.py --redo --only-md5).
Output: `_build/data/tier2/<group>.jsonl` (one record per question), `<group>-files.jsonl` (per file: sections,
        checks), and `<group>-REPORT.md`. build_db.py loads the jsonl (bank 'document', question_id
        doc:<md5>:p<page>:<number>, the same scheme as the LLM cleanup, which wins when both exist).

Method per file:
  1. Lines with normalized boxes per page; running headers/footers (text repeated on 3+ pages, top/bottom 7%,
     "GO ON TO THE NEXT PAGE", bare page numbers) are dropped.
  2. Question anchors: a line starting with "<n>." / "<n>)" whose n continues the sequence (n = last+1, or
     last+2/+3 flagged as a gap, or 1 after a full section = new section). Anchor x positions are clustered into
     columns; every line goes to the column whose start is nearest at or left of it, then columns are read left
     to right, top to bottom. Lines far right of a single-column layout (figure labels, "use this space") are
     kept as side text of the question whose vertical span contains them.
  3. Choices: "(A)" / "A)" / "A." markers at line start; ACT-style F–K letters allowed. Lines after the last
     choice that are not indented like a choice are inter-question text; 150+ letters of it is a passage
     (stimulus) for the following questions.
  4. Checks per question: choices complete for the exam's format, key letter present and among the choices,
     stem not empty; per section: numbering 1..N with no gaps, N equal to the key's length.
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections import Counter, defaultdict
from html import unescape

PDFTOTEXT = "/opt/homebrew/bin/pdftotext"
ROOT = None

# ----------------------------------------------------------------------------------------------- file sets
SSAT_ISEE_RE = re.compile(r"/(SSAT|ISEE)-(UL|ML|LL)/([^/]+)\.pdf$")
SECTION_CODE = re.compile(r"^(?P<test>[A-Za-z]*\d+)-(?P<sec>\d)(?P<kind>[a-z]+)$")
SUBJECT = {"m": "Quantitative", "q": "Quantitative Reasoning", "v": "Verbal", "r": "Reading", "e": "Essay"}
LEVEL = {"UL": "Upper Level", "ML": "Middle Level", "LL": "Lower Level"}


def ssat_isee_files(lib, ft):
    """Section files named <test>-<n><kind>.pdf in the SSAT-xx / ISEE-xx folders, one per md5."""
    rows = ft.execute("select file_id, path from done where path like '%SSAT-%' or path like '%ISEE-%'").fetchall()
    out = {}
    for fid, path in rows:
        m = SSAT_ISEE_RE.search(path)
        if not m:
            continue
        exam, lvl, name = m.groups()
        name = name.replace("Pson", "Pson").strip()
        c = SECTION_CODE.match(name)
        if not c or c["kind"] == "e":          # essays have no questions
            continue
        if fid in out:
            continue
        # ISEE section 'm' is Mathematics Achievement, 'q' Quantitative Reasoning; SSAT 'm' is Quantitative
        subj = SUBJECT.get(c["kind"][0], c["kind"])
        if exam == "ISEE" and c["kind"][0] == "m":
            subj = "Mathematics Achievement"
        out[fid] = dict(file_id=fid, path=path, exam=exam, level=lvl, edition=LEVEL[lvl], code=name,
                        section=subj, max_choice="E" if exam == "SSAT" else "D")
    return list(out.values())


GROUPS = {"ssat-isee": ssat_isee_files}

# ----------------------------------------------------------------------------------------------- keys
KEY_XLSX = "MyDrive/SSAT & ISEE answers.xlsx"
CODE_HDR = re.compile(r"^[A-Za-z]*\d+-\d[a-z]+$")


def load_ssat_isee_keys():
    """{(sheet, code): {n: letter}} from the master answer sheet. Only columns headed by a section code are
    read; student response columns (headed by first names or blank) are ignored and never stored."""
    from openpyxl import load_workbook
    wb = load_workbook(os.path.join(ROOT, KEY_XLSX), read_only=True, data_only=False)
    keys = {}
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        if len(rows) < 3:
            continue
        hdr = rows[1]
        for j, h in enumerate(hdr):
            if not isinstance(h, str) or not CODE_HDR.match(h.strip()):
                continue
            k = {}
            for r in rows[2:]:
                n = r[0] if r else None
                v = r[j] if j < len(r) else None
                if not isinstance(n, (int, float)) or not isinstance(v, str):
                    continue
                v = v.strip().upper()
                if re.fullmatch(r"[A-E]", v):
                    k[int(n)] = v
            if k:
                keys[(ws.title, h.strip())] = k
    return keys

# ----------------------------------------------------------------------------------------------- lines


def pdftotext_lines(path):
    """{page: [(text, x, y, w, h)]} normalized to the page size, from pdftotext -bbox-layout."""
    try:
        xml = subprocess.run([PDFTOTEXT, "-bbox-layout", path, "-"], capture_output=True, text=True,
                             timeout=180).stdout
    except subprocess.TimeoutExpired:
        return {}
    pages = {}
    for pn, pm in enumerate(re.finditer(r'<page width="([\d.]+)" height="([\d.]+)">(.*?)</page>', xml, re.S), 1):
        W, H = float(pm[1]), float(pm[2])
        lines = []
        for lm in re.finditer(r'<line xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</line>',
                              pm[3], re.S):
            words = [unescape(w) for w in re.findall(r"<word[^>]*>(.*?)</word>", lm[5], re.S)]
            t = " ".join(words).strip()
            if t:
                x0, y0, x1, y1 = (float(v) for v in lm.groups()[:4])
                lines.append((t, x0 / W, y0 / H, (x1 - x0) / W, (y1 - y0) / H))
        pages[pn] = lines
    return pages


def file_lines(ft, f):
    """{page: [line dict]} using OCR boxes where the page was OCR'd, pdftotext boxes otherwise."""
    methods = dict(ft.execute("select page, method from pages where file_id=?", (f["file_id"],)).fetchall())
    boxes = defaultdict(list)
    for p, t, x, y, w, h in ft.execute("select page, text, x, y, w, h from ocr_lines where file_id=? "
                                       "order by page, line_no", (f["file_id"],)):
        boxes[p].append((t, x, y, w, h))
    digital = None
    pages, missing = {}, []
    for p in sorted(methods):
        if methods[p] == "vision_ocr":
            if p in boxes:
                pages[p] = boxes[p]
            else:
                missing.append(p)
        else:
            if digital is None:
                digital = pdftotext_lines(os.path.join(ROOT, f["path"]))
            pages[p] = digital.get(p, [])
    out = {p: [dict(t=t.strip(), x=x, y=y, w=w, h=h, page=p) for t, x, y, w, h in ls if t.strip()]
           for p, ls in pages.items()}
    return out, missing


PAGE_NO = re.compile(r"^\d{1,3}$")
FOOTER = re.compile(r"(go|co|g0) on to the next page|^stop\b|^page \d+|use this space for figuring|"
                    r"^do not (write|turn)|^continue\b|^go on\b", re.I)


def norm(t):
    return re.sub(r"[\W\d_]+", " ", t.lower()).strip()


def drop_furniture(pages):
    """Remove running headers/footers: repeated text near the top/bottom, page numbers, 'go on' lines."""
    rep = Counter()
    for ls in pages.values():
        for n in {norm(l["t"]) for l in ls if l["y"] < 0.16 or l["y"] > 0.88}:
            if n:
                rep[n] += 1
    many = {n for n, c in rep.items() if c >= 3 and len(pages) >= 3}
    out = {}
    for p, ls in pages.items():
        keep = []
        for l in ls:
            n = norm(l["t"])
            edge = l["y"] < 0.16 or l["y"] > 0.88
            page_no = PAGE_NO.match(l["t"].strip()) and (l["y"] < 0.1 or l["y"] > 0.9)
            if FOOTER.search(l["t"].strip()) or page_no or (edge and n in many) or l["y"] < 0.03 or l["y"] > 0.965:
                continue
            keep.append(l)
        out[p] = keep
    return out

# ----------------------------------------------------------------------------------------------- split


ANCHOR = re.compile(r"^\s*(\d{1,3})\s*[.)]\s*(.*)$")
SECTION_HDR = re.compile(r"^\s*section\s+\d|^\s*\d+\s+questions\b|^\s*time\W+\d+\s+minutes", re.I)
QC_DIRECTIONS = re.compile(r"quantity in column [ab]\b|compare the quantity in column a", re.I)
QC_NOISE = re.compile(r"^\s*[A-D]O?\s+if\s+the\b|^\s*column [ab]\s*(column [ab])?\s*$|^\s*directions\b", re.I)
MULTI = re.compile(r"(?:^|\s)[\(\[]([A-K])[\)\]]\s*")
CHOICE = re.compile(r"^\s*[\(\[]?\s*([A-K])\s*[\)\].]\s*(.*)$")


def marker(l):
    return bool(ANCHOR.match(l["t"]) and len(l["t"]) > 3) or bool(CHOICE.match(l["t"]))


def column_split(ls):
    """x of the gutter of a two-column page, or None. The gutter is the x in 0.35–0.65 crossed by the fewest
    lines; both sides need question/choice markers (so figure labels beside a one-column layout don't count)."""
    if len(ls) < 12:
        return None
    best = None
    for i in range(35, 66):
        s = i / 100
        left = [l for l in ls if l["x"] + l["w"] <= s + 0.01]
        right = [l for l in ls if l["x"] >= s - 0.01]
        if len(left) < 6 or len(right) < 6:
            continue
        if sum(map(marker, left)) < 2 or sum(map(marker, right)) < 2:
            continue
        # full-width lines above or below the two columns (titles, a passage) don't count against the gutter
        y0, y1 = min(l["y"] for l in right), max(l["y"] for l in right)
        cross = sum(1 for l in ls if l["x"] < s - 0.01 and l["x"] + l["w"] > s + 0.01 and y0 <= l["y"] <= y1)
        if best is None or cross < best[0]:
            best = (cross, s)
    if best and best[0] <= 0.12 * len(ls):
        return best[1]
    return None


def order_page(ls, prev_cols):
    """Lines in reading order (left column, then right), each tagged with its column and a 'side' flag.
    Lines crossing the gutter (titles, instructions) go first, in the left column."""
    s = column_split(ls)
    for l in ls:
        l["col"] = 1 if s is not None and l["x"] >= s - 0.01 else 0
    if s is None:
        # one column: text starting far right of the question text is figure/side text
        xs = sorted(l["x"] for l in ls if marker(l))
        x0 = xs[len(xs) // 4] if xs else min((l["x"] for l in ls), default=0)
        for l in ls:
            l["side"] = l["x"] > x0 + 0.33
    else:
        for l in ls:
            l["side"] = False
    main = sorted([l for l in ls if not l["side"]], key=lambda l: (l["col"], round(l["y"], 3), l["x"]))
    side = [l for l in ls if l["side"]]
    return main, side, s


def synth_question(buf, n, passage):
    """Rebuild question n from lines whose number OCR dropped: a run of choice markers A, B, C... (3+), with
    the stem being the lines just above the first marker (up to 6, no big vertical gap). Returns None if the
    lines don't look like a question."""
    letters = "ABCDEFGHJK"
    idx = [i for i, l in enumerate(buf) if CHOICE.match(l["t"])]
    seq = [CHOICE.match(buf[i]["t"])[1] for i in idx]
    if len(idx) < 3 or seq[0] not in "AF" or any(letters.index(b) != letters.index(a) + 1
                                                    for a, b in zip(seq, seq[1:])):
        return None
    first = idx[0]
    stem_i = first
    while stem_i > 0 and first - stem_i < 6:
        a, b = buf[stem_i - 1], buf[stem_i]
        if a["page"] != b["page"] or b["y"] - (a["y"] + a["h"]) > 0.03 or CHOICE.match(a["t"]):
            break
        stem_i -= 1
    if stem_i == first:
        return None
    q = dict(n=n, gap=0, x=buf[stem_i]["x"], col=buf[stem_i].get("col", 0), page=buf[stem_i]["page"],
             stem=[l["t"] for l in buf[stem_i:first]], choices={}, order=[], lines=list(buf[stem_i:]),
             passage=passage, stem_from_anchor=False, clines=[], qc=False, inferred=True)
    for l in buf[first:]:
        c = CHOICE.match(l["t"])
        if c and (not q["order"] or letters.index(c[1]) > letters.index(q["order"][-1])):
            q["choices"][c[1]] = [c[2]] if c[2] else []
            q["order"].append(c[1])
            q["clines"].append((c[1], l))
        elif q["order"]:
            q["choices"][q["order"][-1]].append(l["t"])
            q["clines"].append((None, l))
    q["rest"] = buf[:stem_i]
    return q


def split_multi(ls):
    """A line like "(A) 12   (B) 15" becomes one line per choice; x is interpolated along the line."""
    out = []
    for l in ls:
        ms = list(MULTI.finditer(l["t"]))
        letters = [m[1] for m in ms]
        if len(ms) < 2 or ms[0].start() > 1 or letters != sorted(letters):
            out.append(l)
            continue
        n = len(l["t"])
        for i, m in enumerate(ms):
            end = ms[i + 1].start() if i + 1 < len(ms) else n
            seg = l["t"][m.start():end].strip()
            frac0, frac1 = m.start() / n, end / n
            out.append(dict(l, t=seg, x=l["x"] + l["w"] * frac0, w=l["w"] * (frac1 - frac0)))
    return out


GUTTER = {}     # page -> gutter x of a two-column page (None for one column); set by split_file


def split_file(pages, max_choice):
    """Walk the file's lines; return sections [[question dict]] and the passages."""
    letters_all = "ABCDEFGHJK"
    sections, cur, last = [], [], 0
    q = None
    passage_buf, passage = [], None
    in_choice = None
    prev_cols = None
    side_by_page = {}
    header_seen = False     # a section header since the last question (needed for a restart at 1)
    qc = False              # inside ISEE-style quantitative comparisons (content printed before the number)

    def close_q():
        nonlocal q
        if q:
            rebuild_choices(q)
            cur.append(q)
        q = None

    for p in sorted(pages):
        pages[p] = split_multi(pages[p])
        main, side, prev_cols = order_page(pages[p], prev_cols)
        side_by_page[p] = side
        GUTTER[p] = prev_cols
        for l in main:
            t = l["t"]
            if SECTION_HDR.search(t):
                header_seen = True
            if QC_DIRECTIONS.search(t):
                qc = True
            a = ANCHOR.match(t)
            n = int(a[1]) if a else None
            # a line starting with a number is a question anchor only if it continues the sequence
            is_anchor = False
            has_text = bool(a and re.search(r"[A-Za-z]{2}", a[2]))
            if a and n is not None:
                if n == last + 1 or (last and last + 1 < n <= last + 3):
                    is_anchor = True
                elif n == 1 and last >= 5 and has_text and header_seen:
                    is_anchor = True
                elif last == 0 and q is None and 1 < n <= 60 and has_text:
                    is_anchor = True        # file starts mid-section (missing pages); flagged below
                # a number indented like choice text is a choice value ("1.1"), not a question
                if is_anchor and in_choice and p == q["page"] and l["x"] > in_choice[1] + 0.015 \
                        and l["col"] == q["col"]:
                    is_anchor = False
                # continuation lines like "30. If each side ..." indented deeper than real anchors
                if is_anchor and q and abs(l["x"] - q["x"]) > 0.03 and l["col"] == q["col"] and p == q["page"] and n != 1:
                    is_anchor = False
            if is_anchor:
                close_q()
                if n == 1 and last >= 5:
                    sections.append(cur)
                    cur = []
                    passage = None
                    qc = False
                # a number lost by OCR: the skipped question's lines sit in the between-question text
                if n == last + 2 and passage_buf:
                    sq = synth_question(passage_buf, last + 1, passage)
                    if sq:
                        passage_buf = sq.pop("rest")
                        rebuild_choices(sq)
                        cur.append(sq)
                        last = last + 1
                stolen = []
                if qc and not has_text:
                    # comparison content sits between the previous number and this one
                    prev = cur[-1] if cur else None
                    if prev and prev.get("qc"):      # only comparisons have content after their number
                        a0 = prev["lines"][0]
                        keep = [prev["lines"][0]]
                        for x in prev["lines"][1:]:
                            (stolen if x["page"] == p and x["y"] > a0["y"] + 0.012 else keep).append(x)
                        prev["lines"] = keep
                        prev["stem"] = [prev["stem"][0]] if prev["stem"] and prev["stem_from_anchor"] else []
                        prev["stem"] += [x["t"] for x in keep[1:]]
                    stolen += [x for x in passage_buf if x["page"] == p and l["y"] - 0.09 < x["y"]
                               and not QC_DIRECTIONS.search(x["t"]) and not QC_NOISE.search(x["t"])]
                    passage_buf = [x for x in passage_buf if x not in stolen]
                if passage_buf:
                    txt = " ".join(x["t"] for x in passage_buf)
                    if len(re.findall(r"[A-Za-z]", txt)) >= 150:
                        passage = dict(text=txt, regions=regions(passage_buf), first=n)
                    passage_buf = []
                q = dict(n=n, gap=n - last - 1 if last and n > last + 1 else 0, x=l["x"], col=l["col"],
                         page=p, stem=[a[2]] if a[2] else [], choices={}, order=[], lines=[l], passage=passage,
                         stem_from_anchor=bool(a[2]), clines=[], qc=qc and not has_text)
                if stolen:
                    stolen.sort(key=lambda x: (round(x["y"], 3), x["x"]))
                    q["stem"] = [x["t"] for x in stolen] + q["stem"]
                    q["lines"] += stolen
                last, in_choice, header_seen = n, None, False
                continue
            if q is None:
                passage_buf.append(l)       # instructions or a passage before the first question
                continue
            c = CHOICE.match(t)
            if c and c[1] in letters_all and (not q["order"] or letters_all.index(c[1]) >
                                               letters_all.index(q["order"][-1])):
                q["choices"][c[1]] = [c[2]] if c[2] else []
                q["order"].append(c[1])
                q["lines"].append(l)
                q["clines"].append((c[1], l))
                in_choice = (c[1], l["x"], l["y"] + l["h"])
                continue
            if in_choice:
                letter, cx, bottom = in_choice
                last_letter = q["order"][-1]
                done = last_letter in (max_choice, "K") or (max_choice == "D" and last_letter == "J")
                prev_l = q["lines"][-1]
                cont = (l["x"] >= cx - 0.005 and l["y"] >= prev_l["y"] - 0.012 and l["y"] - bottom < 0.035 and l["page"] == prev_l["page"]
                        and l["col"] == prev_l["col"])
                if cont and (not done or l["x"] > cx + 0.01):
                    q["choices"][letter].append(t)
                    q["lines"].append(l)
                    q["clines"].append((None, l))
                    in_choice = (letter, cx, l["y"] + l["h"])
                    continue
                if done or not cont:
                    passage_buf.append(l)   # after the last choice: text between questions
                    continue
            elif q["order"]:
                passage_buf.append(l)
                continue
            if passage_buf and not q["order"]:
                q["stem"].extend(x["t"] for x in passage_buf)
                q["lines"].extend(passage_buf)
                passage_buf = []
            q["stem"].append(t)
            q["lines"].append(l)
    close_q()
    if cur:
        sections.append(cur)
    # side text (figure labels) goes to the question on that page whose span contains it
    for sec in sections:
        for qq in sec:
            qq["side"] = []
    allq = [qq for sec in sections for qq in sec]
    for p, side in side_by_page.items():
        on_page = [qq for qq in allq if any(l["page"] == p for l in qq["lines"])]
        for l in side:
            best = None
            for qq in on_page:
                ys = [x["y"] for x in qq["lines"] if x["page"] == p]
                if min(ys) - 0.02 <= l["y"] <= max(ys) + 0.12:
                    best = qq
            if best is None and on_page:
                best = min(on_page, key=lambda qq: min(abs(x["y"] - l["y"]) for x in qq["lines"] if x["page"] == p))
            if best:
                best["side"].append(l)
    return sections


QC_CHOICES = {"A": "The quantity in Column A is greater.", "B": "The quantity in Column B is greater.",
              "C": "The two quantities are equal.",
              "D": "The relationship cannot be determined from the information given."}


def rebuild_choices(q):
    """Choice values printed on their own line ("(B)" then "$10") belong to the marker nearest in height, not to
    the marker read just before them; multi-line choices still continue the marker above."""
    if q.get("qc") and not q["order"]:
        q["choices"] = {k: [v] for k, v in QC_CHOICES.items()}
        q["order"] = list("ABCD")
        return
    marks = [(k, l) for k, l in q["clines"] if k]
    if not marks or not any(not CHOICE.match(l["t"])[2].strip() for k, l in marks):
        return              # every marker has its text on the same line: keep the reading-order result
    text = {k: [CHOICE.match(l["t"])[2]] if CHOICE.match(l["t"])[2].strip() else [] for k, l in marks}
    for k, l in q["clines"]:
        if k:
            continue
        same = [(kk, ll) for kk, ll in marks if ll["page"] == l["page"]]
        if not same:
            continue
        cy = l["y"] + l["h"] / 2
        kk, ll = min(same, key=lambda m: abs(m[1]["y"] + m[1]["h"] / 2 - cy))
        if abs(ll["y"] + ll["h"] / 2 - cy) > max(ll["h"], l["h"]) * 0.8:
            above = [m for m in same if m[1]["y"] <= l["y"] + 0.002]
            if above:
                kk = max(above, key=lambda m: m[1]["y"])[0]
        text[kk].append(l["t"])
    q["choices"] = text


def regions(lines):
    """[{page, bbox:[x,y,w,h]}] union of line boxes per page and column, padded."""
    by = defaultdict(list)
    for l in lines:
        by[(l["page"], l.get("col", 0))].append(l)
    out = []
    for (p, _), ls in sorted(by.items()):
        x0 = min(l["x"] for l in ls) - 0.01
        y0 = min(l["y"] for l in ls) - 0.008
        x1 = max(l["x"] + l["w"] for l in ls) + 0.01
        y1 = max(l["y"] + l["h"] for l in ls) + 0.008
        out.append(dict(page=p, bbox=[round(max(0, x0), 4), round(max(0, y0), 4),
                                      round(min(1, x1) - max(0, x0), 4), round(min(1, y1) - max(0, y0), 4)]))
    return out

# ----------------------------------------------------------------------------------------------- checks


def expected_letters(max_choice, n_choices_seen):
    return list("ABCDE"[: "ABCDE".index(max_choice) + 1])


def add_blocks(sections, pages):
    """Each question's slot per page: from the previous question's bottom (or the column's top) to the next
    question's top (or the column's bottom), across the column (full width for one-column pages, which keeps
    figures drawn beside the text). This is the region to crop when printing the original question."""
    allq = [q for sec in sections for q in sec]
    by = defaultdict(list)
    for q in allq:
        for l in q["lines"]:
            by[(l["page"], l["col"])].append(q)
    figure_q = lambda q: bool(q["side"]) or bool(re.search(r"\bfigure\b|\bgraph\b|\bshown\b|\bdiagram\b|"
                                                         r"\bchart\b|\btable\b|\bbelow\b|\babove\b",
                                                         " ".join(q["stem"]), re.I))
    for (p, c), qs in by.items():
        seen, order = set(), []
        for q in qs:
            if id(q) not in seen:
                seen.add(id(q))
                order.append(q)
        ls = [l for l in pages.get(p, [])]
        col_ls = [l for l in ls if l.get("col", 0) == c] or ls
        g = GUTTER.get(p)
        # slot width: the whole column (whole page for one column); the renderer trims blank margins by ink
        x0, x1 = (0.02, 0.98) if g is None else ((0.02, g) if c == 0 else (g, 0.98))
        top_all = min(l["y"] for l in col_ls) - 0.01
        bot_all = max(l["y"] + l["h"] for l in col_ls) + 0.01
        spans = []
        for q in order:
            ys = [l for l in q["lines"] if l["page"] == p and l["col"] == c]
            spans.append((min(l["y"] for l in ys), max(l["y"] + l["h"] for l in ys)))
        for i, q in enumerate(order):
            if i:
                t = spans[i - 1][1] + 0.003
            elif re.search(r"\babove\b", " ".join(q["stem"]), re.I):
                t = max(top_all, spans[i][0] - 0.3)     # figure printed above the first question on the page
            else:
                t = spans[i][0] - 0.01
            if i + 1 < len(order):
                b = spans[i + 1][0] - 0.008
            else:   # last on the page/column: stop below the choices unless a figure may follow
                b = min(bot_all, spans[i][1] + (0.2 if figure_q(q) else 0.015))
            t, b = max(0.0, t), min(1.0, max(b, spans[i][1] + 0.005))
            q.setdefault("blocks", []).append(dict(page=p, bbox=[round(max(0, x0), 4), round(t, 4),
                                                                 round(min(1, x1) - max(0, x0), 4), round(b - t, 4)]))


def check(sections, key, max_choice):
    recs, sec_checks = [], []
    for si, sec in enumerate(sections):
        nums = [q["n"] for q in sec]
        gaps = [q["n"] for q in sec if q["gap"]]
        sc = dict(section=si + 1, count=len(sec), first=nums[0] if nums else None, last=nums[-1] if nums else None,
                  gaps=gaps, key_len=len(key) if key else None)
        sc["ok"] = bool(sec) and nums[0] == 1 and not gaps and (not key or len(key) == nums[-1])
        sec_checks.append(sc)
        for q in sec:
            want = expected_letters(max_choice, len(q["order"]))
            problems = []
            if q["order"] != want:
                problems.append("choices:" + "".join(q["order"]))
            blank = [k for k in q["order"] if not tidy(" ".join(q["choices"].get(k, [])))]
            if blank and not q.get("qc"):
                problems.append("blank_choices:" + "".join(blank))
            if not " ".join(q["stem"]).strip() and not q["side"]:
                problems.append("empty_stem")
            ans = key.get(q["n"]) if key and len(sections) == 1 else None
            if key and len(sections) == 1:
                if ans is None:
                    problems.append("no_key")
                elif ans not in q["order"]:
                    problems.append("key_not_in_choices")
            elif key:
                problems.append("key_ambiguous_sections")
            if q["gap"]:
                problems.append(f"gap_before:{q['gap']}")
            recs.append(dict(q=q, answer=ans, problems=problems, section=si + 1))
    return recs, sec_checks


def tidy(s):
    return re.sub(r"\s+", " ", s).strip()


def to_record(f, r):
    q = r["q"]
    choices = {k: tidy(" ".join(v)) for k, v in q["choices"].items()}
    return dict(
        question_id=f"doc:{f['file_id']}:p{q['page']}:{q['n']}", file_id=f["file_id"], path=f["path"],
        exam=f["exam"], edition=f["edition"], test_section=f["section"], form=f.get("code"), number=q["n"],
        page=q["page"], stem=tidy(" ".join(q["stem"])), choices=choices, figure_text=tidy(" ".join(
            l["t"] for l in q["side"])), has_figure=bool(re.search(r"\bfigure\b|\bgraph\b|\bshown\b|\bdiagram\b",
                                                                  " ".join(q["stem"]), re.I)) or bool(q["side"]),
        passage=q["passage"]["text"] if q["passage"] else None,
        passage_regions=q["passage"]["regions"] if q["passage"] else None,
        regions=regions(q["lines"] + q["side"]), blocks=sorted(q.get("blocks", []), key=lambda b: b["page"]),
        answer=r["answer"],
        answer_format="mc5" if f["max_choice"] == "E" else "mc4", quantitative_comparison=bool(q.get("qc")),
        number_inferred=bool(q.get("inferred")),
        problems=r["problems"], ok=not r["problems"])

# ----------------------------------------------------------------------------------------------- main


def main():
    global ROOT
    ROOT = os.path.abspath(sys.argv[1])
    args = sys.argv[2:]
    group = args[args.index("--group") + 1]
    only = set(args[args.index("--only") + 1:]) if "--only" in args else None
    lib = sqlite3.connect(f"file:{ROOT}/Tutoring Library/library.db?mode=ro", uri=True)
    ft = sqlite3.connect(f"file:{ROOT}/_build/data/fulltext.sqlite?mode=ro", uri=True)
    files = GROUPS[group](lib, ft)
    if only:
        files = [f for f in files if f["code"] in only or f["file_id"] in only]
    keys = load_ssat_isee_keys() if group == "ssat-isee" else {}
    outdir = os.path.join(ROOT, "_build/data/tier2")
    os.makedirs(outdir, exist_ok=True)
    qout = open(os.path.join(outdir, f"{group}.jsonl"), "w")
    fout = open(os.path.join(outdir, f"{group}-files.jsonl"), "w")
    tot = Counter()
    prob = Counter()
    for f in sorted(files, key=lambda f: f["path"]):
        pages, missing = file_lines(ft, f)
        sheet = f"{f['exam']}-{f['level']}"
        key = keys.get((sheet, f["code"]))
        pages = drop_furniture(pages)
        sections = split_file(pages, f["max_choice"]) if pages else []
        add_blocks(sections, pages)
        recs, sc = check(sections, key, f["max_choice"])
        nq = len(recs)
        nok = sum(not r["problems"] for r in recs)
        for r in recs:
            qout.write(json.dumps(to_record(f, r)) + "\n")
            for pr in r["problems"]:
                prob[pr.split(":")[0]] += 1
        fout.write(json.dumps(dict(file_id=f["file_id"], path=f["path"], code=f["code"], exam=f["exam"],
                                   level=f["level"], section=f["section"], pages=len(pages), no_boxes=missing,
                                   key=bool(key), key_len=len(key) if key else 0, questions=nq, ok=nok,
                                   sections=sc)) + "\n")
        tot["files"] += 1
        tot["questions"] += nq
        tot["ok"] += nok
        tot["files_with_key"] += bool(key)
        tot["files_sections_ok"] += all(s["ok"] for s in sc) and bool(sc)
        tot["files_no_boxes"] += bool(missing)
    print(json.dumps(dict(tot), indent=1))
    print("problems:", dict(prob.most_common()))


if __name__ == "__main__":
    main()
