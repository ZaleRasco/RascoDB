# Paper SAT worksheet generator

The template follows the newer math modules in `LaTeX_References/Math/Paper SAT`, especially `2025_MayA_mod4.tex`. It uses letter paper, a gray masthead, two columns with a center rule, serif question text, and black number tabs. On each page, questions fill the left column first, then continue in the right column. Each question stays with its choices. A continuation arrow appears on pages with more questions to come.

From the project root, run the generator with Python and TeX Live on your path.

```sh
python3 -m tutor.worksheet_pdf questions.json worksheet.pdf --tex worksheet.tex
```

The optional `--tex` argument saves a self-contained source file. If you compile it by hand, run `pdflatex` twice to resolve the final page for the continuation arrow. Use `-` in place of the input filename to read JSON from stdin. RascoLearn uses the same renderer and builds its teacher key from its saved answers and source references.

The input can be a plain list of questions or an object with a `questions` list and optional `title`, `subtitle`, `footer`, and `module` fields. The module is a single digit and appears at both ends of the masthead. Question objects accept the bank's `stem`, `choices`, and optional `id` fields. The ID is selectable PDF text printed in the same gray as the question bar. A two-element pair works too. Questions without an ID get a position-based ID such as `Q001`.

```json
{
  "title": "Factoring quadratics",
  "subtitle": "SAT Math Practice",
  "questions": [
    {
      "id": "practice:factoring:1",
      "stem": "Which expression is equivalent to $x^2+7x+12$?",
      "choices": ["$(x+3)(x+4)$", "$(x+2)(x+6)$", "$(x-3)(x-4)$", "$(x+1)(x+12)$"]
    },
    ["$$x^2-9=0$$\n\nWhat is the positive solution?", []]
  ]
}
```

Choices can also be a mapping keyed by consecutive letters from A to E. Empty choices or `null` print just the prompt for a written-response question. Use blank lines for new paragraphs, `$…$` for inline math, `$$…$$` for display math, and `\\$` for a currency symbol in JSON. This renderer takes text and standard LaTeX math. Tables, figures, and raw LaTeX blocks need their own inputs and layout.

## Keep the teacher key with the PDF

RascoLearn puts a password-protected `teacher-key.pdf` attachment inside each new worksheet, and the **Teacher key** button still opens the regular teacher copy. The worksheet itself opens and prints normally. Students using a viewer with an attachments panel may see the attachment name.

For a standalone worksheet, install the project dependencies and supply the key PDF separately.

```sh
uv sync --project _build
_build/.venv/bin/python -m tutor.worksheet_pdf questions.json worksheet.pdf --key key.pdf
```

To recover a key from the original worksheet, use the attachments panel in a compatible PDF viewer or run:

```sh
_build/.venv/bin/python -m tutor.teacher_key worksheet.pdf recovered-key.pdf
```

The password defaults to `rascolearn/data/teacher-key-password.txt`. The first keyed build creates it with private permissions. Back up that file securely. The worksheet and the original password file are sufficient for recovery after a database loss. For a custom RascoLearn database, the password file sits next to that database. Use `--password-file` with either command to select that file.

Keep the original worksheet PDF. Printing to a new PDF or using a service that strips attachments can discard the embedded key.
