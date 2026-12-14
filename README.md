# RascoDB

RascoDB is a searchable question bank and LLM verification pipeline that I built for my own SAT, ACT and AP tutoring practice. It turns a large archive of test-prep PDFs, an official question-bank export and a legacy question bank into one SQLite database. In that database, every question carries a record of how its text and answer were checked.

**RascoLearn** is a small local app on top of RascoDB. It plans lessons, builds worksheets and grades them.

Work began in November 2026 and is ongoing. The repository holds code, schema and documentation only (see [What is not included](#what-is-not-included)).

## Results

| | |
|---|---|
| Question records | **39,495**: 3,790 from an official College Board question-bank export, 31,606 from a legacy question bank, and 4,099 split or cleaned from test PDFs |
| Pages indexed | **104,637 PDF pages across 5,359 files**, searchable with SQLite FTS5 (typical query ≈20 ms) |
| OCR | 27,132 of those pages OCR'd with Apple Vision. OCR runs only where no usable text layer exists. |
| Math verification | On **1,917 of 1,924** College Board math questions, the blind answer matched the official key (**99.6%**). No math transcription needed correction. |
| Reading and writing verification | Checked **1,831** records built from PDF text. **123 disagreements** were flagged: **80 were real extraction errors**, which were corrected from the page image, 42 were solver mistakes and 1 was unclear. |

## How verification works

Every College Board question goes through three steps:

1. **Transcribe** the question from its page image into Markdown with LaTeX math.
2. **Blind-solve** it from the transcribed text alone, with the answer key withheld.
3. **Adjudicate.** Compare the blind answer with the official key. Re-check every disagreement against the original page image to decide whether the transcription, the solver or the key is at fault.

The key is never shown to the solver, so agreement is evidence that the transcribed text is complete and correct. A disagreement is a flag, not a verdict. In the reading and writing set, about a third of flags (42 of 123) were solver mistakes on correct records. Each record stores its verification state (`answer_matches`, `image_checked`, `human_checked` or `unverified`), and RascoLearn serves only verified questions.

Final College Board state: 3,633 of 3,770 records have answers that match the key, 126 were re-checked against the image and 11 are unverified.

## Pipeline

| Stage | What it does |
|---|---|
| Catalog | Walks the archive, fingerprints files by content hash and labels exam, subject and document kind with rules plus a text-based classifier |
| Full text | Extracts text layers with `pdftotext`, and OCRs scanned pages with Apple Vision (via `ocrmac`). The cache is resumable. |
| Deduplication | Uses 5-word shingles to find duplicate and contained files and to match bank questions to the pages they appear on |
| Database build | Loads everything into `library.db` (schema in `Tutoring Library/schema.sql`). It builds into a temporary file, swaps it in at the end and prints a validation report. |
| Question splitting | Splits SSAT/ISEE section files into 3,131 questions from their OCR layout, with rule checks (numbering sequence, complete choice sets, valid key letters). 2,820 pass every check. |
| LLM transcription and verification | Batch workflows run the transcribe, blind-solve and adjudicate steps. Outputs are validated (stems, choice counts, LaTeX balance) before loading. |

## Design decisions

- **The image is the authority.** OCR and PDF text are treated as drafts. Corrections always come from the page image.
- **OCR is scoped to the subjects I teach.** An early run spent 43% of its first 11,921 OCR'd pages on non-tutored AP subjects, so scanning is now limited to the tutored subjects.
- **Cost was measured, not assumed.** A smaller model at low and medium effort matched the default model on a 60-question test (100% agreement). It runs the rest, at about 5,000 tokens per question.
- **The official bank is never scraped.** Its terms forbid it, so refreshes are manual exports, diffed by question ID across exports. 131 difficulty changes have been tracked so far.
- **Rebuilds are safe.** `library.db` is rebuilt from scripts. Tutoring records live in a separate database that a rebuild can't touch.

## Known limitations

- Image transcription of the reading and writing passages was blocked by the model provider's content filter. Those records are built from PDF text, which loses figures. 155 graph and table questions can't be solved from text alone and are waiting for figure descriptions.
- The legacy bank's ACT English and SAT Writing images lack their passages, so those questions can't be blind-checked until the passages are linked.
- Counts of questions in PDFs not yet split into questions are rough (±40% per file). Only split questions are counted in the 39,495.

## RascoLearn

RascoLearn is a local, single-tutor pilot for one Digital SAT topic: factoring quadratics, split into two skills (monic and nonmonic).

- Each worksheet mixes four verified College Board questions with six original items generated from templates. Follow-up worksheets use fresh items.
- It renders the student worksheet and a teacher key as PDFs. The key is embedded in the worksheet as a password-protected attachment, so it can be recovered from the PDF alone.
- It grades choice letters and exact numeric answers, then reports results by skill and suggests the next focus.
- It drafts session notes and lesson plans with local rules, or optionally with the Claude API when an API key is set. Worksheet selection, keys and grading always run locally.
- The demo roster uses fictional students.

See [`rascolearn/README.md`](rascolearn/README.md) to run it, and [`tutor/README.md`](tutor/README.md) for the shared worksheet renderer.

## Repository layout

```
_build/            build pipeline (uv project: pyproject.toml, uv.lock, scripts/)
Tutoring Library/  schema.sql, SCHEMA.md (design notes) and original worksheet sources (.tex)
tutor/             Paper-SAT-style worksheet renderer and teacher-key tools
rascolearn/        the RascoLearn app (Python standard-library server + static front end)
```

## What is not included

There are no source PDFs, question-bank exports, databases, OCR caches, generated worksheets or student data in this repository. Much of that material is copyrighted, and student records are private. The `.gitignore` is an allow-list, so only code and documentation can be committed. The code needs a corpus of your own to produce anything.

A few site-specific build rules live in a git-ignored `_build/local_rules.json`, loaded by `_build/scripts/local_rules.py`. They cover folders named for individual people, publishers whose material is excluded, and a handful of answers read by hand from copyrighted pages. Without that file the scripts fall back to neutral defaults. A few one-off maintenance scripts tied to the private archive also stay local.

## Built with

Python 3.13 (uv), SQLite with FTS5, Poppler, Apple Vision OCR via `ocrmac`, pypdf, LaTeX, and Claude for transcription, blind solving and adjudication.
