# RascoLearn

A local SAT Math pilot for a single tutor. The demo roster contains two fictional students.

## Start

From the tutoring library's parent directory, use Python 3.11+ and `pdflatex` on your PATH. The project's existing Python environment works.

```sh
_build/.venv/bin/python rascolearn/app.py
```

Open [RascoLearn](http://127.0.0.1:8765/) in a browser. The server reads `Tutoring Library/library.db` in read-only mode. It saves the demo roster, messages, notes, milestones, assigned worksheets, keys, PDFs and results in `rascolearn/data/desk.sqlite3`. To try a clean demo, run with `--database` pointing to another SQLite file. Use `--port` if the default port is busy.

## Walk through two sessions

1. Pick Maya and choose **Plan next lesson**. Build a mixed factoring worksheet. Open both PDFs.
2. Enter answers using the teacher key for a few items and enter a few incorrect answers. You can leave some blank. **Grade and save** shows the result by skill.
3. Use **Draft note** to turn your observation and the result into an editable session note. Save the note and add a score or milestone if relevant.
4. Restart the server and plan the next lesson again. The plan can cite the saved worksheet. The worksheet focus defaults to the weaker skill when both skills have attempts and their rates differ.
5. Build a follow-up and check that it uses fresh items. Switch to Theo to see his separate records.

Every worksheet uses four selected College Board questions and six original items from local factoring templates. The teacher key identifies source question IDs and export pages. Both PDFs and the answer keys are saved with the assignment. The pilot pool supports two fresh worksheets per student. Answer entry supports one submission per worksheet, with choice letters and exact numeric comparisons.

Student PDFs use the shared [Paper SAT worksheet generator](../tutor/README.md), which also accepts a standalone JSON file of questions and choices.

New worksheets carry a password-protected copy of the teacher key. Use `uv sync --project _build` to install the PDF dependency and keep a secure backup of the password file alongside your database. [Key recovery instructions](../tutor/README.md#keep-the-teacher-key-with-the-pdf)

## Optional live model

The demo works offline with local planning and note-drafting rules. To use Claude for free-form chat and drafting, launch the server with `ANTHROPIC_API_KEY` and `TUTORING_MODEL` set in its environment, with an API model ID your account can access. Use synthetic records when demonstrating this mode. The app sends the prompt, relevant demo notes and results, and up to ten recent messages for a chat reply. Worksheet selection, key rendering and grading run locally in both modes.
