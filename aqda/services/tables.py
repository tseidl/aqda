"""Read spreadsheets (.csv, .tsv, .xlsx) as a header row plus data rows of strings.

Used by the table import, which turns each row into a document: one column holds the
text to code, the others can become document variables.
"""

import csv
import io
import re
import zipfile
from collections import Counter
from datetime import date, datetime, time

TABLE_EXTENSIONS = {".csv", ".tsv", ".xlsx"}
# The upload limit applies to the compressed .xlsx; the XML inside may be much larger.
MAX_XLSX_XML_BYTES = 200 * 1024 * 1024
# Python's CSV reader refuses cells above 131,072 characters by default; a whole interview
# or report in one cell is longer. No cell can exceed the upload limit.
csv.field_size_limit(50 * 1024 * 1024)
# The largest table that is read, in cells (rows times columns). A small file can describe
# a huge, nearly empty sheet (one stray cell far to the right or far down), and a table is
# held in memory whole.
MAX_TABLE_CELLS = 20_000_000
# The cells of a sheet that are looked at, empty ones included, before giving up.
MAX_SCANNED_CELLS = 100_000_000
TOO_LARGE_MESSAGE = (
    "The table is too large to import: its rows times its columns come to more than "
    f"{MAX_TABLE_CELLS // 1_000_000} million cells. If most of them are empty, a stray entry "
    "far to the right or far below the data makes the sheet that large; remove it, or "
    "copy the data into a new sheet."
)
# Rows used to suggest which column holds the text.
SUGGESTION_SAMPLE_ROWS = 200


def table_extension(filename: str) -> str | None:
    """Return the table extension of a filename (e.g. '.csv'), or None for other files."""
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return ext if ext in TABLE_EXTENSIONS else None


def _cell_text(value) -> str:
    """Render a spreadsheet cell as text: integers without '.0', dates without midnight."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == time(0) else value.isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    return str(value).replace("\r\n", "\n").replace("\r", "\n").strip()


def _clean_headers(raw: list[str]) -> list[str]:
    """Name empty header cells 'Column N' and make repeated names unique ('name (2)')."""
    headers: list[str] = []
    for i, name in enumerate(raw, start=1):
        base = name.strip() or f"Column {i}"
        candidate, n = base, 2
        while candidate in headers:
            candidate, n = f"{base} ({n})", n + 1
        headers.append(candidate)
    return headers


def _shape(rows: list[list[str]]) -> tuple[list[str], list[list[str]]]:
    """Split off the header row and give every row below it exactly one cell per column."""
    # Empty rows above the header are not the header.
    first = next((i for i, row in enumerate(rows) if any(cell for cell in row)), len(rows))
    rows = rows[first:]
    # Trailing empty columns (common in Excel exports) are dropped.
    width = max((len(r) for r in rows), default=0)
    while width and all(len(r) < width or not r[width - 1] for r in rows):
        width -= 1
    if not rows or width == 0:
        raise ValueError("The table is empty.")
    if len(rows) * width > MAX_TABLE_CELLS:
        # Every row is filled up to the widest one below.
        raise ValueError(TOO_LARGE_MESSAGE)
    headers = _clean_headers((rows[0] + [""] * width)[:width])
    return headers, [(r + [""] * width)[:width] for r in rows[1:]]


def suggest_skip_rows(body: list[list[str]]) -> int:
    """Rows below the header that hold no responses: 2 for a Qualtrics export, else 0.

    Qualtrics puts the question wording in the second row and import IDs such as
    {"ImportId":"QID1"} in the third.
    """
    if len(body) >= 2 and any(cell.startswith('{"ImportId"') for cell in body[1]):
        return 2
    return 0


def _read_delimited(text: str, ext: str) -> list[list[str]]:
    """Parse CSV/TSV text; for .csv the delimiter (comma, semicolon, or tab) is detected."""
    delimiter = "\t"
    if ext == ".csv":
        try:
            delimiter = csv.Sniffer().sniff(text[:20000], delimiters=",;\t").delimiter
        except csv.Error:
            delimiter = ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    raw = _rows_within_limit(reader)
    if delimiter == "\t" and _quotation_marks_swallowed_rows(text, raw):
        # In such a file quotation marks are ordinary characters and every line is a row.
        reader = csv.reader(
            io.StringIO(text, newline=""), delimiter=delimiter, quoting=csv.QUOTE_NONE
        )
        raw = _rows_within_limit(reader)
    return [[_cell_text(cell) for cell in row] for row in raw]


# Collect the rows of a reader, giving up on a table with more cells than are read.
def _rows_within_limit(reader) -> list[list[str]]:
    rows, cells = [], 0
    for row in reader:
        cells += len(row)
        if cells > MAX_TABLE_CELLS:
            raise ValueError(TOO_LARGE_MESSAGE)
        rows.append(row)
    return rows


# The lines of a file that one parsed row was read from, each as its number of cells. Empty
# lines are left out: they are no row in either reading (the end of a file that a stray
# quotation mark swallowed, or a blank line inside a real cell).
def _line_widths(row: list[str]) -> list[int]:
    lines = re.split(r"\r\n|\n|\r", "\t".join(row))
    return [line.count("\t") + 1 for line in lines if line]


# Whether the text ends inside a quoted cell: a line added after it does not come out as a
# row of its own.
def _ends_inside_quotation_marks(text: str) -> bool:
    mark = "end-of-table-7f3a"
    reader = csv.reader(io.StringIO(f"{text}\n{mark}\n", newline=""), delimiter="\t")
    last: list[str] = []
    for row in reader:
        last = row or last
    return last != [mark]


def _quotation_marks_swallowed_rows(text: str, rows: list[list[str]]) -> bool:
    """Whether a tab-separated file was written without quoting, told from how it parsed.

    Tab-separated files often come without any quoting. A cell that merely begins with a
    quotation mark then swallows what follows, tabs and line ends included, up to the next
    quotation mark or the end of the file: whole rows vanish into one cell. A file with
    proper quoting can hold such a cell too (an answer pasted with a tab and a line break),
    so the cell alone does not tell. The signs, in this order:

    1. No cell holds both a tab and a line end: nothing was swallowed.
    2. The file ends inside a quoted cell. Proper quoting closes every cell it opens, so a
       quotation mark was taken for one that was none: unquoted.
    3. Some other cell holds a line end and no tab. Stray marks do not produce that (rows
       are joined across tabs); it is a real multi-line cell, so the file is quoted.
    4. Otherwise, what the cell is made of: where rows were swallowed, every line inside
       it is a complete row, with as many cells as the table's ordinary rows; the lines of
       a real cell are pieces of one cell and break that pattern.

    What stays open: a real cell whose lines happen to be shaped like full rows (a pasted
    dialogue with a tab after each speaker, in a table of matching width) is read as rows
    unless the file shows proper quoting elsewhere (3); and rows swallowed between two
    stray marks in a table whose lines differ in length stay in one cell.
    """
    def swallowed(row: list[str]) -> bool:
        return any("\t" in cell and ("\n" in cell or "\r" in cell) for cell in row)

    suspects = [row for row in rows if swallowed(row)]
    if not suspects:
        return False
    if _ends_inside_quotation_marks(text):
        return True
    ordinary = [row for row in rows if row and not swallowed(row)]
    if any("\n" in cell or "\r" in cell for row in ordinary for cell in row):
        return False
    # The usual number of cells, from the rows about which there is no doubt; if every row
    # is in doubt, from the first line (the header).
    widths = Counter(len(row) for row in ordinary)
    if widths:
        usual = widths.most_common(1)[0][0]
    else:
        first = next((line for line in re.split(r"\r\n|\n|\r", text) if line), "")
        usual = first.count("\t") + 1
    return any(all(width == usual for width in _line_widths(row)) for row in suspects)


def xlsx_sheet_names(content: bytes) -> list[str]:
    """List the names of an .xlsx file's table sheets (chart sheets hold no rows)."""
    workbook = _open_workbook(content)
    try:
        return [sheet.title for sheet in workbook.worksheets]
    finally:
        workbook.close()


def _open_workbook(content: bytes):
    """Open an .xlsx read-only, refusing archives that would expand beyond the limit."""
    from openpyxl import load_workbook

    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if sum(info.file_size for info in archive.infolist()) > MAX_XLSX_XML_BYTES:
                raise ValueError("The spreadsheet is too large to import.")
    except zipfile.BadZipFile:
        raise ValueError("This is not a readable .xlsx file.")
    return load_workbook(io.BytesIO(content), read_only=True, data_only=True)


def _read_xlsx(content: bytes, sheet: str | None) -> list[list[str]]:
    """Read one worksheet (the first if none is named) as rows of cell text."""
    workbook = _open_workbook(content)
    try:
        tables = {ws.title: ws for ws in workbook.worksheets}
        if not tables:
            raise ValueError("The spreadsheet has no sheet with a table.")
        if sheet is not None and sheet not in tables:
            raise ValueError(f"The spreadsheet has no sheet named “{sheet}”.")
        ws = tables[sheet] if sheet is not None else workbook.worksheets[0]
        rows: list[list[str]] = []
        scanned = kept = 0
        for values in ws.iter_rows(values_only=True):
            scanned += len(values)
            # Trailing empty cells are dropped at once, so that a sheet declared much
            # wider than its data is not held in memory, and _shape can trim unused columns.
            last = len(values)
            while last and values[last - 1] in (None, ""):
                last -= 1
            row = [_cell_text(v) for v in values[:last]]
            while row and not row[-1]:
                row.pop()
            kept += len(row)
            if kept > MAX_TABLE_CELLS or scanned > MAX_SCANNED_CELLS:
                raise ValueError(TOO_LARGE_MESSAGE)
            rows.append(row)
    finally:
        workbook.close()
    # Empty rows after the last one with data are no rows of the table.
    while rows and not rows[-1]:
        rows.pop()
    return rows


def read_table(
    filename: str, content: bytes, decode_text, sheet: str | None = None,
    skip_rows: int | None = 0,
) -> tuple[list[str], list[list[str]], int]:
    """Return (column names, data rows, rows skipped) of a .csv, .tsv, or .xlsx upload.

    ``skip_rows`` rows directly below the header are left out (None: as suggested by
    ``suggest_skip_rows``); blank rows are dropped. ``decode_text`` turns CSV bytes into text
    (the document import's encoding detection). Raises ValueError with a researcher-facing
    message when the table cannot be used.
    """
    ext = table_extension(filename)
    if ext is None:
        raise ValueError("Choose a .csv, .tsv, or .xlsx file.")
    rows = _read_xlsx(content, sheet) if ext == ".xlsx" else _read_delimited(decode_text(content), ext)
    headers, body = _shape(rows)
    if skip_rows is None:
        skip_rows = suggest_skip_rows(body)
    data = [r for r in body[max(skip_rows, 0):] if any(cell for cell in r)]
    if not data:
        if skip_rows:
            raise ValueError(f"No rows are left after skipping {skip_rows} below the header.")
        raise ValueError("The table has a header row but no data rows.")
    return headers, data, skip_rows


def suggest_text_column(headers: list[str], rows: list[list[str]]) -> str:
    """Suggest the column with the longest entries on average as the text to code."""
    sample = rows[:SUGGESTION_SAMPLE_ROWS]
    lengths = [sum(len(r[i]) for r in sample) for i in range(len(headers))]
    return headers[max(range(len(headers)), key=lambda i: lengths[i])]
