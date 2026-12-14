"""Print md5s of in-scope, question-bearing files whose OCR'd pages have no line boxes (for fulltext.py --redo).

Usage: python -I backfill_list.py <project_root>     (read-only; prints a summary to stderr)
Question-bearing = document kind practice_test/quiz/worksheet/answer_key, or text_class test/test_with_key/key.
In scope = the OCR scope of fulltext.py (target, AP Physics, SAT Subject Test math/physics).
"""
import os, sqlite3, sys
root = sys.argv[1]
db = sqlite3.connect(f"file:{os.path.join(root, 'Tutoring Library', 'library.db')}?mode=ro", uri=True)
db.execute(f"ATTACH 'file:{os.path.join(root, '_build', 'data', 'fulltext.sqlite')}?mode=ro' AS c")
rows = db.execute("""
    SELECT DISTINCT d.file_id, d.ocr_pages FROM c.done d
    JOIN files f ON f.file_id = d.file_id JOIN documents doc ON doc.document_id = f.document_id
    WHERE d.ocr_pages > 0
      AND NOT EXISTS (SELECT 1 FROM c.ocr_lines o WHERE o.file_id = d.file_id)
      AND (doc.kind IN ('practice_test','quiz','worksheet','answer_key') OR f.text_class IN ('test','test_with_key','key'))
      AND (doc.relevance = 'target' OR doc.exam LIKE 'AP Physics%'
           OR (doc.exam = 'SAT Subject Test' AND (lower(d.path) LIKE '%math%' OR lower(d.path) LIKE '%level%'
               OR lower(d.path) LIKE '%/m1/%' OR lower(d.path) LIKE '%/m2/%' OR lower(d.path) LIKE '%phys%')))""").fetchall()
print(f"backfill: {len(rows)} files, {sum(r[1] for r in rows)} OCR'd pages", file=sys.stderr)
print(" ".join(r[0] for r in rows))
