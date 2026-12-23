"""
Parse PSA data files (.csv, .xlsx, .px) into one normalized JSON format
for CLDHIS charts and tables.

Uses only Python's standard library (zero external dependencies).

Normalized return format:
{
    "title": str,
    "format": "csv" | "xlsx" | "px",
    "meta": {
        "unit": str,
        "source": str,
        "decimals": int | None,
        "notes": str,
        "sheets": [str, ...],        # XLSX only
        "selectedSheet": str,        # XLSX only
        "encoding": str,
        "rowCount": int,             # total parsed rows before browser cap
        "truncated": bool,
        "defaultChart": "bar" | "line" | "table",
        "layout": "long" | "wide",
    },
    "columns": [
        {"key": str, "label": str, "type": "dimension" | "date" | "number"},
        ...
    ],
    "rows": [
        {key: value, ...},
        ...
    ],
}
"""

import csv
import html
import io
import os
import re
import zipfile
from xml.etree import ElementTree

SUPPORTED_EXTENSIONS = (".csv", ".xlsx", ".px")
MAX_ROWS_DEFAULT = 5000

MISSING_TOKENS = {
    "", "-", "--", "---", ".", "..", "...", "....", ":", "n/a", "na", "null", "none"
}
PX_MISSING_TOKENS = {
    ".", "..", "...", "....", "-", ":", ""
}
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_FOOTNOTE_START_RE = re.compile(
    r"^(definition|note|notes|source|sources|legend|footnote|metadata|disclaimer|symbol|symbols)\s*:",
    re.IGNORECASE,
)


class DatasetError(Exception):
    """Raised when a file cannot be parsed into a usable dataset."""


# ---------- Text, HTML & Number Helpers ----------

def _strip_html(text):
    text = _HTML_TAG_RE.sub(" ", str(text or ""))
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _clean_label(text):
    """Trim whitespace and normalise line breaks while preserving readable text."""
    return re.sub(r"\s+", " ", str(text or "").replace("\r", " ").replace("\n", " ")).strip()


def _strip_indent_dots(text):
    """'..Surface water' -> 'Surface water' (PSA OpenSTAT hierarchy indentation)."""
    cleaned = _clean_label(text)
    stripped = re.sub(r"^\.+", "", cleaned).strip()
    return stripped if stripped else cleaned


def _slug_key(text, used):
    base = re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_") or "col"
    key = base
    n = 2
    while key in used:
        key = f"{base}_{n}"
        n += 1
    used.add(key)
    return key


def _parse_number(raw):
    """Return float if raw looks like a number, None if missing, or raise ValueError."""
    text = str(raw if raw is not None else "").strip()
    # Unwrap surrounding quotes from PX values like "." or "12.5"
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1].strip()
    if text.lower() in MISSING_TOKENS:
        return None
    # Remove thousands separators (e.g. "1,234.56") and trailing spaces
    compact = text.replace(",", "").replace(" ", "")
    if re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", compact):
        return float(compact)
    raise ValueError(f"Not a number: {raw!r}")


def _try_number(raw):
    try:
        return True, _parse_number(raw)
    except ValueError:
        return False, raw


def _read_text(path, prefer_px_charset=False):
    with open(path, "rb") as f:
        raw = f.read()

    candidates = []
    if prefer_px_charset:
        head = raw[:8192].decode("latin-1", errors="ignore")
        m_cp = re.search(r'CODEPAGE\s*=\s*"([^"]+)"', head, re.IGNORECASE)
        m_cs = re.search(r'CHARSET\s*=\s*"([^"]+)"', head, re.IGNORECASE)
        if m_cp:
            candidates.append(m_cp.group(1).strip())
        if m_cs and m_cs.group(1).strip().upper() == "ANSI":
            candidates.append("cp1252")

    candidates.extend(["utf-8-sig", "cp1252", "latin-1"])
    tried = set()
    for enc in candidates:
        low = enc.lower()
        if low in tried:
            continue
        tried.add(low)
        try:
            return raw.decode(enc), enc
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("latin-1", errors="replace"), "latin-1"


def _infer_col_type(label, values):
    low = label.lower()
    non_empty = [v for v in values if v is not None and str(v).strip() != ""]
    if not non_empty:
        return "dimension"

    # Year / Period columns stay date/dimension rather than numeric measures
    if any(tok in low for tok in ("year", "period", "quarter", "month", "date")):
        return "date"

    num_hits = 0
    for v in non_empty:
        ok, num = _try_number(v)
        if ok and num is not None:
            num_hits += 1
        elif ok and num is None:
            continue
        else:
            break
    else:
        if num_hits > 0:
            return "number"
        # All values were missing symbols (e.g. "."): treat as numeric measure column
        return "number"

    return "dimension"


def _pick_default_chart(columns, row_count):
    has_num = any(c["type"] == "number" for c in columns)
    if not has_num or row_count == 0:
        return "table"
    has_date = any(c["type"] == "date" for c in columns)
    return "line" if has_date else "bar"


def _is_footnote_row(row):
    non_empty = [c for c in row if _clean_label(c)]
    if not non_empty:
        return False
    first_plain = _strip_html(non_empty[0])
    if len(non_empty) == 1:
        if "<strong" in non_empty[0].lower() or "<b" in non_empty[0].lower():
            return True
        if _FOOTNOTE_START_RE.match(first_plain):
            return True
        if len(first_plain) > 60:
            return True
    elif _FOOTNOTE_START_RE.match(first_plain):
        return True
    return False


def _detect_header_row(rows):
    """Find the most likely table header row, skipping 1-column title banners."""
    max_width = max((len(r) for r in rows[:20]), default=0)
    if max_width == 0:
        return 0, []

    best_idx = 0
    for idx, row in enumerate(rows[:20]):
        non_empty = [i for i, c in enumerate(row) if _clean_label(c)]
        if len(non_empty) >= 2:
            # Classic CSV header: multiple populated cells
            best_idx = idx
            break
        if len(non_empty) == 1 and idx + 1 < len(rows):
            nxt = rows[idx + 1]
            nxt_non_empty = [c for c in nxt if _clean_label(c)]
            # XLSX OpenSTAT pattern: Row 1 is title, Row 2 has blank stub headers + measure header
            if non_empty[0] > 0 and len(nxt_non_empty) >= 2:
                best_idx = idx
                break
            if idx == 0 and len(nxt_non_empty) >= 2:
                continue
    return best_idx, rows[best_idx]


def _normalize_tabular(raw_rows, title, fmt, encoding, notes="", extra_meta=None, max_rows=MAX_ROWS_DEFAULT):
    # Trim leading completely blank rows
    while raw_rows and not any(_clean_label(c) for c in raw_rows[0]):
        raw_rows.pop(0)
    if not raw_rows:
        raise DatasetError("The file contains no readable data rows.")

    header_idx, _ = _detect_header_row(raw_rows)
    title_lines = []
    for r in raw_rows[:header_idx]:
        joined = " ".join(_strip_html(c) for c in r if _clean_label(c)).strip()
        if joined:
            title_lines.append(joined)
    if not title and title_lines:
        title = title_lines[0]

    header_row = list(raw_rows[header_idx])
    data_section = raw_rows[header_idx + 1:]

    # Collect body rows until footnote block starts
    body_rows = []
    footnote_lines = []
    in_notes = False
    for r in data_section:
        if not any(_clean_label(c) for c in r):
            if body_rows:
                # Blank line after data often precedes footnotes
                continue
            continue
        if in_notes or _is_footnote_row(r):
            in_notes = True
            line = " ".join(_strip_html(c) for c in r if _clean_label(c)).strip()
            if line:
                footnote_lines.append(line)
            continue
        body_rows.append(r)

    if not body_rows:
        raise DatasetError("No data rows were found below the header.")

    width = max(len(header_row), max(len(r) for r in body_rows))
    used_keys = set()
    columns = []
    raw_col_values = [[] for _ in range(width)]
    for r in body_rows:
        for i in range(width):
            raw_col_values[i].append(r[i] if i < len(r) else "")

    for i in range(width):
        raw_label = _strip_html(header_row[i]) if i < len(header_row) else ""
        label = raw_label or f"Column {i + 1}"
        col_type = _infer_col_type(label, raw_col_values[i])
        # If header was blank and column looks like 4-digit years, label it sensibly
        if not raw_label:
            sample_vals = [_clean_label(v) for v in raw_col_values[i] if _clean_label(v)]
            if sample_vals and all(re.fullmatch(r"\d{4}", v) for v in sample_vals[:20]):
                label = "Year"
                col_type = "date"
        columns.append({"key": _slug_key(label, used_keys), "label": label, "type": col_type})

    total_rows = len(body_rows)
    truncated = total_rows > max_rows
    rows_out = []
    for r in body_rows[:max_rows]:
        obj = {}
        for i, col in enumerate(columns):
            raw_val = r[i] if i < len(r) else ""
            if col["type"] == "number":
                ok, num = _try_number(raw_val)
                obj[col["key"]] = num if ok else None
            else:
                obj[col["key"]] = _strip_indent_dots(raw_val)
        rows_out.append(obj)

    combined_notes = "\n".join(x for x in (notes, "\n".join(footnote_lines)) if x).strip()
    meta = {
        "unit": "",
        "source": "",
        "decimals": None,
        "notes": combined_notes,
        "encoding": encoding,
        "rowCount": total_rows,
        "truncated": truncated,
        "defaultChart": _pick_default_chart(columns, len(rows_out)),
        "layout": "wide",
    }
    if extra_meta:
        meta.update(extra_meta)

    return {
        "title": title,
        "format": fmt,
        "meta": meta,
        "columns": columns,
        "rows": rows_out,
    }


# ---------- CSV ----------

def parse_csv(path, original_name="", max_rows=MAX_ROWS_DEFAULT):
    text, encoding = _read_text(path)
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ";" if sample.count(";") > sample.count(",") else ","

    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    default_title = os.path.splitext(os.path.basename(original_name or path))[0]
    return _normalize_tabular(
        rows,
        title="",
        fmt="csv",
        encoding=encoding,
        extra_meta={"delimiter": delimiter},
        max_rows=max_rows,
    ) | {"title": _pick_title(rows, default_title)}


def _pick_title(rows, fallback):
    for r in rows:
        non_empty = [_strip_html(c) for c in r if _clean_label(c)]
        if non_empty:
            if len(non_empty) == 1:
                return non_empty[0]
            break
    return fallback


# ---------- XLSX (zero-dependency zipfile + ElementTree) ----------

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
                zp = target.lstrip("/") if target.startswith("/") else "xl/" + target.lstrip("./")
                if zp in names:
                    sheets.append((title, zp))
    except (KeyError, ElementTree.ParseError):
        pass
    if not sheets:
        for zp in sorted(n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)):
            sheets.append((os.path.basename(zp), zp))
    return sheets


def _read_xlsx_sheet(zf, sheet_path, shared):
    root = ElementTree.fromstring(zf.read(sheet_path))
    rows = []
    for el in root.iter():
        if _xml_local(el.tag) != "row":
            continue
        values = {}
        next_col = 0
        for cell in el:
            if _xml_local(cell.tag) != "c":
                continue
            col = _col_index(cell.get("r", "")) if cell.get("r") else next_col
            next_col = col + 1
            kind = cell.get("t", "n")
            v_el = next((c for c in cell if _xml_local(c.tag) == "v"), None)
            raw = v_el.text if v_el is not None and v_el.text is not None else ""
            if kind == "s":
                val = shared[int(raw)] if raw.isdigit() and int(raw) < len(shared) else ""
            elif kind == "inlineStr":
                is_el = next((c for c in cell if _xml_local(c.tag) == "is"), None)
                val = _all_t(is_el) if is_el is not None else ""
            elif kind == "b":
                val = "TRUE" if raw == "1" else "FALSE"
            else:
                val = raw
            values[col] = val
        width = max(values) + 1 if values else 0
        rows.append([values.get(i, "") for i in range(width)])
    return rows


def parse_xlsx(path, sheet=None, original_name="", max_rows=MAX_ROWS_DEFAULT):
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise DatasetError("Could not open the Excel (.xlsx) file.") from exc

    with zf:
        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sroot = ElementTree.fromstring(zf.read("xl/sharedStrings.xml"))
            shared = [_all_t(si) for si in sroot if _xml_local(si.tag) == "si"]

        sheets = _xlsx_sheets(zf)
        if not sheets:
            raise DatasetError("The Excel workbook has no worksheets.")

        sheet_names = [name for name, _ in sheets]
        selected_name, selected_path = sheets[0]
        if sheet:
            match = next((s for s in sheets if s[0].lower() == str(sheet).lower()), None)
            if match is None:
                raise DatasetError(f"Sheet '{sheet}' was not found in the workbook.")
            selected_name, selected_path = match

        rows = _read_xlsx_sheet(zf, selected_path, shared)
        default_title = os.path.splitext(os.path.basename(original_name or path))[0]
        result = _normalize_tabular(
            rows,
            title="",
            fmt="xlsx",
            encoding="xlsx",
            extra_meta={"sheets": sheet_names, "selectedSheet": selected_name},
            max_rows=max_rows,
        )
        result["title"] = _pick_title(rows, default_title)
        return result


# ---------- PX (PC-Axis) with quote-aware tokenizer ----------

def _scan_px_statements(text):
    """Split PC-Axis text into [(keyword_upper, param_or_None, value_str), ...]
    safely ignoring semicolons inside double-quoted strings."""
    statements = []
    n = len(text)
    i = 0
    while i < n:
        # Skip whitespace
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        # Read key up to '='
        eq = text.find("=", i)
        if eq == -1:
            break
        lhs = text[i:eq].strip()
        # Scan value up to unquoted ';'
        j = eq + 1
        in_quotes = False
        while j < n:
            ch = text[j]
            if ch == '"':
                if in_quotes and j + 1 < n and text[j + 1] == '"':
                    j += 2
                    continue
                in_quotes = not in_quotes
            elif ch == ";" and not in_quotes:
                break
            j += 1
        val = text[eq + 1:j].strip()
        i = j + 1

        m_param = re.fullmatch(r'([A-Za-z0-9_-]+)\s*\(\s*"((?:[^"]|"")*)"\s*\)', lhs)
        if m_param:
            key = m_param.group(1).upper()
            param = m_param.group(2).replace('""', '"')
        else:
            key = lhs.upper()
            param = None
        statements.append((key, param, val))
        if key == "DATA":
            break
    return statements


def _px_quoted_list(block):
    return [m.replace('""', '"') for m in re.findall(r'"((?:[^"]|"")*)"', block)]


def _px_text(block):
    items = _px_quoted_list(block)
    return _strip_html(" ".join(items) if items else block)


def _expand_px_data(data_block):
    """Tokenize PC-Axis DATA= block while keeping quoted tokens intact."""
    tokens = []
    i = 0
    n = len(data_block)
    while i < n:
        while i < n and data_block[i].isspace():
            i += 1
        if i >= n:
            break
        if data_block[i] == '"':
            j = i + 1
            while j < n:
                if data_block[j] == '"':
                    if j + 1 < n and data_block[j + 1] == '"':
                        j += 2
                        continue
                    break
                j += 1
            tokens.append(data_block[i:j + 1])
            i = j + 1
        else:
            j = i
            while j < n and not data_block[j].isspace():
                j += 1
            tokens.append(data_block[i:j])
            i = j
    return tokens


def _px_value(tok):
    text = tok.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1].strip()
    if text in PX_MISSING_TOKENS:
        return None
    ok, num = _try_number(text)
    return num if ok else None


def parse_px(path, original_name="", max_rows=MAX_ROWS_DEFAULT):
    text, encoding = _read_text(path, prefer_px_charset=True)
    stmts = _scan_px_statements(text)
    if not stmts:
        raise DatasetError("The PC-Axis (.px) file appears empty or malformed.")

    meta_map = {}
    values_map = {}
    data_block = ""
    for key, param, val in stmts:
        if key == "VALUES" and param is not None:
            values_map[param] = _px_quoted_list(val)
        elif key == "DATA":
            data_block = val
        elif param is None and key not in meta_map:
            meta_map[key] = val

    stub = _px_quoted_list(meta_map.get("STUB", ""))
    heading = _px_quoted_list(meta_map.get("HEADING", ""))
    dims = stub + heading
    if not dims:
        raise DatasetError("The .px file is missing STUB/HEADING dimensions.")

    dim_values = []
    expected = 1
    for dim in dims:
        vals = values_map.get(dim)
        if not vals:
            raise DatasetError(f"The .px file is missing VALUES for dimension '{dim}'.")
        dim_values.append([_strip_indent_dots(v) for v in vals])
        expected *= len(vals)

    tokens = _expand_px_data(data_block)
    if len(tokens) != expected:
        raise DatasetError(
            f"The .px DATA count ({len(tokens)}) does not match dimension product ({expected})."
        )

    decimals_raw = meta_map.get("DECIMALS", "").strip()
    decimals = int(decimals_raw) if decimals_raw.isdigit() else None
    unit = _px_text(meta_map.get("UNITS") or meta_map.get("UNIT") or "")
    source = _px_text(meta_map.get("SOURCE") or "")
    notes = _px_text(meta_map.get("NOTE") or "")
    default_title = os.path.splitext(os.path.basename(original_name or path))[0]
    title = _px_text(meta_map.get("TITLE") or "") or default_title

    used_keys = set()
    columns = []
    for dim in dims:
        col_type = "date" if any(t in dim.lower() for t in ("year", "period", "quarter", "month")) else "dimension"
        columns.append({"key": _slug_key(dim, used_keys), "label": dim, "type": col_type})
    value_key = _slug_key("value", used_keys)
    columns.append({"key": value_key, "label": unit or "Value", "type": "number"})

    # Convert flat row-major DATA array (STUB + HEADING order) into long rows
    dim_sizes = [len(v) for v in dim_values]
    truncated = expected > max_rows
    limit = min(expected, max_rows)
    rows_out = []
    for flat_idx in range(limit):
        rem = flat_idx
        coords = [0] * len(dim_sizes)
        for d in range(len(dim_sizes) - 1, -1, -1):
            coords[d] = rem % dim_sizes[d]
            rem //= dim_sizes[d]
        row = {columns[d]["key"]: dim_values[d][coords[d]] for d in range(len(dims))}
        row[value_key] = _px_value(tokens[flat_idx])
        rows_out.append(row)

    return {
        "title": title,
        "format": "px",
        "meta": {
            "unit": unit,
            "source": source,
            "decimals": decimals,
            "notes": notes,
            "encoding": encoding,
            "rowCount": expected,
            "truncated": truncated,
            "defaultChart": _pick_default_chart(columns, len(rows_out)),
            "layout": "long",
        },
        "columns": columns,
        "rows": rows_out,
    }


# ---------- Dispatcher ----------

def parse_file(path, original_name="", sheet=None, max_rows=MAX_ROWS_DEFAULT):
    ext = os.path.splitext(original_name or path)[1].lower()
    if ext == ".csv":
        return parse_csv(path, original_name=original_name, max_rows=max_rows)
    if ext == ".xlsx":
        return parse_xlsx(path, sheet=sheet, original_name=original_name, max_rows=max_rows)
    if ext == ".px":
        return parse_px(path, original_name=original_name, max_rows=max_rows)
    raise DatasetError(f"Unsupported format '{ext}'. Only .csv, .xlsx, and .px files can be visualized.")