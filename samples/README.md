# Real Sample Files Checklist (Local Only)

Drop **2–3 real files of each format** from PSA Drive into this folder, then run:

```powershell
python samples\inspect_samples.py
```

*(Make sure `samples/` is in your `.gitignore` so real/internal data is never committed to Git.)*

---

## What to Collect From PSA Drive

### `.csv` (2–3 files)
- [ ] One simple flat CSV (1 header row, numeric columns)
- [ ] One messy CSV (commas inside numbers like `"1,234.50"`, quotes, blank rows, or non-comma delimiter)

### `.xlsx` (2–3 files)
- [ ] One simple single-sheet table
- [ ] One real PSA formatted workbook (multi-sheet, title banner above headers, merged cells, or totals/footnotes at the bottom)

### `.px` (2–3 files)
- [ ] One small 2-dimension table (e.g., Province × Year)
- [ ] One multi-dimensional cube (3+ dimensions, e.g., Province × Sector × Commodity × Year)
- [ ] *(If available)* One file containing missing values (`".."`, `"."`, `"-"`) or special characters (`ñ`, `₱`, etc.)

---

## Notes to Record From the Inspector Output

For each format, note these before writing `datasets.py`:

| Format | Check |
|---|---|
| **`.csv`** | Encoding, delimiter, header row number, missing-value symbols |
| **`.xlsx`** | Which sheet holds the data, merged header count, title rows before data, footnote/total rows after data |
| **`.px`** | `CHARSET` / encoding, `STUB` + `HEADING` dimensions, whether `DATA` token count matches expected product, missing-value markers |
