"""Automatic shared-folder collaboration using immutable project snapshots."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import stat as stat_module
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException

from aqda.db import (
    SNAPSHOT_FORMAT,
    UNSAFE_PACKAGE_SQL,
    create_daily_backup,
    get_db,
    read_snapshot_format,
)
from aqda.services.transcription import (
    TranscriptionInProgressError,
    refuse_while_transcribing,
    transcription_in_progress,
)
from aqda.services.coding_runs import (
    RUN_PAUSE_PREFIX,
    RunInProgressError,
    refuse_while_run_in_progress,
    run_in_progress_label,
    run_pause_message,
)

SYNC_INTERVAL_SECONDS = 3
PUBLISH_IDLE_SECONDS = 5


@dataclass(frozen=True)
class SnapshotInfo:
    path: Path
    lineage_id: str
    head_snapshot_id: str
    revision: int
    name: str
    created_at: str
    created_by: str
    parent_by_id: dict[str, str | None]
    mtime_ns: int
    snapshot_format: int = 1


_sync_lock = asyncio.Lock()
_sync_task: asyncio.Task | None = None
_stop_event: asyncio.Event | None = None
_snapshot_cache: dict[Path, tuple[tuple[int, int, int], SnapshotInfo]] = {}
_global_sync_error: str | None = None
_last_sync_check_at: str | None = None
_last_daily_backup_day: str | None = None
logger = logging.getLogger(__name__)


def _inspect_snapshot(path: Path) -> SnapshotInfo:
    """Read and verify snapshot metadata without modifying the shared file."""
    uri = f"file:{quote(str(path))}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        # First statement on a file from outside: nothing in its schema is trusted.
        connection.execute("PRAGMA trusted_schema=OFF")
        check = connection.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise ValueError("snapshot integrity check failed")
        if connection.execute(UNSAFE_PACKAGE_SQL).fetchone()[0]:
            raise ValueError("not a project file written by AQDA")
        projects = connection.execute(
            "SELECT id, name, lineage_id, revision, head_snapshot_id FROM project "
            "WHERE deleted_at IS NULL ORDER BY id LIMIT 2"
        ).fetchall()
        # AQDA writes one project per file. A file with several is not taken for a version
        # of this project: importing it would bring in projects nobody shared here.
        if len(projects) != 1:
            raise ValueError("not a collaboration snapshot")
        project = projects[0]
        if not project["lineage_id"] or not project["head_snapshot_id"]:
            raise ValueError("not a collaboration snapshot")
        rows = connection.execute(
            "SELECT snapshot_id, parent_snapshot_id, created_at, created_by "
            "FROM project_snapshot WHERE project_id=?",
            (project["id"],),
        ).fetchall()
        parent_by_id = {row["snapshot_id"]: row["parent_snapshot_id"] for row in rows}
        head = next(
            (row for row in rows if row["snapshot_id"] == project["head_snapshot_id"]),
            None,
        )
        if head is None:
            raise ValueError("snapshot head is missing from its history")
        return SnapshotInfo(
            path=path,
            lineage_id=project["lineage_id"],
            head_snapshot_id=project["head_snapshot_id"],
            revision=int(project["revision"] or 0),
            name=project["name"],
            created_at=head["created_at"] or "",
            created_by=head["created_by"] or "",
            parent_by_id=parent_by_id,
            mtime_ns=path.stat().st_mtime_ns,
            snapshot_format=read_snapshot_format(connection),
        )
    finally:
        connection.close()


def _inspect_snapshot_bytes(data: bytes) -> SnapshotInfo:
    """Inspect the exact bytes read from a writer file, not a later replacement."""
    temp = tempfile.NamedTemporaryFile(delete=False, suffix=".aqda")
    try:
        temp.write(data)
        temp.close()
        return _inspect_snapshot(Path(temp.name))
    finally:
        if not temp.closed:
            temp.close()
        Path(temp.name).unlink(missing_ok=True)


# Whether a path is an ordinary file: not a link (which could point anywhere on this
# computer) and not a special file (which could keep AQDA waiting forever).
def _is_plain_file(path: Path) -> bool:
    try:
        return stat_module.S_ISREG(path.lstat().st_mode) and not _folders_are_links(path)
    except OSError:
        return False


# Whether a project file sits in linked folders: its `snapshots` folder or the project
# folder above it. (The collaboration location itself may be a link the researcher made.)
def _folders_are_links(path: Path) -> bool:
    return path.parent.is_symlink() or path.parent.parent.is_symlink()


# Read a writer file and make sure it still holds the version that was inspected. A cloud
# client may replace the file between the two steps; it is then left alone for this pass
# (None) and looked at afresh on the next one.
async def _read_inspected(info: SnapshotInfo) -> bytes | None:
    try:
        if not _is_plain_file(info.path):
            raise OSError("not a plain file")
        data = await asyncio.to_thread(info.path.read_bytes)
        read = await asyncio.to_thread(_inspect_snapshot_bytes, data)
    except (OSError, sqlite3.DatabaseError, ValueError):
        _snapshot_cache.pop(info.path, None)
        return None
    if read.head_snapshot_id != info.head_snapshot_id or read.lineage_id != info.lineage_id:
        _snapshot_cache.pop(info.path, None)
        return None
    return data


async def _snapshot_infos(folder: Path) -> list[SnapshotInfo]:
    snapshot_dir = folder / "snapshots"
    # Project files are plain files in a plain folder. A link placed in a shared folder
    # could point anywhere on this computer, so links and special files are not opened.
    if folder.is_symlink() or snapshot_dir.is_symlink() or not snapshot_dir.is_dir():
        return []
    infos: list[SnapshotInfo] = []
    for path in sorted(snapshot_dir.glob("*.aqda")):
        try:
            stat = path.lstat()
            if not stat_module.S_ISREG(stat.st_mode):
                continue
            # The file's identity is part of the key: some drives keep times only to the
            # second, and two versions of a project often have the same size.
            key = (stat.st_size, stat.st_mtime_ns, stat.st_ino)
            cached = _snapshot_cache.get(path)
            if cached and cached[0] == key:
                infos.append(cached[1])
                continue
            info = await asyncio.to_thread(_inspect_snapshot, path)
            _snapshot_cache[path] = (key, info)
            infos.append(info)
        except (OSError, sqlite3.DatabaseError, ValueError):
            # A cloud provider may briefly expose an incomplete download. It is
            # ignored now and retried on the next sync pass.
            continue
    return infos


def _head_infos(infos: list[SnapshotInfo], lineage_id: str | None = None) -> list[SnapshotInfo]:
    relevant = [item for item in infos if not lineage_id or item.lineage_id == lineage_id]
    by_head: dict[str, SnapshotInfo] = {}
    for item in relevant:
        previous = by_head.get(item.head_snapshot_id)
        if previous is None or item.mtime_ns > previous.mtime_ns:
            by_head[item.head_snapshot_id] = item

    ancestor_ids: set[str] = set()
    for item in by_head.values():
        current = item.parent_by_id.get(item.head_snapshot_id)
        seen: set[str] = set()
        while current and current not in seen:
            seen.add(current)
            ancestor_ids.add(current)
            current = item.parent_by_id.get(current)

    heads = [item for snapshot_id, item in by_head.items() if snapshot_id not in ancestor_ids]
    return sorted(heads, key=lambda item: (item.created_at, item.mtime_ns), reverse=True)


async def get_shared_root() -> Path | None:
    db = await get_db()
    try:
        row = await (
            await db.execute("SELECT value FROM setting WHERE key='shared_folder'")
        ).fetchone()
        value = (row["value"] if row else "").strip()
        if value:
            return Path(value).expanduser().resolve()
    finally:
        await db.close()
    roots = await get_shared_roots()
    return roots[0] if roots else None


async def get_shared_roots() -> list[Path]:
    """Return every saved collaboration location plus roots used by linked projects."""
    db = await get_db()
    try:
        rows = await (
            await db.execute(
                "SELECT key, value FROM setting "
                "WHERE key IN ('shared_folder', 'shared_folders')"
            )
        ).fetchall()
        settings = {row["key"]: row["value"] for row in rows}
        project_rows = await (
            await db.execute(
                "SELECT shared_folder FROM project WHERE shared_folder IS NOT NULL "
                "AND deleted_at IS NULL"
            )
        ).fetchall()
    finally:
        await db.close()

    values: list[str] = []
    try:
        saved = json.loads(settings.get("shared_folders", "[]"))
        if isinstance(saved, list):
            values.extend(str(item) for item in saved if isinstance(item, str))
    except (TypeError, ValueError):
        pass
    legacy = settings.get("shared_folder", "").strip()
    if legacy:
        values.append(legacy)
    for row in project_rows:
        values.append(str(Path(row["shared_folder"]).expanduser().resolve().parent))

    roots: list[Path] = []
    seen: set[str] = set()
    for value in values:
        if not value.strip():
            continue
        root = Path(value).expanduser().resolve()
        key = str(root)
        if key not in seen:
            seen.add(key)
            roots.append(root)
    return roots


async def set_shared_root(path: str) -> Path:
    # An empty path would mean the folder AQDA happens to be started from.
    if not path.strip():
        raise HTTPException(400, "Choose a folder for collaboration")
    root = Path(path.strip()).expanduser().resolve()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        # The path names a file, or a place where no folder can be made.
        raise HTTPException(400, f"AQDA cannot use that as a folder: {exc}") from exc
    if not root.is_dir():
        raise HTTPException(400, "The collaboration location must be a folder")
    try:
        # A new file under a name nobody can prepare: an existing file or link is never
        # written to.
        with tempfile.NamedTemporaryFile(dir=root, prefix=".aqda-write-test-") as stream:
            stream.write(b"ok")
    except OSError as exc:
        raise HTTPException(400, f"AQDA cannot write to that folder: {exc}") from exc

    existing = await get_shared_roots()
    saved = [str(root), *(str(item) for item in existing if item != root)]
    db = await get_db()
    try:
        await db.execute(
            "INSERT OR REPLACE INTO setting (key, value) VALUES ('shared_folder', ?)",
            (str(root),),
        )
        await db.execute(
            "INSERT OR REPLACE INTO setting (key, value) VALUES ('shared_folders', ?)",
            (json.dumps(saved),),
        )
        await db.commit()
    finally:
        await db.close()
    return root


async def remove_shared_root(path: str) -> None:
    target = Path(path).expanduser().resolve()
    db = await get_db()
    try:
        linked = await (
            await db.execute(
                "SELECT id, name, shared_folder FROM project "
                "WHERE shared_folder IS NOT NULL AND deleted_at IS NULL"
            )
        ).fetchall()
        in_use = [
            row
            for row in linked
            if Path(row["shared_folder"]).expanduser().resolve().parent == target
        ]
        if in_use:
            names = ", ".join(row["name"] for row in in_use[:3])
            raise HTTPException(
                409,
                f"Stop sharing linked projects from this location first: {names}",
            )
    finally:
        await db.close()

    remaining = [root for root in await get_shared_roots() if root != target]
    db = await get_db()
    try:
        await db.execute(
            "INSERT OR REPLACE INTO setting (key, value) VALUES ('shared_folders', ?)",
            (json.dumps([str(root) for root in remaining]),),
        )
        current = await (
            await db.execute("SELECT value FROM setting WHERE key='shared_folder'")
        ).fetchone()
        if current and Path(current["value"]).expanduser().resolve() == target:
            replacement = str(remaining[0]) if remaining else ""
            await db.execute(
                "INSERT OR REPLACE INTO setting (key, value) "
                "VALUES ('shared_folder', ?)",
                (replacement,),
            )
        await db.commit()
    finally:
        await db.close()


def _folder_component(name: str) -> str:
    cleaned = re.sub(r"[<>:\"/\\|?*\x00-\x1f]", "-", name).strip(" .")
    return cleaned[:80] or "AQDA Project"


def _new_project_folder(root: Path, name: str) -> Path:
    base = _folder_component(name)
    candidate = root / f"{base}.aqda-project"
    counter = 2
    while candidate.exists():
        candidate = root / f"{base} ({counter}).aqda-project"
        counter += 1
    (candidate / "snapshots").mkdir(parents=True)
    return candidate


def _project_folder_for_share(root: Path, project) -> Path:
    previous = project["shared_previous_folder"]
    if previous:
        candidate = Path(previous).expanduser().resolve()
        if candidate.is_relative_to(root) and candidate.name.endswith(".aqda-project"):
            (candidate / "snapshots").mkdir(parents=True, exist_ok=True)
            return candidate
    return _new_project_folder(root, project["name"])


async def _project_row(project_id: int):
    db = await get_db()
    try:
        return await (
            await db.execute("SELECT * FROM project WHERE id=?", (project_id,))
        ).fetchone()
    finally:
        await db.close()


async def _update_sync_state(project_id: int, **fields) -> None:
    if not fields:
        return
    db = await get_db()
    try:
        assignments = ", ".join(f"{key}=?" for key in fields)
        await db.execute(
            f"UPDATE project SET {assignments} WHERE id=?",
            [*fields.values(), project_id],
        )
        await db.commit()
    finally:
        await db.close()


async def _device_id() -> str:
    db = await get_db()
    try:
        row = await (
            await db.execute("SELECT value FROM setting WHERE key='device_id'")
        ).fetchone()
        if not row or not row["value"]:
            raise RuntimeError("AQDA installation ID is missing")
        return row["value"]
    finally:
        await db.close()


def _write_snapshot(
    folder: Path,
    writer_id: str,
    snapshot_id: str,
    revision: int,
    data: bytes,
) -> Path:
    snapshot_dir = folder / "snapshots"
    if folder.is_symlink() or snapshot_dir.is_symlink():
        # A link here would send this computer's version to some other place.
        raise OSError("The shared project's folder is a link, not a folder")
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    safe_writer = re.sub(r"[^A-Za-z0-9_-]", "-", writer_id)
    final_path = snapshot_dir / f"writer-{safe_writer}.aqda"
    temp_path = snapshot_dir / f".{snapshot_id}.{os.getpid()}.tmp"
    try:
        with temp_path.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, final_path)
    finally:
        temp_path.unlink(missing_ok=True)
    return final_path


def _writer_snapshot_path(folder: Path, writer_id: str) -> Path:
    safe_writer = re.sub(r"[^A-Za-z0-9_-]", "-", writer_id)
    return folder / "snapshots" / f"writer-{safe_writer}.aqda"


# Whether the folder already holds the project's current version from this computer. The
# revision alone does not say so: a project replaced by another version of the same
# revision (taking over a colleague's version, or a file imported by hand) is a different
# version under the same number.
def _is_published(project) -> bool:
    if project["shared_last_published_revision"] is None:
        return False
    if project["shared_last_published_revision"] != project["revision"]:
        return False
    # A project without a recorded version (replaced by a file that was never exported) has
    # yet to be written to the folder; publishing gives it one.
    head = project["head_snapshot_id"]
    return bool(head) and head == project["shared_last_snapshot_id"]


async def _publish_project(
    project_id: int, force: bool = False, keep_status: bool = False
) -> dict:
    """Write the project's current version to its folder.

    A successful publish clears the project's status line, unless ``keep_status`` is set:
    a sync pass works its status out once, at its end.
    """
    project = await _project_row(project_id)
    if not project or not project["shared_folder"]:
        raise HTTPException(404, "Project is not linked to a collaboration folder")
    if not force and _is_published(project):
        return {"published": False, "revision": project["revision"]}

    from aqda.routers.export import build_aqda_snapshot

    data, exported_project, snapshot_id = await build_aqda_snapshot(project_id)
    folder = Path(project["shared_folder"])
    await asyncio.to_thread(
        write_project_metadata,
        folder,
        exported_project["name"],
        exported_project["lineage_id"],
    )
    writer_id = await _device_id()
    await asyncio.to_thread(
        _write_snapshot,
        folder,
        writer_id,
        snapshot_id,
        int(exported_project["revision"]),
        data,
    )
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    state = {
        "shared_last_published_revision": exported_project["revision"],
        "shared_last_snapshot_id": snapshot_id,
        "shared_last_sync_at": now,
    }
    if not keep_status:
        state["shared_sync_error"] = None
    await _update_sync_state(project_id, **state)
    return {
        "published": True,
        "revision": exported_project["revision"],
        "snapshot_id": snapshot_id,
        "folder": str(folder),
    }


async def share_project(project_id: int, root_path: str | None = None) -> dict:
    async with _sync_lock:
        project = await _project_row(project_id)
        if not project:
            raise HTTPException(404, "Project not found")
        db = await get_db()
        try:
            mirror = await (
                await db.execute(
                    "SELECT 1 FROM shared_conflict_branch "
                    "WHERE conflict_project_id=? AND status='active'",
                    (project_id,),
                )
            ).fetchone()
            # Sharing publishes at once, and a half-finished run should not go out.
            await refuse_while_run_in_progress(db, [project_id], "share this project")
        finally:
            await db.close()
        if mirror:
            raise HTTPException(
                409,
                "This is a reference copy of concurrent work and cannot be shared separately.",
            )
        folder = Path(project["shared_folder"]) if project["shared_folder"] else None
        if folder is not None and root_path:
            requested_root = Path(root_path).expanduser().resolve()
            current_root = folder.expanduser().resolve().parent
            if requested_root != current_root:
                raise HTTPException(
                    409,
                    f'This project is already collaborating from "{current_root}". '
                    "Stop sharing it before choosing another location.",
                )
        if folder is None:
            roots = await get_shared_roots()
            if root_path:
                requested = Path(root_path).expanduser().resolve()
                root = requested if requested in roots else await set_shared_root(root_path)
            elif len(roots) == 1:
                root = roots[0]
            elif not roots:
                raise HTTPException(400, "Add a collaboration location first")
            else:
                raise HTTPException(400, "Choose which collaboration location to use")
            folder = await asyncio.to_thread(_project_folder_for_share, root, project)
            await _update_sync_state(
                project_id,
                shared_folder=str(folder),
                shared_previous_folder=str(folder),
                shared_last_published_revision=None,
                shared_last_snapshot_id=None,
                shared_sync_error=None,
            )
        await asyncio.to_thread(
            write_project_metadata,
            folder,
            project["name"],
            project["lineage_id"],
        )
        result = await _publish_project(project_id, force=True)
        result["project_id"] = project_id
        return result


async def _mark_ignored(project_id: int, snapshot_id: str) -> None:
    db = await get_db()
    try:
        await db.execute(
            "INSERT OR IGNORE INTO shared_ignored_head (project_id, snapshot_id) VALUES (?, ?)",
            (project_id, snapshot_id),
        )
        await db.commit()
    finally:
        await db.close()


async def _ignored_heads(project_id: int) -> set[str]:
    db = await get_db()
    try:
        rows = await (
            await db.execute(
                "SELECT snapshot_id FROM shared_ignored_head WHERE project_id=?",
                (project_id,),
            )
        ).fetchall()
        return {row["snapshot_id"] for row in rows}
    finally:
        await db.close()


MIRROR_REMOVED_MESSAGE = (
    "Concurrent work still exists in the shared folder. Its local reference "
    "copy was removed, so AQDA is no longer recreating it automatically."
)
FOLDER_UNAVAILABLE_MESSAGE = "Collaboration folder is unavailable"


# The status line of a project that has one reference copy of a colleague's version.
def _reference_copy_message(name: str) -> str:
    return (
        f'Concurrent edits detected; “{name}” is the single local '
        "reference copy of the collaborator's branch and will keep updating."
    )


# The status line of a project whose reference copy the researcher has edited.
def _edited_copy_message(name: str) -> str:
    return (
        f'Concurrent work continues, but “{name}” was edited '
        "locally. AQDA will not overwrite those edits; agree which version to keep."
    )


# The concurrent versions of a project that still wait for a decision: those whose
# reference copy exists and is not in the Trash. A copy the researcher removed is a
# decision already taken, and nothing in the interface could resolve it any more.
async def _open_branches(db, project_id: int) -> list:
    return await (
        await db.execute(
            "SELECT b.id, b.conflict_base_revision, mirror.name, mirror.revision "
            "FROM shared_conflict_branch b "
            "JOIN project mirror ON mirror.id=b.conflict_project_id "
            "WHERE b.project_id=? AND b.status='active' AND mirror.deleted_at IS NULL "
            "ORDER BY b.id",
            (project_id,),
        )
    ).fetchall()


# What a project's status line says while concurrent versions wait for a decision, or
# None when none does. Publishing a local edit must not make this notice disappear.
def _open_branches_message(branches: list) -> str | None:
    if not branches:
        return None
    if len(branches) > 1:
        return f"{len(branches)} concurrent versions still need a resolution choice."
    branch = branches[0]
    if branch["revision"] != branch["conflict_base_revision"]:
        return _edited_copy_message(branch["name"])
    return _reference_copy_message(branch["name"])


def _descends_from(info: SnapshotInfo, ancestor_snapshot_id: str) -> bool:
    current: str | None = info.head_snapshot_id
    seen: set[str] = set()
    while current and current not in seen:
        if current == ancestor_snapshot_id:
            return True
        seen.add(current)
        current = info.parent_by_id.get(current)
    return False


async def _active_conflict_branches(project_id: int) -> list[dict]:
    db = await get_db()
    try:
        rows = await (
            await db.execute(
                "SELECT b.*, p.name AS conflict_name, p.revision AS conflict_revision, "
                "p.deleted_at AS conflict_deleted_at FROM shared_conflict_branch b "
                "LEFT JOIN project p ON p.id=b.conflict_project_id "
                "WHERE b.project_id=? AND b.status='active' ORDER BY b.id",
                (project_id,),
            )
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        await db.close()


async def _update_conflict_branch(branch_id: int, **fields) -> None:
    if not fields:
        return
    db = await get_db()
    try:
        assignments = ", ".join(f"{key}=?" for key in fields)
        await db.execute(
            f"UPDATE shared_conflict_branch SET {assignments}, "
            "updated_at=datetime('now') WHERE id=?",
            [*fields.values(), branch_id],
        )
        await db.commit()
    finally:
        await db.close()


async def _refresh_known_conflict_branch(
    project_id: int,
    info: SnapshotInfo,
) -> dict | None:  # the project's own status line is set by the sync pass, not here
    """Update one existing conflict mirror when the remote branch advances.

    Returning ``None`` means this head belongs to no known branch and should go
    through normal conflict classification. Any returned dictionary means the
    head was handled (including a dismissed or locally edited mirror).
    """
    branches = await _active_conflict_branches(project_id)
    branch = next(
        (
            item
            for item in branches
            if item["source_lineage_id"] == info.lineage_id
            and _descends_from(info, item["latest_snapshot_id"])
        ),
        None,
    )
    if branch is None:
        return None

    # The head is marked as handled only once it is: a refused refresh (an older AQDA's
    # version, a model run in the copy) is retried and its message shown on every pass.
    common_updates = {
        "latest_snapshot_id": info.head_snapshot_id,
        "latest_snapshot_path": str(info.path),
    }
    conflict_id = branch["conflict_project_id"]
    if conflict_id is None or branch["conflict_deleted_at"] is not None:
        message = MIRROR_REMOVED_MESSAGE
        await _mark_ignored(project_id, info.head_snapshot_id)
        await _update_conflict_branch(branch["id"], **common_updates)
        return {
            "handled": True,
            "updated": False,
            "reason": "mirror_removed",
            "sync_error": message,
        }

    if branch["conflict_revision"] != branch["conflict_base_revision"]:
        message = _edited_copy_message(branch["conflict_name"])
        await _mark_ignored(project_id, info.head_snapshot_id)
        await _update_conflict_branch(branch["id"], **common_updates)
        return {
            "handled": True,
            "updated": False,
            "reason": "mirror_edited",
            "sync_error": message,
        }

    from aqda.routers.projects import refresh_conflict_copy

    data = await _read_inspected(info)
    if data is None:
        # The file changed while it was read. Nothing is marked as handled, so the next
        # pass sees the newer version.
        return {"handled": True, "updated": False}
    # The copy is replaced only if it is still as this pass found it; the step that replaces
    # it looks again and notes the new state of the branch in the same write.
    refreshed = await refresh_conflict_copy(
        data,
        conflict_id,
        info.lineage_id,
        only_if_revision=branch["conflict_base_revision"],
        branch_id=branch["id"],
        branch_snapshot=(info.head_snapshot_id, str(info.path)),
    )
    if refreshed is None:
        # Edited (or put in the Trash) while the file was read: left as it is. The next
        # pass finds it edited or removed and says so.
        return {
            "handled": True,
            "updated": False,
            "reason": "mirror_edited",
            "sync_error": _edited_copy_message(branch["conflict_name"]),
        }
    await _mark_ignored(project_id, info.head_snapshot_id)
    mirror_message = (
        "Reference copy of concurrent collaborator work. It updates automatically; "
        "agree which version to keep before coding here."
    )
    await _update_sync_state(conflict_id, shared_sync_error=mirror_message)
    return {"handled": True, "updated": True, "project": refreshed}


async def _create_conflict_copy(
    project_id: int, info: SnapshotInfo, data: bytes, set_status: bool = True
) -> dict | None:
    """Keep a collaborator's diverged version beside the local project, as its reference.

    ``data`` is the content of the file that ``info`` describes, read once by the caller.
    A sync pass sets the project's status line itself (``set_status`` false).
    """
    from aqda.routers.projects import import_package_bytes

    # Named like its badge and the documentation: "… (collaborator reference from Ben, date)".
    result = await import_package_bytes(
        data,
        mode="copy",
        target_lineage_id=info.lineage_id,
        copy_label="collaborator reference",
    )
    if not result["imported"]:
        return None
    copied = result["imported"][0]
    copied_project = await _project_row(copied["id"])
    mirror_message = (
        "Reference copy of concurrent collaborator work. It updates automatically; "
        "agree which version to keep before coding here."
    )
    await _update_sync_state(copied["id"], shared_sync_error=mirror_message)
    db = await get_db()
    try:
        await _record_conflict_branch(db, project_id, info, copied["id"], copied_project)
    except Exception:
        # Without its record the copy would not be known as this version's reference, and
        # the next pass would make another one. Take it back; the next pass starts afresh.
        if db.in_transaction:
            await db.rollback()
        await db.execute("DELETE FROM project WHERE id=?", (copied["id"],))
        await db.commit()
        raise
    finally:
        await db.close()
    await _mark_ignored(project_id, info.head_snapshot_id)
    if set_status:
        await _update_sync_state(
            project_id, shared_sync_error=_reference_copy_message(copied["name"])
        )
    return copied


# Note which reference copy stands for which concurrent version.
async def _record_conflict_branch(db, project_id, info, copy_id, copied_project) -> None:
    await db.execute(
        "INSERT INTO shared_conflict_branch "
        "(project_id, source_lineage_id, anchor_snapshot_id, latest_snapshot_id, "
        "latest_snapshot_path, conflict_project_id, conflict_base_revision) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            project_id,
            info.lineage_id,
            info.head_snapshot_id,
            info.head_snapshot_id,
            str(info.path),
            copy_id,
            copied_project["revision"],
        ),
    )
    await db.commit()


def _ready_to_publish(project, force: bool) -> bool:
    if force:
        return True
    try:
        modified = datetime.fromisoformat(project["modified_at"]).replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - modified).total_seconds() >= PUBLISH_IDLE_SECONDS
    except (TypeError, ValueError):
        return True


async def _older_writer_warning(
    project_id: int, folder: Path, infos: list[SnapshotInfo]
) -> str | None:
    """Warn when a collaborator's latest version in the folder came from an older AQDA.

    Such an AQDA drops model coding runs and coding fields when it saves, so the warning
    is shown only for a project that has them. A collaborator who has since updated but
    not saved again still leaves an older file behind, hence the cautious wording.
    """
    project = await _project_row(project_id)
    if not project:
        return None
    own_path = _writer_snapshot_path(folder, await _device_id())
    older = any(
        info.snapshot_format < SNAPSHOT_FORMAT
        and info.lineage_id == project["lineage_id"]
        and info.path != own_path
        for info in infos
    )
    if not older:
        return None
    from aqda.services.coding_fields import project_has_runs_or_fields

    db = await get_db()
    try:
        if not await project_has_runs_or_fields(db, project_id):
            return None
    finally:
        await db.close()
    return (
        "The shared folder holds a version saved by an older AQDA. An older AQDA cannot "
        "keep model coding runs or coding fields; ask collaborators to update AQDA before "
        "they edit this project."
    )


# Return the label of a model run in progress in this project, or None.
async def _run_in_progress(project_id: int) -> str | None:
    db = await get_db()
    try:
        return await run_in_progress_label(db, project_id)
    finally:
        await db.close()


# Show that sync waits for a model run and report the pass as paused.
async def _pause_for_run(
    project_id: int, label: str, imported: list | None = None, conflicts: list | None = None
) -> dict:
    await _update_sync_state(project_id, shared_sync_error=run_pause_message(label))
    return {
        "project_id": project_id,
        "linked": True,
        "paused_for_run": label,
        "imported": imported or [],
        "conflicts": conflicts or [],
        "published": None,
    }


async def _sync_project(
    project_id: int,
    publish: bool = True,
    force_publish: bool = False,
) -> dict:
    project = await _project_row(project_id)
    if not project or not project["shared_folder"]:
        return {"project_id": project_id, "linked": False}
    if transcription_in_progress(project_id):
        # A collaborator's version would re-create the recording under a new ID and the
        # transcript being made would be lost. Skip this pass; the next one is seconds away.
        return {
            "project_id": project_id, "linked": True, "paused_for_transcription": True,
            "imported": [], "conflicts": [], "published": None,
        }
    waiting_for = await _run_in_progress(project_id)
    if waiting_for is not None:
        # A collaborator's version would re-create every ID under the running program,
        # and a half-finished run should not be published: wait until it ends.
        return await _pause_for_run(project_id, waiting_for)
    if (project["shared_sync_error"] or "").startswith(RUN_PAUSE_PREFIX):
        # The run has ended or gone quiet; later steps set a new status if needed.
        await _update_sync_state(project_id, shared_sync_error=None)
    folder = Path(project["shared_folder"])
    if folder.is_symlink() or not folder.is_dir():
        await _update_sync_state(project_id, shared_sync_error=FOLDER_UNAVAILABLE_MESSAGE)
        return {"project_id": project_id, "linked": True, "error": "folder unavailable"}

    infos = await _snapshot_infos(folder)
    heads = _head_infos(infos, project["lineage_id"])
    ignored = await _ignored_heads(project_id)
    imported = []
    conflicts = []
    branch_errors: list[str] = []

    from aqda.routers.projects import (
        NEWER_FORMAT_MESSAGE,
        SnapshotFormatError,
        import_package_bytes,
    )

    for info in heads:
        if info.head_snapshot_id in ignored or info.head_snapshot_id == project["head_snapshot_id"]:
            continue
        if info.snapshot_format > SNAPSHOT_FORMAT:
            # Nothing of it can be applied; say so instead of failing every sync pass.
            branch_errors.append(NEWER_FORMAT_MESSAGE)
            continue
        try:
            handled_branch = await _refresh_known_conflict_branch(project_id, info)
            if handled_branch is not None:
                if handled_branch.get("updated"):
                    conflicts.append(handled_branch["project"])
                if handled_branch.get("sync_error"):
                    branch_errors.append(handled_branch["sync_error"])
                continue
            data = await _read_inspected(info)
            if data is None:
                # Replaced or unreadable just now; the next pass looks at it again.
                continue
            result = await import_package_bytes(
                data, mode="auto", only_lineage_id=info.lineage_id
            )
            if result["conflicts"]:
                copied = await _create_conflict_copy(project_id, info, data, set_status=False)
                if copied:
                    conflicts.append(copied)
        except TranscriptionInProgressError:
            # A transcription started since the check at the top of this pass (here or in a
            # reference copy). Nothing to report: the next pass tries again.
            continue
        except (SnapshotFormatError, RunInProgressError) as exc:
            # An older AQDA's version would drop runs or fields, or a model run started
            # meanwhile (here or in a reference copy): keep the local project, report it,
            # and try again on the next pass.
            branch_errors.append(exc.detail)
            continue
        except (HTTPException, OSError, sqlite3.Error) as exc:
            # One colleague's file that cannot be applied must not keep the other
            # colleagues' versions from arriving, nor this computer's from going out.
            branch_errors.append(str(getattr(exc, "detail", "") or exc))
            continue
        if result["imported"] and not result["conflicts"]:
            imported.extend(result["imported"])
            await _update_sync_state(
                project_id,
                shared_last_published_revision=info.revision,
                shared_last_snapshot_id=info.head_snapshot_id,
                shared_last_sync_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            )
        project = await _project_row(project_id)

    published = None
    if publish:
        project = await _project_row(project_id)
        # A version received from a colleague counts as in the folder without this computer
        # writing it again. That holds only while a file there contains it: the colleague
        # may have stopped sharing and taken their file along, and the folder would be left
        # with this computer's older file.
        in_folder = bool(project) and any(
            info.lineage_id == project["lineage_id"]
            and _descends_from(info, project["head_snapshot_id"])
            for info in infos
        )
        if (
            project
            and (not _is_published(project) or not in_folder)
            and _ready_to_publish(project, force_publish or _is_published(project))
        ):
            # A program may have started a run since the check at the top of this pass.
            waiting_for = await _run_in_progress(project_id)
            if waiting_for is not None:
                return await _pause_for_run(project_id, waiting_for, imported, conflicts)
            published = await _publish_project(
                project_id, force=not in_folder, keep_status=True
            )
    # The status line is written once, here. It names the concurrent versions that still
    # wait for a decision, then what this pass could not do (or that an older AQDA writes to
    # the folder). With nothing to say, a notice from an earlier pass (folder unavailable,
    # a file that could not be applied) no longer holds and goes.
    db = await get_db()
    try:
        waiting = _open_branches_message(await _open_branches(db, project_id))
    finally:
        await db.close()
    notices = [waiting] if waiting else []
    notices.extend(branch_errors)
    warning = await _older_writer_warning(project_id, folder, infos)
    if warning:
        notices.append(warning)
    project = await _project_row(project_id)
    # The notice about a removed reference copy is given when that colleague's version
    # changes, and stays until this computer next sends or receives a version.
    exchanged = bool(imported) or bool(published and published.get("published"))
    if project and not exchanged and MIRROR_REMOVED_MESSAGE in (project["shared_sync_error"] or ""):
        notices.append(MIRROR_REMOVED_MESSAGE)
    message = " ".join(dict.fromkeys(notices)) or None
    if project and project["shared_sync_error"] != message:
        await _update_sync_state(project_id, shared_sync_error=message)
    return {
        "project_id": project_id,
        "linked": True,
        "imported": imported,
        "conflicts": conflicts,
        "published": published,
    }


async def sync_project(project_id: int) -> dict:
    async with _sync_lock:
        try:
            return await _sync_project(project_id, force_publish=True)
        except Exception as exc:
            await _update_sync_state(project_id, shared_sync_error=str(exc))
            raise


async def sync_all_shared_projects(
    publish: bool = True,
    force_publish: bool = False,
) -> list[dict]:
    async with _sync_lock:
        db = await get_db()
        try:
            rows = await (
                await db.execute(
                    "SELECT id FROM project WHERE shared_folder IS NOT NULL "
                    "AND deleted_at IS NULL ORDER BY id"
                )
            ).fetchall()
        finally:
            await db.close()
        results = []
        for row in rows:
            try:
                results.append(
                    await _sync_project(
                        row["id"], publish=publish, force_publish=force_publish
                    )
                )
            except Exception as exc:
                await _update_sync_state(row["id"], shared_sync_error=str(exc))
        return results


async def discover_shared_projects() -> list[dict]:
    roots = [root for root in await get_shared_roots() if root.is_dir()]
    if not roots:
        return []
    db = await get_db()
    try:
        local_rows = await (
            await db.execute(
                "SELECT id, lineage_id, shared_folder FROM project "
                "WHERE deleted_at IS NULL"
            )
        ).fetchall()
        local_by_lineage = {row["lineage_id"]: row for row in local_rows}
    finally:
        await db.close()

    discovered = []
    seen_folders: set[str] = set()
    for root in roots:
        for folder in sorted(root.glob("*.aqda-project")):
            folder_key = str(folder.resolve())
            if folder_key in seen_folders:
                continue
            seen_folders.add(folder_key)
            infos = await _snapshot_infos(folder)
            for lineage_id in sorted({item.lineage_id for item in infos}):
                heads = _head_infos(infos, lineage_id)
                if not heads:
                    continue
                latest = heads[0]
                local = local_by_lineage.get(lineage_id)
                local_shared_folder = (
                    Path(local["shared_folder"]).expanduser().resolve()
                    if local and local["shared_folder"]
                    else None
                )
                discovered.append({
                    "root": str(root),
                    "folder": str(folder),
                    "name": latest.name,
                    "lineage_id": lineage_id,
                    "revision": latest.revision,
                    "updated_at": latest.created_at,
                    "updated_by": latest.created_by,
                    "head_count": len(heads),
                    "local_project_id": local["id"] if local else None,
                    "linked_project_id": (
                        local["id"] if local_shared_folder == folder.resolve() else None
                    ),
                })
    return discovered


async def open_shared_project(
    folder_path: str,
    local_newer_choice: str | None = None,
) -> dict:
    async with _sync_lock:
        if local_newer_choice not in {None, "use_shared", "use_local"}:
            raise HTTPException(400, "Choose 'use_shared' or 'use_local'")
        roots = await get_shared_roots()
        if not roots:
            raise HTTPException(400, "Add a collaboration location in Settings first")
        folder = Path(folder_path).expanduser().resolve()
        if not any(folder.is_relative_to(root) for root in roots) or not folder.is_dir():
            raise HTTPException(400, "That project is not inside a saved collaboration location")
        infos = await _snapshot_infos(folder)
        heads = _head_infos(infos)
        if not heads:
            raise HTTPException(400, "No valid AQDA snapshots were found in that project")
        primary = heads[0]

        db = await get_db()
        try:
            # Also a copy in the Trash: opening the shared project brings it back.
            already_local = await (
                await db.execute(
                    "SELECT id, name, shared_folder, deleted_at FROM project "
                    "WHERE lineage_id=? LIMIT 1",
                    (primary.lineage_id,),
                )
            ).fetchone()
        finally:
            await db.close()
        if already_local and already_local["shared_folder"]:
            current_folder = Path(already_local["shared_folder"]).expanduser().resolve()
            if current_folder != folder:
                if already_local["deleted_at"] is not None:
                    raise HTTPException(
                        409,
                        f'“{already_local["name"]}” is in the Trash and still linked to '
                        f'"{current_folder.parent}". Restore it and stop sharing it there, '
                        "or delete it for good, before connecting the copy in this location.",
                    )
                raise HTTPException(
                    409,
                    f'“{already_local["name"]}” is already collaborating from '
                    f'"{current_folder.parent}". Stop sharing it there before connecting '
                    "the copy in this location.",
                )

        from aqda.routers.projects import import_package_bytes

        snapshot_data = await _read_inspected(primary)
        if snapshot_data is None:
            raise HTTPException(
                409, "The shared project is being updated right now. Try again in a moment."
            )
        result = await import_package_bytes(
            snapshot_data, mode="auto", only_lineage_id=primary.lineage_id
        )
        trashed_conflict = next(
            (item for item in result["conflicts"] if item.get("trashed")),
            None,
        )
        if trashed_conflict:
            # A copy of this project lies in the Trash. When the shared version contains
            # all of it, it is simply brought back up to date. When the copy in the Trash
            # holds work the shared version lacks, the researcher decides, as for a
            # project that is not in the Trash.
            if trashed_conflict.get("relation") in {"update", "unchanged"}:
                result = await import_package_bytes(
                    snapshot_data,
                    mode="replace",
                    target_lineage_id=primary.lineage_id,
                )
            elif local_newer_choice is None:
                return {
                    "project_id": trashed_conflict["id"],
                    "name": trashed_conflict["name"],
                    "needs_local_newer_choice": True,
                    "local_relation": (
                        "newer" if trashed_conflict.get("relation") == "local_newer"
                        else "divergent"
                    ),
                    "local_trashed": True,
                    "shared_name": primary.name,
                    "folder": str(folder),
                    "conflicts": [],
                }
            elif local_newer_choice == "use_shared":
                # Replacing brings the project out of the Trash in the same step (after a
                # backup); if it is refused, the copy stays in the Trash as it was.
                result = await import_package_bytes(
                    snapshot_data,
                    mode="replace",
                    target_lineage_id=primary.lineage_id,
                )
            else:
                # "use_local" carries on with the copy, so it leaves the Trash; if the
                # next step fails, it goes back.
                trashed_row = await _project_row(trashed_conflict["id"])
                if not trashed_row:
                    raise HTTPException(404, "The project was deleted in the meantime")
                await _update_sync_state(trashed_conflict["id"], deleted_at=None)
                try:
                    result = await import_package_bytes(
                        snapshot_data, mode="auto", only_lineage_id=primary.lineage_id
                    )
                except Exception:
                    await _update_sync_state(
                        trashed_conflict["id"], deleted_at=trashed_row["deleted_at"]
                    )
                    raise

        local_newer = next(
            (
                item
                for item in result["unchanged"]
                if item.get("reason") == "local_newer"
            ),
            None,
        )
        local_divergent = next(
            (item for item in result["conflicts"] if not item.get("trashed")),
            None,
        )
        local_relation = (
            "newer" if local_newer else "divergent" if local_divergent else None
        )
        local_choice_project = local_newer or local_divergent
        backup_path = result.get("backup_path")
        if local_relation and local_newer_choice is None:
            return {
                "project_id": local_choice_project["id"],
                "name": local_choice_project["name"],
                "needs_local_newer_choice": True,
                "local_relation": local_relation,
                "shared_name": primary.name,
                "folder": str(folder),
                "conflicts": [],
            }
        if local_relation and local_newer_choice == "use_shared":
            result = await import_package_bytes(
                snapshot_data,
                mode="replace",
                target_lineage_id=primary.lineage_id,
            )
            backup_path = result.get("backup_path")
        if result["conflicts"]:
            local_id = result["conflicts"][0]["id"]
            await _update_sync_state(
                local_id,
                shared_folder=str(folder),
                shared_last_published_revision=None,
                shared_last_snapshot_id=None,
                shared_last_sync_at=None,
            )
            await _publish_project(local_id, force=True)
            copied = await _create_conflict_copy(local_id, primary, snapshot_data)
            if not copied:
                raise HTTPException(409, "Concurrent versions were detected")
            project_id = local_id
            return {
                "project_id": project_id,
                "name": result["conflicts"][0]["name"],
                "conflicts": result["conflicts"],
            }
        elif result["imported"]:
            project_id = result["imported"][0]["id"]
        elif result["unchanged"]:
            project_id = result["unchanged"][0]["id"]
        else:
            raise HTTPException(400, "The shared project could not be opened")

        await _update_sync_state(
            project_id,
            shared_folder=str(folder),
            shared_last_published_revision=primary.revision,
            shared_last_snapshot_id=primary.head_snapshot_id,
            shared_last_sync_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            shared_sync_error=None,
        )
        await _publish_project(project_id, force=True)
        return {
            "project_id": project_id,
            "name": primary.name,
            "conflicts": result["conflicts"],
            "needs_local_newer_choice": False,
            "backup_path": backup_path,
        }


def get_sync_health() -> dict[str, str | None]:
    return {
        "sync_error": _global_sync_error,
        "last_checked_at": _last_sync_check_at,
    }


async def unlink_shared_project(project_id: int, force: bool = False) -> None:
    """Stop publishing this installation's writer snapshot, then clear the link.

    When the collaboration folder cannot be reached, the snapshot cannot be removed from it.
    That is refused unless ``force`` is set: the folder may be gone for good (deleted, or
    the cloud drive reorganized), and the project must not stay linked to it forever.
    """
    async with _sync_lock:
        project = await _project_row(project_id)
        if not project:
            raise HTTPException(404, "Project not found")
        if project["shared_folder"]:
            folder = Path(project["shared_folder"])
            path = _writer_snapshot_path(folder, await _device_id())
            if not folder.is_dir():
                if not force:
                    raise HTTPException(
                        409,
                        "The collaboration folder is unavailable, so AQDA cannot remove this "
                        "computer's snapshot from it.",
                    )
            else:
                try:
                    if path.is_symlink() or _folders_are_links(path):
                        raise OSError("not a plain file in a plain folder")
                    await asyncio.to_thread(path.unlink, missing_ok=True)
                except OSError as exc:
                    if not force:
                        raise HTTPException(
                            409,
                            "AQDA could not remove this computer's snapshot from the "
                            "collaboration folder.",
                        ) from exc
            _snapshot_cache.pop(path, None)
        db = await get_db()
        try:
            mirrors = await (
                await db.execute(
                    "SELECT conflict_project_id FROM shared_conflict_branch "
                    "WHERE project_id=? AND conflict_project_id IS NOT NULL",
                    (project_id,),
                )
            ).fetchall()
            await db.execute(
                "UPDATE project SET shared_previous_folder=shared_folder, shared_folder=NULL, "
                "shared_last_published_revision=NULL, shared_last_snapshot_id=NULL, "
                "shared_last_sync_at=NULL, shared_sync_error=NULL WHERE id=?",
                (project_id,),
            )
            for mirror in mirrors:
                await db.execute(
                    "UPDATE project SET shared_sync_error=? WHERE id=?",
                    (
                        "Local archive of a former concurrent version. It no longer updates "
                        "because collaboration was stopped.",
                        mirror["conflict_project_id"],
                    ),
                )
            await db.execute(
                "DELETE FROM shared_conflict_branch WHERE project_id=?", (project_id,)
            )
            await db.execute("DELETE FROM shared_ignored_head WHERE project_id=?", (project_id,))
            await db.commit()
        finally:
            await db.close()


async def _rename_as_local_archive(project_id: int, original_name: str) -> dict:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    base = f"{original_name} (previous local version, {stamp})"
    db = await get_db()
    try:
        candidate = base
        counter = 2
        while await (
            await db.execute(
                "SELECT 1 FROM project WHERE name=? AND id<>?", (candidate, project_id)
            )
        ).fetchone():
            candidate = f"{base} {counter}"
            counter += 1
        await db.execute(
            "UPDATE project SET name=?, shared_sync_error=? WHERE id=?",
            (
                candidate,
                "Local archive kept when collaboration switched to the other version. "
                "It no longer updates automatically.",
                project_id,
            ),
        )
        await db.commit()
        row = await (
            await db.execute("SELECT * FROM project WHERE id=?", (project_id,))
        ).fetchone()
        return dict(row)
    finally:
        await db.close()


async def resolve_conflict_copy(conflict_project_id: int, choice: str) -> dict:
    """Resolve one local collaboration branch without discarding either side's work."""
    if choice not in {"use_reference", "keep_current"}:
        raise HTTPException(400, "Choose 'use_reference' or 'keep_current'")

    async with _sync_lock:
        db = await get_db()
        try:
            branch = await (
                await db.execute(
                    "SELECT b.*, original.name AS original_name, "
                    "original.shared_folder AS original_shared_folder, "
                    "mirror.name AS mirror_name, mirror.revision AS mirror_revision, "
                    "mirror.deleted_at AS mirror_deleted_at "
                    "FROM shared_conflict_branch b "
                    "JOIN project original ON original.id=b.project_id "
                    "LEFT JOIN project mirror ON mirror.id=b.conflict_project_id "
                    "WHERE b.conflict_project_id=? AND b.status='active'",
                    (conflict_project_id,),
                )
            ).fetchone()
        finally:
            await db.close()
        if not branch or branch["mirror_deleted_at"] is not None:
            raise HTTPException(404, "This collaborator reference is no longer active")

        original_id = branch["project_id"]
        # Either choice publishes the original, and taking the reference also replaces it.
        db = await get_db()
        try:
            await refuse_while_run_in_progress(
                db, [original_id, conflict_project_id], "resolve this concurrent version"
            )
        finally:
            await db.close()
        # Taking the reference replaces the original's documents; a transcript being made
        # for one of them would have no place afterwards.
        refuse_while_transcribing(
            [original_id, conflict_project_id], "resolve this concurrent version"
        )
        if choice == "keep_current":
            await _publish_project(original_id, force=True)
            db = await get_db()
            try:
                await db.execute(
                    "UPDATE shared_conflict_branch SET status='resolved', "
                    "updated_at=datetime('now') WHERE id=?",
                    (branch["id"],),
                )
                await db.execute(
                    "UPDATE project SET deleted_at=datetime('now'), "
                    "modified_at=datetime('now'), shared_sync_error=? WHERE id=?",
                    (
                        "Local archive of a resolved concurrent version. Restore it from "
                        "Trash if you need to inspect it again.",
                        conflict_project_id,
                    ),
                )
                await db.execute(
                    "UPDATE project SET shared_sync_error=? WHERE id=?",
                    (
                        _open_branches_message(await _open_branches(db, original_id)),
                        original_id,
                    ),
                )
                await db.commit()
            finally:
                await db.close()
            return {
                "project_id": original_id,
                "choice": choice,
                "archived_project_id": conflict_project_id,
                "message": "Kept the current shared version; the reference is in Trash.",
            }

        if branch["mirror_revision"] != branch["conflict_base_revision"]:
            raise HTTPException(
                409,
                "This reference was edited locally, so AQDA will not replace either version "
                "automatically. Export it as an .aqda copy before resolving manually.",
            )
        if not branch["original_shared_folder"]:
            raise HTTPException(409, "The original project is no longer shared")

        snapshot_path = Path(branch["latest_snapshot_path"])
        if not _is_plain_file(snapshot_path):
            raise HTTPException(409, "The collaborator snapshot is currently unavailable")
        try:
            incoming_data = await asyncio.to_thread(snapshot_path.read_bytes)
            info = await asyncio.to_thread(_inspect_snapshot_bytes, incoming_data)
        except (OSError, sqlite3.DatabaseError, ValueError):
            # Typically a file the cloud program is still writing.
            raise HTTPException(
                409, "The collaborator snapshot is being updated. Try again in a moment."
            )
        if (
            info.lineage_id != branch["source_lineage_id"]
            or not _descends_from(info, branch["latest_snapshot_id"])
        ):
            raise HTTPException(
                409,
                "The collaborator snapshot changed unexpectedly. Wait for AQDA to sync and try again.",
            )
        if info.head_snapshot_id != branch["latest_snapshot_id"]:
            # The colleague saved again since this reference was last brought up to date.
            # What would be taken over is not what the researcher has looked at.
            raise HTTPException(
                409,
                "Your collaborator has saved a newer version since this reference was last "
                "updated. AQDA updates the reference within a few seconds; look at it again "
                "and then choose.",
            )
        from aqda.routers.export import build_aqda_snapshot
        from aqda.routers.projects import import_package_bytes

        local_data, archived_state, archived_version = await build_aqda_snapshot(original_id)
        archive_id: int | None = None
        replaced = False
        try:
            archive_result = await import_package_bytes(
                local_data,
                mode="copy",
                target_lineage_id=branch["source_lineage_id"],
            )
            if not archive_result["imported"]:
                raise RuntimeError("AQDA could not preserve the previous local version")
            archive_id = archive_result["imported"][0]["id"]
            archive = await _rename_as_local_archive(archive_id, branch["original_name"])

            # Only if nothing was edited since the archive copy was taken: an edit made in
            # between would be in neither version.
            replace_result = await import_package_bytes(
                incoming_data,
                mode="replace",
                target_lineage_id=branch["source_lineage_id"],
                only_if_revision=int(archived_state["revision"]),
                only_if_head=archived_version,
            )
            if not replace_result["imported"]:
                raise RuntimeError("AQDA could not switch to the collaborator version")
            replaced = True

            remaining_message: str | None = None
            db = await get_db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                await db.execute(
                    "UPDATE shared_conflict_branch SET status='resolved', "
                    "updated_at=datetime('now') WHERE id=?",
                    (branch["id"],),
                )
                # The reference has done its work and goes, unless something was written in
                # it since the check above: then it stays as an ordinary local project.
                deleted = await db.execute(
                    "DELETE FROM project WHERE id=? AND revision=?",
                    (conflict_project_id, branch["conflict_base_revision"]),
                )
                if deleted.rowcount == 0:
                    await db.execute(
                        "UPDATE project SET shared_sync_error=? WHERE id=?",
                        (
                            "Local archive of a former concurrent version. It was edited "
                            "while collaboration switched to that version, so it was kept.",
                            conflict_project_id,
                        ),
                    )
                remaining_message = _open_branches_message(
                    await _open_branches(db, original_id)
                )
                await db.execute(
                    "UPDATE project SET shared_sync_error=? WHERE id=?",
                    (remaining_message, original_id),
                )
                await db.commit()
            finally:
                await db.close()
            await _publish_project(original_id, force=True, keep_status=True)
            return {
                "project_id": original_id,
                "choice": choice,
                "archived_project_id": archive["id"],
                "archived_project_name": archive["name"],
                "backup_path": replace_result["backup_path"],
                "message": (
                    "Switched collaboration to this version and kept the previous local "
                    f'version as “{archive["name"]}”.'
                ),
            }
        except Exception:
            if archive_id is not None and not replaced:
                cleanup = await get_db()
                try:
                    await cleanup.execute("DELETE FROM project WHERE id=?", (archive_id,))
                    await cleanup.commit()
                finally:
                    await cleanup.close()
            raise


async def _sync_loop() -> None:
    global _global_sync_error, _last_sync_check_at, _last_daily_backup_day
    assert _stop_event is not None
    while not _stop_event.is_set():
        try:
            await sync_all_shared_projects()
            day = datetime.now(timezone.utc).strftime("%Y%m%d")
            if _last_daily_backup_day != day:
                await asyncio.to_thread(create_daily_backup)
                _last_daily_backup_day = day
            _global_sync_error = None
            _last_sync_check_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _global_sync_error = str(exc)
            _last_sync_check_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            logger.exception("AQDA background synchronization failed; retrying")
        try:
            await asyncio.wait_for(_stop_event.wait(), timeout=SYNC_INTERVAL_SECONDS)
        except asyncio.TimeoutError:
            pass


async def start_sync_service() -> None:
    global _sync_task, _stop_event
    if _sync_task and not _sync_task.done():
        return
    _stop_event = asyncio.Event()
    _sync_task = asyncio.create_task(_sync_loop(), name="aqda-shared-project-sync")


async def stop_sync_service() -> None:
    global _sync_task, _stop_event
    if _stop_event is not None:
        _stop_event.set()
    if _sync_task is not None:
        await _sync_task
    # A final publish catches changes made immediately before AQDA shuts down.
    await sync_all_shared_projects(publish=True, force_publish=True)
    _sync_task = None
    _stop_event = None


# The names of the shared projects whose current version is not in their folder. Asked
# when AQDA closes, after the final sync, so that the closing page says what is true.
async def unpublished_shared_projects() -> list[str]:
    db = await get_db()
    try:
        rows = await (
            await db.execute(
                "SELECT * FROM project WHERE shared_folder IS NOT NULL "
                "AND deleted_at IS NULL ORDER BY name"
            )
        ).fetchall()
    finally:
        await db.close()
    return [row["name"] for row in rows if not _is_published(row)]


def write_project_metadata(folder: Path, name: str, lineage_id: str) -> None:
    """Optional human-readable marker; snapshots remain the source of truth."""
    if folder.is_symlink():
        raise OSError("The shared project's folder is a link, not a folder")
    metadata = {"format": "aqda-shared-project", "name": name, "lineage_id": lineage_id}
    path = folder / "project.json"
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=folder,
            prefix=".project.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temp_path = Path(stream.name)
            stream.write(json.dumps(metadata, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
