# Tutoring Library — database design (v0.1, draft for review)

The library is three things kept together in this folder:

1. **Original files**: every PDF, document and image stored once, never edited. They are the authoritative source.
2. **`library.db`**: one SQLite database with all metadata: what each file is, how files group into tests, every question, every answer and tag, and where each value came from. The exact definitions are in [`schema.sql`](schema.sql).
3. **Generated views**: the browsable folder tree, the catalog spreadsheet, worksheets/slices, and a plain-text export (one Markdown file per question). All of these can be regenerated from 1 + 2.

If a tag, transcription or folder layout turns out wrong, it is fixed by re-running a process. The originals and IDs never change.

---

## The core idea: two sizes of unit, linked by ordered sets

| Unit | Table | Example |
|---|---|---|
| **Document**: a work you can hand out | `documents` → `files` | "College Board Practice Test 4", with a test PDF, key PDF and explanations PDF |
| **Question**: the atomic unit for tagging and slicing | `questions` | `cb:6d99b141`, `mine:ACT/19Dec/1` |
| **Assessment**: an ordered list of questions | `assessments` → `assessment_items` | an official test form, a section/module, a worksheet, or a generated slice |

Not every document gets split into questions. Books, lesson notes and strategy guides stay document-only. Tests and question banks are split into questions, because that is where slicing pays off.

```
sources ─┐
         ├─< documents ──< files ──< file_locations      (where the bytes are: backup / library / inbox / trash)
         │       │
         │       └──< assessments ──< assessment_items >── questions ──< question_sightings  (each export it appeared in)
         │               (form > section > module;           │  ├──< question_content   (text versions: OCR, LaTeX …)
         │                worksheet; slice)                  │  ├──< answers            (each source's claimed answer)
         │                                                   │  ├──< assets             (the original image / page region)
         └───────────────────────────────────────────────────┤  └──< question_stimuli >── stimuli  (passages, data sets, figures)
                                                             │
taxonomies ──< taxonomy_terms ──< term_crosswalk             └──< tags  (every judgment, with run + date + confidence)
runs  ← referenced by everything derived (who/what/when/which model & prompt)
issues ← review queue (uncertain pairings, transcription mismatches …)
```

## Rules that make it durable

- **Stable IDs.**
  - Files: the md5 of their bytes.
  - Documents: `doc_` plus the start of the main file's md5.
  - Questions: the source's own ID with a prefix, e.g. `cb:` + College Board question ID, or `mine:` + image path.
  - Rebuilding the database gives the same IDs.
- **Facts and judgments are kept apart, and nothing is overwritten.**
  - Answers, tags and text versions are rows that each point at a `runs` record: an import, a manual check, a rule, or an LLM run with its model and prompt version.
  - Running a better tagger adds new rows. Old rows get `is_current = 0` only when the same process supersedes them.
- **Official labels win in the default views.**
  - `v_questions` takes domain, skill and difficulty only from official, source or manual runs.
  - LLM judgments are in `v_llm_tags` for comparison and never silently replace official labels.
- **History is kept, not replaced.**
  - Each College Board export is its own run. Difficulty is stored with the date it was observed (`v_difficulty_history`).
  - A question missing from the latest export becomes `status = 'not_in_latest_export'`, not deleted.
- **Originals are authoritative.**
  - `assets` points at the image or PDF page region that *is* the question.
  - `question_content` holds derived text (owner OCR, lossy PDF text, later Markdown with LaTeX math), each version marked with how it was verified.
- **Rights travel with the content.**
  - `documents.rights` and `questions.rights` (defaulted from `sources`) let exports and slices exclude College Board, TpT or publisher material when sharing.

## Tables at a glance

| Table | One row per | Key columns / notes |
|---|---|---|
| `runs` | import, parse, manual check, rule pass, or LLM run | kind, tool, model, prompt_version, params (JSON) |
| `sources` | origin collection | Drive My Drive / Shared with me, CB question bank, Mine Index; default rights |
| `documents` | logical work | kind, exam, edition, subject, publisher, form_code (`cb14`, `dCB1`), relevance, rights |
| `files` | distinct file content | part: test / key / explanations / test_with_key / …; pages; has_text; pairing confidence |
| `file_locations` | path where those bytes exist | backup, library, inbox or trash path; byte-identical duplicates are extra rows here |
| `assessments` | ordered question set | form, section, module, worksheet, export or slice; parent (form > section > module); slice query |
| `assessment_items` | question in a set | position, printed label |
| `questions` | question (or question part) | bank, external_id, exam, edition, test_section, answer_format (mc4/mc5/numeric/free_response), parent for multi-part, status, first/last seen |
| `question_sightings` | appearance of a question in a source run | export date, file, page range (used to render the page later) |
| `question_content` | text version | format (markdown_latex, owner_ocr, pdf_text_lossy, index_text), stem, choices (JSON), rationale, figure description, verification |
| `answers` | claimed answer | display answer, accepted list (JSON), how it was obtained, run |
| `stimuli` / `question_stimuli` | passage, data set or shared figure / link to questions | role ("passage", "underlined portion 3") |
| `assets` | original image or page region | file, page, bbox (normalized), role (question_image, figure …) |
| `taxonomies` / `taxonomy_terms` | framework / term | official frameworks per exam and edition; `controlled = 0` for the owner's free-text tags |
| `term_crosswalk` | link between terms | e.g. paper-SAT "Heart of Algebra" → Digital SAT "Algebra" (equivalent / broader / narrower / related) |
| `tags` | judgment about a question, document or stimulus | tag_type (domain, skill, difficulty, question_type, concept, applicability, owner_tag), term, value, target_exam, confidence, observed_at, run |
| `issues` | item for human review | open / resolved / wontfix |

`tags.entity_id` and `issues.entity_id` can point at several tables, so they have no foreign-key constraint. The loader checks them instead.

## What gets loaded first (build step 1, no LLM)

| Data | Goes into |
|---|---|
| Catalog of the backup (≈11,300 files) | `documents`, `files`, `file_locations`; relevance and exam from the catalog labels (rule run) |
| 675 confident test↔key pairs | multi-part `documents` (`test` + `key` files); ~100 uncertain pairs → `issues` |
| College Board export, 2026-11-12 (3,770 questions) | `questions` (`cb:`), `answers`, `tags` (official domain/skill/difficulty), `question_sightings` (file + pages), lossy text in `question_content` |
| Older College Board exports in the backup (1,492 questions) | extra `question_sightings` and difficulty `tags` dated by file; 20 questions not in the latest export → `not_in_latest_export` |
| Mine app data `SharedWithMe/mine/combined.js` (29,632 questions, Nov 2021): the primary Mine source; IDs follow the on-disk image spelling | `questions` (`mine:`), `assets` (image), `answers`, owner tags verbatim (`owner_tag`) |
| Mine Index.xlsx (≈26,650 rows): older index | extra `answers`/`tags` from a separate run; 880 questions only here are added; 1,025 answer disagreements with combined.js → both kept, combined.js current, listed in `issues` |
| `mine/categories.js` (647 terms) | `mine-owner` taxonomy terms (the owner's own vocabulary); tags outside it (R&W/science tags, `*`, `&`, `duplicate-questions`) still loaded as free-text `owner_tag` |
| Images with no record in either source | `questions` with `status = 'unindexed'` |
| `mine/user.js` (1,416 entries: the app's edit/upload log) | history rows (`is_current = 0`) for 1,032 entries matching existing questions; 384 uploads without images → text-only questions (latest log entry current) |
| Official framework: Digital SAT, 8 domains / 29 skills | `taxonomies`, `taxonomy_terms` (taken from the exports themselves) |

### Build status (step 1 built 2026-11-13 with `_build/scripts/build_db.py`; 84 MB; integrity and foreign-key checks pass)

| Table | Rows | Notes |
|---|---|---|
| `documents` | 8,225 | 5,351 target / 2,327 maybe / 547 unknown; 703 combine a test with its key (659 high-, 44 medium-confidence pairings) |
| `questions` | 35,396 | College Board: 3,770 active + 20 no longer in the bank. Mine: 30,628 records + 384 text-only uploads from user.js + 594 unindexed images |
| `question_content` | | College Board: question, choices A–D (3,306) and explanation (3,770) as lossy PDF text; 1,140 choice sets have blank math choices awaiting transcription. Mine: owner OCR text |
| `assets` | 30,120 | every Mine image linked to exactly one question (310 images are byte-identical to another) |
| `assessments` | 1,052 | 8 College Board exports; 631 Mine test forms + 413 sections rebuilt from the folder structure |
| `tags` | ≈67,000 | official CB domain/skill/difficulty (with 131 difficulty changes across exports), Mine owner tags verbatim (65% match categories.js) |
| `issues` | 822 | open: 586 answer keys without a linked test (most for printed workbooks that are not in the backup), 224 Mine records without an image, 9 Mine answer conflicts (6 vs the index, 3 vs user.js). Resolved: 2 College Board explanation typos, 1 malformed export |

Rebuild any time with `python -I _build/scripts/build_db.py "<project root>" --force` (needs openpyxl).

### Build step 2: Tier 1 full text and duplicates (built 2026-11-13; no LLM)

| Table | Rows | Notes |
|---|---|---|
| `file_text` | 105,899 | one row per non-empty page (slide for pptx, 1 row for docx/xlsx/images); `method` = pdftotext 77,541 · vision_ocr 26,888 · textutil 839 · ooxml 631. Search aid only: math symbols and layout are lossy |
| `fts_file_text` / `fts_questions` | | FTS5 indexes (porter stemming) over `file_text` and `question_content` (stem, choices, rationale) |
| `v_search_pages` | | search hits with document, exam, kind, relevance and path: `SELECT title, exam, page, path FROM v_search_pages WHERE text MATCH 'discriminant' ORDER BY rank LIMIT 20` |
| `document_similarity` | 8,324 | file pairs: 903 near_duplicate, 2,479 containment (a_contains_b / b_contains_a), 4,942 overlap (5-word shingles, letters only) |
| `file_question_matches` | 93,061 | Mine / College Board questions found on a page (score = share of the question's distinctive shingles on it, ≥ 0.6) |

- Built by `_build/scripts/fulltext.py` (full text + Apple Vision OCR, cached in `_build/data/fulltext.sqlite`) and `dedupe.py` (`_build/data/dedupe/`); `build_db.py` loads both caches if present.
- OCR ran only for the tutored subjects (relevance `target`, AP Physics, SAT Subject Test math/physics); 4,574 other scanned pages are un-OCR'd (`--ocr-all` to add them).
- Per-line OCR boxes stay in the cache (`ocr_lines`), not in library.db; Tier 2 uses them to rebuild reading order.
- Quality: median word recall 96.6% on a digital-page benchmark; see `_build/data/ocr-check/index.html`.

### Build step 3: LLM transcriptions (loaded 2026-11-14, after the quality re-check in `_build/scripts/consolidate_llm.py`)

| Data | Rows | Notes |
|---|---|---|
| College Board `markdown_latex` content | 2,019 | 1,939 math transcriptions from page images (question, choices, explanation, `figure_note`) + 80 R&W records corrected from the image. Verification: 1,934 `answer_matches`, 84 `image_checked`, 1 `unverified` |
| College Board R&W PDF-text rows | 1,751 | not duplicated; their existing `pdf_text_lossy` rows got the check result (1,699 `answer_matches`, 42 `image_checked`, rest unverified) |
| `document`-bank questions | 968 | math questions from 59 high-value tests (official digital SAT 2023–25, SAT QAS 2019–23, ACT 2021–26), `question_id` = `doc:<file md5>:p<page>:<number>`; each has a `page` asset, `markdown_latex` content, the test's key answer when found (`answer_key_page`, current) and the LLM blind answer (`llm_blind_solve`, kept as `is_current = 0`) |
| assessments `asm_clean:<document>` | 59 | the cleaned math questions of each test, in order |
| tags `transcription_quality` / `transcription_check` | | transcriber's self-rating; check verdict where the blind answer disagreed |

- `verification` values: `answer_matches` (blind solve from the text = official/key answer), `image_checked` (a disagreement re-checked against the image; transcription confirmed or corrected), `human_checked` (checked by eye), `answer_mismatch`, `unverified` (no key to compare: most digital-SAT forms).
- Currency dollar signs are escaped (`\$8.00`) so Markdown math renderers keep them as text.
- `v_questions.stem` prefers `markdown_latex`.

Later steps add: library folder paths (`file_locations.location = 'library'`), splitting official tests into questions, Markdown+LaTeX transcriptions with answer-check verification, figure crops, LLM tags, crosswalks between editions, and slices.

## Decisions (confirmed 2026-11-12 unless marked)

1. **Edition labels:**
   - SAT: `Digital (2024+)`, `Paper (2016–2023)`, `Legacy (pre-2016)`.
   - ACT: `Enhanced (2025+)`, `Classic`.
   - SSAT/ISEE: by level (Upper / Middle / Lower).
   - AP: by course-framework year.
2. **A separate exam per AP course:** `AP Calculus AB`, `AP Calculus BC`, `AP Physics 1`, `AP Physics C: Mechanics`, `AP Physics C: E&M`. `Multivariable Calculus` and the school subjects are their own exams.
3. **Owner's Mine tags are loaded verbatim.** They are finer than the official skills: 1,694 distinct tags, e.g. `discriminant` (35 questions), where College Board only says "Nonlinear functions". Linking them to official skills is a later crosswalk job (`term_crosswalk`), not part of the load.
4. **Unrelated files** (audiobooks, AutoCAD videos, an engineering course, MCAT, HEOP, CVs): leave them out of `library.db`; the backup catalog still lists them. *Confirmed.*
5. **Some third-party material is excluded** (2026-11-13): publisher content judged unsuitable for the library is kept out of `library.db`, and material of uncertain origin is kept but flagged `origin unknown`. No Mine or College Board questions are affected.
