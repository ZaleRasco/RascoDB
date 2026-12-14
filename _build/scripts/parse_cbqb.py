"""Parse College Board Educator Question Bank PDF exports into one JSON record per question block.

Usage: python3 -I parse_cbqb.py <out.jsonl> <pdf> [<pdf> ...]
Read-only on the PDFs. Uses pdftotext (raw order) page by page.
"""
import json
import os
import re
import subprocess
import sys

PDFTOTEXT = "/opt/homebrew/bin/pdftotext"
TESTS = ["Reading and Writing", "Math"]
DOMAINS = ["Information and Ideas", "Craft and Structure", "Expression of Ideas", "Standard English Conventions",
           "Algebra", "Advanced Math", "Problem-Solving and Data Analysis", "Geometry and Trigonometry"]
ASSESS = ["PSAT/NMSQT & PSAT 10", "PSAT/NMSQT", "PSAT 10", "PSAT 8/9", "SAT"]
HDR = re.compile(
    r"Question ID\s+([0-9a-f]{8})\s+Assessment\s+Test\s+Domain\s+Skill\s+Difficulty\s+"
    r"(" + "|".join(re.escape(a) for a in ASSESS) + r")\s+(" + "|".join(TESTS) + r")\s+"
    r"(" + "|".join(re.escape(d) for d in sorted(DOMAINS, key=len, reverse=True)) + r")\s+(.*?)\s+ID:\s*\1", re.S)
QID = re.compile(r"Question ID:?\s+([0-9a-f]{8})")
# Answers and choices that the export renders only as images or prints wrongly were read by eye from
# the page. They are copyrighted question content, so they live in local_rules.json, keyed by question ID.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import local_rules  # noqa: E402
MANUAL_ANSWERS = local_rules.get("cbqb_manual_answers", {})
MANUAL_CHOICES = local_rules.get("cbqb_manual_choices", {})


def parse_header(block, qid):
    """Return assessment/test/domain/skill/difficulty for old (2-column) and new (1 value per line) layouts."""
    res = {"assessment": None, "test": None, "domain": None, "skill": None, "difficulty": None, "end": 0, "layout": None}
    h = HDR.match(block)
    if h:
        res.update(assessment=h.group(2), test=h.group(3), domain=h.group(4), skill=" ".join(h.group(5).split()),
                   end=h.end(), layout="old")
        return res
    m = re.search(r"\bDifficulty\s*\n(.*?)\n\s*Question\s*\n", block, re.S)
    if not m:
        return res
    lines = [l.strip() for l in m.group(1).split("\n") if l.strip()]
    for i, l in enumerate(lines):
        if l in ("Easy", "Medium", "Hard"):
            res["difficulty"] = l; del lines[i]; break
    # assessment and test are single lines; domain and skill columns may wrap and interleave
    if lines and lines[0] in ASSESS:
        res["assessment"] = lines.pop(0)
    if lines and lines[0] in TESTS:
        res["test"] = lines.pop(0)
    for d in sorted(DOMAINS, key=len, reverse=True):
        rem, skill = d, []
        for l in lines:
            if rem and rem.startswith(l):
                rem = rem[len(l):].strip()
            else:
                skill.append(l)
        if rem == "":
            res["domain"], res["skill"] = d, " ".join(skill) or None
            break
    else:
        res["skill"] = " ".join(lines) or None
    res["end"] = m.end()
    res["layout"] = "new"
    return res


def split_sections(block):
    """Split a new-layout question block into stem / choices / rationale (text is lossy: math is dropped)."""
    out = {"stem": None, "choices": None, "rationale": None, "rationale_letter": None}
    m = re.search(r"\n\s*Question\s*\n(.*)", block, re.S)
    if not m:
        return out
    rest = m.group(1)
    r = re.search(r"\n\s*Rationale\s*\n(.*)$", rest, re.S)
    if r:
        out["rationale"] = " ".join(r.group(1).split()) or None
        rest = rest[:r.start()]
        lm = re.search(r"Choice ([A-D]) is (?:the (?:best|correct) answer|correct)", out["rationale"] or "")
        out["rationale_letter"] = lm.group(1) if lm else None
    rest = re.split(r"\n\s*Correct Answer:", rest)[0]
    a = re.search(r"\n\s*Answer\s*\n(.*)$", rest, re.S)
    if a:
        stem, ans = rest[:a.start()], a.group(1)
        parts = re.split(r"(?:^|\n)[ \t]*([A-D])\.[ \t]*", "\n" + ans)
        ch = {}
        for i in range(1, len(parts) - 1, 2):
            ch[parts[i]] = " ".join(parts[i + 1].split())
        out["choices"] = ch or None
    else:
        stem = rest
    out["stem"] = " ".join(stem.split()) or None
    return out


def pages(pdf):
    out = subprocess.run([PDFTOTEXT, "-q", "-enc", "UTF-8", pdf, "-"], capture_output=True).stdout.decode("utf-8", "replace")
    return out.split("\f")


def main():
    out_path, pdfs = sys.argv[1], sys.argv[2:]
    n_total = 0
    with open(out_path, "w", encoding="utf-8") as out:
        for pdf in pdfs:
            pg = pages(pdf)
            # concatenate with page markers so we can recover page numbers
            joined, starts = "", []
            for i, t in enumerate(pg, 1):
                starts.append((len(joined), i))
                joined += t + "\n"

            def page_at(pos):
                p = 1
                for s, i in starts:
                    if s <= pos:
                        p = i
                    else:
                        break
                return p

            heads = [m for m in QID.finditer(joined)]
            n = 0
            for j, m in enumerate(heads):
                end = heads[j + 1].start() if j + 1 < len(heads) else len(joined)
                block = joined[m.start():end]
                hd = parse_header(block, m.group(1))
                ans = re.search(r"Correct Answer:\s*(.+?)\s*(?:\n|Rationale)", block)
                diff = re.search(r"Question Difficulty:\s*(Easy|Medium|Hard)", block)
                body = block[hd["end"]:]
                stem = re.split(r"ID: %s Answer|Correct Answer:" % m.group(1), body)[0]
                answer, answer_src = (" ".join(ans.group(1).split()), "correct_answer_line") if ans else (None, None)
                if not answer:
                    re_either = re.search(r"The correct answer is either\s+(.*?)\.(?:\s|$)", " ".join(block.split()))
                    if re_either and re.search(r"\d", re_either.group(1)):
                        answer, answer_src = re_either.group(1), "rationale_text_multiple"
                    ra = None if answer else re.search(r"The correct answer is\s+(-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[^\s,;]+?)\.?(?:\s|$)", block) or \
                         re.search(r"Choice ([A-D]) is (?:the (?:best|correct) answer|correct)", block)
                    if ra and ra.group(1) != "either" and re.search(r"[0-9A-Za-z]", ra.group(1)):
                        answer, answer_src = ra.group(1), "rationale_text"
                if m.group(1) in MANUAL_ANSWERS and not answer:
                    answer, answer_src = MANUAL_ANSWERS[m.group(1)], "manual_visual_check"
                sec = split_sections(block)
                if m.group(1) in MANUAL_CHOICES:
                    sec["choices"], sec["choices_source"] = MANUAL_CHOICES[m.group(1)], "manual_visual_check"
                rec = {
                    "qid": m.group(1),
                    "stem": sec["stem"],
                    "choices": sec["choices"],
                    "rationale": sec["rationale"],
                    "choice_letter_in_rationale": sec["rationale_letter"],
                    "choices_source": sec.get("choices_source", "pdf_text"),
                    "layout": hd["layout"],
                    "assessment": hd["assessment"],
                    "test": hd["test"],
                    "domain": hd["domain"],
                    "skill": hd["skill"],
                    "difficulty": (diff.group(1) if diff else None) or hd["difficulty"],
                    "answer": answer,
                    "answer_source": answer_src,
                    "has_rationale": "Rationale" in block,
                    "file": pdf,
                    "page_start": page_at(m.start()),
                    "page_end": page_at(end - 1),
                    "stem_text_lossy": " ".join(stem.split())[:2000],
                }
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                n += 1
            n_total += n
            print(f"{n:5} question blocks  {pdf.rsplit('/', 1)[-1]}", flush=True)
    print(f"total blocks: {n_total}")


if __name__ == "__main__":
    main()
