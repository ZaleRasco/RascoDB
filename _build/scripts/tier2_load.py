"""Load Tier 2 split questions (`_build/data/tier2/<group>.jsonl`, from tier2_split.py) into library.db.

Called by build_db.py (build step 4). Per question:
  questions          bank 'document', question_id doc:<file md5>:p<page>:<number>; skipped when the LLM cleanup
                     already loaded the same id (its Markdown+LaTeX transcription is better)
  question_content   format 'ocr_split' (line-box OCR or PDF text cut at question boundaries; math is lossy),
                     verification 'unverified'
  assets             one 'question_image' per page slot (bbox = the question's slot, including figures beside it;
                     trim blank margins by ink when rendering)
  stimuli            reading passages (kind 'passage') linked to their questions
  answers            from the answer key ('answer_key_sheet' for the SSAT/ISEE master sheet)
  assessments        one 'section' per split file, items in printed order
  issues             one per question that failed a rule check (choices incomplete, numbering gap, key mismatch ...)
Files whose document comes from an excluded publisher (see local_rules.py) are never loaded.
"""
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import local_rules  # noqa: E402

RUN = "tier2-split-2026-11-16"
EXCLUDED = [e["name"] for e in local_rules.get("excluded_publishers", [])]
GROUPS = {"ssat-isee": ("answer_key_sheet", "SSAT & ISEE answers.xlsx (key columns only; student columns ignored)")}


def load(X, XM, data_dir, issues):
    n = Counter()
    have = [g for g in GROUPS if os.path.exists(os.path.join(data_dir, "tier2", f"{g}.jsonl"))]
    if not have:
        return n
    XM("INSERT INTO runs (run_id,kind,description,tool,params,started_at) VALUES (?,?,?,?,?,?)", [
        (RUN, "parse", "Tier 2: test files split into questions from OCR/PDF line boxes (columns, numbering, choice "
         "markers), answer keys attached, rule checks; no LLM", "tier2_split.py", json.dumps({"groups": have}),
         "2026-11-16")])
    files = {fid: (did, rights or "", pub or "") for fid, did, rights, pub in X(
        "SELECT f.file_id, f.document_id, d.rights, d.publisher FROM files f JOIN documents d USING(document_id)")}
    existing = {r[0] for r in X("SELECT question_id FROM questions WHERE bank='document'")}
    for g in have:
        how, _ = GROUPS[g]
        meta = {json.loads(l)["file_id"]: json.loads(l) for l in open(os.path.join(data_dir, "tier2", f"{g}-files.jsonl"))}
        items = {}
        for line in open(os.path.join(data_dir, "tier2", f"{g}.jsonl"), encoding="utf-8"):
            r = json.loads(line)
            fid = r["file_id"]
            if fid not in files:
                n["skipped_file_not_in_db"] += 1
                continue
            did, rights, pub = files[fid]
            if any(rights.startswith(name) or pub.startswith(name) for name in EXCLUDED):
                n["skipped_excluded_publisher"] += 1
                continue
            q = r["question_id"]
            if q in existing:
                n["skipped_already_loaded"] += 1
                continue
            existing.add(q)
            X("""INSERT INTO questions (question_id,bank,external_id,exam,edition,test_section,answer_format,calculator,
                 status,rights,notes) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
              (q, "document", f"{r['form']}#{r['number']}", r["exam"], r["edition"], r["test_section"],
               r["answer_format"], "unknown", "active", rights or None,
               f"page {r['page']}, printed number {r['number']}" + (" (number inferred: OCR lost it)"
                                                                    if r.get("number_inferred") else "")))
            for i, b in enumerate(r["blocks"]):
                x, y, w, h = b["bbox"]
                X("INSERT INTO assets (asset_id,file_id,page,bbox,question_id,role,run_id) VALUES (?,?,?,?,?,?,?)",
                  (f"{q}:slot{i}", fid, b["page"], json.dumps(dict(x=x, y=y, w=w, h=h)), q, "question_image", RUN))
            X("""INSERT INTO question_content (question_id,format,stem,choices,figure_note,run_id,verification)
                 VALUES (?,?,?,?,?,?,?)""",
              (q, "ocr_split", r["stem"], json.dumps(r["choices"], ensure_ascii=False) if r["choices"] else None,
               ("figure text (OCR): " + r["figure_text"]) if r.get("figure_text") else None, RUN, "unverified"))
            if r.get("passage"):
                sid = f"stim:{fid}:p{r['passage_regions'][0]['page']}:{len(r['passage'])}"
                if not X("SELECT 1 FROM stimuli WHERE stimulus_id=?", (sid,)).fetchone():
                    X("INSERT INTO stimuli (stimulus_id,kind,content,run_id,notes) VALUES (?,?,?,?,?)",
                      (sid, "passage", r["passage"], RUN, "OCR text, reading order rebuilt from line boxes"))
                    for i, pr in enumerate(r["passage_regions"]):
                        x, y, w, h = pr["bbox"]
                        X("INSERT INTO assets (asset_id,file_id,page,bbox,stimulus_id,role,run_id) VALUES (?,?,?,?,?,?,?)",
                          (f"{sid}:r{i}", fid, pr["page"], json.dumps(dict(x=x, y=y, w=w, h=h)), sid, "other", RUN))
                    n["passages"] += 1
                X("INSERT INTO question_stimuli VALUES (?,?,?)", (q, sid, "passage"))
            if r.get("answer"):
                X("INSERT INTO answers (question_id,answer,how,run_id,is_current) VALUES (?,?,?,?,1)",
                  (q, r["answer"], how, RUN))
                n["with_answer"] += 1
            if r["problems"]:
                issues.append(("question", q, "Tier 2 split: rule check failed", ", ".join(r["problems"]), RUN))
            else:
                n["passed_checks"] += 1
            items.setdefault(fid, []).append((q, r["number"]))
            n["questions"] += 1
        for fid, its in items.items():
            m = meta[fid]
            did = files[fid][0]
            title = X("SELECT title FROM documents WHERE document_id=?", (did,)).fetchone()[0]
            aid = f"asm_t2:{fid}"
            X("INSERT INTO assessments (assessment_id,kind,title,document_id,exam,edition,run_id,notes) VALUES (?,?,?,?,?,?,?,?)",
              (aid, "section", f"{title}: {m['section']}", did, m["exam"], m.get("level") and
               {"UL": "Upper Level", "ML": "Middle Level", "LL": "Lower Level"}.get(m["level"]), RUN,
               f"{len(its)} questions split by tier2_split.py; key {'attached' if m['key'] else 'not found'}"))
            XM("INSERT INTO assessment_items VALUES (?,?,?,?)",
               [(aid, i + 1, q, str(num)) for i, (q, num) in enumerate(its)])
            n["assessments"] += 1
    return n
