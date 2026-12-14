"""Build and grade the Digital SAT factoring pilot's worksheets."""

from fractions import Fraction
import json
from pathlib import Path
import re
from tutor.teacher_key import DEFAULT_PASSWORD_FILE
from tutor.worksheet_pdf import compile_pdf, plain_tex, render_pdf

TOPIC = "Factoring quadratics"
SKILLS = {"monic": "Monic quadratics", "nonmonic": "Nonmonic quadratics"}
# Teaching tags for selected College Board records. The bank supplies wording, choices, and keys.
ANCHORS = {
    "5d93c782": "monic", "c3b116d7": "nonmonic", "717a1964": "monic",
    "062f86db": "nonmonic", "a4f61d75": "monic", "f76c1858": "nonmonic",
    "87a3de81": "monic", "13e57f0a": "nonmonic", "c7a187a7": "monic",
    "e51bf5b1": "nonmonic", "4b6f0a3f": "monic", "7a6d06bf": "nonmonic",
    "d4950429": "monic", "1e8d7183": "nonmonic", "4880eecb": "monic",
}
MONIC = [(1, 2, 1, -5), (1, 3, 1, -7), (1, 4, 1, 9), (1, 2, 1, -9),
         (1, 5, 1, 7), (1, 4, 1, -7), (1, 2, 1, 6), (1, 5, 1, -9)]
NONMONIC = [(2, 3, 1, -4), (3, -2, 1, 5), (2, 5, 1, 7), (4, 3, 1, -7),
            (5, -2, 1, 4), (2, 7, 1, 3), (3, 4, 1, -5), (5, 3, 1, 9)]


def official_items(library):
    identifiers = ["cb:" + value for value in ANCHORS]
    parameters = ",".join("?" for _ in identifiers)
    rows = library.execute(f"""
        SELECT q.question_id, q.answer_format, q.difficulty, q.answer,
               c.stem, c.choices, s.page_start, l.path
        FROM v_questions q
        JOIN question_content c USING (question_id)
        JOIN question_sightings s USING (question_id)
        JOIN file_locations l USING (file_id)
        WHERE q.question_id IN ({parameters}) AND q.status = 'active'
          AND c.format = 'markdown_latex' AND c.is_current = 1
          AND c.verification IN ('answer_matches', 'image_checked', 'human_checked')
          AND c.figure_note IS NULL AND s.seen_at = '2026-11-12' AND l.is_primary = 1
        """, identifiers)
    by_id = {}
    for question_id, fmt, difficulty, answer, stem, choices, page, path in rows:
        choices = json.loads(choices) if choices else {}
        accepted = re.split(r",\s*(?:or\s+)?|\s+or\s+", answer) if answer else []
        if fmt == "mc4" and (set(choices) != set("ABCD") or answer not in choices):
            continue
        if fmt == "numeric" and (not accepted or any(number(value) is None for value in accepted)):
            continue
        by_id[question_id] = {
            "id": question_id, "skill": ANCHORS[question_id[3:]], "format": fmt,
            "difficulty": difficulty, "stem": stem, "choices": choices, "answers": accepted,
            "source": f"College Board · {question_id[3:]} · {Path(path).name} · p. {page}",
        }
    return [by_id[question_id] for question_id in identifiers if question_id in by_id]


def term(coefficient, variable):
    return f"{'' if coefficient == 1 else coefficient}{variable}"


def signed(coefficient, variable=""):
    if coefficient == 0:
        return ""
    magnitude = term(abs(coefficient), variable) if variable else str(abs(coefficient))
    return f" {'+' if coefficient > 0 else '-'} {magnitude}"


def product(p, r, q, s):
    return p * q, p * s + q * r, r * s


def factors(p, r, q, s):
    return f"({term(p, 'x')}{signed(r)})({term(q, 'x')}{signed(s)})"


def variant(skill, index, recipe):
    p, r, q, s = recipe
    a, b, c = product(p, r, q, s)
    expression = f"{term(a, 'x^2')}{signed(b, 'x')}{signed(c)}"
    choices = {}
    if index % 3 == 0:
        stem = f"Which expression is equivalent to ${expression}$?"
        # Candidate errors include losing the leading coefficient and mishandling the constant's signs.
        alternatives = [(p, -r, q, s), (p, r, q, -s), (p, -r, q, -s), (1, r, 1, s), (p, r + 1, q, s)]
        show = [recipe]
        seen = {product(*recipe)}
        for wrong in alternatives:
            polynomial = product(*wrong)
            if polynomial not in seen:
                show.append(wrong)
                seen.add(polynomial)
            if len(show) == 4:
                break
        offset = (index // 3 + (skill == "nonmonic")) % 4
        ordered = show[-offset:] + show[:-offset] if offset else show
        choices = {letter: f"${factors(*choice)}$" for letter, choice in zip("ABCD", ordered)}
        answer = "ABCD"[offset]
    elif index % 3 == 1:
        stem = (f"The expression ${term(a, 'x^2')}{signed(b, 'x')} + c$ can be written as "
                f"${factors(*recipe)}$. What is the value of $c$?")
        answer = str(c)
    else:
        stem = f"$$ {expression} = 0 $$\n\nWhat is the greater solution to the given equation?"
        answer = str(max(Fraction(-r, p), Fraction(-s, q)))
    return {
        "id": f"variant:{skill}:{index + 1}", "skill": skill, "format": "mc4" if choices else "numeric",
        "difficulty": None, "stem": stem, "choices": choices, "answers": [answer],
        "source": "Original practice · factoring template",
    }


def select_items(library, used, focus):
    official = [item for item in official_items(library) if item["id"] not in used]
    variants = [variant(skill, index, recipe) for skill, recipes in zip(SKILLS, (MONIC, NONMONIC))
                for index, recipe in enumerate(recipes)]
    chosen = []
    for is_official, pool in ((True, official), (False, variants)):
        for skill in SKILLS:
            count = ((3 if skill == focus else 1) if is_official else (4 if skill == focus else 2))
            if focus == "mixed":
                count = 2 if is_official else 3
            available = [item for item in pool if item["skill"] == skill and item["id"] not in used]
            if len(available) < count:
                raise ValueError(f"The pilot has run out of fresh {SKILLS[skill].lower()} items for this mix. "
                                 "Try a different focus or another demo student.")
            chosen.extend(available[:count])

    # Interleave official examples and original practice and keep an official item at the end.
    order = (0, 4, 2, 7, 5, 1, 8, 6, 9, 3)
    return [chosen[index] for index in order]


def number(value):
    value = value.strip().replace("−", "-")
    if len(value) <= 30 and re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+|\d+/[+-]?\d+)", value):
        try:
            return Fraction(value)
        except (ValueError, ZeroDivisionError):
            pass
    return None


def grade(items, submitted):
    results = []
    for item, raw in zip(items, submitted):
        raw = raw.strip()
        if not raw:
            correct = None
        elif item["format"] == "mc4":
            correct = raw.upper() in item["answers"]
        else:
            parsed = number(raw)
            correct = parsed is not None and any(number(answer) == parsed for answer in item["answers"])
        results.append({"item_id": item["id"], "skill": item["skill"], "answer": raw, "correct": correct})
    return results


TEX_START = r"""
\documentclass[11pt,letterpaper]{article}
\usepackage[margin=0.68in]{geometry}
\usepackage{amsmath,array,xcolor}
\definecolor{ink}{HTML}{18353D}
\setlength{\parindent}{0pt}
\setlength{\parskip}{5pt}
\pagestyle{plain}
\begin{document}
\sffamily
"""


def render_key(items):
    sections = [r"{\LARGE\bfseries\color{ink} Teacher key}\par", r"{\Large Factoring quadratics}\par\medskip"]
    for position, item in enumerate(items, 1):
        sections.extend([
            rf"{{\bfseries {position}. {plain_tex(' or '.join(item['answers']))}}} \quad {SKILLS[item['skill']]}\par",
            r"{\small " + plain_tex(item["source"].replace("·", "|")) + r"}\par\smallskip",
        ])
    return "\n".join(sections)


def render_pdfs(items, *, password_file=DEFAULT_PASSWORD_FILE):
    key = compile_pdf(TEX_START + render_key(items) + "\n" + r"\end{document}")
    worksheet = render_pdf(items, title=TOPIC, subtitle="SAT Math Practice",
                           key_pdf=key, password_file=password_file)
    return worksheet, key
