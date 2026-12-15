"""Shared-folder collaboration.

Every computer writes its whole project, with the history of who changed what, into one
file of its own in the project's folder. A sync pass combines every file that holds work
this computer lacks into the local project (`services/combine.py`: any order of arrival
gives the same result) and then writes this computer's file again if it has changed.
"""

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
from aqda.services import combine, shared_state
from aqda.services.shared_state import unpack
from aqda.services.transcription import (
    TranscriptionInProgressError,
    transcription_in_progress,
    refuse_while_transcribing,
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
    # The start of sharing the file belongs to and how much of each writer's work it
    # holds (None for a file of an AQDA that cannot combine versions).
    epoch: str | None = None
    vector: dict | None = None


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
        epoch = vector = None
        has_state = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='shared_state'"
        ).fetchone()
        if has_state:
            stored = connection.execute(
                "SELECT epoch, state FROM shared_state WHERE project_id=?", (project["id"],)
            ).fetchone()
            if stored:
                try:
                    vector = dict(unpack(stored["state"])["vector"])
                    epoch = stored["epoch"]
                    if not all(isinstance(writer, str) and isinstance(number, int)
                               for writer, number in vector.items()):
                        raise ValueError("vector")
                except Exception as exc:
                    raise ValueError("unreadable history of changes") from exc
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
            epoch=epoch,
            vector=vector,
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
    # The history counts as well: a file written right after an update of AQDA can carry
    # the version name of the file it replaces.
    if (read.head_snapshot_id, read.lineage_id, read.epoch, read.vector) != (
        info.head_snapshot_id, info.lineage_id, info.epoch, info.vector
    ):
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


def _project_folder_for_share(root: Path, project, existing: Path | None = None) -> Path:
    previous = project["shared_previous_folder"]
    if previous:
        candidate = Path(previous).expanduser().resolve()
        if candidate.is_relative_to(root) and candidate.name.endswith(".aqda-project"):
            (candidate / "snapshots").mkdir(parents=True, exist_ok=True)
            return candidate
    if existing is not None:
        (existing / "snapshots").mkdir(parents=True, exist_ok=True)
        return existing
    return _new_project_folder(root, project["name"])


# The folder in a location that already belongs to this project, if there is one. The
# remembered path alone does not find it when the location has moved on this computer (a
# cloud folder under a new path) or the project was shared somewhere else in between; a
# second folder "name (2)" beside the first would then leave the old one behind for good.
# A folder with a file this AQDA can combine is preferred to one with older files only.
async def _existing_folder_of(root: Path, lineage_id: str) -> Path | None:
    found: list[tuple[int, str, Path]] = []
    for folder in sorted(root.glob("*.aqda-project")):
        if folder.is_symlink() or not folder.is_dir():
            continue
        try:
            marker = json.loads((folder / "project.json").read_text(encoding="utf-8"))
            named = marker.get("lineage_id") if isinstance(marker, dict) else None
        except (OSError, ValueError):
            named = None
        infos = await _snapshot_infos(folder)
        lineages = {item.lineage_id for item in infos}
        if lineage_id not in lineages and not (named == lineage_id and not lineages):
            continue
        joined = _file_to_join(infos)
        usable = joined is not None and joined.lineage_id == lineage_id
        found.append((0 if usable else 1, folder.name, folder))
    return min(found)[2] if found else None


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


OWN_FILE_MESSAGE = (
    "This computer's earlier file in the shared folder holds work that could not be read "
    "yet, so AQDA does not write over it. This usually passes in a moment (the cloud "
    "program is still fetching the file). If it stays: the file is {name} in the "
    "project's folder under snapshots; deleting it lets AQDA write a new one."
)


# Whether writing this computer's file now could replace the only copy of some work: the
# file is there and cannot be read at the moment, or it belongs to this start of sharing
# and holds something the project's history does not (after a backup was restored, when
# reading it failed).
async def _own_file_holds_more(folder: Path, project_id: int) -> str | None:
    own = _writer_snapshot_path(folder, await _device_id())
    if not await asyncio.to_thread(own.is_file):
        return None
    project = await _project_row(project_id)
    known = await _stored_state(project_id)
    info = next((i for i in await _snapshot_infos(folder) if i.path == own), None)
    if info is None:
        return OWN_FILE_MESSAGE.format(name=own.name)
    if (
        known is not None and project is not None
        and info.lineage_id == project["lineage_id"]
        and info.epoch == known["state"]["epoch"]
        and not combine.contains(known["state"], {"vector": info.vector})
    ):
        return OWN_FILE_MESSAGE.format(name=own.name)
    return None


async def share_project(project_id: int, root_path: str | None = None) -> dict:
    async with _sync_lock:
        project = await _project_row(project_id)
        if not project:
            raise HTTPException(404, "Project not found")
        db = await get_db()
        try:
            # Sharing publishes at once, and a half-finished run should not go out.
            await refuse_while_run_in_progress(db, [project_id], "share this project")
        finally:
            await db.close()
        refuse_while_transcribing([project_id], "share this project")
        folder = Path(project["shared_folder"]) if project["shared_folder"] else None
        newly_linked = folder is None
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
            existing = await _existing_folder_of(root, project["lineage_id"])
            folder = await asyncio.to_thread(
                _project_folder_for_share, root, project, existing
            )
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
        known = await _stored_state(project_id)
        if known is not None:
            # The folder may hold work of this very project that is not on this computer
            # (in its own earlier file as well, after a backup was restored): that is
            # taken in before this computer's file is written anew.
            await _sync_project(project_id, publish=False)
        refused = await _own_file_holds_more(folder, project_id)
        if refused:
            if newly_linked:
                # Not shared after all: the next pass must not write the file either.
                await _update_sync_state(
                    project_id,
                    shared_folder=None,
                    shared_previous_folder=project["shared_previous_folder"],
                    shared_last_published_revision=project["shared_last_published_revision"],
                    shared_last_snapshot_id=project["shared_last_snapshot_id"],
                    shared_sync_error=project["shared_sync_error"],
                )
            raise HTTPException(409, refused)
        result = await _publish_project(project_id, force=True, keep_status=known is not None)
        result["project_id"] = project_id
        return result


FOLDER_UNAVAILABLE_MESSAGE = "Collaboration folder is unavailable"
OTHER_START_MESSAGE = (
    "The shared folder also holds this project from another start of sharing (someone "
    "shared their own copy of it again). Those versions are not combined with yours: "
    "agree on one, and let the others open it from the folder."
)
OLDER_AQDA_MESSAGE = (
    "The shared folder holds a version saved by an older AQDA, which cannot be combined "
    "with yours. Ask your collaborators to update AQDA and open the project from the "
    "folder again."
)


def _ready_to_publish(project, force: bool) -> bool:
    if force:
        return True
    try:
        modified = datetime.fromisoformat(project["modified_at"]).replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - modified).total_seconds() >= PUBLISH_IDLE_SECONDS
    except (TypeError, ValueError):
        return True


# Whether the project's history can be brought up to date now: not while a model run or
# a transcription keeps changing it.
async def quiet_enough_to_record(project_id: int) -> bool:
    return not transcription_in_progress(project_id) and (
        await _run_in_progress(project_id) is None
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


async def _stored_state(project_id: int) -> dict | None:
    db = await get_db()
    try:
        return await shared_state.load(db, project_id)
    finally:
        await db.close()


async def _sync_project(
    project_id: int,
    publish: bool = True,
    force_publish: bool = False,
) -> dict:
    project = await _project_row(project_id)
    if not project or not project["shared_folder"]:
        return {"project_id": project_id, "linked": False}
    if transcription_in_progress(project_id):
        # The finished transcript is stored in one step that expects the document as it
        # was. Skip this pass; the next one is seconds away.
        return {
            "project_id": project_id, "linked": True, "paused_for_transcription": True,
            "imported": [], "conflicts": [], "published": None,
        }
    waiting_for = await _run_in_progress(project_id)
    if waiting_for is not None:
        # A half-finished run should not be published, and a colleague's version should
        # not change the project under the running program: wait until it ends.
        return await _pause_for_run(project_id, waiting_for)
    if (project["shared_sync_error"] or "").startswith(RUN_PAUSE_PREFIX):
        await _update_sync_state(project_id, shared_sync_error=None)
    folder = Path(project["shared_folder"])
    if folder.is_symlink() or not folder.is_dir():
        await _update_sync_state(project_id, shared_sync_error=FOLDER_UNAVAILABLE_MESSAGE)
        return {"project_id": project_id, "linked": True, "error": "folder unavailable"}

    from aqda.routers.projects import (
        NEWER_FORMAT_MESSAGE,
        SnapshotFormatError,
        import_package_bytes,
    )

    known = await _stored_state(project_id)
    if known is None:
        # Shared before this project had a history of changes: writing its file gives it one.
        await _publish_project(project_id, force=True, keep_status=True)
        known = await _stored_state(project_id)
    infos = [
        info for info in await _snapshot_infos(folder)
        if info.lineage_id == project["lineage_id"]
    ]
    imported = []
    notices: list[str] = []
    for info in infos:
        if info.snapshot_format > SNAPSHOT_FORMAT:
            notices.append(NEWER_FORMAT_MESSAGE)
            continue
        if info.epoch is None:
            who = f" by {info.created_by}" if info.created_by else ""
            notices.append(
                f"{OLDER_AQDA_MESSAGE} (It was saved{who}; the file is {info.path.name} in "
                "the project's folder. If that computer no longer takes part, the file "
                "can be deleted.)"
            )
            continue
        if info.epoch != known["state"]["epoch"]:
            notices.append(OTHER_START_MESSAGE)
            continue
        if combine.contains(known["state"], {"vector": info.vector}):
            continue  # nothing in it that this computer lacks (its own file, usually)
        try:
            data = await _read_inspected(info)
            if data is None:
                continue  # replaced or unreadable just now; the next pass looks again
            result = await import_package_bytes(
                data, mode="auto", only_lineage_id=info.lineage_id
            )
        except TranscriptionInProgressError:
            continue
        except (SnapshotFormatError, RunInProgressError) as exc:
            notices.append(exc.detail)
            continue
        except (HTTPException, OSError, sqlite3.Error) as exc:
            # One colleague's file that cannot be combined must not keep the others'
            # from arriving, nor this computer's work from going out.
            notices.append(str(getattr(exc, "detail", "") or exc))
            continue
        imported.extend(result["imported"])
        known = await _stored_state(project_id)
        if result["imported"]:
            await _update_sync_state(
                project_id,
                shared_last_sync_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            )

    published = None
    if publish:
        project = await _project_row(project_id)
        own = _writer_snapshot_path(folder, await _device_id())
        # This computer's file is written when the project has changed since, and also
        # when the file is missing (removed by hand, or by a cloud service) or holds
        # another project. Never over a file of its own whose work is not in the
        # project, or that cannot be read just now.
        missing = not any(info.path == own for info in infos)
        refused = await _own_file_holds_more(folder, project_id)
        if refused:
            notices.append(refused)
        elif (
            project
            and (not _is_published(project) or missing)
            and _ready_to_publish(project, force_publish or _is_published(project) or missing)
        ):
            waiting_for = await _run_in_progress(project_id)
            if waiting_for is not None:
                return await _pause_for_run(project_id, waiting_for, imported, [])
            published = await _publish_project(project_id, force=missing, keep_status=True)
    # The status line is written once, here, from what this pass found. With nothing to
    # say, a notice from an earlier pass no longer holds and goes.
    message = " ".join(dict.fromkeys(notices)) or None
    project = await _project_row(project_id)
    if project and project["shared_sync_error"] != message:
        await _update_sync_state(project_id, shared_sync_error=message)
    return {
        "project_id": project_id,
        "linked": True,
        "imported": imported,
        "conflicts": [],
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
                "SELECT p.id, p.lineage_id, p.shared_folder, s.epoch FROM project p "
                "LEFT JOIN shared_state s ON s.project_id=p.id WHERE p.deleted_at IS NULL"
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
                # The file "Open project" would join: the same choice as there.
                joined = _file_to_join(infos)
                if joined is not None and joined.lineage_id != lineage_id:
                    joined = None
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
                    # Whether the copy on this computer belongs to the same start of
                    # sharing: then both are put together, else the copy is set aside.
                    "local_joins": bool(
                        local and local["epoch"] is not None and joined is not None
                        and joined.epoch == local["epoch"]
                    ),
                    # Saved by an older AQDA only: it cannot be opened before the
                    # person who shares it has updated and shared it once more.
                    "needs_update": joined is None,
                    "linked_project_id": (
                        local["id"] if local_shared_folder == folder.resolve() else None
                    ),
                })
    # A folder with nothing but an older AQDA's files is passed over once the same project
    # can be opened from another folder: that one is where the team went on.
    current = {item["lineage_id"] for item in discovered if not item["needs_update"]}
    return [
        item for item in discovered
        if not (item["needs_update"] and item["lineage_id"] in current)
    ]


# The file whose start of sharing is joined when a project is opened from its folder: the
# newest one that this AQDA can combine (None when all are from an older AQDA).
def _file_to_join(infos: list[SnapshotInfo]) -> SnapshotInfo | None:
    combinable = [
        info for info in infos
        if info.snapshot_format <= SNAPSHOT_FORMAT and info.epoch is not None
    ]
    return max(combinable, key=lambda info: info.mtime_ns) if combinable else None


EARLIER_COPY_NOTE = (
    "Your copy of this project from before it was shared anew. The shared project is a "
    "separate entry in your project list; this copy is yours alone and is not updated."
)


# Make a local project that cannot be combined with the shared one an ordinary project of
# its own (a new identity and a telling name), so that the shared one can be opened.
async def _set_aside_local_copy(project_id: int, name: str) -> dict:
    import uuid

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    db = await get_db()
    try:
        before = await (
            await db.execute(
                "SELECT id, lineage_id, name, deleted_at, shared_folder, shared_previous_folder, "
                "shared_last_published_revision, shared_last_snapshot_id, shared_last_sync_at, "
                "shared_sync_error FROM project WHERE id=?", (project_id,),
            )
        ).fetchone()
        history = await (
            await db.execute("SELECT * FROM shared_state WHERE project_id=?", (project_id,))
        ).fetchone()
        await db.execute(
            "UPDATE project SET lineage_id=?, name=?, deleted_at=NULL, shared_folder=NULL, "
            "shared_previous_folder=NULL, shared_last_published_revision=NULL, "
            "shared_last_snapshot_id=NULL, shared_last_sync_at=NULL, shared_sync_error=? "
            "WHERE id=?",
            (str(uuid.uuid4()), f"{name} (my earlier copy, {stamp})", EARLIER_COPY_NOTE,
             project_id),
        )
        await db.execute("DELETE FROM shared_state WHERE project_id=?", (project_id,))
        await db.commit()
        # For undoing, should the shared project then fail to open.
        return {"project": dict(before), "history": dict(history) if history else None}
    finally:
        await db.close()


async def open_shared_project(folder_path: str) -> dict:
    """Open a project from a collaboration folder on this computer and link it."""
    async with _sync_lock:
        roots = await get_shared_roots()
        if not roots:
            raise HTTPException(400, "Add a collaboration location in Settings first")
        folder = Path(folder_path).expanduser().resolve()
        if not any(folder.is_relative_to(root) for root in roots) or not folder.is_dir():
            raise HTTPException(400, "That project is not inside a saved collaboration location")
        infos = [info for info in await _snapshot_infos(folder)
                 if info.snapshot_format <= SNAPSHOT_FORMAT]
        if not infos:
            raise HTTPException(400, "No valid AQDA snapshots were found in that project")
        primary = _file_to_join(infos)
        if primary is None:
            raise HTTPException(
                409,
                "This shared project was last saved by an older AQDA. Ask the person who "
                "shares it to update AQDA and to click Collaborate on the project once "
                "more, with the same folder; then open it here.",
            )
        db = await get_db()
        try:
            local = await (
                await db.execute(
                    "SELECT id, name, shared_folder, deleted_at FROM project "
                    "WHERE lineage_id=? LIMIT 1",
                    (primary.lineage_id,),
                )
            ).fetchone()
            known = await shared_state.load(db, local["id"]) if local else None
        finally:
            await db.close()
        if local and local["shared_folder"]:
            current_folder = Path(local["shared_folder"]).expanduser().resolve()
            if current_folder != folder:
                raise HTTPException(
                    409,
                    f'“{local["name"]}” is already collaborating from '
                    f'"{current_folder.parent}". Stop sharing it there before connecting '
                    "the copy in this location.",
                )
        from aqda.routers.projects import import_package_bytes

        # The shared file is read before anything is changed on this computer.
        data = await _read_inspected(primary)
        if data is None:
            raise HTTPException(
                409, "The shared project is being updated right now. Try again in a moment."
            )
        set_aside = None
        as_it_was = None
        if local and (known is None or known["state"]["epoch"] != primary.epoch):
            # A copy from before sharing was started anew (after an update of AQDA, for
            # example): it stays, as a project of its own.
            as_it_was = await _set_aside_local_copy(local["id"], local["name"])
            set_aside, local = local["id"], None
        elif local and local["deleted_at"] is not None:
            as_it_was = {"project": {"id": local["id"], "deleted_at": local["deleted_at"]},
                         "history": None}
            db = await get_db()
            try:
                await db.execute("UPDATE project SET deleted_at=NULL WHERE id=?", (local["id"],))
                await db.commit()
            finally:
                await db.close()
        try:
            result = await import_package_bytes(
                data, mode="auto", only_lineage_id=primary.lineage_id
            )
            if not (result["imported"] or result["unchanged"]):
                raise HTTPException(400, "The shared project could not be opened")
        except Exception:
            # Nothing was opened: the copy on this computer goes back to how it was.
            if as_it_was:
                db = await get_db()
                try:
                    was = as_it_was["project"]
                    columns = [key for key in was if key != "id"]
                    await db.execute(
                        f"UPDATE project SET {', '.join(f'{c}=?' for c in columns)} WHERE id=?",
                        [was[c] for c in columns] + [was["id"]],
                    )
                    history = as_it_was["history"]
                    if history:
                        await db.execute(
                            f"INSERT OR REPLACE INTO shared_state ({', '.join(history)}) "
                            f"VALUES ({', '.join('?' for _ in history)})",
                            list(history.values()),
                        )
                    await db.commit()
                finally:
                    await db.close()
            raise
        project_id = (result["imported"] or result["unchanged"])[0]["id"]
        await _update_sync_state(
            project_id,
            shared_folder=str(folder),
            shared_previous_folder=str(folder),
            shared_last_published_revision=None,
            shared_last_snapshot_id=None,
            shared_last_sync_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            shared_sync_error=None,
        )
        # Combine what the other files hold and write this computer's own.
        await _sync_project(project_id, force_publish=True)
        return {
            "project_id": project_id,
            "name": primary.name,
            "backup_path": result.get("backup_path"),
            "set_aside_project_id": set_aside,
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
            await db.execute(
                "UPDATE project SET shared_previous_folder=shared_folder, shared_folder=NULL, "
                "shared_last_published_revision=NULL, shared_last_snapshot_id=NULL, "
                "shared_last_sync_at=NULL, shared_sync_error=NULL WHERE id=?",
                (project_id,),
            )
            await db.commit()
        finally:
            await db.close()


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
