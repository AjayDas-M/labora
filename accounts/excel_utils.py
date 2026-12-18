"""Utilities for parsing uploaded CSV/XLSX spreadsheets and generating XLSX templates."""
import csv
import io
import re
import zipfile
import xml.etree.ElementTree as ET


class SpreadsheetError(Exception):
    pass


def _col_to_index(col_letters: str) -> int:
    idx = 0
    for ch in col_letters.upper():
        if "A" <= ch <= "Z":
            idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _read_xlsx_bytes(raw: bytes) -> list[list[str]]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise SpreadsheetError("The uploaded file is not a valid .xlsx workbook.") from exc

    with zf:
        names = set(zf.namelist())

        # Shared strings
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.findall("{*}si"):
                parts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                shared.append("".join(parts))

        # Prefer worksheet named 'Students' if workbook.xml maps it, else first sheet
        sheet_path = None
        if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            rel_map = {}
            for rel in rels_root:
                rid = rel.attrib.get("Id")
                target = rel.attrib.get("Target", "")
                if rid and target:
                    target = target.lstrip("/")
                    if not target.startswith("xl/"):
                        target = "xl/" + target
                    rel_map[rid] = target
            sheets = list(wb_root.iter())
            candidates = [s for s in sheets if s.tag.endswith("}sheet") or s.tag == "sheet"]
            chosen = None
            for s in candidates:
                if (s.attrib.get("name") or "").strip().lower() == "students":
                    chosen = s
                    break
            if chosen is None and candidates:
                chosen = candidates[0]
            if chosen is not None:
                for k, v in chosen.attrib.items():
                    if k.endswith("}id") or k == "r:id":
                        sheet_path = rel_map.get(v)
                        break

        if not sheet_path or sheet_path not in names:
            sheet_candidates = sorted(n for n in names if re.match(r"^xl/worksheets/sheet\d+\.xml$", n))
            if not sheet_candidates:
                raise SpreadsheetError("No worksheet found inside the .xlsx file.")
            sheet_path = sheet_candidates[0]

        ws_root = ET.fromstring(zf.read(sheet_path))
        rows: list[list[str]] = []
        for row_el in ws_root.iter():
            if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                continue
            cells: dict[int, str] = {}
            max_col = -1
            for c_el in row_el:
                if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                    continue
                ref = c_el.attrib.get("r", "")
                m = re.match(r"^([A-Za-z]+)", ref)
                col_idx = _col_to_index(m.group(1)) if m else (max_col + 1)
                if col_idx > max_col:
                    max_col = col_idx

                ctype = c_el.attrib.get("t", "")
                val = ""
                if ctype == "inlineStr":
                    val = "".join(t.text or "" for t in c_el.iter() if t.tag.endswith("}t") or t.tag == "t")
                else:
                    v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                    if v_el is not None and v_el.text is not None:
                        if ctype == "s":
                            try:
                                val = shared[int(v_el.text)]
                            except (ValueError, IndexError):
                                val = v_el.text
                        elif ctype == "b":
                            val = "TRUE" if v_el.text == "1" else "FALSE"
                        else:
                            val = v_el.text
                cells[col_idx] = str(val).strip()

            if max_col >= 0:
                row_list = [cells.get(i, "") for i in range(max_col + 1)]
                if any(cell != "" for cell in row_list):
                    rows.append(row_list)
        return rows


def _read_csv_bytes(raw: bytes) -> list[list[str]]:
    text = None
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise SpreadsheetError("Unable to decode CSV file. Please save it as UTF-8.")
    reader = csv.reader(io.StringIO(text))
    rows = [[str(c).strip() for c in r] for r in reader]
    return [r for r in rows if any(c != "" for c in r)]


def parse_spreadsheet(file_obj) -> list[list[str]]:
    """Read an uploaded .csv or .xlsx file into a list of non-empty string rows."""
    name = (getattr(file_obj, "name", "") or "").lower()
    raw = file_obj.read()
    if hasattr(file_obj, "seek"):
        try:
            file_obj.seek(0)
        except Exception:
            pass

    if name.endswith(".csv"):
        return _read_csv_bytes(raw)
    if name.endswith(".xlsx"):
        return _read_xlsx_bytes(raw)
    if name.endswith(".xls"):
        try:
            import xlrd  # type: ignore

            wb = xlrd.open_workbook(file_contents=raw)
            sh = wb.sheet_by_name("Students") if "Students" in wb.sheet_names() else wb.sheet_by_index(0)
            rows = []
            for rx in range(sh.nrows):
                row = [str(sh.cell_value(rx, cx)).strip() for cx in range(sh.ncols)]
                if any(c != "" for c in row):
                    rows.append(row)
            return rows
        except ImportError as exc:
            raise SpreadsheetError("Legacy .xls binary format requires saving as .xlsx or .csv.") from exc
    raise SpreadsheetError("Unsupported file format. Please upload a .xlsx or .csv file.")


def build_student_import_template_xlsx(classroom=None, subject=None) -> bytes:
    """Generate the student bulk import .xlsx template."""
    import xlsxwriter

    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    hdr_fmt = wb.add_format({"bold": True, "bg_color": "#002C49", "font_color": "#FFFFFF", "border": 1})
    cell_fmt = wb.add_format({"border": 1})

    ws = wb.add_worksheet("Students")
    headers = ["Student Name", "Student Email", "Username", "Register Number"]
    for col, h in enumerate(headers):
        ws.write(0, col, h, hdr_fmt)
        ws.set_column(col, col, 24)

    ws2 = wb.add_worksheet("Instructions")
    ws2.set_column(0, 0, 26)
    ws2.set_column(1, 1, 14)
    ws2.set_column(2, 2, 54)
    inst_rows = [
        ["Column", "Required", "Notes"],
        ["Student Name", "Yes", "Full name of the student"],
        ["Student Email", "Yes", "Unique email address (also used for sign-in)"],
        ["Username", "No", "Optional. Defaults to Student Email or Register Number"],
        ["Register Number", "Yes", "Unique roll / register number per student"],
        ["Programme / Subject", "No", "Automatically inherited from the selected subject or batch"],
    ]
    target = subject or classroom
    if target is not None:
        dept_code = target.department.code if getattr(target, "department", None) else ""
        inst_rows.extend([
            ["", "", ""],
            ["Subject", "Code", "Department"],
            [target.name, target.code, dept_code],
        ])
    for r_idx, row in enumerate(inst_rows):
        for c_idx, val in enumerate(row):
            ws2.write(r_idx, c_idx, val, hdr_fmt if r_idx in (0, 7) else cell_fmt)

    wb.close()
    return buf.getvalue()


def build_admin_import_template_xlsx(kind: str = "student") -> bytes:
    """Generate an Admin bulk import .xlsx template for students or faculty."""
    import xlsxwriter

    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    hdr_fmt = wb.add_format({"bold": True, "bg_color": "#002C49", "font_color": "#FFFFFF", "border": 1})

    if kind == "faculty":
        ws = wb.add_worksheet("Faculty")
        headers = ["Faculty Name", "Email", "Designation"]
    else:
        ws = wb.add_worksheet("Students")
        headers = ["Student Name", "Roll Number", "Email", "Academic Batch"]

    for col, h in enumerate(headers):
        ws.write(0, col, h, hdr_fmt)
        ws.set_column(col, col, 24)

    wb.close()
    return buf.getvalue()


def build_batch_student_import_template_xlsx(batch) -> bytes:
    """Generate a batch-scoped student bulk import .xlsx template."""
    import xlsxwriter

    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    hdr_fmt = wb.add_format({"bold": True, "bg_color": "#002C49", "font_color": "#FFFFFF", "border": 1})
    cell_fmt = wb.add_format({"border": 1})

    ws = wb.add_worksheet("Students")
    headers = ["Student Name", "Roll Number", "Email"]
    for col, h in enumerate(headers):
        ws.write(0, col, h, hdr_fmt)
        ws.set_column(col, col, 26)

    ws2 = wb.add_worksheet("Instructions")
    ws2.set_column(0, 0, 22)
    ws2.set_column(1, 1, 12)
    ws2.set_column(2, 2, 54)
    dept_code = batch.department.code if getattr(batch, "department", None) else ""
    inst_rows = [
        ["Column", "Required", "Notes"],
        ["Student Name", "Yes", "Full name of the student"],
        ["Roll Number", "Yes", "Unique roll / register number (case-insensitive)"],
        ["Email", "Yes", "Unique email address (receives activation invitation)"],
        ["", "", ""],
        ["Target Batch", "Programme", "Semester"],
        [batch.name, dept_code, str(batch.semester)],
    ]
    for r_idx, row in enumerate(inst_rows):
        for c_idx, val in enumerate(row):
            ws2.write(r_idx, c_idx, val, hdr_fmt if r_idx in (0, 5) else cell_fmt)

    wb.close()
    return buf.getvalue()
