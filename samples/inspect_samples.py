"""
Inspect real .csv, .xlsx, and .px sample files before writing datasets.py.

Uses only Python's standard library (Python 3.7+).

Usage:
    python samples/inspect_samples.py
    python samples/inspect_samples.py path/to/other_folder
"""

import csv
import io
import os
import re
import sys
import zipfile
from xml.etree import ElementTree

MISSING_CSV_TOKENS = {"", "-", "--", ".", "..", "...", "n/a", "na", "null", "none"}
MISSING_PX_TOKENS = {".", "..", "...", "-", "....", '"."', '".."', '"..."', '"-"', '""'}
SUPPORTED = (".csv", ".xlsx", ".px")
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def read_text_with_encoding(path, prefer_px_charset=False):
    with open(path, "rb") as f:
        raw = f.read()

    candidates = []
    if prefer_px_charset:
        head = raw[:4096].decode("latin-1", errors="ignore")
        m_cp = re.search(r'CODEPAGE\s*=\s*"([^"]+)"', head, re.IGNORECASE)
        m_cs = re.search(r'CHARSET\s*=\s*"([^"]+)"', head, re.IGNORECASE)
        if m_cp:
            candidates.append(m_cp.group(1).strip())
        if m_cs and m_cs.group(1).strip().upper() == "ANSI":
            candidates.append("cp1252")

    candidates.extend(["utf-8-sig", "cp1252", "latin-1"])
    tried = set()
    for enc in candidates:
        key = enc.lower()
        if key in tried:
            continue
        tried.add(key)
        try:
            return raw.decode(enc), enc
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("latin-1", errors="replace"), "latin-1 (fallback)"


def shorten(text, width=28):
    text = str(text).replace("\r", " ").replace("\n", " ").strip()
    return text if len(text) <= width else text[: width - 3] + "..."


def print_preview_rows(rows, max_rows=5, max_cols=8):
    for idx, row in enumerate(rows[:max_rows], start=1):
        shown = [shorten(c) for c in row[:max_cols]]
        suffix = " ..." if len(row) > max_cols else ""
        print(f"    Row {idx}: {shown}{suffix}")


# -------------------- CSV --------------------

def inspect_csv(path):
    text, encoding = read_text_with_encoding(path)
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","

    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    non_empty = [r for r in rows if any(c.strip() for c in r)]
    col_counts = sorted({len(r) for r in non_empty})

    missing_seen = {}
    for row in non_empty[1:]:
        for cell in row:
            tok = cell.strip().lower()
            if tok in MISSING_CSV_TOKENS:
                label = "<blank>" if tok == "" else tok
                missing_seen[label] = missing_seen.get(label, 0) + 1

    delim_label = {"\t": "\\t", ",": ",", ";": ";", "|": "|"}.get(delimiter, repr(delimiter))
    print(f"  Format:       CSV")
    print(f"  Encoding:     {encoding}")
    print(f"  Delimiter:    '{delim_label}'")
    print(f"  Rows:         {len(non_empty)} non-empty ({len(rows)} total)")
    print(f"  Col counts:   {col_counts}")
    if missing_seen:
        top = ", ".join(f"{k}: {v}" for k, v in sorted(missing_seen.items()))
        print(f"  Missing-like: {top}")
    print("  Preview:")
    print_preview_rows(non_empty, max_rows=5)


# -------------------- XLSX --------------------

def _xml_local(tag):
    return tag.rsplit("}", 1)[-1]


def _all_t(el):
    return "".join(t.text or "" for t in el.iter() if _xml_local(t.tag) == "t")


def _col_index(ref):
    idx = 0
    for ch in ref:
        if not ch.isalpha():
            break
        idx = idx * 26 + (ord(ch.upper()) - 64)
    return idx - 1


def _xlsx_sheets(zf):
    names = set(zf.namelist())
    sheets = []
    try:
        wb = ElementTree.fromstring(zf.read("xl/workbook.xml"))
        rels = ElementTree.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        targets = {r.get("Id"): r.get("Target") for r in rels}
        for el in wb.iter():
            if _xml_local(el.tag) == "sheet":
                title = el.get("name", "Sheet")
                target = targets.get(el.get(f"{{{_REL_NS}}}id"), "")
                if target.startswith("/"):
                    zp = target.lstrip("/")
                else:
                    zp = "xl/" + target.lstrip("./")
                if zp in names:
                    sheets.append((title, zp))
    except (KeyError, ElementTree.ParseError):
        pass

    if not sheets:
        for zp in sorted(n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)):
            sheets.append((os.path.basename(zp), zp))
    return sheets


def _read_sheet_preview(zf, sheet_path, shared):
    root = ElementTree.fromstring(zf.read(sheet_path))
    merged = 0
    row_count = 0
    max_col = 0
    preview = []

    for el in root.iter():
        local = _xml_local(el.tag)
        if local == "mergeCell":
            merged += 1
        elif local == "row":
            row_count += 1
            values = {}
            next_col = 0
            for cell in el:
                if _xml_local(cell.tag) != "c":
                    continue
                col = _col_index(cell.get("r", "")) if cell.get("r") else next_col
                next_col = col + 1
                max_col = max(max_col, col + 1)
                if len(preview) >= 6:
                    continue
                kind = cell.get("t", "n")
                v_el = next((c for c in cell if _xml_local(c.tag) == "v"), None)
                raw = v_el.text if v_el is not None and v_el.text else ""
                if kind == "s":
                    val = shared[int(raw)] if raw.isdigit() and int(raw) < len(shared) else ""
                elif kind == "inlineStr":
                    is_el = next((c for c in cell if _xml_local(c.tag) == "is"), None)
                    val = _all_t(is_el) if is_el is not None else ""
                else:
                    val = raw
                values[col] = val
            if len(preview) < 6:
                width = max(values) + 1 if values else 0
                preview.append([values.get(i, "") for i in range(width)])

    return row_count, max_col, merged, preview


def inspect_xlsx(path):
    with zipfile.ZipFile(path) as zf:
        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sroot = ElementTree.fromstring(zf.read("xl/sharedStrings.xml"))
            shared = [_all_t(si) for si in sroot if _xml_local(si.tag) == "si"]

        sheets = _xlsx_sheets(zf)
        print(f"  Format:       XLSX ({len(sheets)} sheet(s))")
        for title, zp in sheets:
            rows, cols, merged, preview = _read_sheet_preview(zf, zp, shared)
            print(f"  Sheet '{title}': ~{rows} rows, {cols} cols, {merged} merged cell(s)")
            print_preview_rows(preview, max_rows=6)


# -------------------- PX (PC-Axis) --------------------

def _px_quoted_list(block):
    return [m.replace('""', '"') for m in re.findall(r'"((?:[^"]|"")*)"', block)]


def _px_keyword(header, name):
    pattern = rf'(?im)^\s*{re.escape(name)}\s*=\s*(.*?);'
    m = re.search(pattern, header, re.DOTALL)
    return m.group(1).strip() if m else None


def _px_values_map(header):
    found = {}
    for m in re.finditer(r'(?im)^\s*VALUES\s*\(\s*"([^"]+)"\s*\)\s*=\s*(.*?);', header, re.DOTALL):
        dim = m.group(1).strip()
        found[dim] = _px_quoted_list(m.group(2))
    return found


def _px_first_text(header, name):
    raw = _px_keyword(header, name)
    if not raw:
        return None
    items = _px_quoted_list(raw)
    return " ".join(items) if items else raw


def inspect_px(path):
    text, encoding = read_text_with_encoding(path, prefer_px_charset=True)
    m_data = re.search(r"(?im)^\s*DATA\s*=", text)
    header = text[: m_data.start()] if m_data else text
    data_section = text[m_data.end() :] if m_data else ""
    if ";" in data_section:
        data_section = data_section.split(";", 1)[0]

    stub_raw = _px_keyword(header, "STUB") or ""
    heading_raw = _px_keyword(header, "HEADING") or ""
    stub = _px_quoted_list(stub_raw)
    heading = _px_quoted_list(heading_raw)
    values_map = _px_values_map(header)

    dims = stub + heading
    expected = 1 if dims else 0
    dim_summary = []
    for dim in dims:
        vals = values_map.get(dim, [])
        dim_summary.append(f"{dim} ({len(vals)})")
        expected *= len(vals)

    tokens = data_section.split()
    missing_seen = {}
    for tok in tokens:
        if tok in MISSING_PX_TOKENS:
            missing_seen[tok] = missing_seen.get(tok, 0) + 1

    print(f"  Format:       PX (PC-Axis)")
    print(f"  Encoding:     {encoding}")
    print(f"  CHARSET/CP:   {_px_first_text(header, 'CHARSET') or '—'} / {_px_first_text(header, 'CODEPAGE') or '—'}")
    print(f"  TITLE:        {shorten(_px_first_text(header, 'TITLE') or '—', 90)}")
    print(f"  UNIT:         {_px_first_text(header, 'UNIT') or '—'}")
    print(f"  DECIMALS:     {_px_first_text(header, 'DECIMALS') or '—'}")
    print(f"  SOURCE:       {_px_first_text(header, 'SOURCE') or '—'}")
    print(f"  STUB:         {stub}")
    print(f"  HEADING:      {heading}")
    print(f"  Dimensions:   {', '.join(dim_summary) or '—'}")
    print(f"  DATA tokens:  {len(tokens)} found vs {expected} expected")
    if expected and len(tokens) != expected:
        print("  WARNING:      DATA count does not match dimension product (check multiline values or R-list format).")
    if missing_seen:
        top = ", ".join(f"{k}: {v}" for k, v in sorted(missing_seen.items()))
        print(f"  Missing vals: {top}")
    if tokens:
        print(f"  First values: {tokens[:10]}")


# -------------------- Main --------------------

def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__))
    if not os.path.isdir(folder):
        print(f"Folder not found: {folder}")
        raise SystemExit(1)

    files = sorted(
        os.path.join(folder, name)
        for name in os.listdir(folder)
        if name.lower().endswith(SUPPORTED) and os.path.isfile(os.path.join(folder, name))
    )

    if not files:
        print(f"No .csv, .xlsx, or .px files found in: {folder}")
        print("Drop real sample files from PSA Drive into this folder and run again.")
        return

    print(f"Scanning {len(files)} file(s) in {folder}\n")
    for path in files:
        name = os.path.basename(path)
        size_kb = os.path.getsize(path) / 1024.0
        print(f"=== {name} ({size_kb:.1f} KB) ===")
        ext = os.path.splitext(name)[1].lower()
        try:
            if ext == ".csv":
                inspect_csv(path)
            elif ext == ".xlsx":
                inspect_xlsx(path)
            elif ext == ".px":
                inspect_px(path)
        except Exception as exc:
            print(f"  ERROR:        {type(exc).__name__}: {exc}")
        print()


if __name__ == "__main__":
    main()
