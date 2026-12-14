"""Attach an encrypted teacher key to a worksheet and recover it without the app."""

import argparse
from io import BytesIO
import os
from pathlib import Path
import secrets
from tempfile import NamedTemporaryFile

ATTACHMENT = "teacher-key.pdf"
PASSWORD_FILENAME = "teacher-key-password.txt"
DEFAULT_PASSWORD_FILE = Path(__file__).resolve().parent.parent / "rascolearn" / "data" / PASSWORD_FILENAME


def pdf_library():
    try:
        import pypdf
    except ImportError as exc:
        raise ValueError("Run uv sync --project _build and use _build/.venv/bin/python for keyed PDFs.") from exc
    return pypdf


def teacher_password(path, *, create=False):
    try:
        password = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        if not create:
            raise ValueError("Restore the original teacher-key password file to recover this attachment.") from None
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="ascii", dir=path.parent) as draft:
            draft.write(secrets.token_hex(32) + "\n")
            draft.flush()
            # An exclusive link publishes the complete 0600 file even if another process starts first.
            try:
                os.link(draft.name, path)
            except FileExistsError:
                pass
            password = path.read_text(encoding="utf-8").strip()
    if not password or len(password.encode("utf-8")) > 127 or "\n" in password or "\r" in password:
        raise ValueError("Use a nonempty, single-line teacher-key password of at most 127 bytes.")
    return password


def attach_teacher_key(student_pdf, key_pdf, *, password_file=DEFAULT_PASSWORD_FILE):
    pypdf = pdf_library()
    try:
        key = pypdf.PdfWriter(clone_from=BytesIO(key_pdf))
        worksheet = pypdf.PdfWriter(clone_from=BytesIO(student_pdf))
    except pypdf.errors.PdfReadError as exc:
        raise ValueError("Provide readable PDFs for the worksheet and teacher key.") from exc

    key.encrypt(teacher_password(password_file, create=True), algorithm="AES-256")
    locked = BytesIO()
    key.write(locked)
    attachment = worksheet.add_attachment(ATTACHMENT, locked.getvalue())
    attachment.subtype = pypdf.generic.NameObject("/application/pdf")
    combined = BytesIO()
    worksheet.write(combined)
    return combined.getvalue()


def recover_teacher_key(worksheet_pdf, *, password_file=DEFAULT_PASSWORD_FILE):
    pypdf = pdf_library()
    try:
        worksheet = pypdf.PdfReader(BytesIO(worksheet_pdf))
        attachments = worksheet.attachments.get(ATTACHMENT, [])
        if len(attachments) != 1:
            raise ValueError("Expected one embedded teacher key in this worksheet.")
        key = pypdf.PdfReader(BytesIO(attachments[0]))
        if not key.is_encrypted:
            raise ValueError("The embedded teacher key should be encrypted.")
        if not key.decrypt(teacher_password(password_file)):
            raise ValueError("The teacher-key password does not open this attachment.")
        output = BytesIO()
        pypdf.PdfWriter(clone_from=key).write(output)
        return output.getvalue()
    except pypdf.errors.PdfReadError as exc:
        raise ValueError("Could not read the worksheet or its teacher-key attachment.") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worksheet", type=Path, help="Student worksheet PDF")
    parser.add_argument("output", type=Path, help="Destination for the recovered teacher key PDF")
    parser.add_argument("--password-file", type=Path, default=DEFAULT_PASSWORD_FILE)
    args = parser.parse_args()
    try:
        key = recover_teacher_key(args.worksheet.read_bytes(), password_file=args.password_file)
        with args.output.open("xb") as destination:
            destination.write(key)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
