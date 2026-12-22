"""
Read and write simple Excel (.xlsx) files using only Python's built-in modules.

An .xlsx file is really a ZIP file full of small XML files. That means we can
make and read one without installing anything (no openpyxl needed).

Two functions are all the rest of the project uses:

    write_rows("users.xlsx", [["Name", "Age"], ["Ana", "30"]])
    rows = read_rows("users.xlsx")        # -> [["Name", "Age"], ["Ana", "30"]]

Every cell is treated as text. This is on purpose: it keeps phone numbers like
0917... and passwords like 00123 exactly as typed.
"""

import os
import re
import zipfile
from xml.etree import ElementTree
from xml.sax.saxutils import escape

# Characters XML cannot hold (control characters except tab, newline, return)
_BAD_XML_CHARS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


class XlsxError(Exception):
    """The file is missing, locked, or not a valid .xlsx file."""


# ============================== WRITING ==============================

def _column_letter(index):
    """0 -> 'A', 1 -> 'B', 26 -> 'AA'"""
    letters = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def write_rows(path, rows, widths=None, sheet_name="Users"):
    """Save a list of rows (each a list of text values) as an .xlsx file.
    The first row is treated as a header (bold, and frozen at the top)."""
    column_count = max(len(row) for row in rows)
    widths = widths or [20] * column_count

    sheet_rows = []
    for row_number, row in enumerate(rows, start=1):
        style = 1 if row_number == 1 else 2            # 1 = bold header, 2 = plain text
        cells = []
        for col_number, value in enumerate(row):
            text = _BAD_XML_CHARS.sub("", str(value))
            if text == "":
                continue
            cells.append(
                f'<c r="{_column_letter(col_number)}{row_number}" s="{style}" t="inlineStr">'
                f'<is><t xml:space="preserve">{escape(text)}</t></is></c>')
        sheet_rows.append(f'<row r="{row_number}">{"".join(cells)}</row>')

    columns = "".join(
        f'<col min="{i}" max="{i}" width="{w}" customWidth="1" style="2"/>'
        for i, w in enumerate(widths, start=1))

    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{_MAIN}">'
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        '</sheetView></sheetViews>'
        f'<cols>{columns}</cols>'
        f'<sheetData>{"".join(sheet_rows)}</sheetData>'
        '</worksheet>')

    parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '</Types>'),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{_REL}/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>'),
        "xl/workbook.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<workbook xmlns="{_MAIN}" xmlns:r="{_REL}">'
            f'<sheets><sheet name="{escape(sheet_name)}" sheetId="1" r:id="rId1"/></sheets></workbook>'),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{_REL}/worksheet" Target="worksheets/sheet1.xml"/>'
            f'<Relationship Id="rId2" Type="{_REL}/styles" Target="styles.xml"/>'
            '</Relationships>'),
        # Style 0 = normal, 1 = bold header, 2 = "Text" format (so Excel never
        # turns 0917... into 917... or strips leading zeros from a password).
        "xl/styles.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<styleSheet xmlns="{_MAIN}">'
            '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
            '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="3">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="49" fontId="1" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1"/>'
            '<xf numFmtId="49" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
            '</cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
            '</styleSheet>'),
        "xl/worksheets/sheet1.xml": sheet,
    }

    # Write to a temporary file first, then swap it in. If something goes wrong
    # half-way, the old file is untouched.
    temp_path = path + ".tmp"
    try:
        with zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED) as z:
            for name, content in parts.items():
                z.writestr(name, content)
        os.replace(temp_path, path)
    except OSError as problem:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise XlsxError(f"Could not save {os.path.basename(path)} ({problem.strerror or problem})") from problem


# ============================== READING ==============================

def _name(element):
    """Tag name without the XML namespace: '{...}row' -> 'row'"""
    return element.tag.rsplit("}", 1)[-1]


def _all_text(element):
    """Join every <t> text piece inside an element (handles rich text)."""
    return "".join(t.text or "" for t in element.iter() if _name(t) == "t")


def _column_index(cell_ref):
    """'C7' -> 2,  'AB3' -> 27"""
    index = 0
    for char in cell_ref:
        if not char.isalpha():
            break
        index = index * 26 + (ord(char.upper()) - 64)
    return index - 1


def _plain_number(text):
    """Excel stores numbers like 9171234567 as '9171234567' or '9.171234567E9'.
    Turn them back into the digits the person typed."""
    try:
        number = float(text)
    except ValueError:
        return text
    if number.is_integer() and abs(number) < 1e15:
        return str(int(number))
    return text


def _find_first_sheet(z):
    """Return the zip path of the first worksheet in the workbook."""
    names = z.namelist()
    try:
        workbook = ElementTree.fromstring(z.read("xl/workbook.xml"))
        rels = ElementTree.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        targets = {r.get("Id"): r.get("Target") for r in rels}
        for element in workbook.iter():
            if _name(element) == "sheet":
                target = targets.get(element.get(f"{{{_REL}}}id"))
                if target:
                    path = target.lstrip("/") if target.startswith("/") else "xl/" + target
                    if path in names:
                        return path
    except (KeyError, ElementTree.ParseError):
        pass
    sheets = sorted(n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
    if not sheets:
        raise XlsxError("No worksheet found in the Excel file")
    return sheets[0]


def read_rows(path):
    """Read the first sheet of an .xlsx file. Returns a list of rows, each a
    list of text values. Works with files saved by Excel, LibreOffice and Google Sheets."""
    try:
        with zipfile.ZipFile(path) as z:
            shared = []
            if "xl/sharedStrings.xml" in z.namelist():
                root = ElementTree.fromstring(z.read("xl/sharedStrings.xml"))
                shared = [_all_text(si) for si in root if _name(si) == "si"]
            sheet = ElementTree.fromstring(z.read(_find_first_sheet(z)))
    except FileNotFoundError:
        raise
    except (zipfile.BadZipFile, ElementTree.ParseError, KeyError) as problem:
        raise XlsxError(f"{os.path.basename(path)} is not a valid Excel (.xlsx) file") from problem
    except OSError as problem:
        raise XlsxError(f"Could not open {os.path.basename(path)} ({problem.strerror or problem})") from problem

    rows = []
    for row in sheet.iter():
        if _name(row) != "row":
            continue
        values = {}
        next_col = 0
        for cell in row:
            if _name(cell) != "c":
                continue
            col = _column_index(cell.get("r", "")) if cell.get("r") else next_col
            next_col = col + 1
            kind = cell.get("t", "n")
            value_el = next((c for c in cell if _name(c) == "v"), None)
            raw = value_el.text if value_el is not None and value_el.text else ""

            if kind == "s":
                text = shared[int(raw)] if raw.isdigit() and int(raw) < len(shared) else ""
            elif kind == "inlineStr":
                inline = next((c for c in cell if _name(c) == "is"), None)
                text = _all_text(inline) if inline is not None else ""
            elif kind == "b":
                text = "TRUE" if raw == "1" else "FALSE"
            elif kind == "e":
                text = ""
            elif kind == "str":
                text = raw
            else:
                text = _plain_number(raw) if raw else ""
            values[col] = text

        width = max(values) + 1 if values else 0
        rows.append([values.get(i, "") for i in range(width)])
    return rows
