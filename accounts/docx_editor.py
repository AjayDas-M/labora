"""Utilities for converting DOCX templates to HTML preview/editor content and back."""

from datetime import datetime, timezone
import html
import io
import os
import re
from html.parser import HTMLParser
from xml.etree import ElementTree as ET

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from docxtpl import DocxTemplate
from rest_framework.exceptions import ValidationError

_JINJA_TAG_RE = re.compile(r"(\{\{.*?\}\}|\{%.*?%\})", re.DOTALL)
_ALIGN_TO_CSS = {
    WD_ALIGN_PARAGRAPH.CENTER: "center",
    WD_ALIGN_PARAGRAPH.RIGHT: "right",
    WD_ALIGN_PARAGRAPH.JUSTIFY: "justify",
}
_CSS_TO_ALIGN = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
    "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
}
_UNSAFE_HTML_RE = re.compile(
    r"<\s*(script|iframe|object|embed)\b|javascript\s*:|on[a-z]+\s*=",
    re.IGNORECASE,
)


def _numbering_formats(doc: Document) -> dict[str, str]:
    """Return {numId: numFmt} from the document's numbering XML when available."""
    formats: dict[str, str] = {}
    try:
        num_part = doc.part.numbering_part
        root = ET.fromstring(num_part.blob)
    except Exception:
        return formats

    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    abstract_fmts: dict[str, str] = {}
    for abs_num in root.findall(f"{{{w_ns}}}abstractNum"):
        abs_id = abs_num.get(f"{{{w_ns}}}abstractNumId")
        if not abs_id:
            continue
        for lvl in abs_num.findall(f"{{{w_ns}}}lvl"):
            if lvl.get(f"{{{w_ns}}}ilvl") in (None, "0"):
                num_fmt = lvl.find(f"{{{w_ns}}}numFmt")
                if num_fmt is not None:
                    abstract_fmts[abs_id] = num_fmt.get(f"{{{w_ns}}}val", "bullet")
                break

    for num_el in root.findall(f"{{{w_ns}}}num"):
        num_id = num_el.get(f"{{{w_ns}}}numId")
        abs_ref = num_el.find(f"{{{w_ns}}}abstractNumId")
        if num_id and abs_ref is not None:
            abs_id = abs_ref.get(f"{{{w_ns}}}val")
            if abs_id in abstract_fmts:
                formats[num_id] = abstract_fmts[abs_id]
    return formats


def _list_kind(para: Paragraph, num_formats: dict[str, str]) -> str | None:
    """Return 'ul' or 'ol' if paragraph is a list item, else None."""
    style_name = ((para.style.name if para.style else "") or "").lower()
    if "list bullet" in style_name or "bullet" in style_name:
        return "ul"
    if "list number" in style_name or "number" in style_name:
        return "ol"

    p_pr = para._p.pPr
    if p_pr is None:
        return None
    num_pr = p_pr.find(qn("w:numPr"))
    if num_pr is None:
        return None
    num_id_el = num_pr.find(qn("w:numId"))
    num_id = num_id_el.get(qn("w:val")) if num_id_el is not None else None
    if num_id == "0":
        return None
    fmt = num_formats.get(num_id or "", "bullet")
    return "ul" if fmt == "bullet" else "ol"


def _heading_tag(para: Paragraph) -> str:
    """Map Word paragraph style name to HTML block tag."""
    style_name = ((para.style.name if para.style else "") or "").strip().lower()
    if style_name in ("title", "heading 1"):
        return "h1"
    if style_name in ("subtitle", "heading 2"):
        return "h2"
    if style_name.startswith("heading "):
        suffix = style_name.split("heading ", 1)[1].strip()
        if suffix.isdigit() and int(suffix) >= 3:
            return "h3"
    return "p"


def _merge_runs_preserving_jinja(para: Paragraph) -> list[tuple[str, bool, bool, bool]]:
    """Collect runs from a paragraph and keep Jinja2 tags unbroken across formatting runs."""
    raw_runs: list[tuple[str, bool, bool, bool]] = []
    for r in para.runs:
        txt = r.text or ""
        if not txt:
            continue
        fmt = (bool(r.bold), bool(r.italic), bool(r.underline))
        if raw_runs and raw_runs[-1][1:] == fmt:
            raw_runs[-1] = (raw_runs[-1][0] + txt, *fmt)
        else:
            raw_runs.append((txt, *fmt))

    if not raw_runs:
        full = para.text or ""
        return [(full, False, False, False)] if full else []

    full_text = "".join(item[0] for item in raw_runs)
    if "{{" not in full_text and "{%" not in full_text:
        return raw_runs

    # Keep every character's formatting, then force each Jinja2 tag to share its start format.
    chars: list[tuple[str, bool, bool, bool]] = []
    for txt, b, i, u in raw_runs:
        for ch in txt:
            chars.append((ch, b, i, u))

    for match in _JINJA_TAG_RE.finditer(full_text):
        start, end = match.span()
        tag_fmt = chars[start][1:]
        for idx in range(start, end):
            chars[idx] = (chars[idx][0], *tag_fmt)

    merged: list[tuple[str, bool, bool, bool]] = []
    for ch, b, i, u in chars:
        fmt = (b, i, u)
        if merged and merged[-1][1:] == fmt:
            merged[-1] = (merged[-1][0] + ch, *fmt)
        else:
            merged.append((ch, *fmt))
    return merged


def _runs_to_html(para: Paragraph) -> str:
    """Render paragraph runs to safe inline HTML without altering Jinja2 expressions."""
    runs = _merge_runs_preserving_jinja(para)
    if not runs:
        return "<br>"
    parts: list[str] = []
    for txt, bold, italic, underline in runs:
        escaped = html.escape(txt, quote=False).replace("\n", "<br>")
        if underline:
            escaped = f"<u>{escaped}</u>"
        if italic:
            escaped = f"<em>{escaped}</em>"
        if bold:
            escaped = f"<strong>{escaped}</strong>"
        parts.append(escaped)
    return "".join(parts)


def _align_attr(para: Paragraph) -> str:
    """Return inline text-align style attribute when non-default alignment is set."""
    align = _ALIGN_TO_CSS.get(para.alignment)
    return f' style="text-align: {align}"' if align else ""


def docx_to_html(f_obj) -> dict:
    """Convert an uploaded .docx FileField into HTML, structured blocks, and metadata."""
    fname = f_obj.name.rsplit("/", 1)[-1]
    size = None
    updated_at = None
    try:
        size = f_obj.size
    except Exception:
        size = None
    try:
        updated_at = datetime.fromtimestamp(os.path.getmtime(f_obj.path), tz=timezone.utc).isoformat()
    except Exception:
        updated_at = None

    try:
        f_obj.open("rb")
        raw = f_obj.read()
    finally:
        try:
            f_obj.close()
        except Exception:
            pass

    try:
        doc = Document(io.BytesIO(raw))
    except Exception:
        return {
            "preview_available": False,
            "filename": fname,
            "size": size,
            "updated_at": updated_at,
            "html": "",
            "blocks": [],
        }

    num_formats = _numbering_formats(doc)
    html_parts: list[str] = []
    blocks: list[dict] = []
    open_list: str | None = None

    def close_list() -> None:
        nonlocal open_list
        if open_list:
            html_parts.append(f"</{open_list}>")
            open_list = None

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            text = (para.text or "").strip()
            list_tag = _list_kind(para, num_formats)
            if list_tag:
                if open_list != list_tag:
                    close_list()
                    open_list = list_tag
                    html_parts.append(f"<{list_tag}>")
                html_parts.append(f"<li{_align_attr(para)}>{_runs_to_html(para)}</li>")
                if text:
                    blocks.append({"type": "list_item", "list": list_tag, "text": text})
                continue

            close_list()
            if not text:
                continue
            tag = _heading_tag(para)
            html_parts.append(f"<{tag}{_align_attr(para)}>{_runs_to_html(para)}</{tag}>")
            blocks.append(
                {
                    "type": "heading" if tag.startswith("h") else "paragraph",
                    "level": int(tag[1]) if tag.startswith("h") else None,
                    "text": text,
                }
            )
        elif isinstance(child, CT_Tbl):
            close_list()
            tbl = Table(child, doc)
            row_htmls: list[str] = []
            row_texts: list[list[str]] = []
            for row in tbl.rows:
                cell_htmls: list[str] = []
                cell_texts: list[str] = []
                for cell in row.cells:
                    cell_parts = [
                        f"<p{_align_attr(cp)}>{_runs_to_html(cp)}</p>"
                        for cp in cell.paragraphs
                        if (cp.text or "").strip() or len(cell.paragraphs) == 1
                    ]
                    cell_inner = "".join(cell_parts) if cell_parts else "<p><br></p>"
                    cell_htmls.append(f"<td>{cell_inner}</td>")
                    cell_texts.append(" ".join((cp.text or "").strip() for cp in cell.paragraphs).strip())
                row_htmls.append(f"<tr>{''.join(cell_htmls)}</tr>")
                if any(cell_texts):
                    row_texts.append(cell_texts)
            if row_htmls:
                html_parts.append(f"<table><tbody>{''.join(row_htmls)}</tbody></table>")
            if row_texts:
                blocks.append({"type": "table", "rows": row_texts})

    close_list()
    return {
        "preview_available": True,
        "filename": fname,
        "size": size,
        "updated_at": updated_at,
        "html": "".join(html_parts),
        "blocks": blocks,
    }


def _parse_style(attrs: dict[str, str | None]) -> dict[str, str]:
    """Parse inline CSS style attributes into a lowercase key/value dict."""
    out: dict[str, str] = {}
    style = attrs.get("style") or ""
    for part in style.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip().lower()] = v.strip().lower()
    if attrs.get("align") and "text-align" not in out:
        out["text-align"] = str(attrs["align"]).strip().lower()
    return out


class _DocxHTMLParser(HTMLParser):
    """Parse contenteditable HTML into structured block and table operations."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[dict] = []
        self._fmt_stack: list[tuple[bool, bool, bool]] = [(False, False, False)]
        self._list_stack: list[str] = []
        self._current_block: dict | None = None
        self._in_table = False
        self._table_rows: list[list[dict]] = []
        self._current_row: list[dict] | None = None
        self._current_cell: dict | None = None
        self._in_ignored_tag = False

    def _cur_fmt(self) -> tuple[bool, bool, bool]:
        return self._fmt_stack[-1]

    def _start_block(self, kind: str, align: str | None = None, list_kind: str | None = None) -> None:
        self._flush_block()
        self._current_block = {
            "kind": kind,
            "align": align if align in _CSS_TO_ALIGN else None,
            "list_kind": list_kind,
            "runs": [],
        }

    def _flush_block(self) -> None:
        if self._current_block is None:
            return
        block = self._current_block
        self._current_block = None
        if self._current_cell is not None:
            self._current_cell["paragraphs"].append(block)
            return
        has_text = any(txt.strip() or "\n" in txt for txt, _, _, _ in block["runs"])
        if has_text or block["kind"] in ("h1", "h2", "h3", "li"):
            self.blocks.append(block)

    def _append_text(self, text: str) -> None:
        if not text or self._in_ignored_tag:
            return
        if self._in_table and self._current_cell is None:
            return
        if self._current_block is None:
            if not text.strip():
                return
            self._start_block("p")
        b, i, u = self._cur_fmt()
        if self._current_cell is not None and self._current_cell.get("is_header"):
            b = True
        runs = self._current_block["runs"]
        if runs and runs[-1][1:] == (b, i, u):
            runs[-1] = (runs[-1][0] + text, b, i, u)
        else:
            runs.append((text, b, i, u))

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attrs = {k.lower(): v for k, v in attrs_list}
        style = _parse_style(attrs)
        align = style.get("text-align")

        if tag in ("script", "style", "iframe", "object", "embed"):
            self._in_ignored_tag = True
            return

        if tag in ("b", "strong"):
            b, i, u = self._cur_fmt()
            self._fmt_stack.append((True, i, u))
            return
        if tag in ("i", "em"):
            b, i, u = self._cur_fmt()
            self._fmt_stack.append((b, True, u))
            return
        if tag == "u":
            b, i, u = self._cur_fmt()
            self._fmt_stack.append((b, i, True))
            return
        if tag == "span":
            b, i, u = self._cur_fmt()
            fw = style.get("font-weight", "")
            if fw == "bold" or (fw.isdigit() and int(fw) >= 600):
                b = True
            if style.get("font-style") == "italic":
                i = True
            if "underline" in style.get("text-decoration", ""):
                u = True
            self._fmt_stack.append((b, i, u))
            return
        if tag == "br":
            self._append_text("\n")
            return

        if tag in ("ul", "ol"):
            if not self._in_table:
                self._flush_block()
            self._list_stack.append(tag)
            return

        if tag == "table":
            self._flush_block()
            self._in_table = True
            self._table_rows = []
            return
        if tag == "tr" and self._in_table:
            self._current_row = []
            return
        if tag in ("td", "th") and self._in_table and self._current_row is not None:
            self._current_cell = {"paragraphs": [], "is_header": tag == "th"}
            return

        if tag in ("h1", "h2", "h3", "p", "div", "blockquote"):
            if self._current_block is not None and tag == "div" and not self._current_block["runs"]:
                if align in _CSS_TO_ALIGN and not self._current_block["align"]:
                    self._current_block["align"] = align
                return
            kind = tag if tag in ("h1", "h2", "h3") else "p"
            self._start_block(kind, align=align)
            return

        if tag == "li":
            lk = self._list_stack[-1] if self._list_stack else "ul"
            self._start_block("li", align=align, list_kind=lk)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in ("script", "style", "iframe", "object", "embed"):
            self._in_ignored_tag = False
            return
        if tag in ("b", "strong", "i", "em", "u", "span"):
            if len(self._fmt_stack) > 1:
                self._fmt_stack.pop()
            return
        if tag in ("ul", "ol"):
            self._flush_block()
            if self._list_stack:
                self._list_stack.pop()
            return
        if tag in ("h1", "h2", "h3", "p", "div", "blockquote", "li"):
            self._flush_block()
            return
        if tag in ("td", "th") and self._current_cell is not None:
            self._flush_block()
            if self._current_row is not None:
                self._current_row.append(self._current_cell)
            self._current_cell = None
            return
        if tag == "tr" and self._current_row is not None:
            if self._current_row:
                self._table_rows.append(self._current_row)
            self._current_row = None
            return
        if tag == "table" and self._in_table:
            self._in_table = False
            if self._table_rows:
                self.blocks.append({"kind": "table", "rows": self._table_rows})
            self._table_rows = []

    def handle_data(self, data: str) -> None:
        cleaned = data.replace("\r\n", "\n").replace("\r", "\n")
        if "\n" in cleaned and self._current_block is None and not cleaned.strip():
            return
        self._append_text(cleaned.replace("\n", " ") if self._current_block is None else cleaned.replace("\n", ""))


def _write_runs(para: Paragraph, runs: list[tuple[str, bool, bool, bool]]) -> None:
    """Write formatted runs into a paragraph while keeping Jinja2 tags intact."""
    full_text = "".join(txt for txt, _, _, _ in runs)
    if "{{" in full_text or "{%" in full_text:
        chars: list[tuple[str, bool, bool, bool]] = []
        for txt, b, i, u in runs:
            for ch in txt:
                chars.append((ch, b, i, u))
        for match in _JINJA_TAG_RE.finditer(full_text):
            start, end = match.span()
            tag_fmt = chars[start][1:]
            for idx in range(start, end):
                chars[idx] = (chars[idx][0], *tag_fmt)
        rebuilt: list[tuple[str, bool, bool, bool]] = []
        for ch, b, i, u in chars:
            fmt = (b, i, u)
            if rebuilt and rebuilt[-1][1:] == fmt:
                rebuilt[-1] = (rebuilt[-1][0] + ch, *fmt)
            else:
                rebuilt.append((ch, *fmt))
        runs = rebuilt

    for txt, b, i, u in runs:
        if not txt:
            continue
        lines = txt.split("\n")
        for idx, segment in enumerate(lines):
            if segment:
                run = para.add_run(segment)
                run.bold = b
                run.italic = i
                run.underline = u
            if idx < len(lines) - 1:
                br_run = para.add_run()
                br_run.add_break()


def html_to_docx(html_str: str) -> bytes:
    """Convert rich-text editor HTML into validated .docx bytes compatible with docxtpl."""
    if not isinstance(html_str, str) or not html_str.strip():
        raise ValidationError({"html": "Document content cannot be empty."})
    if len(html_str) > 2 * 1024 * 1024:
        raise ValidationError({"html": "Document content exceeds the 2 MB editing limit."})
    if _UNSAFE_HTML_RE.search(html_str):
        raise ValidationError({"html": "Unsupported active scripts or unsafe attributes in document content."})

    parser = _DocxHTMLParser()
    try:
        parser.feed(html_str)
        parser.close()
    except Exception:
        raise ValidationError({"html": "Malformed document HTML content."})

    blocks = parser.blocks
    has_meaningful = any(
        (b["kind"] == "table" and b["rows"])
        or (b["kind"] != "table" and any(txt.strip() for txt, _, _, _ in b.get("runs", [])))
        for b in blocks
    )
    if not has_meaningful:
        raise ValidationError({"html": "Document content cannot be blank."})

    doc = Document()
    for block in blocks:
        kind = block["kind"]
        if kind == "table":
            rows = block["rows"]
            col_count = max(len(r) for r in rows)
            if col_count == 0:
                continue
            tbl = doc.add_table(rows=len(rows), cols=col_count)
            try:
                tbl.style = "Table Grid"
            except Exception:
                pass
            for r_idx, row in enumerate(rows):
                for c_idx, cell_data in enumerate(row):
                    cell = tbl.cell(r_idx, c_idx)
                    cell_paras = cell_data.get("paragraphs") or []
                    if not cell_paras:
                        cell.text = ""
                        continue
                    for p_idx, p_data in enumerate(cell_paras):
                        para = cell.paragraphs[0] if p_idx == 0 else cell.add_paragraph()
                        if p_data.get("align") in _CSS_TO_ALIGN:
                            para.alignment = _CSS_TO_ALIGN[p_data["align"]]
                        _write_runs(para, p_data.get("runs", []))
            continue

        if kind in ("h1", "h2", "h3"):
            para = doc.add_heading(level=int(kind[1]))
        elif kind == "li":
            style = "List Number" if block.get("list_kind") == "ol" else "List Bullet"
            try:
                para = doc.add_paragraph(style=style)
            except Exception:
                para = doc.add_paragraph()
        else:
            para = doc.add_paragraph()

        if block.get("align") in _CSS_TO_ALIGN:
            para.alignment = _CSS_TO_ALIGN[block["align"]]
        _write_runs(para, block.get("runs", []))

    buf = io.BytesIO()
    doc.save(buf)
    docx_bytes = buf.getvalue()

    try:
        tpl = DocxTemplate(io.BytesIO(docx_bytes))
        tpl.get_undeclared_template_variables()
    except Exception as exc:
        raise ValidationError({"html": f"Invalid Jinja2 template syntax: {exc}"})

    return docx_bytes
