"""Consolidate and quality-check the LLM transcription outputs before they are loaded into library.db (read-only on inputs).

Usage: uv run --project _build python -I _build/scripts/consolidate_llm.py <project_root>

Inputs
  College Board: _build/data/transcription/out/<batch>.transcription.jsonl (+ .adjudication.jsonl corrections) and the
    check results (blind-check-results.json, rw-blind-check-results.json, checks-recovered-from-journals.json,
    cb-finish-2026-11-14-*.json; later sources win).
  OCR cleanup: _build/data/cleanup/out/<batch>.pages.jsonl (+ .verify.jsonl corrections), cleanup-run-2026-11-14.json
    (blind answers), manual-corrections.jsonl, spotcheck-sample.json (questions checked by eye).
Outputs (loaded by build_db.py)
  _build/data/transcription/cb-consolidated.jsonl, _build/data/cleanup/cleanup-consolidated.jsonl,
  _build/data/llm-load-check.md (the quality re-check report)
"""
import ast
import glob
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict

ROOT = sys.argv[1]
TR = os.path.join(ROOT, "_build", "data", "transcription")
CL = os.path.join(ROOT, "_build", "data", "cleanup")
lib = sqlite3.connect(f"file:{os.path.join(ROOT, 'Tutoring Library', 'library.db')}?mode=ro", uri=True)
report = ["# Quality re-check of LLM outputs before loading (consolidate_llm.py)", ""]


def norm_fig(figs):
    out = []
    for f in figs or []:
        if isinstance(f, dict):
            out.append({"location": f.get("location") or "", "description": f.get("description") or ""})
        elif isinstance(f, str) and f.strip():
            out.append({"location": "", "description": f})
    return out


def latex_ok(*texts):
    """Unescaped $ come in pairs and braces balance (cheap structural check)."""
    s = " ".join(t for t in texts if isinstance(t, str))
    dollars = len(re.findall(r"(?<!\\)\$", s))
    return dollars % 2 == 0 and s.count("{") == s.count("}")


PROSE = re.compile(r"\b[A-Za-z]{2,}[,.]?\s+[A-Za-z]{2,}\b")


def _fix_dollars(t, all_literal=False):
    """Escape dollar signs that are currency, not math delimiters. $$...$$ blocks are left alone. Inline $ are paired
    left to right; a pair whose content reads as prose ('13.50 per hour at her ...') means the opening $ was currency:
    escape it and pair again from the next $. An unpaired $ left at the end is escaped too."""
    if not isinstance(t, str) or "$" not in t:
        return t
    if all_literal:
        return re.sub(r"(?<!\\)\$", r"\\$", t)
    parts = re.split(r"(\$\$.*?\$\$)", t, flags=re.S)       # keep display math intact
    out = []
    for part in parts:
        if part.startswith("$$") and part.endswith("$$") and len(part) >= 4:
            out.append(part)
            continue
        pos = [m.start() for m in re.finditer(r"(?<!\\)\$", part)]
        esc, i = set(), 0
        while i < len(pos):
            if i + 1 >= len(pos):
                esc.add(pos[i]); break
            inner = re.sub(r"\\[A-Za-z]+(\{[^}]*\})?", " ", part[pos[i] + 1:pos[i + 1]])
            if PROSE.search(inner):
                esc.add(pos[i]); i += 1          # currency: the next $ starts a new pair
            else:
                i += 2
        out.append("".join("\\$" if k in esc else ch for k, ch in enumerate(part)))
    return "".join(out)


def escape_currency(rec_texts, all_literal=False):
    new = [_fix_dollars(t, all_literal) for t in rec_texts]
    return new, new != rec_texts


NORM = lambda s: re.sub(r"[\s$\\]|\\left|\\right", "", str(s)).upper().rstrip(".").replace("−", "-").replace("DFRAC", "FRAC")


def num_val(x):
    x = x.replace("FRAC{", "").replace("}{", "/").replace("}", "")
    if re.fullmatch(r"-?\d*\.?\d+(/\d*\.?\d+)?", x):
        a, _, b = x.partition("/")
        try:
            return float(a) / float(b) if b else float(a)
        except (ValueError, ZeroDivisionError):
            return None
    return None


def same_answer(a, refs):
    cand = {NORM(x) for x in re.split(r",| or |;", str(a)) if x.strip()}
    alts = {NORM(x) for r in refs for x in re.split(r",| or |;", str(r)) if x.strip()}
    if cand & alts:
        return True
    cv = [v for v in map(num_val, cand) if v is not None]
    av = [v for v in map(num_val, alts) if v is not None]
    return any(abs(c - t) < 1e-3 * max(1, abs(t)) for c in cv for t in av)


# ================================================================== College Board
qinfo = {q: (fmt, st) for q, fmt, st in lib.execute("SELECT question_id, answer_format, status FROM questions WHERE bank='cb_eqb'")}
db_ans = defaultdict(list)
for q, a, acc in lib.execute("SELECT question_id, answer, accepted FROM answers WHERE question_id LIKE 'cb:%' AND is_current=1"):
    db_ans[q].append(a)
    if acc:
        db_ans[q] += json.loads(acc)

checks, blinds = {}, {}
for f in ("blind-check-results.json", "rw-blind-check-results.json"):
    d = json.load(open(os.path.join(TR, f)))
    for b, v in d["checks"].items():
        for c in v["results"]:
            checks[c["id"]] = c
    for b, v in d["blinds"].items():
        for a in v["answers"]:
            blinds[a["id"]] = a
rec_path = os.path.join(TR, "checks-recovered-from-journals.json")
if os.path.exists(rec_path):
    checks.update(json.load(open(rec_path)))
for f in sorted(glob.glob(os.path.join(TR, "cb-finish-2026-11-14-*.json"))):
    for r in json.load(open(f)):
        for c in r.get("check") or []:
            checks[c["id"]] = c
        for a in r.get("blind") or []:
            blinds[a["id"]] = a


def batch_rank(b):           # which copy of a question to keep when it appears in several batches
    if b.startswith("pilot"):
        return 0
    if re.fullmatch(r"cb0\d\d[a-f]\d?", b):
        return 3             # content-filter splits (newest, checked)
    return 2


recs = {}
for f in sorted(glob.glob(os.path.join(TR, "out", "*.transcription.jsonl"))):
    b = os.path.basename(f).split(".")[0]
    for l in open(f, encoding="utf-8"):
        if not l.strip():
            continue
        r = json.loads(l)
        if r["id"] in recs and batch_rank(recs[r["id"]]["batch"]) > batch_rank(b):
            continue
        recs[r["id"]] = dict(r, batch=b)
corr = Counter()
for f in glob.glob(os.path.join(TR, "out", "*.adjudication.jsonl")):
    for l in open(f, encoding="utf-8"):
        if not l.strip():
            continue
        a = json.loads(l)
        r = recs.get(a["id"])
        if r and a.get("corrected") and a.get("stem"):
            r.update(stem=a["stem"], choices=a.get("choices", r.get("choices")),
                     figures=a.get("figures", r.get("figures")), corrected_by_check=a.get("verdict"))
            corr[a.get("verdict")] += 1

cb_out, cb_issue = [], Counter()
for q, r in recs.items():
    if q not in qinfo:
        cb_issue["not a College Board question in library.db (skipped)"] += 1
        continue
    fmt = qinfo[q][0]
    ch = r.get("choices") or None
    keys_ = list(ch) if isinstance(ch, dict) else []
    texts, fixed = escape_currency([r.get("stem")] + [ch[k] for k in keys_], all_literal=(r.get("source_method") == "pdf_text"))
    if fixed:
        r["stem"] = texts[0]
        ch = dict(zip(keys_, texts[1:]))
        cb_issue["currency $ escaped (fixed)"] += 1
    problems = []
    if not (r.get("stem") or "").strip():
        problems.append("empty stem")
    if fmt in ("mc4", "mc5"):
        want = 4 if fmt == "mc4" else 5
        filled = len([v for v in ch.values() if str(v).strip()]) if isinstance(ch, dict) else 0
        fig_choice = any(re.search(r"choice", (f.get("location") or "") if isinstance(f, dict) else "", re.I) for f in r.get("figures") or [])
        if filled != want and not fig_choice:
            problems.append(f"{want - filled} of {want} choices empty or missing")
    elif fmt == "numeric" and ch:
        problems.append("numeric question has choices")
    if not latex_ok(r.get("stem"), *(ch or {}).values() if isinstance(ch, dict) else []):
        problems.append("unbalanced LaTeX ($ or braces)")
    c, bl = checks.get(q), blinds.get(q)
    if c and c["status"] in ("agree", "equivalent"):
        ver = "answer_matches"
    elif c and bl and same_answer(bl["answer"], db_ans.get(q, [])):
        ver = "answer_matches"          # the stored key was malformed and has since been fixed in library.db
    elif c and c.get("verdict") in ("solver_error", "key_issue", "transcription_error", "figure_needed"):
        ver = "image_checked"           # disagreement re-checked against the image: transcription confirmed or corrected
    elif c:
        ver = "answer_mismatch"
    else:
        ver = "unverified"
    if any("choices empty" in p for p in problems) and ver != "image_checked":
        ver = "unverified"              # an answer match means little when choice text is missing
    for p in problems:
        cb_issue[p] += 1
    cb_out.append(dict(question_id=q, batch=r["batch"], source_method=r.get("source_method") or "llm_image",
                       stem=r.get("stem"), choices=ch, rationale=r.get("rationale"), figures=norm_fig(r.get("figures")),
                       flags=r.get("flags") or [], quality=r.get("quality"), corrected_by_check=r.get("corrected_by_check"),
                       check_status=c["status"] if c else None, check_verdict=c.get("verdict") if c else None,
                       blind_answer=bl["answer"] if bl else None, verification=ver, problems=problems))
with open(os.path.join(TR, "cb-consolidated.jsonl"), "w", encoding="utf-8") as fh:
    for r in cb_out:
        fh.write(json.dumps(r, ensure_ascii=False) + "\n")
active = {q for q, (f, s) in qinfo.items() if s == "active"}
have = {r["question_id"] for r in cb_out}
vc = Counter(r["verification"] for r in cb_out)
report += ["## College Board", "",
           f"- records: {len(cb_out)} (image transcriptions {sum(r['source_method'] != 'pdf_text' for r in cb_out)}, "
           f"PDF-text records {sum(r['source_method'] == 'pdf_text' for r in cb_out)}); active questions covered: "
           f"{len(active & have)} / {len(active)}; missing: {sorted(active - have)[:10]}",
           f"- verification: {dict(vc)}",
           f"- records corrected by the image re-check: {dict(corr)}",
           f"- structural problems: {dict(cb_issue) or 'none'}", ""]

# ================================================================== OCR cleanup
sel = {c["file_id"]: c for c in json.load(open(os.path.join(CL, "selection.json")))}
docmeta = {fid: (did, exam, edition, rights, src) for fid, did, exam, edition, rights, src in lib.execute(
    "SELECT f.file_id, d.document_id, d.exam, d.edition, d.rights, d.source_id FROM files f JOIN documents d USING(document_id)")}
run = json.load(open(os.path.join(CL, "cleanup-run-2026-11-14.json")))
blind = {a["qid"]: a for r in run for a in (r.get("blind") or [])}
vchecked = {v["qid"]: v["verdict"] for r in run if isinstance(r.get("verify"), list) for v in r["verify"]}
test_out = os.path.join(CL, "out-test")
for f in glob.glob(os.path.join(test_out, "*.pages.jsonl")):      # test batches: blind answers from their run
    pass
tr = os.environ.get("CLEANUP_TEST_OUTPUT", "")   # optional: raw workflow output to recover the test-run results from
tp = os.path.join(CL, "cleanup-test-2026-11-14.json")
if not os.path.exists(tp) and os.path.exists(tr):
    t = json.load(open(tr))["result"]
    json.dump(json.loads(t) if isinstance(t, str) else t, open(tp, "w"), indent=1)
if os.path.exists(tp):
    for r in json.load(open(tp)):
        for a in r.get("blind") or []:
            blind.setdefault(a["qid"], a)
        for v in (r.get("verify") if isinstance(r.get("verify"), list) else []):
            vchecked.setdefault(v["qid"], v["verdict"])
pages, keys = defaultdict(list), defaultdict(list)
for f in sorted(glob.glob(os.path.join(CL, "out", "*.pages.jsonl"))):
    for l in open(f, encoding="utf-8"):
        if l.strip():
            p = json.loads(l)
            for q in p.get("questions") or []:
                pages[p["file_id"]].append((p["page"], q))
            for k in p.get("key_entries") or []:
                keys[p["file_id"]].append(k)
fixes = {}
for f in glob.glob(os.path.join(CL, "out", "*.verify.jsonl")):
    for l in open(f, encoding="utf-8"):
        if l.strip():
            v = json.loads(l)
            if v.get("verdict") in ("corrected", "figure_added") and v.get("stem"):
                fixes[v["qid"]] = dict(v, by="llm image re-check")
manual = {}
for l in open(os.path.join(CL, "manual-corrections.jsonl"), encoding="utf-8"):
    if l.strip():
        m = json.loads(l)
        manual[m["qid"]] = m
eyes = set()
for pr, fid, pg, nq, f in json.load(open(os.path.join(CL, "spotcheck-sample.json"))):
    eyes |= {q["qid"] for p, q in pages[fid] if p == pg}
eyes |= set(manual)


def num(s):
    m = re.match(r"\d+", str(s).strip())
    return int(m.group()) if m else None


cl_out, cl_issue, kstat = [], Counter(), Counter()
for fid, qs in pages.items():
    did, exam, edition, rights, src = docmeta.get(fid, (None,) * 5)
    math_keys = [k for k in keys.get(fid, []) if re.search(r"math|cal", k.get("section", ""), re.I)]
    multi = len({k["section"] for k in math_keys}) > 1
    kmap = defaultdict(dict)
    for k in math_keys:
        sec = ("nocalc" if re.search(r"no\s*cal", k["section"], re.I) else "calc") if multi else "math"
        kmap[sec][num(k["number"])] = k["answer"]
    paper_sat = exam == "SAT" and edition != "Digital (2024+)" and "custom digital sat" not in (sel.get(fid, {}).get("path") or "").lower()
    run_i, prev = 0, None
    for pg, q in sorted(qs, key=lambda x: (x[0], num(x[1].get("number")) or 0)):
        n = num(q.get("number"))
        if n is not None and prev is not None and n < prev - 5:
            run_i += 1
        if n is not None:
            prev = n
        stem = (q.get("stem") or "").strip()
        if not stem or re.search(r"missing from the source", stem, re.I):
            cl_issue["skipped: no question text (missing from the source)"] += 1
            continue
        rec = dict(q)
        if q["qid"] in fixes:
            v = fixes[q["qid"]]
            rec.update(stem=v["stem"], choices=v.get("choices", rec.get("choices")), figures=v.get("figures", rec.get("figures")))
        if q["qid"] in manual and manual[q["qid"]].get("figures"):
            rec["figures"] = manual[q["qid"]]["figures"]
        sec = ("nocalc" if run_i == 0 else "calc") if (paper_sat and multi) else "math"
        key = kmap.get(sec, {}).get(n) if kmap else None
        b = blind.get(q["qid"])
        match = same_answer(b["answer"], [key]) if (b and key) else None
        if q["qid"] in eyes:
            ver = "human_checked"
        elif match is True:
            ver = "answer_matches"
        elif match is False:
            ver = "answer_mismatch"
        elif vchecked.get(q["qid"]) in ("ok", "corrected", "figure_added"):
            ver = "image_checked"
        else:
            ver = "unverified"
        if key is not None:
            kstat["agree" if match else "disagree"] += 1
        ch = rec.get("choices") or None
        keys_ = list(ch) if isinstance(ch, dict) else []
        texts, fixed = escape_currency([rec.get("stem")] + [ch[k] for k in keys_])
        if fixed:
            rec["stem"] = texts[0]
            ch = dict(zip(keys_, texts[1:]))
            cl_issue["currency $ escaped (fixed)"] += 1
        problems = []
        if isinstance(ch, dict) and len(ch) not in (4, 5):
            problems.append(f"{len(ch)} choices")
        if not latex_ok(rec.get("stem"), *(ch.values() if isinstance(ch, dict) else [])):
            problems.append("unbalanced LaTeX ($ or braces)")
        for p in problems:
            cl_issue[p] += 1
        fmt = "numeric" if not ch else ("mc5" if len(ch) == 5 else "mc4")
        calc = "not_allowed" if sec == "nocalc" else ("allowed" if sec in ("calc", "math") and exam in ("SAT", "ACT") else "unknown")
        cl_out.append(dict(question_id="doc:" + q["qid"], external_id=q["qid"], file_id=fid, document_id=did, page=pg,
                           number=q.get("number"), exam=exam, edition=edition, rights=rights, source_id=src,
                           answer_format=fmt, calculator=calc, stem=rec["stem"], choices=ch,
                           figures=norm_fig(rec.get("figures")), flags=q.get("flags") or [], quality=q.get("quality"),
                           corrected=("manual" if q["qid"] in manual else ("llm" if q["qid"] in fixes else None)),
                           key_answer=key, blind_answer=b["answer"] if b else None,
                           blind_confidence=b["confidence"] if b else None, verification=ver, problems=problems,
                           manual_note=manual.get(q["qid"], {}).get("explanation")))
ids = Counter(r["question_id"] for r in cl_out)
dups = [q for q, n in ids.items() if n > 1]
if dups:
    cl_issue[f"duplicate question ids (kept first): {len(dups)}"] += 1
    seen, uniq = set(), []
    for r in cl_out:
        if r["question_id"] not in seen:
            seen.add(r["question_id"])
            uniq.append(r)
    cl_out = uniq
with open(os.path.join(CL, "cleanup-consolidated.jsonl"), "w", encoding="utf-8") as fh:
    for r in cl_out:
        fh.write(json.dumps(r, ensure_ascii=False) + "\n")
vc = Counter(r["verification"] for r in cl_out)
report += ["## OCR cleanup", "",
           f"- questions: {len(cl_out)} from {len({r['file_id'] for r in cl_out})} files; with a blind answer: "
           f"{sum(r['blind_answer'] is not None for r in cl_out)}",
           f"- verification: {dict(vc)}",
           f"- blind answer vs the test's own key: {dict(kstat)}",
           f"- corrected: by the LLM image re-check {sum(r['corrected'] == 'llm' for r in cl_out)}, manually "
           f"{sum(r['corrected'] == 'manual' for r in cl_out)}",
           f"- structural problems / skips: {dict(cl_issue) or 'none'}", ""]
open(os.path.join(ROOT, "_build", "data", "llm-load-check.md"), "w", encoding="utf-8").write("\n".join(report) + "\n")
print("\n".join(report))
