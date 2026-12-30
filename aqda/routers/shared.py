"""Shared-project folder configuration and synchronization routes."""

import asyncio
import platform
import shutil
import sqlite3
import subprocess
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import aqda.db as db_module
from aqda.db import get_db
from aqda.services import shared_state
from aqda.services.shared_projects import (
    discover_shared_projects,
    get_shared_root,
    get_shared_roots,
    get_sync_health,
    open_shared_project,
    quiet_enough_to_record,
    remove_shared_root,
    set_shared_root,
    share_project,
    sync_all_shared_projects,
    sync_project,
    unlink_shared_project,
)

router = APIRouter()


class FolderUpdate(BaseModel):
    path: str


class OpenSharedProject(BaseModel):
    folder: str


class ShareProjectRequest(BaseModel):
    root: str | None = None


def _choose_folder_native() -> str | None:
    """Open the operating system's folder picker when one is available."""
    system = platform.system()
    if system == "Darwin" and shutil.which("osascript"):
        result = subprocess.run(
            [
                "osascript",
                "-e",
                'POSIX path of (choose folder with prompt "Choose your AQDA collaboration folder")',
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    elif system == "Windows" and shutil.which("powershell"):
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d=New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$d.Description='Choose your AQDA collaboration folder'; "
            "if($d.ShowDialog() -eq 'OK'){Write-Output $d.SelectedPath}"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            check=False,
        )
    elif shutil.which("zenity"):
        result = subprocess.run(
            ["zenity", "--file-selection", "--directory", "--title=Choose AQDA folder"],
            capture_output=True,
            text=True,
            check=False,
        )
    elif shutil.which("kdialog"):
        result = subprocess.run(
            ["kdialog", "--getexistingdirectory", str(Path.home())],
            capture_output=True,
            text=True,
            check=False,
        )
    else:
        return None
    selected = result.stdout.strip()
    return selected or None


# Counts the backups by what they were made for, so Settings can say what it counted:
# a fresh instance holds a daily backup long before any collaborator update happens.
def _backup_counts(backups: list[Path]) -> dict:
    daily = sum(1 for path in backups if path.name.startswith("aqda-daily-"))
    updates = sum(1 for path in backups if path.name.startswith("aqda-before-shared-update-"))
    return {
        "daily": daily,
        "before_collaborator_update": updates,
        "other": len(backups) - daily - updates,
    }


# When a backup file was last changed; 0 for one that an update's clean-up removed in the
# moment between listing the folder and looking at the file.
def _modified(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


@router.get("")
async def shared_status():
    root = await get_shared_root()
    roots = await get_shared_roots()
    db = await get_db()
    try:
        linked = await (
            await db.execute(
                "SELECT id, name, lineage_id, revision, shared_folder, "
                "shared_last_published_revision, shared_last_snapshot_id, "
                "shared_last_sync_at, shared_sync_error FROM project "
                "WHERE shared_folder IS NOT NULL AND deleted_at IS NULL ORDER BY name"
            )
        ).fetchall()
    finally:
        await db.close()
    backup_dir = db_module.DATA_DIR / "backups"
    backups = (
        sorted(backup_dir.glob("*.db"), key=_modified, reverse=True)
        if backup_dir.exists()
        else []
    )
    discovered = await discover_shared_projects()
    root_items = []
    for item in roots:
        available = item.is_dir()
        root_items.append({
            "path": str(item),
            "name": item.name or str(item),
            "available": available,
            "project_count": sum(
                1 for project in discovered if project.get("root") == str(item)
            ),
            "standalone_aqda_count": (
                len(list(item.glob("*.aqda"))) if available else 0
            ),
            "linked_project_count": sum(
                1
                for project in linked
                if Path(project["shared_folder"]).expanduser().resolve().parent == item
            ),
        })
    return {
        "root": str(root) if root else "",
        "roots": root_items,
        "linked": [dict(row) for row in linked],
        "discovered": discovered,
        "standalone_aqda_count": sum(
            item["standalone_aqda_count"] for item in root_items
        ),
        "backup_folder": str(backup_dir),
        "backup_count": len(backups),
        "backup_counts": _backup_counts(backups),
        "latest_backup": str(backups[0]) if backups else None,
        **get_sync_health(),
    }


@router.put("/folder")
async def update_shared_folder(data: FolderUpdate):
    root = await set_shared_root(data.path)
    return {"path": str(root), "discovered": await discover_shared_projects()}


@router.delete("/folder", status_code=204)
async def delete_shared_folder(data: FolderUpdate):
    await remove_shared_root(data.path)


@router.post("/folder/pick")
async def pick_shared_folder():
    selected = await asyncio.to_thread(_choose_folder_native)
    if not selected:
        raise HTTPException(
            400,
            "No folder was selected. You can paste the folder path in Settings instead.",
        )
    root = await set_shared_root(selected)
    return {"path": str(root), "discovered": await discover_shared_projects()}


@router.post("/projects/{project_id}/share")
async def enable_project_sharing(
    project_id: int,
    data: ShareProjectRequest | None = None,
):
    return await share_project(project_id, data.root if data else None)


@router.post("/projects/{project_id}/sync")
async def sync_one_project(project_id: int):
    return await sync_project(project_id)


@router.post("/sync")
async def sync_everything():
    return {"projects": await sync_all_shared_projects(force_publish=True)}


@router.post("/open")
async def open_project(data: OpenSharedProject):
    return await open_shared_project(data.folder)


# Run one step on a project inside the write slot and save it.
async def _in_write_step(step):
    db = await get_db()
    try:
        await db.execute("BEGIN IMMEDIATE")
        result = await step(db)
        await db.commit()
        return result
    except Exception:
        if db.in_transaction:
            await db.rollback()
        raise
    finally:
        await db.close()


class PointDecision(BaseModel):
    uid: str
    group: str
    choice: int | str
    token: str


@router.get("/projects/{project_id}/arrivals")
async def project_arrivals(project_id: int):
    """What came from collaborators: notes not yet read, open points, removed things."""
    db = await get_db()
    try:
        # The lists are of the project as it is now: work that the history does not hold
        # yet (a code removed "in the usual way" a moment ago) is recorded first.
        pending = await shared_state.has_unrecorded_work(db, project_id)
    finally:
        await db.close()
    # Not under a model run or a transcription (the project changes all the time then),
    # and never an error for a list that is only read: it is shown as it was last.
    if pending and await quiet_enough_to_record(project_id):
        try:
            await _in_write_step(lambda step: shared_state.seal_project(step, project_id))
        except (HTTPException, sqlite3.Error):
            pass  # the next sync pass reports what is wrong
    db = await get_db()
    try:
        await db.execute("BEGIN")  # all three lists describe the same moment
        return {
            "notes": await shared_state.unseen_notes(db, project_id),
            "points": await shared_state.list_points(db, project_id),
            "removed": await shared_state.list_removed(db, project_id),
        }
    finally:
        await db.close()


@router.post("/projects/{project_id}/notes/seen", status_code=204)
async def notes_seen(project_id: int):
    await _in_write_step(lambda db: shared_state.mark_notes_seen(db, project_id))


# A project that is not shared can carry a note from AQDA (sharing has to be started once
# more after the update; this is your earlier copy). Reading it puts it away. The status
# line of a shared project is not touched: every sync pass works that one out anew.
@router.post("/projects/{project_id}/note/read", status_code=204)
async def project_note_read(project_id: int):
    async def clear(db):
        await db.execute(
            "UPDATE project SET shared_sync_error=NULL WHERE id=? AND shared_folder IS NULL",
            (project_id,),
        )

    await _in_write_step(clear)


@router.post("/projects/{project_id}/points/decide", status_code=204)
async def decide_point(project_id: int, data: PointDecision):
    await _in_write_step(
        lambda db: shared_state.decide_point(
            db, project_id, data.uid, data.group, data.choice, data.token
        )
    )


@router.post("/projects/{project_id}/removed/{item_id}/restore")
async def restore_removed(project_id: int, item_id: int):
    return await _in_write_step(
        lambda db: shared_state.restore_removed(db, project_id, item_id)
    )


@router.delete("/projects/{project_id}/removed/{item_id}", status_code=204)
async def discard_removed(project_id: int, item_id: int):
    await _in_write_step(lambda db: shared_state.discard_removed(db, project_id, item_id))
    # A kept recording can be large: its room goes back to the disk (in small steps).
    await asyncio.to_thread(db_module.compact_database)


@router.delete("/projects/{project_id}/link", status_code=204)
async def unlink_project(project_id: int, force: bool = False):
    """Stop sharing; ``force`` also when the collaboration folder cannot be reached."""
    await unlink_shared_project(project_id, force=force)
