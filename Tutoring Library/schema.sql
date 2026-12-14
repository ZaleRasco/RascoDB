-- Tutoring Library — library.db schema, version 0.1 (DRAFT FOR REVIEW)
-- SQLite >= 3.37 (STRICT tables, JSON functions). Run with: PRAGMA foreign_keys = ON;
--
-- Conventions
--   * IDs are TEXT and stable across rebuilds (derived from content hashes or source-native IDs).
--   * Timestamps/dates are ISO 8601 TEXT ('2026-11-12' or '2026-11-12T23:41:00').
--   * JSON columns are TEXT checked with json_valid().
--   * Anything derived or judged (tags, transcriptions, answers, pairings) points at a row in `runs`,
--     so every value says where it came from. Re-running a process adds rows; it never overwrites.

PRAGMA foreign_keys = ON;

------------------------------------------------------------------ provenance
CREATE TABLE runs (
    run_id         TEXT PRIMARY KEY,            -- e.g. 'import-cbqb-2026-11-12', 'llm-tag-skill-v3-2027-01-05'
    kind           TEXT NOT NULL CHECK (kind IN ('import','parse','manual','rule','llm','verification','build')),
    description    TEXT NOT NULL,
    tool           TEXT,                        -- script name + version/hash
    model          TEXT,                        -- LLM model id when kind = 'llm'
    prompt_version TEXT,
    params         TEXT CHECK (params IS NULL OR json_valid(params)),
    started_at     TEXT NOT NULL,
    finished_at    TEXT,
    notes          TEXT
) STRICT;

CREATE TABLE sources (                          -- where material came from
    source_id      TEXT PRIMARY KEY,            -- 'gdrive-mydrive', 'gdrive-shared', 'cb-eqb', 'mine-index'
    name           TEXT NOT NULL,
    acquired_at    TEXT,
    default_rights TEXT,                        -- inherited by documents/questions unless overridden
    notes          TEXT
) STRICT;

------------------------------------------------------------------ documents & files
CREATE TABLE documents (                        -- a logical work: a test form, workbook, worksheet, book, notes
    document_id    TEXT PRIMARY KEY,            -- 'doc_' + first 12 hex of the primary file's md5
    title          TEXT NOT NULL,
    kind           TEXT NOT NULL,               -- practice_test | worksheet | quiz | workbook | book | notes |
                                                --   lesson_plan | question_bank_export | reference | other
    exam           TEXT,                        -- SAT | ACT | SSAT | ISEE | HSPT | AP Calculus | AP Physics | School Math ...
    edition        TEXT,                        -- 'Digital (2024+)', 'Paper (2016-2023)', 'Enhanced (2025+)', 'Upper Level' ...
    subject        TEXT,                        -- section/subject: Math, Reading and Writing, Science, Physics 1 ...
    publisher      TEXT,                        -- College Board | ACT | Kaplan | teacher-made ...
    form_code      TEXT,                        -- owner/publisher code: cb14, dCB1, IT#2, Blue Math V3.0
    year           INTEGER,
    relevance      TEXT CHECK (relevance IN ('target','maybe','unknown','unrelated')),
    rights         TEXT,                        -- 'College Board copyright; own instructional use' ...
    source_id      TEXT REFERENCES sources(source_id),
    labels_run_id  TEXT REFERENCES runs(run_id),-- how exam/edition/kind were assigned (rules, manual, llm)
    kind_rules     TEXT,                        -- the keyword-rule kind, kept when the text check overrode it
    notes          TEXT
) STRICT;

CREATE TABLE files (                            -- one row per distinct file content
    file_id        TEXT PRIMARY KEY,            -- md5 of the bytes
    document_id    TEXT REFERENCES documents(document_id),
    part           TEXT NOT NULL DEFAULT 'main' CHECK (part IN
                   ('main','test','test_with_key','key','explanations','scoring','answer_sheet','audio','image','other')),
    format         TEXT NOT NULL,               -- pdf | docx | xlsx | png ...
    bytes          INTEGER NOT NULL,
    pages          INTEGER,
    has_text       INTEGER CHECK (has_text IN (0,1)),
    text_excerpt   TEXT,                        -- first ~1500 chars of extracted text (search aid only)
    pairing_run_id TEXT REFERENCES runs(run_id),-- how this file was attached to its document
    pairing_confidence TEXT CHECK (pairing_confidence IN ('high','medium','low','manual')),
    text_class     TEXT CHECK (text_class IN ('test','test_with_key','key','prose','little_text')),  -- textclass.py
    notes          TEXT
) STRICT;

CREATE TABLE file_locations (                   -- every path where a file's bytes exist (duplicates, library copy)
    file_id        TEXT NOT NULL REFERENCES files(file_id),
    location       TEXT NOT NULL CHECK (location IN ('backup','library','inbox','trash')),
    path           TEXT NOT NULL,               -- relative to the project root
    is_primary     INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0,1)),
    PRIMARY KEY (location, path)
) STRICT;

------------------------------------------------------------------ assessments (ordered question sets)
CREATE TABLE assessments (                      -- official form, section, module, worksheet, export, or generated slice
    assessment_id  TEXT PRIMARY KEY,            -- 'asm_dCB1', 'asm_dCB1_M1', 'slice_satd-math-linear-hard-001'
    kind           TEXT NOT NULL CHECK (kind IN ('form','section','module','worksheet','export','slice')),
    title          TEXT NOT NULL,
    document_id    TEXT REFERENCES documents(document_id),       -- NULL for generated slices
    parent_id      TEXT REFERENCES assessments(assessment_id),   -- form > section > module
    position       INTEGER,                                      -- order within parent
    exam           TEXT,
    edition        TEXT,
    time_limit_min INTEGER,
    query          TEXT,                        -- for slices: the SQL/filter that generated it
    run_id         TEXT REFERENCES runs(run_id),
    notes          TEXT
) STRICT;

CREATE TABLE assessment_items (
    assessment_id  TEXT NOT NULL REFERENCES assessments(assessment_id),
    position       INTEGER NOT NULL,
    question_id    TEXT NOT NULL REFERENCES questions(question_id),
    label          TEXT,                        -- printed number, e.g. '12'
    PRIMARY KEY (assessment_id, position)
) STRICT;

------------------------------------------------------------------ questions & content
CREATE TABLE questions (
    question_id    TEXT PRIMARY KEY,            -- namespaced: 'cb:6d99b141', 'mine:ACT/19Dec/1', 'doc:<doc_id>:<n>'
    bank           TEXT NOT NULL CHECK (bank IN ('cb_eqb','mine','document')),
    external_id    TEXT,                        -- source-native id (CB question id, Mine image path)
    exam           TEXT,
    edition        TEXT,
    test_section   TEXT,                        -- 'Math', 'Reading and Writing', 'English', 'Physics C: Mechanics' ...
    answer_format  TEXT CHECK (answer_format IN ('mc4','mc5','numeric','free_response','multi_part','unknown')),
    parent_question_id TEXT REFERENCES questions(question_id),   -- multi-part FRQ parts point at the parent
    part_label     TEXT,                        -- '(a)', '(b)(i)'
    calculator     TEXT CHECK (calculator IN ('allowed','not_allowed','unknown')),
    status         TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','not_in_latest_export','unindexed','excluded')),
    rights         TEXT,
    source_id      TEXT REFERENCES sources(source_id),
    first_seen     TEXT,
    last_seen      TEXT,
    notes          TEXT
) STRICT;

CREATE TABLE question_sightings (               -- each time a question appeared in a source (tracks CB bank changes)
    question_id    TEXT NOT NULL REFERENCES questions(question_id),
    run_id         TEXT NOT NULL REFERENCES runs(run_id),
    seen_at        TEXT NOT NULL,               -- export date
    file_id        TEXT REFERENCES files(file_id),
    page_start     INTEGER,
    page_end       INTEGER,
    PRIMARY KEY (question_id, run_id)
) STRICT;

CREATE TABLE question_content (                 -- versioned text representations; originals stay in assets/files
    content_id     INTEGER PRIMARY KEY,
    question_id    TEXT NOT NULL REFERENCES questions(question_id),
    format         TEXT NOT NULL CHECK (format IN ('markdown_latex','owner_ocr','pdf_text_lossy','index_text','ocr_split')),
                                                -- ocr_split: Tier 2 OCR/PDF text cut at question boundaries (math lossy)
    stem           TEXT,                        -- question text
    choices        TEXT CHECK (choices IS NULL OR json_valid(choices)),   -- {"A":"...","B":"..."}
    rationale      TEXT,
    figure_note    TEXT,                        -- text description of figures for LLM use
    run_id         TEXT NOT NULL REFERENCES runs(run_id),
    verification   TEXT CHECK (verification IN ('unverified','answer_matches','answer_mismatch','image_checked','human_checked')),
                                                -- image_checked: a disagreement re-checked against the image (transcription confirmed or corrected)
    is_current     INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0,1))
) STRICT;

CREATE TABLE answers (                          -- facts, but sources can disagree, so keep each claim
    answer_id      INTEGER PRIMARY KEY,
    question_id    TEXT NOT NULL REFERENCES questions(question_id),
    answer         TEXT NOT NULL,               -- canonical display form: 'B', '403', '10/3, 15/4, or 25/6'
    accepted       TEXT CHECK (accepted IS NULL OR json_valid(accepted)),  -- ["10/3","15/4","25/6","3.333",...]
    how            TEXT,                        -- 'correct_answer_line' | 'rationale_text' | 'owner_index' | 'manual_visual_check'
    run_id         TEXT NOT NULL REFERENCES runs(run_id),
    is_current     INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0,1))
) STRICT;

------------------------------------------------------------------ stimuli & assets
CREATE TABLE stimuli (                          -- passages, data sets, shared figures/tables
    stimulus_id    TEXT PRIMARY KEY,
    kind           TEXT NOT NULL CHECK (kind IN ('passage','paired_passages','data_set','figure','table','other')),
    content        TEXT,                        -- markdown_latex when transcribed
    run_id         TEXT REFERENCES runs(run_id),
    notes          TEXT
) STRICT;

CREATE TABLE question_stimuli (
    question_id    TEXT NOT NULL REFERENCES questions(question_id),
    stimulus_id    TEXT NOT NULL REFERENCES stimuli(stimulus_id),
    role           TEXT,                        -- 'passage', 'figure 1', 'underlined portion 3'
    PRIMARY KEY (question_id, stimulus_id)
) STRICT;

CREATE TABLE assets (                           -- original images / page regions that ARE the question (authoritative)
    asset_id       TEXT PRIMARY KEY,
    file_id        TEXT NOT NULL REFERENCES files(file_id),
    page           INTEGER,                     -- for PDFs
    bbox           TEXT CHECK (bbox IS NULL OR json_valid(bbox)),  -- {"x":..,"y":..,"w":..,"h":..} normalized 0-1
    question_id    TEXT REFERENCES questions(question_id),
    stimulus_id    TEXT REFERENCES stimuli(stimulus_id),
    role           TEXT NOT NULL CHECK (role IN ('question_image','page','figure','choice_image','rationale_image','other')),
    run_id         TEXT REFERENCES runs(run_id)
) STRICT;

------------------------------------------------------------------ taxonomies & tags
CREATE TABLE taxonomies (
    taxonomy_id    TEXT PRIMARY KEY,            -- 'cb-dsat-2024', 'act-2025', 'ap-physics1-ced-2024', 'concepts-v1', 'mine-owner'
    name           TEXT NOT NULL,
    exam           TEXT,
    edition        TEXT,
    version        TEXT,
    controlled     INTEGER NOT NULL DEFAULT 1 CHECK (controlled IN (0,1)),  -- 0 = free text (owner tags)
    source_url     TEXT,
    notes          TEXT
) STRICT;

CREATE TABLE taxonomy_terms (
    term_id        TEXT PRIMARY KEY,            -- 'cb-dsat-2024:skill:linear-functions'
    taxonomy_id    TEXT NOT NULL REFERENCES taxonomies(taxonomy_id),
    level          TEXT NOT NULL,               -- 'test' | 'domain' | 'skill' | 'unit' | 'topic' | 'difficulty' | 'concept'
    label          TEXT NOT NULL,
    parent_term_id TEXT REFERENCES taxonomy_terms(term_id),
    UNIQUE (taxonomy_id, level, label)
) STRICT;

CREATE TABLE term_crosswalk (                   -- links between editions/exams, e.g. old 'Heart of Algebra' -> DSAT 'Algebra'
    from_term_id   TEXT NOT NULL REFERENCES taxonomy_terms(term_id),
    to_term_id     TEXT NOT NULL REFERENCES taxonomy_terms(term_id),
    relation       TEXT NOT NULL CHECK (relation IN ('equivalent','broader','narrower','related')),
    run_id         TEXT REFERENCES runs(run_id),
    PRIMARY KEY (from_term_id, to_term_id)
) STRICT;

CREATE TABLE tags (                             -- every judgment about a question or document, with provenance
    tag_id         INTEGER PRIMARY KEY,
    entity_type    TEXT NOT NULL CHECK (entity_type IN ('question','document','stimulus')),
    entity_id      TEXT NOT NULL,
    tag_type       TEXT NOT NULL,               -- domain | skill | difficulty | question_type | concept | applicability | owner_tag
    term_id        TEXT REFERENCES taxonomy_terms(term_id),   -- set for controlled vocabularies
    value          TEXT NOT NULL,               -- label (copied for readability) or free text
    target_exam    TEXT,                        -- for applicability: which exam/edition this judgment is about
    confidence     REAL CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1),
    observed_at    TEXT,                        -- when the source asserted it (export date) — enables difficulty history
    run_id         TEXT NOT NULL REFERENCES runs(run_id),
    is_current     INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0,1))
) STRICT;

------------------------------------------------------------------ review queue
CREATE TABLE issues (                           -- things a human should look at
    issue_id       INTEGER PRIMARY KEY,
    entity_type    TEXT NOT NULL,
    entity_id      TEXT NOT NULL,
    issue          TEXT NOT NULL,               -- 'uncertain test/key pairing', 'transcription answer mismatch' ...
    detail         TEXT,
    status         TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','resolved','wontfix')),
    run_id         TEXT REFERENCES runs(run_id),
    resolved_note  TEXT
) STRICT;

------------------------------------------------------------------ indexes
CREATE INDEX idx_files_document   ON files(document_id);
CREATE INDEX idx_loc_file         ON file_locations(file_id);
CREATE INDEX idx_items_question   ON assessment_items(question_id);
CREATE INDEX idx_q_bank           ON questions(bank, exam, test_section);
CREATE INDEX idx_content_q        ON question_content(question_id, is_current);
CREATE INDEX idx_answers_q        ON answers(question_id, is_current);
CREATE INDEX idx_assets_q         ON assets(question_id);
CREATE INDEX idx_tags_entity      ON tags(entity_type, entity_id, tag_type, is_current);
CREATE INDEX idx_tags_term        ON tags(term_id, is_current);
CREATE INDEX idx_issues_open      ON issues(status, entity_type);

------------------------------------------------------------------ convenience views
-- One row per question with its current answer and labels flattened. Labels come ONLY from
-- source/official/manual runs (kind import|parse|manual), so LLM guesses never override official labels;
-- query `tags` directly (or v_llm_tags) for LLM judgments.
CREATE VIEW v_questions AS
SELECT q.question_id, q.bank, q.exam, q.edition, q.test_section, q.answer_format, q.status,
       (SELECT a.answer FROM answers a WHERE a.question_id = q.question_id AND a.is_current = 1
        ORDER BY a.answer_id DESC LIMIT 1)                                                    AS answer,
       (SELECT t.value FROM tags t WHERE t.entity_type='question' AND t.entity_id=q.question_id
          AND t.tag_type='domain' AND t.is_current=1
          AND t.run_id IN (SELECT run_id FROM runs WHERE kind IN ('import','parse','manual'))
          ORDER BY t.observed_at DESC LIMIT 1)     AS domain,
       (SELECT t.value FROM tags t WHERE t.entity_type='question' AND t.entity_id=q.question_id
          AND t.tag_type='skill' AND t.is_current=1
          AND t.run_id IN (SELECT run_id FROM runs WHERE kind IN ('import','parse','manual'))
          ORDER BY t.observed_at DESC LIMIT 1)      AS skill,
       (SELECT t.value FROM tags t WHERE t.entity_type='question' AND t.entity_id=q.question_id
          AND t.tag_type='difficulty' AND t.is_current=1
          AND t.run_id IN (SELECT run_id FROM runs WHERE kind IN ('import','parse','manual'))
          ORDER BY t.observed_at DESC LIMIT 1) AS difficulty,
       (SELECT c.stem FROM question_content c WHERE c.question_id=q.question_id AND c.is_current=1
        ORDER BY (c.format='markdown_latex') DESC, c.content_id DESC LIMIT 1)                AS stem,
       (SELECT s.file_id || '#p' || s.page_start FROM question_sightings s
        WHERE s.question_id=q.question_id ORDER BY s.seen_at DESC LIMIT 1)                   AS latest_location
FROM questions q;

-- Difficulty history: every difficulty a source has asserted for a question, oldest first.
CREATE VIEW v_difficulty_history AS
SELECT entity_id AS question_id, value AS difficulty, observed_at, run_id
FROM tags WHERE entity_type='question' AND tag_type='difficulty'
ORDER BY entity_id, observed_at;

-- LLM (and rule) judgments, separate from official labels, for comparison and review.
CREATE VIEW v_llm_tags AS
SELECT t.entity_id AS question_id, t.tag_type, t.value, t.target_exam, t.confidence, r.model, r.prompt_version, t.run_id
FROM tags t JOIN runs r ON r.run_id = t.run_id
WHERE t.entity_type = 'question' AND r.kind IN ('llm','rule') AND t.is_current = 1;

------------------------------------------------------------------ Tier 1: full text + search (build step 2, no LLM)
-- Full text of every document file, one row per page (slide for pptx; 1 row for docx/xlsx/images).
-- Built by _build/scripts/fulltext.py into a cache (_build/data/fulltext.sqlite) and copied here by build_db.py.
CREATE TABLE file_text (
    file_id        TEXT NOT NULL REFERENCES files(file_id),
    page           INTEGER NOT NULL,
    method         TEXT NOT NULL CHECK (method IN ('pdftotext','vision_ocr','textutil','ooxml')),
    text           TEXT NOT NULL,               -- search aid only: math symbols and layout are lossy
    PRIMARY KEY (file_id, page)
) STRICT;

-- Full-text indexes (FTS5, porter stemming: "projectile" also finds "projectiles").
--   SELECT ... FROM fts_file_text WHERE fts_file_text MATCH 'discriminant'      -> rowid = file_text.rowid
--   SELECT ... FROM fts_questions WHERE fts_questions MATCH 'projectile'         -> rowid = question_content.content_id
CREATE VIRTUAL TABLE fts_file_text USING fts5(text, content='file_text', content_rowid='rowid',
                                              tokenize='porter unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE fts_questions USING fts5(stem, choices, rationale, content='question_content',
                                              content_rowid='content_id', tokenize='porter unicode61 remove_diacritics 2');

-- Page-level search results with their document, ready to filter by exam/kind/relevance.
--   SELECT * FROM v_search_pages WHERE text MATCH 'discriminant' ORDER BY rank LIMIT 20;   (MATCH works on the fts column)
CREATE VIEW v_search_pages AS
SELECT x.rowid AS rowid, x.text AS text, x.rank AS rank, ft.file_id, ft.page, ft.method,
       d.document_id, d.title, d.exam, d.kind, d.relevance,
       (SELECT l.path FROM file_locations l WHERE l.file_id = ft.file_id ORDER BY l.is_primary DESC LIMIT 1) AS path
FROM fts_file_text x
JOIN file_text ft ON ft.rowid = x.rowid
JOIN files f ON f.file_id = ft.file_id
LEFT JOIN documents d ON d.document_id = f.document_id;

-- Duplicate / overlap detection (local text similarity; _build/scripts/dedupe.py)
CREATE TABLE document_similarity (               -- pairs of files whose text largely overlaps
    file_a         TEXT NOT NULL REFERENCES files(file_id),
    file_b         TEXT NOT NULL REFERENCES files(file_id),
    jaccard        REAL NOT NULL,               -- shingle-set Jaccard similarity (0-1)
    a_in_b         REAL NOT NULL,               -- share of A's shingles found in B (containment)
    b_in_a         REAL NOT NULL,
    relation       TEXT NOT NULL CHECK (relation IN ('near_duplicate','a_contains_b','b_contains_a','overlap')),
    run_id         TEXT NOT NULL REFERENCES runs(run_id),
    PRIMARY KEY (file_a, file_b)
) STRICT;

CREATE TABLE file_question_matches (             -- bank questions (Mine / College Board) whose text appears in a file
    file_id        TEXT NOT NULL REFERENCES files(file_id),
    question_id    TEXT NOT NULL REFERENCES questions(question_id),
    page           INTEGER,                     -- best-matching page
    score          REAL NOT NULL,               -- share of the question's shingles found on that page
    run_id         TEXT NOT NULL REFERENCES runs(run_id),
    PRIMARY KEY (file_id, question_id)
) STRICT;
