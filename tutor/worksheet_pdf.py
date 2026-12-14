"""Render text and math questions in the Paper SAT math layout."""

import argparse
from collections.abc import Mapping, Sequence
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from tutor.teacher_key import DEFAULT_PASSWORD_FILE, attach_teacher_key

TEMPLATE = Path(__file__).with_name("paper_sat.tex")
TEXT_ESCAPES = str.maketrans({
    "$": r"\$", "&": r"\&", "%": r"\%", "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}",
    "\\": r"\textbackslash{}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}", "−": r"\textminus{}",
})
MATH_SYMBOLS = str.maketrans({
    "−": "-", "×": r"\times ", "÷": r"\div ", "≤": r"\le ", "≥": r"\ge ", "≠": r"\ne ",
    "π": r"\pi ", "°": r"^{\circ}", "²": "^2", "³": "^3",
})
MATH_DELIMITER = re.compile(r"(?<!\\)\$\$|(?<!\\)\$")
MATH_COMMANDS = set(r"""
    frac dfrac tfrac sqrt binom left right big Big bigg Bigg bigl bigr Bigl Bigr biggl biggr
    text textbf textit mathrm mathbf mathsf mathit mathbb mathcal operatorname displaystyle textstyle
    times div cdot pm mp le leq ge geq ne neq approx equiv infty in notin ni cup cap subset subseteq
    sim simeq cong perp parallel mid colon smallsetminus emptyset varnothing
    sum prod int lim log ln exp sin cos tan sec csc cot arcsin arccos arctan max min gcd lcm
    angle triangle circ degree overline underline bar vec hat dot ddot tilde widehat widetilde
    pi theta alpha beta gamma delta epsilon varepsilon eta lambda mu nu rho sigma tau phi varphi omega
    Delta Sigma Omega ell ldots cdots vdots ddots bmod pmod quad qquad vert Vert lvert rvert
    overbrace underbrace overset underset boxed
""".split()) | set(" ,;!:%&_#${}|")
FORBIDDEN_MATH = re.compile(r"(?<!\\)[%&#]|\^\^|\n\s*\n")


def plain_tex(text):
    return text.replace(r"\$", "$").translate(TEXT_ESCAPES)


def question_tex(text):
    """Escape prose and retain supported inline or display LaTeX math."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if re.search(r"[\x00-\x08\x0b-\x1f]", text):
        raise ValueError("Remove control characters from the text.")
    output = []
    start = 0
    opening = None
    for match in MATH_DELIMITER.finditer(text):
        piece = text[start:match.start()]
        if opening is None:
            output.append(plain_tex(piece))
            opening = match[0]
        else:
            if opening != match[0] or not piece.strip():
                raise ValueError("Use matching $...$ or $$...$$ math delimiters. Escape currency as \\$.")
            math = piece.translate(MATH_SYMBOLS).strip()
            unsupported = set(re.findall(r"\\([a-zA-Z]+|.)", math)) - MATH_COMMANDS
            if unsupported:
                raise ValueError("Unsupported math command: " + ", ".join("\\" + name for name in sorted(unsupported)))
            if FORBIDDEN_MATH.search(math):
                raise ValueError("Unexpected special character or blank line inside math.")
            output.append(f"${math}$" if opening == "$" else "\n\\[" + math + "\\]\n")
            opening = None
        start = match.end()
    if opening:
        raise ValueError("Unclosed math delimiter. Escape currency as \\$.")
    output.append(plain_tex(text[start:]))
    return "".join(output)


def choices_in_order(choices):
    if choices is None or choices == {} or choices == [] or choices == ():
        return ()
    if isinstance(choices, Mapping):
        labels = "ABCDE"[:len(choices)]
        if set(choices) != set(labels):
            raise ValueError("Use consecutive choice letters from A through E.")
        choices = [choices[letter] for letter in labels]
    if not isinstance(choices, (list, tuple)) or not 2 <= len(choices) <= 5:
        raise ValueError("Provide two to five choices or leave choices empty for a written response.")
    if any(not isinstance(option, str) or not option.strip() for option in choices):
        raise ValueError("Provide nonempty text for each choice.")
    return choices


def student_tex(items, *, title="SAT Math Practice", subtitle="", footer="SAT Math Practice", module=""):
    """Accept bank item dictionaries or ordered (stem, choices) pairs."""
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)) or not items:
        raise ValueError("Provide a nonempty list of questions.")
    if type(module) is int:
        module = str(module)
    fields = {"title": title, "subtitle": subtitle, "footer": footer, "module": module}
    if any(not isinstance(value, str) or any(ord(char) < 32 for char in value) for value in fields.values()):
        raise ValueError("Provide single-line text for the worksheet header and footer.")
    if not title.strip():
        raise ValueError("Provide a worksheet title.")
    if module and not re.fullmatch(r"[1-9]", module):
        raise ValueError("Use one digit for the module, or leave it blank.")
    metadata = "\n".join(rf"\newcommand*{{\worksheet{field}}}{{{plain_tex(value.strip())}}}"
                         for field, value in fields.items())
    questions = []
    for position, item in enumerate(items, 1):
        try:
            identifier = None
            if isinstance(item, Mapping):
                stem, choices = item.get("stem", item.get("question")), item.get("choices")
                identifier = item.get("id")
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                stem, choices = item
            else:
                raise ValueError("Provide a stem and choices as an object or a two-element pair.")
            if not isinstance(stem, str) or not stem.strip():
                raise ValueError("Provide a nonempty question stem.")
            if identifier is None:
                identifier = f"Q{position:03d}"
            if not isinstance(identifier, str) or not identifier.strip() or re.search(r"[\x00-\x1f]", identifier):
                raise ValueError("Provide a nonempty, single-line question ID.")
            parts = [question_tex(stem.strip())]
            choices = choices_in_order(choices)
            if choices:
                options = "\n".join(r"\item " + question_tex(option.strip()) for option in choices)
                parts.extend((r"\begin{worksheetchoices}", options, r"\end{worksheetchoices}"))
            questions.append(r"\worksheetquestion{" + plain_tex(identifier.strip()) + "}{"
                             + "\n".join(parts) + "}\n")
        except ValueError as exc:
            raise ValueError(f"Question {position}: {exc}") from exc
    template = TEMPLATE.read_text(encoding="utf-8")
    return template.replace("%% METADATA %%", metadata, 1).replace("%% QUESTIONS %%", "\n".join(questions), 1)


def compile_pdf(source, *, passes=1):
    """Compile a complete LaTeX document in an isolated temporary directory."""
    with TemporaryDirectory(prefix="tutor-worksheet-") as scratch:
        directory = Path(scratch)
        (directory / "worksheet.tex").write_text(source, encoding="utf-8")
        for _ in range(passes):
            try:
                result = subprocess.run(
                    ["pdflatex", "-no-shell-escape", "-halt-on-error", "-interaction=nonstopmode",
                     "-file-line-error", "worksheet.tex"],
                    cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=25,
                    env={**os.environ, "openin_any": "p", "openout_any": "p"},
                )
            except FileNotFoundError as exc:
                raise ValueError("Install pdflatex to generate worksheet PDFs.") from exc
            except subprocess.TimeoutExpired as exc:
                raise ValueError("The PDF renderer timed out.") from exc
            if result.returncode:
                log = "\n".join(result.stdout.decode(errors="replace").splitlines()[-18:])
                raise RuntimeError("LaTeX could not compile the worksheet.\n" + log)
        return (directory / "worksheet.pdf").read_bytes()


def render_pdf(items, *, key_pdf=None, password_file=DEFAULT_PASSWORD_FILE, **metadata):
    worksheet = compile_pdf(student_tex(items, **metadata), passes=2)
    if key_pdf is not None:
        return attach_teacher_key(worksheet, key_pdf, password_file=password_file)
    return worksheet


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="A JSON file with questions, or - to read from stdin")
    parser.add_argument("output", type=Path, help="Destination PDF")
    parser.add_argument("--tex", type=Path, help="Also save the complete LaTeX source")
    parser.add_argument("--key", type=Path, help="Attach this teacher key PDF with password protection")
    parser.add_argument("--password-file", type=Path, help="Use a different teacher-key password file")
    args = parser.parse_args()
    try:
        if args.output.suffix.lower() != ".pdf" or (args.tex and args.tex.suffix.lower() != ".tex"):
            raise ValueError("Use .pdf for the PDF destination and .tex for the source destination.")
        if args.password_file and not args.key:
            raise ValueError("Use --password-file together with --key.")
        if args.key and args.key.resolve() == args.output.resolve():
            raise ValueError("Choose a separate destination for the student worksheet.")
        data = json.loads(sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            fields = {key: data[key] for key in ("title", "subtitle", "footer", "module") if key in data}
            items = data.get("questions")
        else:
            fields, items = {}, data
        source = student_tex(items, **fields)
        pdf = compile_pdf(source, passes=2)
        if args.key:
            pdf = attach_teacher_key(pdf, args.key.read_bytes(),
                                     password_file=args.password_file or DEFAULT_PASSWORD_FILE)
        args.output.write_bytes(pdf)
        if args.tex:
            args.tex.write_text(source, encoding="utf-8")
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
