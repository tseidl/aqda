"""Document management routes."""

import asyncio
import base64
import json
import re
import time
from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, UploadFile, File, Form
from pydantic import BaseModel

import aqda.db as db_module
from aqda.db import get_db, id_chunks, MAX_UPLOAD_BYTES, touch_project, touch_projects
from aqda.services.document_text import codeable_text, text_hash
from aqda.services.transcription import (
    MAX_SPEAKERS,
    WHISPER_MODELS,
    TranscriptionCancelled,
    TranscriptionError,
    transcribe_recording,
    transcription_running,
)
from aqda.services.tables import read_table, suggest_text_column, table_extension, xlsx_sheet_names

IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.tiff', '.tif'}
AUDIO_EXTENSIONS = {'.mp3', '.wav', '.m4a', '.ogg', '.flac', '.webm', '.wma', '.aac'}
# Binary office formats AQDA cannot read; decoding them as text yields garbage.
UNSUPPORTED_EXTENSIONS = {'.doc', '.odt', '.rtf', '.pages', '.ppt', '.pptx', '.zip'}
UNSUPPORTED_MESSAGE = "This format is not supported. Save the file as .docx, .txt, or .pdf first."
OLD_EXCEL_MESSAGE = "This format is not supported. Save the spreadsheet as .xlsx or .csv first."
# Spreadsheets go through the table import, where the researcher picks the text column.
TABLE_MESSAGE = "Import a spreadsheet on its own, so you can choose the column with the text."
# Rows shown in the table import preview.
TABLE_PREVIEW_ROWS = 5

AUDIO_MIME_MAP = {
    '.mp3': 'audio/mpeg',
    '.wav': 'audio/wav',
    '.m4a': 'audio/mp4',
    '.ogg': 'audio/ogg',
    '.flac': 'audio/flac',
    '.webm': 'audio/webm',
    '.wma': 'audio/x-ms-wma',
    '.aac': 'audio/aac',
}

router = APIRouter()


class DocumentUpdate(BaseModel):
    name: str | None = None
    label: str | None = None


ALLOWED_DOCUMENT_FIELDS = {"name", "label"}


class VariableUpdate(BaseModel):
    key: str
    value: str


async def _get_doc_variables(db, document_id: int) -> dict[str, str]:
    cursor = await db.execute(
        "SELECT key, value FROM document_variable WHERE document_id=?",
        (document_id,),
    )
    rows = await cursor.fetchall()
    return {r["key"]: r["value"] for r in rows}


async def _get_all_doc_variables(db, project_id: int) -> dict[int, dict[str, str]]:
    cursor = await db.execute(
        "SELECT dv.document_id, dv.key, dv.value "
        "FROM document_variable dv "
        "JOIN document d ON d.id = dv.document_id "
        "WHERE d.project_id=?",
        (project_id,),
    )
    rows = await cursor.fetchall()
    result: dict[int, dict[str, str]] = {}
    for r in rows:
        result.setdefault(r["document_id"], {})[r["key"]] = r["value"]
    return result


@router.get("")
async def list_documents(project_id: int):
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT id, project_id, name, source_type, label, exclude_from_ai, "
            "created_at, modified_at "
            "FROM document WHERE project_id=? ORDER BY name",
            (project_id,),
        )
        rows = await cursor.fetchall()
        all_vars = await _get_all_doc_variables(db, project_id)
        docs = []
        for r in rows:
            d = dict(r)
            d["variables"] = all_vars.get(d["id"], {})
            docs.append(d)
        return docs
    finally:
        await db.close()


async def _parse_filename_variables(db, filename: str) -> dict[str, str]:
    """Parse meta-variables from a filename using a configured regex pattern.

    Settings:
      filename_pattern: regex with named groups, e.g. (?P<gender>[MF])(?P<age>\\d+)_(?P<city>\\w+)
      filename_variables: comma-separated variable names (fallback for positional groups)

    Example: pattern = "(?P<id>\\d+)_(?P<gender>[MF])(?P<age>\\d+)_(?P<city>\\w+)"
             filename = "Interview_01_M35_NYC_2024.txt"
    """
    cursor = await db.execute(
        "SELECT key, value FROM setting WHERE key IN ('filename_pattern', 'filename_variables')"
    )
    rows = await cursor.fetchall()
    settings = {r["key"]: r["value"] for r in rows}
    return _parse_filename_variables_cached(settings, filename)


def _parse_filename_variables_cached(settings: dict[str, str], filename: str) -> dict[str, str]:
    """Parse meta-variables from a filename using pre-fetched settings."""
    pattern = settings.get("filename_pattern", "").strip()
    if not pattern:
        return {}

    # Strip extension for matching
    name_without_ext = filename.rsplit('.', 1)[0] if '.' in filename else filename
    if len(pattern) > 500:
        return {}
    try:
        match = re.search(pattern, name_without_ext)
    except re.error:
        return {}

    if not match:
        return {}

    result = {}
    # Named groups
    named = match.groupdict()
    if named:
        result.update({k: v for k, v in named.items() if v is not None})
    else:
        # Positional groups with variable names from settings
        var_names = [v.strip() for v in settings.get("filename_variables", "").split(",") if v.strip()]
        groups = match.groups()
        for i, val in enumerate(groups):
            if val is not None and i < len(var_names):
                result[var_names[i]] = val
    return result


async def _save_doc_variables(db, document_id: int, variables: dict[str, str]):
    """Save variables for a document."""
    current = await _get_doc_variables(db, document_id)
    changed = False
    for key, value in variables.items():
        if value.strip() and current.get(key) != value:
            await db.execute(
                "INSERT INTO document_variable (document_id, key, value) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(document_id, key) DO UPDATE SET value=excluded.value",
                (document_id, key, value),
            )
            changed = True
    return changed


def _decode_text_bytes(data: bytes) -> str:
    """Decode uploaded text bytes robustly.

    NVivo (Windows) often exports .txt as UTF-16 or UTF-8-with-BOM. Force-decoding
    those as UTF-8 produced NUL-laden content that passed the non-empty check but
    rendered as empty on export and broke embeddings. Sniff the BOM, fall back
    UTF-8 -> UTF-16 -> latin-1, then strip any stray BOM / NUL characters.
    """
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        # A damaged file still opens, with a mark where bytes could not be read.
        text = data.decode("utf-16", errors="replace")
    elif data[:3] == b"\xef\xbb\xbf":
        text = data.decode("utf-8-sig", errors="replace")
    elif b"\x00" in data:
        # NUL bytes without a BOM -> almost certainly UTF-16. Decoding the wrong
        # endianness does not raise (it silently yields garbage), so guess from
        # which byte of each pair holds the (usually zero) high byte.
        odd_nuls = data[1::2].count(0)
        even_nuls = data[0::2].count(0)
        guess = "utf-16-le" if odd_nuls >= even_nuls else "utf-16-be"
        try:
            text = data.decode(guess)
        except UnicodeDecodeError:
            text = data.decode("utf-8", errors="replace")
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("latin-1")
    text = text.replace(chr(0xFEFF), "").replace("\x00", "")
    # One kind of line end. Windows files end lines with two characters; kept, they count
    # as two in every position after them, which other QDA programs may read differently.
    return text.replace("\r\n", "\n").replace("\r", "\n")


# How files begin that are not text, whatever their name says: archives and office files,
# databases, PDFs, pictures, sound and video. Read as text they give pages of garbage.
_BINARY_SIGNATURES = (
    b"PK\x03\x04", b"SQLite format 3\x00", b"%PDF-", b"\xd0\xcf\x11\xe0", b"\x89PNG",
    b"\xff\xd8\xff", b"GIF8", b"RIFF", b"OggS", b"ID3", b"fLaC", b"\x1f\x8b", b"Rar!",
    b"7z\xbc\xaf", b"{\\rtf",
)
PROJECT_FILE_MESSAGE = (
    "This is an AQDA project file, not a document. Open it with “Import Project” on the page "
    "that lists your projects."
)


# Whether a file that would be imported as plain text is in fact something else.
def _looks_binary(data: bytes) -> bool:
    return data.startswith(_BINARY_SIGNATURES) or data[4:8] == b"ftyp"


# Read an uploaded file into memory, or None when it is over the size limit. The size is
# known before reading, so a file that is too large is never loaded.
async def _read_within_limit(file: UploadFile) -> bytes | None:
    if file.size is not None and file.size > MAX_UPLOAD_BYTES:
        return None
    content = await file.read()
    return None if len(content) > MAX_UPLOAD_BYTES else content


TOO_LARGE_MESSAGE = f"File too large. Maximum size is {MAX_UPLOAD_BYTES // (1024*1024)} MB."


def _detect_source_type(filename: str) -> str:
    """Classify an upload; 'docx', 'table', 'old_excel', and 'unsupported' are import-time
    kinds, not stored types."""
    ext = '.' + filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    if ext == '.pdf':
        return 'pdf'
    if ext == '.docx':
        return 'docx'
    if ext in IMAGE_EXTENSIONS:
        return 'image'
    if ext in AUDIO_EXTENSIONS:
        return 'audio'
    if ext in UNSUPPORTED_EXTENSIONS:
        return 'unsupported'
    if ext == '.xls':
        return 'old_excel'
    if table_extension(filename):
        return 'table'
    return 'text'


async def _read_upload_text(filename: str, content_bytes: bytes) -> tuple[str, str]:
    """Return (stored source_type, content) for an upload; raises ValueError if unreadable."""
    source_type = _detect_source_type(filename)
    if source_type == "unsupported":
        raise ValueError(UNSUPPORTED_MESSAGE)
    if source_type == "old_excel":
        raise ValueError(OLD_EXCEL_MESSAGE)
    if source_type == "table":
        raise ValueError(TABLE_MESSAGE)
    if not content_bytes:
        # Typically a file in a cloud folder that is listed but not downloaded yet.
        raise ValueError(
            "The file is empty (0 bytes). If it is kept in a cloud folder, make sure it has "
            "been downloaded to this computer, then import it again."
        )
    if source_type == "pdf":
        return "pdf", await _extract_pdf_text(content_bytes)
    if source_type == "docx":
        # Word documents become plain text documents once their paragraphs are extracted.
        return "text", await _extract_docx_text(content_bytes)
    if source_type == "image":
        ext = filename.rsplit('.', 1)[-1].lower()
        mime = f"image/{'jpeg' if ext in ('jpg', 'jpeg') else ext}"
        return "image", f"data:{mime};base64,{base64.b64encode(content_bytes).decode('ascii')}"
    if source_type == "audio":
        ext = '.' + filename.rsplit('.', 1)[-1].lower()
        mime = AUDIO_MIME_MAP.get(ext, 'audio/mpeg')
        return "audio", f"data:{mime};base64,{base64.b64encode(content_bytes).decode('ascii')}"
    if content_bytes.startswith(b"SQLite format 3\x00"):
        raise ValueError(PROJECT_FILE_MESSAGE)
    if _looks_binary(content_bytes):
        raise ValueError(UNSUPPORTED_MESSAGE)
    return "text", _decode_text_bytes(content_bytes)


# Imports go into a project that exists and is not in the Trash.
async def _require_project(db, project_id: int) -> None:
    cursor = await db.execute(
        "SELECT id FROM project WHERE id=? AND deleted_at IS NULL", (project_id,)
    )
    if not await cursor.fetchone():
        raise HTTPException(404, "Project not found")


@router.post("", status_code=201)
async def upload_document(
    project_id: int = Form(...),
    file: UploadFile = File(...),
):
    content_bytes = await _read_within_limit(file)
    if content_bytes is None:
        raise HTTPException(413, TOO_LARGE_MESSAGE)
    filename = file.filename or "untitled"
    try:
        source_type, text = await _read_upload_text(filename, content_bytes)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception:
        raise HTTPException(400, "Document could not be read")

    if not text.strip():
        raise HTTPException(400, "Document is empty or could not be read")

    db = await get_db()
    try:
        await _require_project(db, project_id)
        cursor = await db.execute(
            "INSERT INTO document (project_id, name, content, source_type) VALUES (?, ?, ?, ?)",
            (project_id, filename, text, source_type),
        )
        doc_id = cursor.lastrowid
        # Parse filename variables
        file_vars = await _parse_filename_variables(db, filename)
        if file_vars:
            await _save_doc_variables(db, doc_id, file_vars)
        await touch_project(db, project_id)
        await db.commit()
        cursor = await db.execute(
            "SELECT id, project_id, name, source_type, created_at, modified_at "
            "FROM document WHERE id=?",
            (doc_id,),
        )
        return dict(await cursor.fetchone())
    finally:
        await db.close()


@router.post("/bulk", status_code=201)
async def upload_documents_bulk(
    project_id: int = Form(...),
    files: list[UploadFile] = File(...),
):
    db = await get_db()
    try:
        await _require_project(db, project_id)
        # Cache filename pattern settings once for the whole batch
        cursor = await db.execute(
            "SELECT key, value FROM setting WHERE key IN ('filename_pattern', 'filename_variables')"
        )
        rows = await cursor.fetchall()
        pattern_settings = {r["key"]: r["value"] for r in rows}

        results = []
        doc_ids = []
        skipped = []
        for file in files:
            content_bytes = await _read_within_limit(file)
            filename = file.filename or "untitled"
            if content_bytes is None:
                skipped.append({"name": filename, "reason": f"exceeds {MAX_UPLOAD_BYTES // (1024*1024)} MB limit"})
                continue
            # Isolate per-file extraction failures (e.g. a corrupt PDF) so one bad
            # file is skipped instead of aborting the whole batch before commit.
            try:
                source_type, text = await _read_upload_text(filename, content_bytes)
            except ValueError as exc:
                skipped.append({"name": filename, "reason": str(exc)})
                continue
            except Exception:
                skipped.append({"name": filename, "reason": "could not be read"})
                continue
            if not text.strip():
                skipped.append({"name": filename, "reason": "empty or unreadable"})
                continue
            cursor = await db.execute(
                "INSERT INTO document (project_id, name, content, source_type) VALUES (?, ?, ?, ?)",
                (project_id, filename, text, source_type),
            )
            doc_id = cursor.lastrowid
            doc_ids.append(doc_id)
            # Parse filename variables using cached settings
            file_vars = _parse_filename_variables_cached(pattern_settings, filename)
            if file_vars:
                await _save_doc_variables(db, doc_id, file_vars)
            # Each document is stored, and counted as a change to the project, in its own
            # step: reading the next file (a long PDF takes a while) then does not keep
            # other saves waiting, and what is stored always matches the project's revision.
            await touch_project(db, project_id)
            await db.commit()
        for chunk in id_chunks(doc_ids):
            placeholders = ",".join("?" * len(chunk))
            cursor = await db.execute(
                f"SELECT id, project_id, name, source_type, created_at, modified_at "
                f"FROM document WHERE id IN ({placeholders})",
                chunk,
            )
            results.extend(dict(r) for r in await cursor.fetchall())
        results.sort(key=lambda document: document["name"])
        return {"documents": results, "skipped": skipped}
    finally:
        await db.close()


def _table_preview_sync(
    filename: str, content: bytes, sheet: str | None, skip_rows: int | None
) -> dict:
    """Read a spreadsheet and describe it for the import dialog."""
    sheets = xlsx_sheet_names(content) if table_extension(filename) == ".xlsx" else []
    headers, rows, skipped = read_table(filename, content, _decode_text_bytes, sheet, skip_rows)
    return {
        "skip_rows": skipped,
        # Whether AQDA chose the skipped rows itself (a recognized survey export).
        "skip_rows_suggested": skip_rows is None and skipped > 0,
        "columns": headers,
        "rows": rows[:TABLE_PREVIEW_ROWS],
        "row_count": len(rows),
        "sheets": sheets,
        "sheet": sheet if sheet is not None else (sheets[0] if sheets else None),
        "suggested_text_column": suggest_text_column(headers, rows),
    }


async def _read_table_upload(file: UploadFile) -> tuple[str, bytes]:
    """Read an uploaded spreadsheet, enforcing the upload size limit."""
    content = await _read_within_limit(file)
    if content is None:
        raise HTTPException(413, TOO_LARGE_MESSAGE)
    if not content:
        # Typically a file in a cloud folder that is listed but not downloaded yet.
        raise HTTPException(
            400,
            "The file is empty (0 bytes). If it is kept in a cloud folder, make sure it has "
            "been downloaded to this computer, then import it again.",
        )
    return file.filename or "table.csv", content


@router.post("/table-preview")
async def preview_table(
    file: UploadFile = File(...),
    sheet: str | None = Form(None),
    skip_rows: int | None = Form(None),
):
    """Return a spreadsheet's columns and first rows, so the researcher can pick the text column.

    Without ``skip_rows``, rows below the header are skipped only for a recognized survey export.
    """
    filename, content = await _read_table_upload(file)
    if skip_rows is not None and skip_rows < 0:
        raise HTTPException(400, "The number of rows to skip cannot be negative.")
    try:
        return await asyncio.to_thread(_table_preview_sync, filename, content, sheet, skip_rows)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception:
        raise HTTPException(400, "The table could not be read.")


@router.post("/table-import", status_code=201)
async def import_table(
    project_id: int = Form(...),
    file: UploadFile = File(...),
    text_column: str = Form(...),
    name_column: str | None = Form(None),
    variable_columns: str = Form("[]"),
    sheet: str | None = Form(None),
    skip_rows: int = Form(0),
):
    """Create one document per spreadsheet row.

    ``text_column`` becomes the document text, ``name_column`` (optional) its name, and each
    of ``variable_columns`` (a JSON list) a document variable. The ``skip_rows`` rows below the
    header are left out, and rows without text are skipped.
    """
    filename, content = await _read_table_upload(file)
    if skip_rows < 0:
        raise HTTPException(400, "The number of rows to skip cannot be negative.")
    try:
        headers, rows, _ = await asyncio.to_thread(
            read_table, filename, content, _decode_text_bytes, sheet, skip_rows
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception:
        raise HTTPException(400, "The table could not be read.")

    try:
        var_names = json.loads(variable_columns)
    except json.JSONDecodeError:
        raise HTTPException(400, "Invalid list of variable columns.")
    if not isinstance(var_names, list) or not all(isinstance(v, str) for v in var_names):
        raise HTTPException(400, "Invalid list of variable columns.")
    name_column = name_column or None
    unknown = [c for c in [text_column, name_column, *var_names] if c is not None and c not in headers]
    if unknown:
        raise HTTPException(400, f"The table has no column named “{unknown[0]}”.")
    text_idx = headers.index(text_column)
    name_idx = headers.index(name_column) if name_column else None
    var_idx = [(v, headers.index(v)) for v in dict.fromkeys(var_names) if v != text_column]

    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    digits = len(str(len(rows)))
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT id FROM project WHERE id=? AND deleted_at IS NULL", (project_id,)
        )
        if not await cursor.fetchone():
            raise HTTPException(404, "Project not found")
        imported, skipped, first_id = 0, 0, None
        for number, row in enumerate(rows, start=1):
            text = row[text_idx]
            if not text.strip():
                skipped += 1
                continue
            name = (row[name_idx].strip() if name_idx is not None else "") or (
                f"{stem} – row {number:0{digits}d}"
            )
            cursor = await db.execute(
                "INSERT INTO document (project_id, name, content, source_type) VALUES (?, ?, ?, 'text')",
                (project_id, name, text),
            )
            doc_id = cursor.lastrowid
            first_id = first_id or doc_id
            values = [(doc_id, key, row[i]) for key, i in var_idx if row[i].strip()]
            if values:
                await db.executemany(
                    "INSERT INTO document_variable (document_id, key, value) VALUES (?, ?, ?)",
                    values,
                )
            imported += 1
        if not imported:
            raise HTTPException(400, f"No row has text in “{text_column}”.")
        await touch_project(db, project_id)
        await db.commit()
        return {"imported": imported, "skipped_empty": skipped, "first_document_id": first_id}
    finally:
        await db.close()


class BulkDeleteRequest(BaseModel):
    ids: list[int]


class AiExclusionUpdate(BaseModel):
    project_id: int
    excluded_ids: list[int]
    # Every document the researcher saw while choosing; the choice only applies to that list.
    listed_ids: list[int]


# Longest passage quoted in the note added to a memo whose document is deleted.
MEMO_NOTE_PASSAGE_CHARS = 300


def _deleted_document_note(name: str, passage: str | None) -> str:
    """The note that tells a researcher which deleted document (and passage) a memo was about."""
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not passage:
        return f"[This memo was linked to the document “{name}”, deleted on {date}.]"
    if len(passage) > MEMO_NOTE_PASSAGE_CHARS:
        passage = passage[:MEMO_NOTE_PASSAGE_CHARS].rstrip() + "…"
    return (
        f"[This memo was linked to a passage in the document “{name}”, deleted on {date}: "
        f"“{passage}”]"
    )


# The memos that belong to documents: linked to one directly, or only through a coded
# passage in it (AQDA's own windows always set both; a file from elsewhere may not).
_DOCUMENT_MEMOS = (
    "FROM memo m LEFT JOIN coding c ON c.id=m.coding_id "
    "WHERE COALESCE(m.document_id, c.document_id) IN ({marks})"
)


async def _detach_memos(db, ids: list[int]) -> None:
    """Keep memos written about deleted documents, noting at the top what they were linked to."""
    rows = []
    for chunk in id_chunks(ids):
        marks = ",".join("?" * len(chunk))
        rows += await (
            await db.execute(
                "SELECT m.id, m.content, m.start_pos, m.end_pos, m.document_id, "
                "c.selected_text, d.name, d.content AS text, d.transcript, d.source_type "
                + _DOCUMENT_MEMOS.format(marks=marks).replace(
                    "WHERE", "JOIN document d ON d.id=COALESCE(m.document_id, c.document_id) WHERE"
                ),
                chunk,
            )
        ).fetchall()
    for row in rows:
        passage = None
        if (
            row["document_id"] is not None
            and row["start_pos"] is not None
            and row["end_pos"] is not None
        ):
            text = row["transcript"] if row["source_type"] == "audio" else row["text"]
            passage = (text or "")[row["start_pos"]:row["end_pos"]].strip() or None
        passage = passage or (row["selected_text"] or "").strip() or None
        note = _deleted_document_note(row["name"], passage)
        content = f"{note}\n\n{row['content']}" if row["content"] else note
        await db.execute(
            "UPDATE memo SET content=?, document_id=NULL, coding_id=NULL, start_pos=NULL, "
            "end_pos=NULL, modified_at=datetime('now') WHERE id=?",
            (content, row["id"]),
        )


@router.post("/delete-impact")
async def documents_delete_impact(data: BulkDeleteRequest):
    """Count what deleting these documents removes (codings) and keeps (memos)."""
    if not data.ids:
        return {"document_count": 0, "coding_count": 0, "memo_count": 0}
    db = await get_db()
    try:
        counts = {"document_count": 0, "coding_count": 0, "memo_count": 0}
        for chunk in id_chunks(dict.fromkeys(data.ids)):
            marks = ",".join("?" * len(chunk))
            row = await (
                await db.execute(
                    f"SELECT (SELECT COUNT(*) FROM document WHERE id IN ({marks})) AS docs, "
                    f"(SELECT COUNT(*) FROM coding WHERE document_id IN ({marks}) "
                    "AND deleted_at IS NULL) AS codings, "
                    f"(SELECT COUNT(*) {_DOCUMENT_MEMOS.format(marks=marks)}) AS memos",
                    [*chunk, *chunk, *chunk],
                )
            ).fetchone()
            counts["document_count"] += row["docs"]
            counts["coding_count"] += row["codings"]
            counts["memo_count"] += row["memos"]
        return counts
    finally:
        await db.close()


@router.put("/ai-exclusions")
async def set_ai_exclusions(data: AiExclusionUpdate):
    """Set exactly which of a project's documents all AI features ignore."""
    db = await get_db()
    try:
        # Check and change the documents in one transaction.
        await db.execute("BEGIN IMMEDIATE")
        rows = await (
            await db.execute(
                "SELECT id, exclude_from_ai FROM document WHERE project_id=?",
                (data.project_id,),
            )
        ).fetchall()
        wanted = set(data.excluded_ids)
        # The whole set is replaced, so a choice made on an outdated document list (for
        # example before a collaborator's version arrived) must not change current exclusions.
        current = {row["id"] for row in rows}
        if set(data.listed_ids) != current or not wanted <= current:
            raise HTTPException(
                409, "The document list changed while you were choosing. Please choose again."
            )
        changes = [
            (1 if row["id"] in wanted else 0, row["id"])
            for row in rows
            if bool(row["exclude_from_ai"]) != (row["id"] in wanted)
        ]
        if changes:
            await db.executemany("UPDATE document SET exclude_from_ai=? WHERE id=?", changes)
            await touch_project(db, data.project_id)
        await db.commit()
        return {"excluded_ids": sorted(row["id"] for row in rows if row["id"] in wanted)}
    except Exception:
        if db.in_transaction:
            await db.rollback()
        raise
    finally:
        await db.close()


@router.post("/parse-variables")
async def parse_variables_bulk(project_id: int):
    """Re-parse filename variables for all documents in a project."""
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT key, value FROM setting WHERE key IN ('filename_pattern', 'filename_variables')"
        )
        rows = await cursor.fetchall()
        pattern_settings = {r["key"]: r["value"] for r in rows}
        if not pattern_settings.get("filename_pattern", "").strip():
            raise HTTPException(400, "No filename pattern configured in Settings")

        cursor = await db.execute(
            "SELECT id, name FROM document WHERE project_id=?", (project_id,)
        )
        docs = await cursor.fetchall()
        updated = 0
        for doc in docs:
            file_vars = _parse_filename_variables_cached(pattern_settings, doc["name"])
            if file_vars:
                if await _save_doc_variables(db, doc["id"], file_vars):
                    updated += 1
        if updated:
            await touch_project(db, project_id)
        await db.commit()
        return {"updated": updated, "total": len(docs)}
    finally:
        await db.close()


@router.post("/bulk-delete", status_code=204)
async def delete_documents_bulk(data: BulkDeleteRequest):
    if not data.ids:
        return
    db = await get_db()
    try:
        ids = list(dict.fromkeys(data.ids))
        project_ids: set[int] = set()
        for chunk in id_chunks(ids):
            marks = ",".join("?" * len(chunk))
            cursor = await db.execute(
                f"SELECT DISTINCT project_id FROM document WHERE id IN ({marks})", chunk
            )
            project_ids.update(row["project_id"] for row in await cursor.fetchall())
        await _detach_memos(db, ids)
        for chunk in id_chunks(ids):
            marks = ",".join("?" * len(chunk))
            await db.execute(f"DELETE FROM document WHERE id IN ({marks})", chunk)
            await db.execute(
                f"DELETE FROM document_variable WHERE document_id IN ({marks})", chunk
            )
        await touch_projects(db, project_ids)
        await db.commit()
    finally:
        await db.close()


@router.get("/{document_id}")
async def get_document(document_id: int):
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT * FROM document WHERE id=?", (document_id,)
        )
        row = await cursor.fetchone()
        if not row:
            raise HTTPException(404, "Document not found")
        d = _document_out(row)
        d["variables"] = await _get_doc_variables(db, document_id)
        return d
    finally:
        await db.close()


@router.get("/{document_id}/text")
async def get_document_text(document_id: int):
    """Return the text codings point into, with its length and a fingerprint.

    Programs that code documents (model runs) read the text here and send the fingerprint
    back, so AQDA can refuse their passages if the text has changed in between.
    """
    db = await get_db()
    try:
        row = await (
            await db.execute(
                "SELECT id, project_id, name, content, transcript, source_type, "
                "exclude_from_ai FROM document WHERE id=?",
                (document_id,),
            )
        ).fetchone()
        if not row:
            raise HTTPException(404, "Document not found")
        text = codeable_text(row)
        return {
            "document_id": row["id"],
            "project_id": row["project_id"],
            "name": row["name"],
            "exclude_from_ai": bool(row["exclude_from_ai"]),
            "text": text,
            "length": len(text),
            "text_hash": text_hash(text),
        }
    finally:
        await db.close()


@router.patch("/{document_id}")
async def update_document(document_id: int, data: DocumentUpdate):
    db = await get_db()
    try:
        current = await (
            await db.execute("SELECT * FROM document WHERE id=?", (document_id,))
        ).fetchone()
        if not current:
            raise HTTPException(404, "Document not found")
        # Only update fields the client actually sent (so label can be cleared to '')
        fields = data.model_dump(exclude_unset=True)
        updates = []
        values = []
        for field, val in fields.items():
            if field not in ALLOWED_DOCUMENT_FIELDS:
                continue
            if field == "name" and val is None:
                raise HTTPException(422, "A document needs a name")
            if current[field] == val:
                continue
            updates.append(f"{field}=?")
            values.append(val)
        if updates:
            updates.append("modified_at=datetime('now')")
            values.append(document_id)
            await db.execute(
                f"UPDATE document SET {', '.join(updates)} WHERE id=?", values
            )
        cursor = await db.execute("SELECT * FROM document WHERE id=?", (document_id,))
        row = await cursor.fetchone()
        if updates:
            await touch_project(db, row["project_id"])
            await db.commit()
        return _document_out(row)
    finally:
        await db.close()


@router.delete("/{document_id}", status_code=204)
async def delete_document(document_id: int):
    db = await get_db()
    try:
        cursor = await db.execute("SELECT project_id FROM document WHERE id=?", (document_id,))
        row = await cursor.fetchone()
        await _detach_memos(db, [document_id])
        await db.execute("DELETE FROM document WHERE id=?", (document_id,))
        if row:
            await touch_project(db, row["project_id"])
        await db.commit()
    finally:
        await db.close()


@router.get("/{document_id}/variables")
async def get_variables(document_id: int):
    db = await get_db()
    try:
        return await _get_doc_variables(db, document_id)
    finally:
        await db.close()


@router.put("/{document_id}/variables")
async def set_variables(document_id: int, items: list[VariableUpdate]):
    db = await get_db()
    try:
        cursor = await db.execute("SELECT project_id FROM document WHERE id=?", (document_id,))
        doc = await cursor.fetchone()
        if not doc:
            raise HTTPException(404, "Document not found")
        current = await _get_doc_variables(db, document_id)
        changed = False
        for item in items:
            if item.value.strip() and current.get(item.key) != item.value:
                await db.execute(
                    "INSERT INTO document_variable (document_id, key, value) "
                    "VALUES (?, ?, ?) "
                    "ON CONFLICT(document_id, key) DO UPDATE SET value=excluded.value",
                    (document_id, item.key, item.value),
                )
                changed = True
            elif not item.value.strip() and item.key in current:
                await db.execute(
                    "DELETE FROM document_variable WHERE document_id=? AND key=?",
                    (document_id, item.key),
                )
                changed = True
        if changed and doc:
            await touch_project(db, doc["project_id"])
        await db.commit()
        return await _get_doc_variables(db, document_id)
    finally:
        await db.close()


@router.delete("/{document_id}/variables/{key}")
async def delete_variable(document_id: int, key: str):
    db = await get_db()
    try:
        cursor = await db.execute("SELECT project_id FROM document WHERE id=?", (document_id,))
        doc = await cursor.fetchone()
        deleted = await db.execute(
            "DELETE FROM document_variable WHERE document_id=? AND key=?",
            (document_id, key),
        )
        if doc and deleted.rowcount:
            await touch_project(db, doc["project_id"])
        await db.commit()
        return await _get_doc_variables(db, document_id)
    finally:
        await db.close()


def _extract_pdf_text_sync(content_bytes: bytes) -> str:
    """Extract text from PDF bytes using pdfplumber (CPU-bound, sync)."""
    import io
    import pdfplumber

    pages = []
    with pdfplumber.open(io.BytesIO(content_bytes)) as pdf:
        for page in pdf.pages:
            text = page.extract_text()
            if text:
                pages.append(text)
    return "\n\n".join(pages)


async def _extract_pdf_text(content_bytes: bytes) -> str:
    """Extract PDF text off the event loop so uploads don't block other requests."""
    return await asyncio.to_thread(_extract_pdf_text_sync, content_bytes)


# WordprocessingML comes in the common transitional flavour and the ISO strict one.
_WORD_NAMESPACES = {
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
}
# Markup-compatibility branches are alternative representations of the same content.
_MC_NAMESPACE = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
# The upload limit applies to the compressed file; the XML inside may be much larger.
MAX_DOCX_XML_BYTES = 100 * 1024 * 1024


def _read_zip_member(archive, name: str, limit: int) -> bytes:
    """Read one archive member, refusing to expand beyond ``limit`` bytes."""
    with archive.open(name) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("The Word document is too large to read")
    return data


def _extract_docx_text_sync(content_bytes: bytes) -> str:
    """Extract paragraph text from a .docx with the standard library only.

    Every WordprocessingML paragraph (including those inside tables and text
    boxes) becomes one line; runs, tabs, and line breaks are joined in document
    order. Formatting, images, and headers/footers are dropped.
    """
    import io
    import zipfile
    from xml.etree import ElementTree

    with zipfile.ZipFile(io.BytesIO(content_bytes)) as archive:
        xml = _read_zip_member(archive, "word/document.xml", MAX_DOCX_XML_BYTES)
    root = ElementTree.fromstring(xml)
    namespace = root.tag[1:root.tag.index("}")] if root.tag.startswith("{") else ""
    if namespace not in _WORD_NAMESPACES:
        raise ValueError("Not a Word document")
    tag = {kind: f"{{{namespace}}}{kind}" for kind in ("p", "t", "tab", "br", "cr")}

    # Use one text-bearing alternative; this extractor does not render drawing formats.
    def content_children(node):
        if node.tag == _MC_NAMESPACE + "AlternateContent":
            for choice in node.findall(_MC_NAMESPACE + "Choice"):
                if any(text.text for text in choice.iter(tag["t"])):
                    yield choice
                    return
            fallback = node.find(_MC_NAMESPACE + "Fallback")
            if fallback is not None:
                yield fallback
        else:
            yield from node

    def paragraphs(node):
        """Yield paragraphs in document order, skipping duplicated fallback markup."""
        for child in content_children(node):
            if child.tag == tag["p"]:
                yield child
            yield from paragraphs(child)

    def collect(node, parts: list[str]) -> None:
        """Gather one paragraph's own text; nested paragraphs are yielded separately."""
        for child in content_children(node):
            if child.tag == tag["p"]:
                continue
            if child.tag == tag["t"]:
                parts.append(child.text or "")
            elif child.tag == tag["tab"]:
                parts.append("\t")
            elif child.tag in (tag["br"], tag["cr"]):
                parts.append("\n")
            else:
                collect(child, parts)

    lines = []
    for paragraph in paragraphs(root):
        parts: list[str] = []
        collect(paragraph, parts)
        lines.append("".join(parts))
    return "\n".join(lines)


async def _extract_docx_text(content_bytes: bytes) -> str:
    """Extract Word text off the event loop."""
    return await asyncio.to_thread(_extract_docx_text_sync, content_bytes)


def _document_out(row) -> dict:
    """A document row for the interface, with `transcript_info` as an object, not JSON text."""
    d = dict(row)
    info = d.get("transcript_info")
    try:
        d["transcript_info"] = json.loads(info) if info else None
    except ValueError:
        d["transcript_info"] = None
    return d


class SpeakerNames(BaseModel):
    names: list[str]


@router.put("/{document_id}/transcript-speakers")
async def rename_transcript_speakers(document_id: int, data: SpeakerNames):
    """Name the speakers of a transcript ("Speaker 1" becomes "Interviewer").

    The names are kept beside the text, so no coded passage moves.
    """
    db = await get_db()
    try:
        row = await (
            await db.execute("SELECT * FROM document WHERE id=?", (document_id,))
        ).fetchone()
        if not row:
            raise HTTPException(404, "Document not found")
        info = _document_out(row)["transcript_info"]
        if not info or not info.get("speakers"):
            raise HTTPException(400, "This transcript has no speakers to name")
        if len(data.names) != len(info["speakers"]):
            raise HTTPException(400, "Give one name for every speaker")
        names = [name.strip()[:60] for name in data.names]
        if any(not name for name in names):
            raise HTTPException(400, "A speaker's name cannot be empty")
        if names != info["speakers"]:
            info["speakers"] = names
            await db.execute(
                "UPDATE document SET transcript_info=?, modified_at=datetime('now') WHERE id=?",
                (json.dumps(info, ensure_ascii=False), document_id),
            )
            await touch_project(db, row["project_id"])
            await db.commit()
            row = await (
                await db.execute("SELECT * FROM document WHERE id=?", (document_id,))
            ).fetchone()
        d = _document_out(row)
        d["variables"] = await _get_doc_variables(db, document_id)
        return d
    finally:
        await db.close()


# Memos that point into a document's text: by a passage, or by a coding on the document.
_PASSAGE_MEMOS = (
    "FROM memo m LEFT JOIN coding c ON c.id=m.coding_id "
    "WHERE (m.document_id=? OR c.document_id=?) "
    "AND (m.start_pos IS NOT NULL OR m.coding_id IS NOT NULL)"
)


async def _transcript_dependents(db, document_id: int) -> dict:
    """Count what refers to positions in a recording's transcript.

    Codings in use, codings that are removed but restorable (their code is in the trash, or
    their model run was removed), and memos on passages.
    """
    row = await (
        await db.execute(
            "SELECT (SELECT COUNT(*) FROM coding WHERE document_id=? AND deleted_at IS NULL) "
            "AS codings, (SELECT COUNT(*) FROM coding WHERE document_id=? "
            f"AND deleted_at IS NOT NULL) AS trashed, (SELECT COUNT(*) {_PASSAGE_MEMOS}) AS memos",
            (document_id, document_id, document_id, document_id),
        )
    ).fetchone()
    return {
        "coding_count": row["codings"],
        "trashed_coding_count": row["trashed"],
        "memo_count": row["memos"],
    }


def _replaced_transcript_note(passage: str | None) -> str:
    """The note on a memo whose passage belonged to a transcript that has been replaced."""
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not passage:
        return f"[This memo was linked to a passage of an earlier transcript, replaced on {date}.]"
    if len(passage) > MEMO_NOTE_PASSAGE_CHARS:
        passage = passage[:MEMO_NOTE_PASSAGE_CHARS].rstrip() + "…"
    return (
        f"[This memo was linked to a passage of an earlier transcript, replaced on {date}: "
        f"“{passage}”]"
    )


async def _clear_transcript_dependents(db, document_id: int, old_transcript: str) -> None:
    """Remove what pointed into a replaced transcript.

    Positions in the old text mean nothing in the new one. Codings go for good (also those in
    the code trash, which could otherwise be restored onto the wrong words). Memos on passages
    stay with the recording and get a note quoting the passage they were about.
    """
    rows = await (
        await db.execute(
            f"SELECT m.id, m.content, m.start_pos, m.end_pos, c.selected_text {_PASSAGE_MEMOS}",
            (document_id, document_id),
        )
    ).fetchall()
    for row in rows:
        passage = None
        if row["start_pos"] is not None and row["end_pos"] is not None:
            passage = old_transcript[row["start_pos"]:row["end_pos"]].strip() or None
        passage = passage or (row["selected_text"] or "").strip() or None
        note = _replaced_transcript_note(passage)
        content = f"{note}\n\n{row['content']}" if row["content"] else note
        await db.execute(
            "UPDATE memo SET content=?, coding_id=NULL, start_pos=NULL, end_pos=NULL, "
            "modified_at=datetime('now') WHERE id=?",
            (content, row["id"]),
        )
    await db.execute("DELETE FROM coding WHERE document_id=?", (document_id,))


@router.get("/{document_id}/transcribe-impact")
async def transcribe_impact(document_id: int):
    """Say what transcribing a recording again would remove (codings) and unlink (memos)."""
    db = await get_db()
    try:
        row = await (
            await db.execute("SELECT transcript FROM document WHERE id=?", (document_id,))
        ).fetchone()
        if not row:
            raise HTTPException(404, "Document not found")
        impact = await _transcript_dependents(db, document_id)
        return {"has_transcript": bool(row["transcript"]), **impact}
    finally:
        await db.close()


STOPPED_MESSAGE = "The transcription was stopped. Nothing was changed."

# Recordings being transcribed right now (document IDs): a second request for one is refused.
_TRANSCRIBING: set[int] = set()
# How far each of them is: stage, fraction (0 to 1, or None), when it started, and whether
# the researcher asked to stop. Read by the interface, also after a page reload.
_PROGRESS: dict[int, dict] = {}
# Transcriptions run one after the other, because two speech models at once can use up a
# laptop's memory. The lock belongs to the event loop it was made in.
_queue_lock: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None


def _transcription_queue() -> asyncio.Lock:
    global _queue_lock
    loop = asyncio.get_running_loop()
    if _queue_lock is None or _queue_lock[0] is not loop:
        _queue_lock = (loop, asyncio.Lock())
    return _queue_lock[1]


@router.get("/{document_id}/transcribe-progress")
async def transcribe_progress(document_id: int):
    """Say whether this recording is being transcribed, and how far that is."""
    state = _PROGRESS.get(document_id)
    if state is None:
        return {"running": False}
    fraction = state["fraction"]
    return {
        "running": True,
        "stage": state["stage"],
        "percent": None if fraction is None else round(100 * fraction),
        "seconds": int(time.monotonic() - state["started"]),
        "stopping": state["cancel"],
    }


@router.post("/{document_id}/transcribe-cancel")
async def cancel_transcription(document_id: int):
    """Ask a running transcription to stop. Nothing of it is stored."""
    state = _PROGRESS.get(document_id)
    if state is None:
        return {"running": False}
    if state["stage"] == "saving":
        # The transcript is being put in place; from here on it cannot be taken back.
        return {"running": True, "stopping": False}
    state["cancel"] = True
    return {"running": True, "stopping": True}


@router.post("/{document_id}/transcribe")
async def transcribe_audio(
    document_id: int, replace: bool = False, speakers: int = 0, model: str | None = None
):
    """Transcribe an audio document with faster-whisper; the audio itself is kept.

    ``speakers`` of 2 or more also finds out who speaks when: the transcript then has one
    paragraph per speaker turn. Paragraph times and speakers go to ``transcript_info``.
    ``model`` is the Whisper model to use; without it the one chosen in Settings.

    A recording that already has a transcript is transcribed again only with ``replace``.
    The new transcript then takes the place of the old one, and what referred to positions in
    the old text is removed or unlinked (see `_clear_transcript_dependents`), after a backup.
    """
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        raise HTTPException(
            400,
            'Audio transcription requires faster-whisper. Install with: pipx inject aqda "aqda[audio]"',
        )

    if speakers < 0 or speakers > MAX_SPEAKERS:
        raise HTTPException(400, f"The number of speakers must be between 1 and {MAX_SPEAKERS}")
    if model is not None and model not in WHISPER_MODELS:
        raise HTTPException(400, "Transcription model must be one of: " + ", ".join(WHISPER_MODELS))

    # Checked and marked in one step, before anything is awaited: two requests arriving
    # together cannot both pass.
    if document_id in _TRANSCRIBING:
        raise HTTPException(
            409,
            "This recording is already being transcribed. The transcript appears when that "
            "is finished.",
        )
    _TRANSCRIBING.add(document_id)
    try:
        return await _transcribe_marked(document_id, replace, speakers, model)
    finally:
        _TRANSCRIBING.discard(document_id)


# Transcribe a recording that is already marked as being transcribed (see transcribe_audio).
async def _transcribe_marked(
    document_id: int, replace: bool, speakers: int, model: str | None
) -> dict:
    # Read what is needed and let the connection go: transcribing can take a long time.
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM document WHERE id=?", (document_id,))
        row = await cursor.fetchone()
        if not row:
            raise HTTPException(404, "Document not found")
        doc = dict(row)
        if doc["source_type"] != "audio":
            raise HTTPException(400, "Document is not an audio file")
        if doc["transcript"] and not replace:
            raise HTTPException(
                409, "This recording already has a transcript. Confirm to replace it."
            )
        # content format: data:<mime>;base64,<data>
        content = doc["content"]
        if ";base64," not in content:
            raise HTTPException(400, "Invalid audio content format")
        mime_part = content.split(";")[0].replace("data:", "")
        ext = {v: k for k, v in AUDIO_MIME_MAP.items()}.get(mime_part, ".wav")
        audio_bytes = base64.b64decode(content.split(";base64,", 1)[1])
        if model is None:
            setting_row = await (
                await db.execute("SELECT value FROM setting WHERE key='whisper_model'")
            ).fetchone()
            model = setting_row["value"] if setting_row else "base"
    finally:
        await db.close()

    import os
    import tempfile

    tmp_path = None
    state = {"stage": "waiting", "fraction": None, "started": time.monotonic(), "cancel": False}

    def report(stage: str, fraction: float | None = None) -> None:
        state["stage"], state["fraction"] = stage, fraction

    _PROGRESS[document_id] = state
    queue = _transcription_queue()
    has_turn = False
    try:
        with transcription_running(doc["project_id"]):
            with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
                tmp.write(audio_bytes)
                tmp_path = tmp.name
            del audio_bytes, content, doc["content"]

            # Transcribe off the event loop: loading the model and decoding are CPU-bound
            # and can run for minutes. A failure is usually a model that could not be
            # downloaded (no internet on first use) or one the installed faster-whisper
            # does not know yet.
            try:
                # Wait for the turn in short steps, so that stopping works while waiting.
                while not has_turn:
                    if state["cancel"]:
                        raise TranscriptionCancelled()
                    try:
                        await asyncio.wait_for(queue.acquire(), timeout=0.5)
                        has_turn = True
                    except asyncio.TimeoutError:
                        pass
                transcript, info = await asyncio.to_thread(
                    transcribe_recording, tmp_path, model, speakers,
                    db_module.DATA_DIR / "models", report, lambda: state["cancel"],
                )
            except TranscriptionCancelled:
                raise HTTPException(409, STOPPED_MESSAGE)
            except asyncio.CancelledError:
                # The request itself was abandoned (AQDA is closing): tell the work in the
                # other thread to stop too, instead of letting it run on unseen.
                state["cancel"] = True
                raise
            except TranscriptionError as exc:
                raise HTTPException(500, str(exc))
            except Exception as exc:
                if "metadata_errors" in str(exc):
                    # faster-whisper with PyAV 19 or newer; see the `audio` extra.
                    raise HTTPException(
                        500,
                        "Transcription failed because the installed audio library (PyAV) is "
                        "too new for the transcription extension. To fix it, run "
                        'pipx runpip aqda install "av<19" in a terminal and start AQDA again.',
                    )
                raise HTTPException(
                    500, f'Transcription with the Whisper model "{model}" failed: {exc}'
                )
            # Last moment to stop: asked for during the final sentence or the speaker step,
            # the request must not replace a transcript and what is coded on it after all.
            # Marking the stage and reading the request happen without a pause in between,
            # so a Stop either comes before this line or is answered with "too late".
            if state["cancel"]:
                raise HTTPException(409, STOPPED_MESSAGE)
            report("saving")
            if not transcript.strip():
                raise HTTPException(400, "Transcription produced no text")
            return await _store_transcript(document_id, transcript, info, replace)
    finally:
        if has_turn:
            queue.release()
        _PROGRESS.pop(document_id, None)
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass  # still open in an abandoned transcription (Windows); the system clears it


# The backup before a transcript with codings or memos is replaced; without it, no change.
async def _transcript_backup():
    try:
        return await asyncio.to_thread(db_module.create_transcript_backup)
    except Exception:
        raise HTTPException(
            500,
            "AQDA could not make a backup before replacing the transcript, "
            "so nothing was changed.",
        )


async def _store_transcript(document_id: int, transcript: str, info: dict, replace: bool) -> dict:
    """Put a finished transcript in place, in one step that nothing else can interleave.

    The recording is looked at again, because minutes have passed: it may be gone, or have
    got a transcript (and codings) from another transcription in the meantime. A transcript
    is only ever replaced on request. What pointed into a replaced transcript cannot be kept;
    if there is anything, a backup comes first, and a failed backup changes nothing.
    """
    state_sql = (
        "SELECT d.project_id, d.transcript, p.revision FROM document d "
        "JOIN project p ON p.id=d.project_id WHERE d.id=?"
    )
    db = await get_db()
    try:
        # A backup is a full copy of the database and takes a while on a large one. It is
        # taken before the write step, so that other saves do not wait for it, and holds
        # everything as long as the project has not changed since (its revision tells).
        backup = backed_up_revision = None
        early = await (await db.execute(state_sql, (document_id,))).fetchone()
        if replace and early and early["transcript"]:
            if any((await _transcript_dependents(db, document_id)).values()):
                backup = await _transcript_backup()
                backed_up_revision = early["revision"]

        await db.execute("BEGIN IMMEDIATE")
        row = await (await db.execute(state_sql, (document_id,))).fetchone()
        if not row:
            raise HTTPException(404, "The document was deleted during transcription")
        old_transcript = row["transcript"]
        if old_transcript and not replace:
            raise HTTPException(
                409,
                "This recording got a transcript while this one was being made, so the new "
                "one was not used. Use Transcribe again to replace the transcript.",
            )
        replaced = None
        if old_transcript:
            replaced = await _transcript_dependents(db, document_id)
            if any(replaced.values()):
                if backup is None or row["revision"] != backed_up_revision:
                    # Something was edited in the moment between: the backup is taken again.
                    backup = await _transcript_backup()
                replaced["backup"] = backup.name
            await _clear_transcript_dependents(db, document_id, old_transcript)

        # The transcript sits beside the audio, which stays in `content`.
        await db.execute(
            "UPDATE document SET transcript=?, transcript_info=?, "
            "modified_at=datetime('now') WHERE id=?",
            (transcript, json.dumps(info, ensure_ascii=False), document_id),
        )
        await db.execute("DELETE FROM embedding_cache WHERE document_id=?", (document_id,))
        await touch_project(db, row["project_id"])
        await db.commit()

        updated = await (
            await db.execute("SELECT * FROM document WHERE id=?", (document_id,))
        ).fetchone()
        d = _document_out(updated)
        d["variables"] = await _get_doc_variables(db, document_id)
        if replaced is not None:
            d["replaced"] = replaced
        return d
    except Exception:
        if db.in_transaction:
            await db.rollback()
        raise
    finally:
        await db.close()
