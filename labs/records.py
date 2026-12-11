"""
Automatic lab record generation.

PDF  -> xhtml2pdf + pypdf page selection
DOCX -> docxtpl using programme (Department) template or CollegeSettings template,
        with python-docx programmatic fallback otherwise.

Only approved submissions go into a record.
"""
import io
import os
import re

from django.template.loader import render_to_string
from django.utils import timezone
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt

from accounts.models import CollegeSettings

from .models import Classroom, Submission


class RecordRangeError(ValueError):
    pass


def parse_range_spec(text: str, what: str = "numbers") -> list[int]:
    t = (text or "").strip()
    if not t:
        raise RecordRangeError(f"Enter {what}, for example 1-3 or 2,4,6-8.")
    seen: set[int] = set()
    for raw_tok in t.split(","):
        tk = raw_tok.strip()
        if not tk:
            raise RecordRangeError("Remove the extra comma.")
        m = re.match(r"^(\d+)(?:\s*-\s*(\d+))?$", tk)
        if not m:
            raise RecordRangeError(f'"{tk}" is not valid. Use numbers like 1-3 or 2,4,6-8.')
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else a
        if b < a:
            raise RecordRangeError(f"The range {tk} runs backwards. Write it as {b}-{a}.")
        if a < 1:
            raise RecordRangeError("Numbers start from 1.")
        if b - a > 999:
            raise RecordRangeError("That range is too large.")
        for n in range(a, b + 1):
            seen.add(n)
    return sorted(seen)


# ---------------------------------------------------------------------------
# Shared context builder
# ---------------------------------------------------------------------------
def record_entry(sub: Submission) -> dict:
    ex = sub.record_execution or sub.executions.filter(status="Accepted").order_by("-created_at").first()
    output, stdin = "", ""
    if ex:
        output = ex.stdout or ""
        if ex.stderr:
            output += ("\n" if output else "") + ex.stderr
        stdin = ex.stdin
    p = sub.practical
    return {
        "submission_id": sub.id,
        "experiment_no": p.experiment_no if p else 0,
        "title": p.title if p else (sub.practical_title_snapshot or "Archived Practical"),
        "aim": p.effective_aim if p else "",
        "language": p.get_language_display() if p else "",
        "code": sub.code,
        "stdin": stdin or (p.sample_input if p else ""),
        "output": output or "(no output)",
        "result": sub.result or "The program was executed successfully and the output was verified.",
        "date": timezone.localtime(sub.submitted_at or sub.updated_at).strftime("%d-%m-%Y"),
        "approved_by": sub.approved_by.get_full_name() or sub.approved_by.username if sub.approved_by else "",
        "approved_on": timezone.localtime(sub.approved_at).strftime("%d-%m-%Y") if sub.approved_at else "",
    }


def record_context(student, target, submissions) -> dict:
    cs = CollegeSettings.load()
    is_room = isinstance(target, Classroom)

    if is_room:
        subj_code = target.course_code
        subj_name = target.subject_name
        semester = str(student.semester or (target.subject.semester if target.subject else ""))
        academic_year = target.batch or (target.subject.academic_year if target.subject else "")
        prog_dept = target.programme or student.department
    else:
        subj_code = target.code
        subj_name = target.name
        semester = str(target.semester)
        academic_year = target.academic_year
        prog_dept = target.department or student.department

    template_path = None
    if prog_dept and prog_dept.record_template:
        try:
            if os.path.exists(prog_dept.record_template.path):
                template_path = prog_dept.record_template.path
        except Exception:
            template_path = None
    if not template_path and cs.record_template:
        try:
            if os.path.exists(cs.record_template.path):
                template_path = cs.record_template.path
        except Exception:
            template_path = None

    dept_name = prog_dept.name if prog_dept else ""
    return {
        "college": cs,
        "logo_path": cs.logo.path if cs.logo else None,
        "college_name": cs.college_name,
        "college_address": cs.college_address,
        "record_title": cs.record_title,
        "record_footer": cs.record_footer,
        "template_path": template_path,
        "student": {
            "name": student.get_full_name() or student.username,
            "roll_no": student.roll_no,
            "batch": student.batch,
            "department": dept_name,
        },
        "student_name": student.get_full_name() or student.username,
        "roll_no": student.roll_no,
        "batch": student.batch,
        "department": dept_name,
        "subject": {
            "name": subj_name,
            "code": subj_code,
            "semester": semester,
            "academic_year": academic_year,
        },
        "subject_name": subj_name,
        "subject_code": subj_code,
        "semester": semester,
        "academic_year": academic_year,
        "entries": [record_entry(s) for s in submissions],
        "generated_at": timezone.localtime(timezone.now()).strftime("%d-%m-%Y %H:%M"),
    }


# ---------------------------------------------------------------------------
# PDF via xhtml2pdf + pypdf page slicing
# ---------------------------------------------------------------------------
def _ensure_pdf_engine():
    try:
        import xhtml2pdf  # noqa: F401
        return
    except ImportError:
        pass
    import sys
    from pathlib import Path

    for p in [
        Path.home() / "AppData" / "Local" / "Programs" / "Python" / "Python312" / "Lib" / "site-packages",
        Path.home() / "AppData" / "Local" / "Programs" / "Python" / "Python311" / "Lib" / "site-packages",
        Path.home() / "AppData" / "Local" / "Programs" / "Python" / "Python313" / "Lib" / "site-packages",
        Path.home() / "AppData" / "Local" / "Programs" / "Python" / "Python314" / "Lib" / "site-packages",
    ]:
        if p.exists() and str(p) not in sys.path:
            sys.path.append(str(p))
            try:
                import xhtml2pdf  # noqa: F401
                return
            except ImportError:
                continue


def build_pdf(ctx) -> bytes:
    _ensure_pdf_engine()
    from xhtml2pdf import pisa  # noqa: PLC0415

    html = render_to_string("labs/record.html", ctx)
    buf = io.BytesIO()
    result = pisa.CreatePDF(html.encode("utf-8"), dest=buf)
    if result.err:
        raise RuntimeError(f"xhtml2pdf error: {result.err}")
    return buf.getvalue()


def build_pdf_with_pages(ctx, pages_spec: str = "") -> tuple[bytes, int, int]:
    """Generate PDF and optionally slice specific 1-based pages using pypdf."""
    from pypdf import PdfReader, PdfWriter  # noqa: PLC0415

    pdf_bytes = build_pdf(ctx)
    reader = PdfReader(io.BytesIO(pdf_bytes))
    total = len(reader.pages)
    if not (pages_spec or "").strip():
        return pdf_bytes, total, total

    page_nums = parse_range_spec(pages_spec, "a page range")
    for n in page_nums:
        if n > total:
            raise RecordRangeError(f"Page {n} is out of range. The selected programs have {total} page(s).")

    writer = PdfWriter()
    for n in page_nums:
        writer.add_page(reader.pages[n - 1])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue(), len(page_nums), total


# ---------------------------------------------------------------------------
# DOCX via docxtpl (programme/college template) or python-docx (fallback)
# ---------------------------------------------------------------------------
def build_docx(ctx) -> bytes:
    tpl_path = ctx.get("template_path")
    if tpl_path:
        try:
            return _build_docx_from_template(ctx, tpl_path)
        except Exception:
            pass  # Fall through to programmatic on any template error
    return _build_docx_programmatic(ctx)


def _build_docx_from_template(ctx, template_path: str) -> bytes:
    from docxtpl import DocxTemplate  # noqa: PLC0415

    tpl = DocxTemplate(template_path)
    tpl.render(ctx)
    buf = io.BytesIO()
    tpl.save(buf)
    return buf.getvalue()


def _mono(paragraph, text):
    run = paragraph.add_run(text)
    run.font.name = "Courier New"
    run.font.size = Pt(9.5)
    return run


def _build_docx_programmatic(ctx) -> bytes:
    """Programmatic DOCX generation used when no template is uploaded."""
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Times New Roman"
    style.font.size = Pt(12)
    cs = ctx["college"]

    def header():
        if ctx.get("logo_path"):
            try:
                doc.add_picture(ctx["logo_path"], width=Pt(60))
                doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
            except Exception:
                pass
        h = doc.add_paragraph()
        h.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = h.add_run(cs.college_name.upper())
        r.bold = True
        r.font.size = Pt(15)
        if cs.college_address:
            a = doc.add_paragraph(cs.college_address)
            a.alignment = WD_ALIGN_PARAGRAPH.CENTER

    header()
    t = doc.add_paragraph()
    t.alignment = WD_ALIGN_PARAGRAPH.CENTER
    tr = t.add_run(cs.record_title)
    tr.bold = True
    tr.font.size = Pt(18)
    s, st = ctx["subject"], ctx["student"]
    table = doc.add_table(rows=0, cols=2)
    table.style = "Table Grid"
    for k, v in [
        ("Name", st["name"]),
        ("Roll No", st["roll_no"]),
        ("Batch", st["batch"]),
        ("Department", st["department"]),
        ("Subject", f"{s['code']} - {s['name']}"),
        ("Semester", str(s["semester"])),
        ("Academic Year", s["academic_year"]),
    ]:
        row = table.add_row().cells
        row[0].text, row[1].text = k, v or ""
    doc.add_paragraph()
    doc.add_paragraph("INDEX").runs[0].bold = True
    idx = doc.add_table(rows=1, cols=4)
    idx.style = "Table Grid"
    for c, txt in zip(idx.rows[0].cells, ["Exp No", "Date", "Title", "Teacher Sign"]):
        c.text = txt
    for e in ctx["entries"]:
        r = idx.add_row().cells
        r[0].text, r[1].text, r[2].text, r[3].text = str(e["experiment_no"]), e["date"], e["title"], ""
    if cs.record_footer:
        doc.add_paragraph()
        doc.add_paragraph(cs.record_footer)

    for e in ctx["entries"]:
        doc.add_page_break()
        p = doc.add_paragraph()
        p.add_run(f"Experiment No: {e['experiment_no']}").bold = True
        p.add_run(f"\t\t\tDate: {e['date']}")
        h = doc.add_paragraph()
        h.alignment = WD_ALIGN_PARAGRAPH.CENTER
        hr = h.add_run(e["title"].upper())
        hr.bold = True
        for label, body, mono in [
            ("Aim", e["aim"], False),
            (f"Source Code ({e['language']})", e["code"], True),
        ] + (
            [("Input", e["stdin"], True)] if e["stdin"].strip() else []
        ) + [
            ("Output", e["output"], True),
            ("Result", e["result"], False),
        ]:
            doc.add_paragraph().add_run(label + ":").bold = True
            para = doc.add_paragraph()
            if mono:
                _mono(para, body)
            else:
                para.add_run(body)
        sign = doc.add_paragraph()
        sign.add_run(f"\nApproved: {e['approved_on']}\t\t\tTeacher signature: ____________")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
