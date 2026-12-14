"""Project management routes."""

import asyncio
import hashlib
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite
from fastapi import APIRouter, HTTPException, UploadFile, File, Form
from pydantic import BaseModel

from aqda.db import (
    SNAPSHOT_FORMAT,
    create_shared_update_backup,
    get_db,
    id_chunks,
    read_snapshot_format_async,
)
from aqda.services import combine, shared_state
from aqda.services.coding_fields import project_has_runs_or_fields
from aqda import db as db_module
from aqda.services.coding_runs import refuse_while_run_in_progress
from aqda.services.transcription import refuse_while_transcribing

router = APIRouter()


class ProjectCreate(BaseModel):
    name: str
    description: str = ""


class ProjectUpdate(BaseModel):
    name: str | None = None
    description: str | None = None


@router.get("")
async def list_projects():
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT p.*, "
            "(SELECT COUNT(*) FROM document WHERE project_id=p.id) as doc_count, "
            "(SELECT COUNT(*) FROM code WHERE project_id=p.id AND deleted_at IS NULL) as code_count "
            "FROM project p WHERE p.deleted_at IS NULL ORDER BY p.modified_at DESC"
        )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]
    finally:
        await db.close()


@router.post("", status_code=201)
async def create_project(data: ProjectCreate):
    db = await get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO project (name, description, lineage_id) VALUES (?, ?, ?)",
            (data.name, data.description, str(uuid.uuid4())),
        )
        await db.commit()
        project_id = cursor.lastrowid
        cursor = await db.execute(
            "SELECT p.* FROM project p WHERE p.id=?",
            (project_id,),
        )
        return dict(await cursor.fetchone())
    finally:
        await db.close()


@router.get("/trash/list")
async def list_trash():
    """List soft-deleted projects."""
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT p.*, "
            "(SELECT COUNT(*) FROM document WHERE project_id=p.id) as doc_count, "
            "(SELECT COUNT(*) FROM code WHERE project_id=p.id AND deleted_at IS NULL) as code_count "
            "FROM project p WHERE p.deleted_at IS NOT NULL ORDER BY p.deleted_at DESC"
        )
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


@router.get("/{project_id}")
async def get_project(project_id: int):
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT p.* FROM project p WHERE p.id=?",
            (project_id,),
        )
        row = await cursor.fetchone()
        if not row:
            raise HTTPException(404, "Project not found")
        return dict(row)
    finally:
        await db.close()


ALLOWED_PROJECT_FIELDS = {"name", "description"}


@router.patch("/{project_id}")
async def update_project(project_id: int, data: ProjectUpdate):
    db = await get_db()
    try:
        current = await (
            await db.execute("SELECT * FROM project WHERE id=?", (project_id,))
        ).fetchone()
        if not current:
            raise HTTPException(404, "Project not found")
        updates = []
        values = []
        for field, val in data.model_dump(exclude_none=True).items():
            if field not in ALLOWED_PROJECT_FIELDS:
                continue
            if current[field] == val:
                continue
            updates.append(f"{field}=?")
            values.append(val)
        if not updates:
            return dict(current)
        updates.append("modified_at=datetime('now')")
        updates.append("revision=revision+1")
        values.append(project_id)
        await db.execute(
            f"UPDATE project SET {', '.join(updates)} WHERE id=?", values
        )
        await db.commit()
        cursor = await db.execute("SELECT * FROM project WHERE id=?", (project_id,))
        return dict(await cursor.fetchone())
    finally:
        await db.close()


@router.delete("/{project_id}", status_code=204)
async def delete_project(project_id: int):
    """Soft-delete a project (moves to trash)."""
    db = await get_db()
    try:
        await db.execute(
            "UPDATE project SET deleted_at=datetime('now'), modified_at=datetime('now') "
            "WHERE id=? AND deleted_at IS NULL",
            (project_id,),
        )
        await db.commit()
    finally:
        await db.close()


@router.post("/{project_id}/restore")
async def restore_project(project_id: int):
    """Restore a soft-deleted project."""
    db = await get_db()
    try:
        await db.execute(
            "UPDATE project SET deleted_at=NULL, modified_at=datetime('now') "
            "WHERE id=? AND deleted_at IS NOT NULL",
            (project_id,),
        )
        await db.commit()
        cursor = await db.execute("SELECT * FROM project WHERE id=?", (project_id,))
        row = await cursor.fetchone()
        if not row:
            raise HTTPException(404, "Project not found")
        return dict(row)
    finally:
        await db.close()


@router.delete("/{project_id}/permanent", status_code=204)
async def delete_project_permanent(project_id: int, force: bool = False):
    """Permanently delete a project (no recovery).

    ``force`` deletes a shared project even when its collaboration folder is unreachable
    and this computer's snapshot therefore cannot be removed from it.
    """
    # Only a project that is in the Trash is deleted for good. The Trash list of another
    # window may be out of date: the project restored since, and worked on, must not go
    # because of a click on what that window still shows. `force` does not change this.
    restored = (
        "This project is no longer in the Trash (it was restored in the meantime), so it "
        "was not deleted."
    )
    db = await get_db()
    try:
        project = await (
            await db.execute(
                "SELECT shared_folder, deleted_at FROM project WHERE id=?", (project_id,)
            )
        ).fetchone()
    finally:
        await db.close()
    if project and project["deleted_at"] is None:
        raise HTTPException(400, restored)
    if project and project["shared_folder"]:
        from aqda.services.shared_projects import unlink_shared_project

        await unlink_shared_project(project_id, force=force)

    db = await get_db()
    try:
        # Asked again in the deleting statement itself: restored in this very moment, it stays.
        cursor = await db.execute(
            "DELETE FROM project WHERE id=? AND deleted_at IS NOT NULL", (project_id,)
        )
        await db.commit()
        if project and cursor.rowcount == 0:
            still_there = await (
                await db.execute("SELECT 1 FROM project WHERE id=?", (project_id,))
            ).fetchone()
            if still_there:
                raise HTTPException(400, restored)
    finally:
        await db.close()
    # A deleted project with recordings leaves much unused room in the database file.
    await asyncio.to_thread(db_module.compact_database)


class SnapshotFormatError(HTTPException):
    """A project file this AQDA must not apply because of its content format.

    Shared-folder sync catches it, shows the message in the project's status, and carries
    on with other work instead of failing the whole pass.
    """

    def __init__(self, detail: str):
        super().__init__(409, detail)


NEWER_FORMAT_MESSAGE = (
    "This project was saved by a newer version of AQDA. Update AQDA to open it or to "
    "receive these changes."
)


# Message for a project whose runs or fields an older AQDA's version would drop.
def older_format_message(project_name: str) -> str:
    return (
        f"“{project_name}” has model coding runs or coding fields, but the incoming version "
        "was saved by an older AQDA that cannot keep them. It was not applied, so nothing "
        "was lost. The collaborator needs to update AQDA."
    )


# Refuse a package written in a content format newer than this AQDA understands.
async def _check_newer_format(src) -> int:
    incoming_format = await read_snapshot_format_async(src)
    if incoming_format > SNAPSHOT_FORMAT:
        raise SnapshotFormatError(NEWER_FORMAT_MESSAGE)
    return incoming_format


# Refuse to replace a project whose runs or fields an older-format package cannot carry.
async def _check_older_format(dst, incoming_format: int, project) -> None:
    # Model runs and coding fields are kept by every file from format 2 on.
    if incoming_format < 2 and await project_has_runs_or_fields(
        dst, project["id"]
    ):
        raise SnapshotFormatError(older_format_message(project["name"]))


# Delete a project's content before a newer version is copied in (rows only, not the
# project itself). Every table holding project content must be named here.
async def _delete_project_contents(dst, project_id: int) -> None:
    await dst.execute("DELETE FROM memo WHERE project_id=?", (project_id,))
    # Documents take their codings (and those codings' field answers), variables, and
    # run records with them.
    await dst.execute("DELETE FROM document WHERE project_id=?", (project_id,))
    await dst.execute("DELETE FROM coding_field WHERE project_id=?", (project_id,))
    await dst.execute("DELETE FROM coding_run WHERE project_id=?", (project_id,))
    await dst.execute("DELETE FROM code_deletion_batch WHERE project_id=?", (project_id,))
    await dst.execute("DELETE FROM code WHERE project_id=?", (project_id,))
    # Notes about arrivals and what collaborators removed belong to the contents that go.
    await dst.execute("DELETE FROM shared_note WHERE project_id=?", (project_id,))
    await dst.execute("DELETE FROM removed_item WHERE project_id=?", (project_id,))


# Refuse a project file that holds views or triggers; see db.UNSAFE_PACKAGE_SQL.
async def _refuse_unsafe_package(src) -> None:
    unsafe = await (await src.execute(db_module.UNSAFE_PACKAGE_SQL)).fetchone()
    if unsafe and unsafe[0]:
        raise HTTPException(400, "This is not a project file written by AQDA.")


# The codes of an imported project whose parents form a loop (A under B under A). AQDA never
# writes that, but a damaged or crafted file can hold it, and a loop would hang every step
# that walks from a code to its parents or children. Such codes come in at the top level.
def _codes_in_parent_loops(source_codes) -> set[int]:
    parents = {code["id"]: _value(code, "parent_id") for code in source_codes}
    looped: set[int] = set()
    for start in parents:
        seen: list[int] = []
        current = start
        while current in parents and current not in seen:
            seen.append(current)
            current = parents[current]
        if current in seen:
            looped.update(seen[seen.index(current):])
    return looped


def _value(row, key: str, default=None):
    """Read an optional column from an aiosqlite.Row (for legacy packages)."""
    try:
        return row[key]
    except (IndexError, KeyError):
        return default


async def _source_snapshots(src, project_id: int) -> list[dict]:
    try:
        cursor = await src.execute(
            "SELECT snapshot_id, parent_snapshot_id, revision, created_at, created_by "
            "FROM project_snapshot WHERE project_id=? ORDER BY created_at",
            (project_id,),
        )
        return [dict(row) for row in await cursor.fetchall()]
    except aiosqlite.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise


async def _unique_project_name(dst, requested: str, suffix: str = "") -> str:
    base = requested.strip() or "Imported project"
    candidate = f"{base}{suffix}"
    counter = 2
    while True:
        cursor = await dst.execute(
            "SELECT 1 FROM project WHERE name=? AND deleted_at IS NULL", (candidate,)
        )
        if not await cursor.fetchone():
            return candidate
        candidate = f"{base}{suffix} {counter}"
        counter += 1


# The history of changes a project file carries (None for a file of an older AQDA, and
# for a copy of a whole database that holds work its history does not know).
async def _incoming_state(src, source_project) -> dict | None:
    rows = await _rows_if_table(
        src, "SELECT * FROM shared_state WHERE project_id=?", (source_project["id"],)
    )
    if not rows:
        return None
    try:
        state = shared_state.unpack(rows[0]["state"])
        if not (
            isinstance(state, dict) and isinstance(state["records"], dict)
            and isinstance(state["vector"], dict) and isinstance(state["writers"], dict)
            and state["epoch"] == rows[0]["epoch"]
        ):
            raise ValueError("shape")
        for record in state["records"].values():
            entries = [entry for group in record["groups"].values() for entry in group]
            if not isinstance(record["table"], str) or not all(
                isinstance(entry, list) and len(entry) in (3, 4)
                and isinstance(entry[0], str) and isinstance(entry[1], int)
                for entry in entries
            ):
                raise ValueError("shape")
            for entry in entries:
                if len(entry) == 4 and not (isinstance(entry[3], list) and all(
                    isinstance(dot, list) and len(dot) == 2 and isinstance(dot[0], str)
                    and isinstance(dot[1], int) for dot in entry[3]
                )):
                    raise ValueError("shape")
        if not all(isinstance(n, int) for n in state["vector"].values()) or not all(
            isinstance(name, str) for name in state["writers"].values()
        ):
            raise ValueError("shape")
        if rows[0]["sealed_revision"] != _value(source_project, "revision"):
            # A copy of a whole database (a backup) that holds work done after its
            # history was last brought up to date. That work has no place in the history,
            # and two such copies could not be told apart, so the file is not combined:
            # it is offered as a separate project or in place of the local one.
            return None
    except Exception:
        raise HTTPException(400, INCONSISTENT_FILE_MESSAGE)
    return state


# How a local project relates to a version in a file: "combine" (the file holds work this
# computer lacks), "unchanged" (the same), "local_newer" (nothing new in it) or "conflict" (they cannot be
# combined: one of them has no history of changes, or they come from different starts).
async def _relation(dst, local_project, incoming_state: dict | None) -> str:
    if incoming_state is None:
        return "conflict"
    known = await shared_state.load(dst, local_project["id"])
    if known is None or known["state"]["epoch"] != incoming_state["epoch"]:
        return "conflict"
    if not combine.contains(known["state"], incoming_state):
        return "combine"
    same = combine.contains(incoming_state, known["state"]) and (
        known["sealed_revision"] == local_project["revision"]
    )
    return "unchanged" if same else "local_newer"


# Read a document's content or transcript from a project file, by the document's uid.
def _texts_of(src, source_project_id: int):
    async def texts(uid: str, kind: str):
        column = "content" if kind == "content" else "transcript"
        row = await (
            await src.execute(
                f"SELECT {column} FROM document WHERE project_id=? AND uid=?",
                (source_project_id, uid),
            )
        ).fetchone()
        return row[0] if row else None

    return texts


async def _rows_if_table(src, sql: str, params) -> list:
    """Run a query on a source package; a table it predates yields no rows."""
    try:
        return await (await src.execute(sql, params)).fetchall()
    except aiosqlite.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise


INCONSISTENT_FILE_MESSAGE = (
    "This project file is damaged: some of its records refer to others that are missing. "
    "Nothing was imported. Ask for a fresh copy, or use a backup."
)


async def _rows_of_required_table(src, sql: str, params) -> list:
    """Run a query on a table the file must have, given what else it holds."""
    try:
        return await (await src.execute(sql, params)).fetchall()
    except aiosqlite.OperationalError as exc:
        if "no such table" in str(exc).lower():
            raise HTTPException(400, INCONSISTENT_FILE_MESSAGE) from exc
        raise


async def _copy_runs(
    src, dst, source_project_id: int, target_project_id: int, doc_map: dict, code_map: dict
) -> dict[int, int]:
    """Copy model coding runs and their read documents; return the run ID map.

    The run's uuid stays the same (programs address a run by it). Its captured codebook
    is a historical record and is copied unchanged, including any IDs inside it.
    """
    run_map: dict[int, int] = {}
    runs = await _rows_if_table(
        src, "SELECT * FROM coding_run WHERE project_id=? ORDER BY id", (source_project_id,)
    )
    for run in runs:
        cursor = await dst.execute(
            "INSERT INTO coding_run (project_id, uuid, label, model, instructions, settings, "
            "codebook, allow_new_codes, proposed_parent_code_id, status, note, started_at, "
            "last_activity_at, finished_at, deleted_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                target_project_id,
                _value(run, "uuid") or str(uuid.uuid4()),
                _value(run, "label", "") or "",
                _value(run, "model", "") or "",
                _value(run, "instructions", "") or "",
                _value(run, "settings", "{}") or "{}",
                _value(run, "codebook"),
                _value(run, "allow_new_codes", 0) or 0,
                code_map.get(_value(run, "proposed_parent_code_id")),
                _value(run, "status", "finished") or "finished",
                _value(run, "note", "") or "",
                _value(run, "started_at"),
                _value(run, "last_activity_at"),
                _value(run, "finished_at"),
                _value(run, "deleted_at"),
            ),
        )
        run_map[run["id"]] = cursor.lastrowid

    if run_map:
        # A file that has runs has the table of what they read; it is not optional then.
        rows = []
        for chunk in id_chunks(list(run_map)):
            placeholders = ",".join("?" * len(chunk))
            rows += await _rows_of_required_table(
                src,
                f"SELECT * FROM coding_run_document WHERE run_id IN ({placeholders})",
                chunk,
            )
        for row in rows:
            new_doc = doc_map.get(row["document_id"])
            if new_doc is None:
                continue
            await dst.execute(
                "INSERT INTO coding_run_document (run_id, document_id, text_hash, "
                "processed_at, submitted, accepted, refused, raw_response) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_map[row["run_id"]],
                    new_doc,
                    _value(row, "text_hash"),
                    _value(row, "processed_at"),
                    _value(row, "submitted", 0) or 0,
                    _value(row, "accepted", 0) or 0,
                    _value(row, "refused", "[]") or "[]",
                    _value(row, "raw_response"),
                ),
            )
    return run_map


async def _copy_coding_fields(
    src, dst, source_project_id: int, target_project_id: int, coding_map: dict
) -> None:
    """Copy a project's coding fields and the answers of the copied codings."""
    fields = await _rows_if_table(
        src, "SELECT * FROM coding_field WHERE project_id=? ORDER BY id", (source_project_id,)
    )
    field_map: dict[int, int] = {}
    for field in fields:
        cursor = await dst.execute(
            "INSERT INTO coding_field (uid, project_id, name, kind, sort_order, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                _value(field, "uid"),
                target_project_id,
                field["name"],
                _value(field, "kind", "text") or "text",
                _value(field, "sort_order", 0) or 0,
                _value(field, "created_at"),
            ),
        )
        field_map[field["id"]] = cursor.lastrowid
    if not field_map:
        return
    # A file that has coding fields has the table of their answers.
    rows = []
    for chunk in id_chunks(list(field_map)):
        placeholders = ",".join("?" * len(chunk))
        rows += await _rows_of_required_table(
            src,
            f"SELECT coding_id, field_id, value FROM coding_field_value "
            f"WHERE field_id IN ({placeholders})",
            chunk,
        )
    await dst.executemany(
        "INSERT INTO coding_field_value (coding_id, field_id, value) VALUES (?, ?, ?)",
        [
            (coding_map[row["coding_id"]], field_map[row["field_id"]], row["value"])
            for row in rows
            if row["coding_id"] in coding_map
        ],
    )


async def _copy_project_contents(
    src,
    dst,
    source_project,
    target_project_id: int,
    snapshots: list[dict],
):
    """Copy one project's child records while remapping every internal ID."""
    source_project_id = source_project["id"]

    cursor = await src.execute("SELECT * FROM document WHERE project_id=?", (source_project_id,))
    docs = await cursor.fetchall()
    doc_map: dict[int, int] = {}
    for doc in docs:
        cursor = await dst.execute(
            "INSERT INTO document (uid, project_id, name, content, source_type, transcript, "
            "transcript_info, label, exclude_from_ai, created_at, modified_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _value(doc, "uid"),
                target_project_id,
                doc["name"],
                doc["content"],
                _value(doc, "source_type", "text"),
                _value(doc, "transcript"),
                _value(doc, "transcript_info"),
                _value(doc, "label", "") or "",
                _value(doc, "exclude_from_ai", 0) or 0,
                _value(doc, "created_at"),
                _value(doc, "modified_at"),
            ),
        )
        doc_map[doc["id"]] = cursor.lastrowid

    try:
        for old_doc_id, new_doc_id in doc_map.items():
            cursor = await src.execute(
                "SELECT key, value FROM document_variable WHERE document_id=?", (old_doc_id,)
            )
            for variable in await cursor.fetchall():
                await dst.execute(
                    "INSERT INTO document_variable (document_id, key, value) VALUES (?, ?, ?)",
                    (new_doc_id, variable["key"], variable["value"]),
                )
    except aiosqlite.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise

    source_batches = []
    try:
        cursor = await src.execute(
            "SELECT * FROM code_deletion_batch WHERE project_id=?",
            (source_project_id,),
        )
        source_batches = await cursor.fetchall()
    except aiosqlite.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise
    batch_map = {batch["id"]: str(uuid.uuid4()) for batch in source_batches}

    cursor = await src.execute("SELECT * FROM code WHERE project_id=?", (source_project_id,))
    source_codes = await cursor.fetchall()
    code_map: dict[int, int] = {}
    for code in source_codes:
        cursor = await dst.execute(
            "INSERT INTO code (uid, project_id, parent_id, name, description, color, "
            "sort_order, created_at, deleted_at, deletion_batch_id) "
            "VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)",
            (
                _value(code, "uid"),
                target_project_id,
                code["name"],
                _value(code, "description", "") or "",
                _value(code, "color", "#6366f1") or "#6366f1",
                _value(code, "sort_order", 0) or 0,
                _value(code, "created_at"),
                _value(code, "deleted_at"),
                batch_map.get(_value(code, "deletion_batch_id")),
            ),
        )
        code_map[code["id"]] = cursor.lastrowid
    looped = _codes_in_parent_loops(source_codes)
    for code in source_codes:
        parent_id = _value(code, "parent_id")
        if parent_id in code_map and code["id"] not in looped:
            await dst.execute(
                "UPDATE code SET parent_id=? WHERE id=?",
                (code_map[parent_id], code_map[code["id"]]),
            )

    for batch in source_batches:
        root_code_id = code_map.get(batch["root_code_id"])
        if root_code_id is not None:
            await dst.execute(
                "INSERT INTO code_deletion_batch "
                "(uid, id, project_id, root_code_id, deleted_at) VALUES (?, ?, ?, ?, ?)",
                (
                    _value(batch, "uid"),
                    batch_map[batch["id"]],
                    target_project_id,
                    root_code_id,
                    batch["deleted_at"],
                ),
            )

    run_map = await _copy_runs(src, dst, source_project_id, target_project_id, doc_map, code_map)

    coding_map: dict[int, int] = {}
    if doc_map:
        # By project, not by a list of document IDs (SQLite limits the values per query).
        cursor = await src.execute(
            "SELECT cg.* FROM coding cg JOIN document d ON d.id=cg.document_id "
            "WHERE d.project_id=?",
            (source_project_id,),
        )
        for coding in await cursor.fetchall():
            new_doc = doc_map.get(coding["document_id"])
            new_code = code_map.get(coding["code_id"])
            if new_doc is None or new_code is None:
                continue
            # A coding made by a model, or accepted from one, must keep saying so. If its
            # run is missing from the file, importing it would make it a coding by hand.
            for column in ("run_id", "accepted_from_run_id"):
                if _value(coding, column) is not None and _value(coding, column) not in run_map:
                    raise HTTPException(400, INCONSISTENT_FILE_MESSAGE)
            cursor = await dst.execute(
                "INSERT INTO coding (document_id, code_id, start_pos, end_pos, selected_text, "
                "coder, created_at, deleted_at, deletion_batch_id, offset_unit, repair_status, "
                "run_id, accepted_from_run_id, uid, text_version) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    new_doc,
                    new_code,
                    coding["start_pos"],
                    coding["end_pos"],
                    coding["selected_text"],
                    _value(coding, "coder", "") or "",
                    _value(coding, "created_at"),
                    _value(coding, "deleted_at"),
                    batch_map.get(_value(coding, "deletion_batch_id")),
                    _value(coding, "offset_unit", "legacy_utf16") or "legacy_utf16",
                    _value(coding, "repair_status"),
                    run_map.get(_value(coding, "run_id")),
                    run_map.get(_value(coding, "accepted_from_run_id")),
                    _value(coding, "uid"),
                    _value(coding, "text_version"),
                ),
            )
            coding_map[coding["id"]] = cursor.lastrowid

    await _copy_coding_fields(src, dst, source_project_id, target_project_id, coding_map)

    try:
        cursor = await src.execute("SELECT * FROM memo WHERE project_id=?", (source_project_id,))
        for memo in await cursor.fetchall():
            await dst.execute(
                "INSERT INTO memo (project_id, document_id, code_id, coding_id, start_pos, "
                "end_pos, title, content, created_at, modified_at, offset_unit, repair_status, "
                "uid, text_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    target_project_id,
                    doc_map.get(_value(memo, "document_id")),
                    code_map.get(_value(memo, "code_id")),
                    coding_map.get(_value(memo, "coding_id")),
                    _value(memo, "start_pos"),
                    _value(memo, "end_pos"),
                    _value(memo, "title", "") or "",
                    _value(memo, "content", "") or "",
                    _value(memo, "created_at"),
                    _value(memo, "modified_at"),
                    _value(memo, "offset_unit", "legacy_utf16") or "legacy_utf16",
                    _value(memo, "repair_status"),
                    _value(memo, "uid"),
                    _value(memo, "text_version"),
                ),
            )
    except aiosqlite.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise

    for snapshot in snapshots:
        await dst.execute(
            "INSERT OR IGNORE INTO project_snapshot "
            "(snapshot_id, project_id, parent_snapshot_id, revision, created_at, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                snapshot["snapshot_id"],
                target_project_id,
                snapshot.get("parent_snapshot_id"),
                snapshot["revision"],
                snapshot["created_at"],
                snapshot.get("created_by", "") or "",
            ),
        )


# The text AQDA embeds for a document: the transcript for audio, else the content.
_EMBEDDED_TEXT_SQL = "CASE WHEN source_type='audio' THEN transcript ELSE content END"


def _text_key(text: str | None) -> str:
    """Identify a document text, to recognize it again under a new document ID."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


async def _set_embeddings_aside(dst, project_id: int) -> dict[str, int]:
    """Keep a project's cached embeddings while a newer version replaces its documents.

    Replacing a project re-creates every document under a new ID, and the cache is deleted
    with the old documents. The rows are copied to a temporary table and the old document
    IDs returned by text, so ``_restore_embeddings`` can hand them to the new documents
    whose text is unchanged. Embeddings stay on this computer; snapshots never carry them.
    """
    await dst.execute("DROP TABLE IF EXISTS temp.aqda_kept_embedding")
    rows = await (
        await dst.execute(
            f"SELECT id, {_EMBEDDED_TEXT_SQL} AS text FROM document WHERE project_id=? "
            "AND id IN (SELECT DISTINCT document_id FROM embedding_cache WHERE project_id=?)",
            (project_id, project_id),
        )
    ).fetchall()
    if not rows:
        return {}
    await dst.execute(
        "CREATE TEMP TABLE aqda_kept_embedding AS "
        "SELECT * FROM embedding_cache WHERE project_id=?",
        (project_id,),
    )
    return {_text_key(row["text"]): row["id"] for row in rows}


async def _restore_embeddings(dst, project_id: int, kept: dict[str, int]) -> None:
    """Give the embeddings set aside to the new documents that have the same text."""
    if not kept:
        return
    from aqda.routers.ai import _chunk_id

    documents = await (
        await dst.execute(
            f"SELECT id, {_EMBEDDED_TEXT_SQL} AS text FROM document WHERE project_id=?",
            (project_id,),
        )
    ).fetchall()
    for document in documents:
        old_id = kept.get(_text_key(document["text"]))
        if old_id is None:
            continue
        chunks = await (
            await dst.execute(
                "SELECT model, start_pos, end_pos, chunk_text, embedding "
                "FROM temp.aqda_kept_embedding WHERE document_id=?",
                (old_id,),
            )
        ).fetchall()
        await dst.executemany(
            "INSERT OR IGNORE INTO embedding_cache "
            "(id, document_id, project_id, model, start_pos, end_pos, chunk_text, embedding) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    # The chunk ID includes the document ID, so it is derived again.
                    _chunk_id(
                        document["id"], chunk["start_pos"], chunk["end_pos"],
                        chunk["model"], chunk["chunk_text"],
                    ),
                    document["id"], project_id, chunk["model"], chunk["start_pos"],
                    chunk["end_pos"], chunk["chunk_text"], chunk["embedding"],
                )
                for chunk in chunks
            ],
        )
    await dst.execute("DROP TABLE IF EXISTS temp.aqda_kept_embedding")


@router.post("/import-db", status_code=201)
async def import_from_db(
    file: UploadFile = File(...),
    mode: str = Form("auto"),
    target_lineage_id: str | None = Form(None),
):
    """Import or safely fast-forward projects from an AQDA snapshot.

    Collaboration snapshots retain a stable lineage and snapshot ancestry. An
    incoming descendant updates the existing project only when its current
    revision still matches a shared ancestor. Divergent work is never overwritten.
    Legacy databases without lineage metadata continue to import as new projects.
    """
    content = await file.read()
    return await import_package_bytes(content, mode, target_lineage_id)


async def import_package_bytes(
    content: bytes,
    mode: str = "auto",
    target_lineage_id: str | None = None,
    copy_label: str = "separate copy",
    only_if_revision: int | None = None,
    only_if_head: str | None = None,
    only_lineage_id: str | None = None,
):
    """Internal import entry point used by uploads and shared-folder sync.

    ``only_lineage_id`` limits the import to one project of the file, whatever else the
    file holds: the shared-folder sync names the project it looked at.

    ``copy_label`` names a project kept beside the local one (mode "copy").

    ``only_if_revision`` and ``only_if_head`` (mode "replace") refuse the replacement when
    the local project has changed since the caller looked at it, for example since it was
    set aside as an archive copy. The revision tells an edit, the version (head snapshot)
    that the project was replaced by another one of the same revision.
    """
    if mode not in {"auto", "copy", "replace"}:
        raise HTTPException(400, "Import mode must be 'auto', 'copy', or 'replace'")
    if mode in {"copy", "replace"} and not target_lineage_id:
        raise HTTPException(400, "A target project lineage is required for conflict resolution")
    if not content:
        raise HTTPException(400, "The project file is empty")
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")

    imported: list[dict] = []
    conflicts: list[dict] = []
    unchanged: list[dict] = []
    backup_path: str | None = None
    src = dst = None
    try:
        # Written inside the block that removes the file: a full disk must not leave a
        # part of someone's project behind.
        with tmp:
            tmp.write(content)
        src = await aiosqlite.connect(tmp.name)
        src.row_factory = aiosqlite.Row
        # First statement on a file from outside: nothing in its schema is trusted.
        await src.execute("PRAGMA trusted_schema=OFF")
        dst = await get_db()

        try:
            try:
                check = await (await src.execute("PRAGMA quick_check")).fetchone()
                if not check or check[0] != "ok":
                    raise HTTPException(400, "The project snapshot is incomplete or corrupted")
                await _refuse_unsafe_package(src)
                try:
                    cursor = await src.execute("SELECT * FROM project WHERE deleted_at IS NULL")
                except aiosqlite.OperationalError as exc:
                    if "no such column" not in str(exc).lower():
                        raise
                    cursor = await src.execute("SELECT * FROM project")
                source_projects = await cursor.fetchall()
            except aiosqlite.DatabaseError:
                # Raised by the very first statement when the file is not a database at all.
                raise HTTPException(
                    400,
                    "Not an AQDA project file. Expected an .aqda file "
                    "(from Export → Save a copy to send) or an AQDA database.",
                )

            incoming_format = await _check_newer_format(src)

            states = {
                source_project["id"]: await _incoming_state(src, source_project)
                for source_project in source_projects
            }

            # Decide what happens to each project in the file (create, copy, update) and
            # refuse what must not happen. It only reads, and is done twice: once to know
            # whether a backup is needed, and again inside the write step, where it counts.
            async def plan_import():
                plans, conflicts, unchanged = [], [], []
                for source_project in source_projects:
                    lineage_id = _value(source_project, "lineage_id")
                    if mode in {"copy", "replace"} and lineage_id != target_lineage_id:
                        continue
                    if only_lineage_id is not None and lineage_id != only_lineage_id:
                        continue
                    incoming_revision = int(_value(source_project, "revision", 0) or 0)
                    incoming_head = _value(source_project, "head_snapshot_id")
                    snapshots = await _source_snapshots(src, source_project["id"])
                    incoming_state = states[source_project["id"]]

                    local_project = None
                    if lineage_id and mode in {"auto", "replace"}:
                        cursor = await dst.execute(
                            "SELECT * FROM project WHERE lineage_id=?", (lineage_id,)
                        )
                        local_project = await cursor.fetchone()

                    if local_project:
                        if mode == "replace":
                            if (
                                only_if_revision is not None
                                and local_project["revision"] != only_if_revision
                            ) or (
                                only_if_head is not None
                                and local_project["head_snapshot_id"] != only_if_head
                            ):
                                raise HTTPException(
                                    409,
                                    f"“{local_project['name']}” was changed while AQDA prepared "
                                    "this step, so nothing was replaced. Try again.",
                                )
                            plans.append(("update", source_project, local_project, snapshots))
                            continue
                        # Two versions of one project can be combined when both carry
                        # the history of changes of the same start of sharing.
                        relation = await _relation(dst, local_project, incoming_state)
                        if local_project["deleted_at"] is None and relation == "combine":
                            plans.append(("combine", source_project, local_project, snapshots))
                        elif local_project["deleted_at"] is None and relation != "conflict":
                            unchanged.append({
                                "id": local_project["id"],
                                "name": local_project["name"],
                                "lineage_id": lineage_id,
                                "reason": relation,
                            })
                        else:
                            latest = next(
                                (s for s in snapshots if s["snapshot_id"] == incoming_head), {}
                            )
                            conflicts.append({
                                # How the local project relates to the incoming version
                                # (combine, unchanged or conflict), for a caller that may
                                # bring a project back from the Trash.
                                "relation": relation,
                                "id": local_project["id"],
                                "name": local_project["name"],
                                "incoming_name": source_project["name"],
                                "lineage_id": lineage_id,
                                "local_revision": local_project["revision"],
                                "incoming_revision": incoming_revision,
                                "incoming_coder": latest.get("created_by", ""),
                                "trashed": local_project["deleted_at"] is not None,
                            })
                    else:
                        plans.append(("copy" if mode == "copy" else "create", source_project, None, snapshots))

                # Checked before the backup, so a refused update leaves no trace at all.
                # Replacing a project re-creates every record ID, which a model run in
                # progress would not survive; a new project from the file is always fine.
                for action, _, local_project, _ in plans:
                    if action in ("update", "combine"):
                        await refuse_while_run_in_progress(
                            dst, [local_project["id"]],
                            f"replace the contents of “{local_project['name']}”",
                        )
                        # The same holds for a recording that is being transcribed.
                        refuse_while_transcribing(
                            [local_project["id"]],
                            f"replace the contents of “{local_project['name']}”",
                        )
                        if action == "update":
                            await _check_older_format(dst, incoming_format, local_project)
                return plans, conflicts, unchanged

            keep_row = await (
                await dst.execute("SELECT value FROM setting WHERE key='shared_update_backups'")
            ).fetchone()
            keep = int(keep_row["value"]) if keep_row and keep_row["value"].isdigit() else 10

            # A backup is a full copy of the database and takes a while on a large one. It
            # is taken before the write slot, so that other saves do not wait for it. It
            # holds everything as long as the projects to be replaced have not changed
            # since, which the revision numbers and versions remembered here tell.
            early_plans, _, _ = await plan_import()
            def state(local_project):
                return (local_project["revision"], local_project["head_snapshot_id"])

            backed_up = {
                local_project["id"]: state(local_project)
                for action, _, local_project, _ in early_plans
                if action in ("update", "combine")
            }
            if backed_up:
                backup_path = str(await asyncio.to_thread(create_shared_update_backup, keep))

            # Reserve the write slot before the plan that counts is made. This keeps
            # classification and replacement atomic with respect to every other browser
            # request that could edit the project.
            await dst.execute("BEGIN IMMEDIATE")
            plans, conflicts, unchanged = await plan_import()
            updated = [
                local_project for action, _, local_project, _ in plans
                if action in ("update", "combine")
            ]
            if not updated:
                backup_path = None
            elif any(backed_up.get(row["id"]) != state(row) for row in updated):
                # Something was edited in the moment between: the backup is taken again.
                backup_path = str(await asyncio.to_thread(create_shared_update_backup, keep))

            for action, source_project, local_project, snapshots in plans:
                incoming_lineage = _value(source_project, "lineage_id")
                incoming_revision = int(_value(source_project, "revision", 0) or 0)
                incoming_head = _value(source_project, "head_snapshot_id")

                note = None
                if action == "combine":
                    # The colleague's work is combined into the project where it lies:
                    # records keep their IDs, and nothing of either side is replaced.
                    project_id = local_project["id"]
                    note = await shared_state.receive_state(
                        dst, project_id, states[source_project["id"]],
                        _texts_of(src, source_project["id"]),
                    )
                    name = local_project["name"]
                    if note is None:
                        unchanged.append({
                            "id": project_id, "name": name, "lineage_id": incoming_lineage,
                            "reason": "local_newer",
                        })
                        continue
                elif action == "update":
                    project_id = local_project["id"]
                    kept_embeddings = await _set_embeddings_aside(dst, project_id)
                    await _delete_project_contents(dst, project_id)
                    await dst.execute(
                        "UPDATE project SET name=?, description=?, created_at=?, modified_at=?, "
                        "deleted_at=NULL, revision=?, head_snapshot_id=? WHERE id=?",
                        (
                            source_project["name"],
                            _value(source_project, "description", "") or "",
                            _value(source_project, "created_at"),
                            _value(source_project, "modified_at"),
                            incoming_revision,
                            incoming_head,
                            project_id,
                        ),
                    )
                    await _copy_project_contents(
                        src, dst, source_project, project_id, snapshots
                    )
                    await _restore_embeddings(dst, project_id, kept_embeddings)
                    await shared_state.adopt_state(dst, project_id, states[source_project["id"]])
                    name = source_project["name"]
                else:
                    if action == "copy":
                        lineage_id = str(uuid.uuid4())
                        revision = 0
                        head_snapshot_id = None
                        history = []
                        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                        head = next(
                            (item for item in snapshots if item["snapshot_id"] == incoming_head),
                            {},
                        )
                        creator = head.get("created_by", "")
                        source = f" from {creator}" if creator else ""
                        suffix = f" ({copy_label}{source}, {stamp})"
                    else:
                        lineage_id = incoming_lineage or str(uuid.uuid4())
                        revision = incoming_revision
                        head_snapshot_id = incoming_head
                        history = snapshots
                        suffix = ""
                    name = await _unique_project_name(dst, source_project["name"], suffix)
                    cursor = await dst.execute(
                        "INSERT INTO project (name, description, created_at, modified_at, "
                        "lineage_id, revision, head_snapshot_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            name,
                            _value(source_project, "description", "") or "",
                            _value(source_project, "created_at"),
                            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                            lineage_id,
                            revision,
                            head_snapshot_id,
                        ),
                    )
                    project_id = cursor.lastrowid
                    await _copy_project_contents(
                        src, dst, source_project, project_id, history
                    )
                    if action == "create":
                        await shared_state.adopt_state(
                            dst, project_id, states[source_project["id"]]
                        )

                imported.append({
                    "id": project_id,
                    "name": name,
                    "action": "update" if action == "combine" else action,
                    "combined": action == "combine",
                    "note": note,
                    "lineage_id": (
                        incoming_lineage if action in ("update", "combine") else lineage_id
                    ),
                })

            if imported:
                from aqda.services.offsets import repair_legacy_offsets

                await repair_legacy_offsets(dst, [item["id"] for item in imported])
            await dst.commit()
        except Exception:
            if dst and dst.in_transaction:
                await dst.rollback()
            raise
    finally:
        if src:
            await src.close()
        if dst:
            await dst.close()
        Path(tmp.name).unlink(missing_ok=True)

    if any(item["action"] == "update" for item in imported):
        # A colleague's version without a recording the old one held leaves its room unused.
        await asyncio.to_thread(db_module.compact_database)
    return {
        "imported": imported,
        "conflicts": conflicts,
        "unchanged": unchanged,
        "count": len(imported),
        "backup_path": backup_path,
    }
