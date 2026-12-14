import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi import HTTPException

import aqda.db as db_module
from aqda.routers import projects, shared as shared_router
from aqda.routers.export import build_aqda_snapshot
from aqda.services import shared_projects as shared_service
from aqda.services.shared_projects import (
    discover_shared_projects,
    open_shared_project,
    set_shared_root,
    share_project,
    sync_project,
    unlink_shared_project,
)


async def project_row(project_id: int):
    db = await db_module.get_db()
    try:
        return await (
            await db.execute("SELECT * FROM project WHERE id=?", (project_id,))
        ).fetchone()
    finally:
        await db.close()


async def project_count() -> int:
    db = await db_module.get_db()
    try:
        return (await (await db.execute("SELECT COUNT(*) FROM project")).fetchone())[0]
    finally:
        await db.close()


async def project_rows():
    db = await db_module.get_db()
    try:
        return await (await db.execute("SELECT * FROM project ORDER BY id")).fetchall()
    finally:
        await db.close()


# Settings says what its backup count holds: a new installation has a daily backup, which
# is not a backup made before a collaborator update.
@pytest.mark.asyncio
async def test_backups_are_counted_by_purpose(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "fresh")
    await db_module.init_db()
    assert (await shared_router.shared_status())["backup_count"] == 0

    db_module.create_daily_backup()
    status = await shared_router.shared_status()
    assert status["backup_count"] == 1
    assert status["backup_counts"] == {"daily": 1, "before_collaborator_update": 0, "other": 0}

    db_module.create_shared_update_backup(keep=10)
    db_module.create_merge_backup()
    status = await shared_router.shared_status()
    assert status["backup_count"] == 3
    assert status["backup_counts"] == {"daily": 1, "before_collaborator_update": 1, "other": 1}


@pytest.mark.asyncio
async def test_shared_folder_opens_once_then_syncs_both_directions(tmp_path, use_data_dir):
    shared_root = tmp_path / "Google Drive" / "AQDA"

    alice_data = use_data_dir(tmp_path / "alice")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    alice = await projects.create_project(projects.ProjectCreate(name="Shared interviews"))
    shared = await share_project(alice["id"])
    folder = Path(shared["folder"])
    assert len(list((folder / "snapshots").glob("*.aqda"))) == 1

    use_data_dir(tmp_path / "bob")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    discovered = await discover_shared_projects()
    assert discovered[0]["name"] == "Shared interviews"
    opened = await open_shared_project(discovered[0]["folder"])
    bob_id = opened["project_id"]
    await projects.update_project(
        bob_id, projects.ProjectUpdate(description="Bob coded the second interview")
    )
    await sync_project(bob_id)
    assert len(list((folder / "snapshots").glob("*.aqda"))) == 2

    use_data_dir(alice_data)
    await sync_project(alice["id"])
    assert (await project_row(alice["id"]))["description"] == "Bob coded the second interview"

    use_data_dir(tmp_path / "bob")
    await unlink_shared_project(bob_id)
    assert (await project_row(bob_id))["shared_folder"] is None
    assert len(list((folder / "snapshots").glob("*.aqda"))) == 1

    resumed = await share_project(bob_id)
    assert resumed["folder"] == str(folder)
    assert len(list(shared_root.glob("*.aqda-project"))) == 1
    assert len(list((folder / "snapshots").glob("*.aqda"))) == 2


@pytest.mark.asyncio
async def test_projects_choose_between_multiple_collaboration_locations(
    tmp_path, use_data_dir
):
    use_data_dir(tmp_path / "many-teams")
    await db_module.init_db()
    drive_team = tmp_path / "Google Drive" / "Policy team"
    university_team = tmp_path / "University Cloud" / "Methods team"
    await set_shared_root(str(drive_team))
    await set_shared_root(str(university_team))

    policy = await projects.create_project(projects.ProjectCreate(name="Policy study"))
    methods = await projects.create_project(projects.ProjectCreate(name="Methods study"))

    with pytest.raises(HTTPException, match="Choose which collaboration location"):
        await share_project(policy["id"])

    policy_shared = await share_project(policy["id"], str(drive_team))
    methods_shared = await share_project(methods["id"], str(university_team))
    assert Path(policy_shared["folder"]).parent == drive_team
    assert Path(methods_shared["folder"]).parent == university_team
    with pytest.raises(HTTPException, match="already collaborating"):
        await share_project(policy["id"], str(university_team))

    metadata = json.loads(
        (Path(policy_shared["folder"]) / "project.json").read_text(encoding="utf-8")
    )
    assert metadata["name"] == "Policy study"
    assert not list(Path(policy_shared["folder"]).glob(".project.*.tmp"))

    status = await shared_router.shared_status()
    roots = {item["path"]: item for item in status["roots"]}
    assert set(roots) == {str(drive_team), str(university_team)}
    assert roots[str(drive_team)]["project_count"] == 1
    assert roots[str(drive_team)]["linked_project_count"] == 1
    assert roots[str(university_team)]["project_count"] == 1
    assert roots[str(university_team)]["linked_project_count"] == 1
    assert {item["name"] for item in status["discovered"]} == {
        "Policy study",
        "Methods study",
    }

    duplicate_folder = university_team / "Policy duplicate.aqda-project"
    duplicate_folder.mkdir()
    (duplicate_folder / "snapshots").mkdir()
    source_snapshot = next(
        (Path(policy_shared["folder"]) / "snapshots").glob("*.aqda")
    )
    (duplicate_folder / "snapshots" / source_snapshot.name).write_bytes(
        source_snapshot.read_bytes()
    )
    duplicate = next(
        item
        for item in await discover_shared_projects()
        if item["folder"] == str(duplicate_folder)
    )
    assert duplicate["local_project_id"] == policy["id"]
    assert duplicate["linked_project_id"] is None
    with pytest.raises(HTTPException, match="already collaborating"):
        await open_shared_project(str(duplicate_folder))


@pytest.mark.asyncio
async def test_background_sync_retries_after_transient_failure(
    tmp_path, use_data_dir, monkeypatch
):
    use_data_dir(tmp_path / "resilient-sync")
    await db_module.init_db()
    stop_event = asyncio.Event()
    attempts = 0

    async def flaky_sync():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("database is locked")
        stop_event.set()
        return []

    monkeypatch.setattr(shared_service, "_stop_event", stop_event)
    monkeypatch.setattr(shared_service, "SYNC_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(shared_service, "sync_all_shared_projects", flaky_sync)
    monkeypatch.setattr(shared_service, "create_daily_backup", lambda: None)
    monkeypatch.setattr(shared_service, "_last_daily_backup_day", None)

    await asyncio.wait_for(shared_service._sync_loop(), timeout=1)

    assert attempts == 2
    health = shared_service.get_sync_health()
    assert health["sync_error"] is None
    assert health["last_checked_at"] is not None


# A folder that is gone for good must not keep a project linked (or undeletable) forever.
@pytest.mark.asyncio
async def test_sharing_can_be_stopped_when_the_folder_is_gone(tmp_path, use_data_dir):
    import shutil

    use_data_dir(tmp_path / "vanished")
    await db_module.init_db()
    shared_root = tmp_path / "Cloud" / "Team"
    await set_shared_root(str(shared_root))
    kept = await projects.create_project(projects.ProjectCreate(name="Kept study"))
    trashed = await projects.create_project(projects.ProjectCreate(name="Trashed study"))
    await share_project(kept["id"])
    await share_project(trashed["id"])
    shutil.rmtree(shared_root)

    with pytest.raises(HTTPException) as refused:
        await unlink_shared_project(kept["id"])
    assert refused.value.status_code == 409
    assert (await project_row(kept["id"]))["shared_folder"] is not None
    await unlink_shared_project(kept["id"], force=True)
    assert (await project_row(kept["id"]))["shared_folder"] is None

    await projects.delete_project(trashed["id"])
    with pytest.raises(HTTPException) as refused:
        await projects.delete_project_permanent(trashed["id"])
    assert refused.value.status_code == 409
    await projects.delete_project_permanent(trashed["id"], force=True)
    assert await project_row(trashed["id"]) is None


# The collaboration location must name a folder: not nothing, and not an existing file.
@pytest.mark.asyncio
async def test_collaboration_location_must_be_a_folder(tmp_path, use_data_dir):
    from fastapi import HTTPException

    from aqda.services import shared_projects as service

    use_data_dir(tmp_path / "data")
    await db_module.init_db()
    a_file = tmp_path / "notes.txt"
    a_file.write_text("x")
    for wrong in ("", "   ", str(a_file)):
        with pytest.raises(HTTPException) as refused:
            await service.set_shared_root(wrong)
        assert refused.value.status_code == 400
    assert (await service.set_shared_root(str(tmp_path / "shared"))).is_dir()


# "Collaboration folder is unavailable" goes away when the folder is back, also when
# nothing was edited in the meantime.
@pytest.mark.asyncio
async def test_the_unavailable_notice_goes_when_the_folder_returns(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "data")
    await db_module.init_db()
    await set_shared_root(str(tmp_path / "Drive"))
    project = await projects.create_project(projects.ProjectCreate(name="Study"))
    folder = Path((await share_project(project["id"]))["folder"])

    away = folder.with_name("away")
    folder.rename(away)
    await sync_project(project["id"])
    assert "unavailable" in (await project_row(project["id"]))["shared_sync_error"]

    away.rename(folder)
    await sync_project(project["id"])
    assert (await project_row(project["id"]))["shared_sync_error"] is None


# A file that a cloud client replaces between looking at it and reading it is left for the
# next pass, instead of being applied under the name of the version seen before.
@pytest.mark.asyncio
async def test_a_file_replaced_while_reading_is_left_for_the_next_pass(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "data")
    await db_module.init_db()
    await set_shared_root(str(tmp_path / "Drive"))
    project = await projects.create_project(projects.ProjectCreate(name="Study"))
    folder = Path((await share_project(project["id"]))["folder"])
    seen = (await shared_service._snapshot_infos(folder))[0]
    assert await shared_service._read_inspected(seen) is not None

    await projects.update_project(project["id"], projects.ProjectUpdate(description="Newer"))
    await sync_project(project["id"])
    assert await shared_service._read_inspected(seen) is None
    fresh = (await shared_service._snapshot_infos(folder))[0]
    assert fresh.head_snapshot_id != seen.head_snapshot_id
    assert await shared_service._read_inspected(fresh) is not None


# The same in a whole sync pass: Alice's file is replaced by her next version after Bob's
# AQDA has looked at it and before it reads it. That pass applies nothing and records
# nothing; the next one brings Bob to Alice's newest version.
@pytest.mark.asyncio
async def test_a_pass_does_not_apply_a_file_replaced_under_it(
    tmp_path, use_data_dir, monkeypatch
):
    shared_root = tmp_path / "Drive"
    alice_data = use_data_dir(tmp_path / "alice")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    alice = await projects.create_project(projects.ProjectCreate(name="Study"))
    folder = Path((await share_project(alice["id"]))["folder"])
    bob_data = use_data_dir(tmp_path / "bob")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    bob = (await open_shared_project(str(folder)))["project_id"]

    use_data_dir(alice_data)
    await projects.update_project(alice["id"], projects.ProjectUpdate(description="Alice 1"))
    await sync_project(alice["id"])
    alice_file = max((folder / "snapshots").glob("*.aqda"), key=lambda p: p.stat().st_mtime_ns)
    first_version = alice_file.read_bytes()
    await projects.update_project(alice["id"], projects.ProjectUpdate(description="Alice 2"))
    await sync_project(alice["id"])
    second_version = alice_file.read_bytes()
    alice_file.write_bytes(first_version)

    use_data_dir(bob_data)
    read = shared_service._read_inspected
    replaced = []

    async def replaced_before_reading(info):
        if not replaced and info.path == alice_file:
            alice_file.write_bytes(second_version)
            replaced.append(info.head_snapshot_id)
        return await read(info)

    monkeypatch.setattr(shared_service, "_read_inspected", replaced_before_reading)
    result = await sync_project(bob)
    assert replaced and result["imported"] == []
    row = await project_row(bob)
    assert row["description"] == "" and row["shared_last_snapshot_id"] != replaced[0]

    result = await sync_project(bob)
    assert len(result["imported"]) == 1
    assert (await project_row(bob))["description"] == "Alice 2"


# One colleague's file that cannot be applied does not stop this computer's own changes
# from going out; the reason is shown as the project's status.
@pytest.mark.asyncio
async def test_a_file_that_cannot_be_applied_does_not_stop_the_pass(
    tmp_path, use_data_dir, monkeypatch
):
    shared_root = tmp_path / "Drive"
    alice_data = use_data_dir(tmp_path / "alice")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    alice = await projects.create_project(projects.ProjectCreate(name="Study"))
    folder = Path((await share_project(alice["id"]))["folder"])
    use_data_dir(tmp_path / "bob")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    bob = (await open_shared_project(str(folder)))["project_id"]
    await projects.update_project(bob, projects.ProjectUpdate(description="Bob 1"))
    await sync_project(bob)

    use_data_dir(alice_data)
    await projects.update_project(alice["id"], projects.ProjectUpdate(description="Alice 1"))

    async def refuse(*args, **kwargs):
        raise HTTPException(400, "The project snapshot is incomplete or corrupted")

    monkeypatch.setattr(projects, "import_package_bytes", refuse)
    result = await sync_project(alice["id"])
    assert result["published"]["published"] is True
    assert "incomplete or corrupted" in (await project_row(alice["id"]))["shared_sync_error"]


# Links and special files in a shared folder are not opened as project files.
@pytest.mark.asyncio
async def test_links_in_the_shared_folder_are_not_opened(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "data")
    await db_module.init_db()
    await set_shared_root(str(tmp_path / "Drive"))
    project = await projects.create_project(projects.ProjectCreate(name="Study"))
    folder = Path((await share_project(project["id"]))["folder"])
    real = next((folder / "snapshots").glob("*.aqda"))
    outside = tmp_path / "elsewhere.aqda"
    outside.write_bytes(real.read_bytes())
    try:
        (folder / "snapshots" / "writer-link.aqda").symlink_to(outside)
    except OSError:
        pytest.skip("this system does not allow links here")
    infos = await shared_service._snapshot_infos(folder)
    assert [info.path for info in infos] == [real]


# Closing AQDA syncs first and says which shared projects did not reach their folder.
@pytest.mark.asyncio
async def test_closing_reports_shared_projects_that_were_not_synced(tmp_path, use_data_dir):
    from types import SimpleNamespace

    from aqda.routers import system

    use_data_dir(tmp_path / "data")
    await db_module.init_db()
    await set_shared_root(str(tmp_path / "Drive"))
    reached = await projects.create_project(projects.ProjectCreate(name="Reached"))
    missed = await projects.create_project(projects.ProjectCreate(name="Missed"))
    await share_project(reached["id"])
    folder = Path((await share_project(missed["id"]))["folder"])
    for project in (reached, missed):
        await projects.update_project(
            project["id"], projects.ProjectUpdate(description="Edited just before closing")
        )
    assert await shared_service.unpublished_shared_projects() == ["Missed", "Reached"]
    folder.rename(folder.with_name("away"))

    server = SimpleNamespace(should_exit=False)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(uvicorn_server=server)))
    answer = await system.shutdown_aqda(request)
    assert answer["closing"] is True
    assert answer["not_synced"] == ["Missed"] and answer["sync_checked"] is True
    await asyncio.sleep(0.3)
    assert server.should_exit is True


# AQDA closes even when it cannot read which shared projects reached their folder (the
# database busy or unreadable at that moment), and says that it could not check.
@pytest.mark.asyncio
async def test_closing_does_not_depend_on_the_check_of_shared_projects(
    tmp_path, use_data_dir, monkeypatch
):
    import sqlite3
    from types import SimpleNamespace

    from aqda.routers import system

    use_data_dir(tmp_path / "data")
    await db_module.init_db()

    async def unreadable():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(system, "unpublished_shared_projects", unreadable)
    server = SimpleNamespace(should_exit=False)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(uvicorn_server=server)))
    answer = await system.shutdown_aqda(request)
    assert answer["closing"] is True
    assert answer["not_synced"] == [] and answer["sync_checked"] is False
    await asyncio.sleep(0.3)
    assert server.should_exit is True


# A file in the folder that holds several projects is not a version of the shared project.
# Taking it in would create projects here that nobody shared with this researcher.
@pytest.mark.asyncio
async def test_a_shared_file_with_several_projects_is_left_alone(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "data")
    await db_module.init_db()
    await set_shared_root(str(tmp_path / "Drive"))
    project = await projects.create_project(projects.ProjectCreate(name="Study"))
    folder = Path((await share_project(project["id"]))["folder"])

    package, _, _ = await build_aqda_snapshot(project["id"])
    crafted = folder / "snapshots" / "writer-someone-else.aqda"
    crafted.write_bytes(package)
    connection = sqlite3.connect(crafted)
    connection.execute(
        "INSERT INTO project (name, lineage_id, revision) VALUES ('Unrelated', 'other', 3)"
    )
    connection.execute("UPDATE project SET revision=revision+5 WHERE name='Study'")
    connection.commit()
    connection.close()

    with pytest.raises(ValueError):
        shared_service._inspect_snapshot(crafted)
    result = await sync_project(project["id"])
    assert result["imported"] == [] and result["conflicts"] == []
    assert [row["name"] for row in await project_rows()] == ["Study"]

    # Even handed to the import directly, only the project that was asked for is looked at.
    result = await projects.import_package_bytes(
        crafted.read_bytes(), mode="auto", only_lineage_id=project["lineage_id"]
    )
    assert [row["name"] for row in await project_rows()] == ["Study"]


# A copy of the shared project that lies in the Trash comes back when the project is
# opened from the folder, and the work in it is combined with the shared version.
@pytest.mark.asyncio
@pytest.mark.parametrize("edited", [True, False])
async def test_opening_a_shared_project_over_a_copy_in_the_trash(tmp_path, use_data_dir, edited):
    shared_root = tmp_path / "Drive"
    use_data_dir(tmp_path / "alice")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    alice = await projects.create_project(projects.ProjectCreate(name="Study"))
    folder = Path((await share_project(alice["id"]))["folder"])
    baseline = next((folder / "snapshots").glob("*.aqda")).read_bytes()
    await projects.update_project(alice["id"], projects.ProjectUpdate(description="Alice 1"))
    await sync_project(alice["id"])

    use_data_dir(tmp_path / "bob")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    bob = (await projects.import_package_bytes(baseline))["imported"][0]["id"]
    if edited:
        await projects.update_project(bob, projects.ProjectUpdate(name="Study of trust"))
    await projects.delete_project(bob)

    opened = await open_shared_project(str(folder))
    assert opened["project_id"] == bob and await project_count() == 1
    row = await project_row(bob)
    assert row["deleted_at"] is None and row["description"] == "Alice 1"
    assert row["name"] == ("Study of trust" if edited else "Study")
    assert row["shared_folder"] == str(folder)


# What a computer received from a colleague is in its own file as well, so it stays in
# the folder when that colleague stops sharing and takes their file along.
@pytest.mark.asyncio
async def test_a_received_version_stays_in_the_folder_when_its_file_leaves(
    tmp_path, use_data_dir
):
    shared_root = tmp_path / "Drive"
    alice_data = use_data_dir(tmp_path / "alice")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    alice = (await projects.create_project(projects.ProjectCreate(name="Study")))["id"]
    folder = Path((await share_project(alice))["folder"])
    bob_data = use_data_dir(tmp_path / "bob")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    bob = (await open_shared_project(str(folder)))["project_id"]

    use_data_dir(alice_data)
    await projects.update_project(alice, projects.ProjectUpdate(description="Version 2"))
    await sync_project(alice)
    use_data_dir(bob_data)
    assert (await sync_project(bob))["imported"]
    use_data_dir(alice_data)
    await unlink_shared_project(alice)
    use_data_dir(bob_data)
    files = list((folder / "snapshots").glob("*.aqda"))
    assert len(files) == 1
    connection = sqlite3.connect(files[0])
    try:
        assert connection.execute("SELECT description FROM project").fetchone()[0] == "Version 2"
    finally:
        connection.close()
    # Bob's file is written again if it disappears.
    files[0].unlink()
    shared_service._snapshot_cache.clear()
    await shared_service.sync_all_shared_projects()
    assert len(list((folder / "snapshots").glob("*.aqda"))) == 1
