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
    resolve_conflict_copy,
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
async def test_existing_local_changes_require_choice_before_connecting(
    tmp_path, use_data_dir
):
    shared_root = tmp_path / "Drive" / "coding"

    alice_data = use_data_dir(tmp_path / "alice-existing")
    await db_module.init_db()
    alice = await projects.create_project(projects.ProjectCreate(name="Existing study"))
    baseline, _, _ = await build_aqda_snapshot(alice["id"])

    bob_data = use_data_dir(tmp_path / "bob-existing")
    await db_module.init_db()
    imported = await projects.import_package_bytes(baseline)
    bob_id = imported["imported"][0]["id"]
    await projects.update_project(
        bob_id, projects.ProjectUpdate(description="Minor local test coding")
    )

    use_data_dir(alice_data)
    await set_shared_root(str(shared_root))
    (shared_root / "Existing study.aqda").write_bytes(baseline)
    folder = Path((await share_project(alice["id"]))["folder"])

    use_data_dir(bob_data)
    await set_shared_root(str(shared_root))
    assert (await shared_router.shared_status())["standalone_aqda_count"] == 1
    discovered = await discover_shared_projects()
    assert discovered[0]["local_project_id"] == bob_id
    assert discovered[0]["linked_project_id"] is None

    needs_choice = await open_shared_project(str(folder))
    assert needs_choice["needs_local_newer_choice"] is True
    assert needs_choice["local_relation"] == "newer"
    assert (await project_row(bob_id))["description"] == "Minor local test coding"
    assert (await project_row(bob_id))["shared_folder"] is None

    connected = await open_shared_project(str(folder), "use_shared")
    assert connected["needs_local_newer_choice"] is False
    assert connected["backup_path"]
    assert (await project_row(bob_id))["description"] == ""
    assert (await project_row(bob_id))["shared_folder"] == str(folder)
    assert await project_count() == 1
    assert len(list((folder / "snapshots").glob("*.aqda"))) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["use_shared", "use_local"])
async def test_divergent_local_copy_requires_choice_before_connecting(
    tmp_path, use_data_dir, choice
):
    shared_root = tmp_path / "Drive" / "divergent-study"

    use_data_dir(tmp_path / "alice-divergent-open")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    alice = await projects.create_project(projects.ProjectCreate(name="Divergent study"))
    folder = Path((await share_project(alice["id"]))["folder"])
    baseline = next((folder / "snapshots").glob("*.aqda")).read_bytes()
    await projects.update_project(
        alice["id"], projects.ProjectUpdate(description="Alice changed the shared copy")
    )
    await sync_project(alice["id"])

    use_data_dir(tmp_path / "bob-divergent-open")
    await db_module.init_db()
    imported = await projects.import_package_bytes(baseline)
    bob_id = imported["imported"][0]["id"]
    await projects.update_project(
        bob_id, projects.ProjectUpdate(description="Bob independently changed his copy")
    )
    await set_shared_root(str(shared_root))

    writer_count = len(list((folder / "snapshots").glob("*.aqda")))
    needs_choice = await open_shared_project(str(folder))
    assert needs_choice["needs_local_newer_choice"] is True
    assert needs_choice["local_relation"] == "divergent"
    assert (await project_row(bob_id))["description"] == "Bob independently changed his copy"
    assert (await project_row(bob_id))["shared_folder"] is None
    assert len(list((folder / "snapshots").glob("*.aqda"))) == writer_count

    connected = await open_shared_project(str(folder), choice)
    assert (await project_row(bob_id))["shared_folder"] == str(folder)
    if choice == "use_shared":
        assert connected["backup_path"]
        assert (await project_row(bob_id))["description"] == "Alice changed the shared copy"
        assert await project_count() == 1
    else:
        assert connected["conflicts"]
        assert (await project_row(bob_id))["description"] == (
            "Bob independently changed his copy"
        )
        assert await project_count() == 2
        mirror = next(row for row in await project_rows() if row["id"] != bob_id)
        assert mirror["description"] == "Alice changed the shared copy"
        assert mirror["shared_folder"] is None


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
async def test_simultaneous_shared_edits_keep_both_versions(tmp_path, use_data_dir):
    shared_root = tmp_path / "Drive"

    alice_data = use_data_dir(tmp_path / "alice")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    alice = await projects.create_project(projects.ProjectCreate(name="Parallel study"))
    folder = Path((await share_project(alice["id"]))["folder"])

    bob_data = use_data_dir(tmp_path / "bob")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    bob = await open_shared_project(str(folder))

    use_data_dir(alice_data)
    await projects.update_project(
        alice["id"], projects.ProjectUpdate(description="Alice branch")
    )
    await sync_project(alice["id"])

    use_data_dir(bob_data)
    await projects.update_project(
        bob["project_id"], projects.ProjectUpdate(description="Bob branch")
    )
    result = await sync_project(bob["project_id"])
    assert len(result["conflicts"]) == 1
    assert await project_count() == 2
    original = await project_row(bob["project_id"])
    assert original["description"] == "Bob branch"
    assert "single local reference copy" in original["shared_sync_error"]
    assert len(list(shared_root.glob("*.aqda-project"))) == 1
    # The copy is named like its badge in the interface, a collaborator reference.
    reference = result["conflicts"][0]["name"]
    assert reference.startswith("Parallel study (collaborator reference")
    assert "conflicting copy" not in reference

    # One collaborator can keep publishing while the other remains divergent.
    # The existing reference copy advances; neither local projects nor shared
    # project folders multiply on every new remote head.
    for version in range(2, 6):
        use_data_dir(alice_data)
        await projects.update_project(
            alice["id"], projects.ProjectUpdate(description=f"Alice branch {version}")
        )
        await sync_project(alice["id"])

        use_data_dir(bob_data)
        await sync_project(bob["project_id"])
        assert await project_count() == 2
        assert len(list(shared_root.glob("*.aqda-project"))) == 1

    rows = await project_rows()
    mirror = next(row for row in rows if row["id"] != bob["project_id"])
    assert mirror["description"] == "Alice branch 5"
    assert mirror["shared_folder"] is None
    assert "updates automatically" in mirror["shared_sync_error"]
    assert (await projects.get_project(mirror["id"]))["is_conflict_mirror"] == 1
    with pytest.raises(HTTPException, match="cannot be shared separately"):
        await share_project(mirror["id"])

    resolved = await resolve_conflict_copy(mirror["id"], "use_reference")
    assert resolved["project_id"] == bob["project_id"]
    assert resolved["backup_path"]
    assert "previous local version" in resolved["archived_project_name"]
    assert (await project_row(bob["project_id"]))["description"] == "Alice branch 5"
    archive = await project_row(resolved["archived_project_id"])
    assert archive["description"] == "Bob branch"
    assert archive["shared_folder"] is None
    assert await project_count() == 2
    assert len(list(shared_root.glob("*.aqda-project"))) == 1
    for writer in (folder / "snapshots").glob("*.aqda"):
        snapshot = sqlite3.connect(writer)
        try:
            assert snapshot.execute("SELECT description FROM project").fetchone()[0] == (
                "Alice branch 5"
            )
        finally:
            snapshot.close()

    # The collaborator whose current branch won dismisses the other reference
    # locally. Both computers now continue from Alice's same snapshot history.
    use_data_dir(alice_data)
    alice_rows = await project_rows()
    alice_mirror = next(row for row in alice_rows if row["id"] != alice["id"])
    kept = await resolve_conflict_copy(alice_mirror["id"], "keep_current")
    assert kept["project_id"] == alice["id"]
    assert (await project_row(alice_mirror["id"]))["deleted_at"] is not None
    assert (await project_row(alice["id"]))["shared_sync_error"] is None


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


@pytest.mark.asyncio
async def test_a_refused_reference_copy_refresh_is_retried(tmp_path, use_data_dir):
    import uuid

    shared_root = tmp_path / "Drive"
    alice_data = use_data_dir(tmp_path / "alice")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    alice = await projects.create_project(projects.ProjectCreate(name="Parallel study"))
    folder = Path((await share_project(alice["id"]))["folder"])

    bob_data = use_data_dir(tmp_path / "bob")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    bob = (await open_shared_project(str(folder)))["project_id"]

    use_data_dir(alice_data)
    await projects.update_project(alice["id"], projects.ProjectUpdate(description="Alice 1"))
    await sync_project(alice["id"])
    use_data_dir(bob_data)
    await projects.update_project(bob, projects.ProjectUpdate(description="Bob branch"))
    assert len((await sync_project(bob))["conflicts"]) == 1
    mirror = next(row for row in await project_rows() if row["id"] != bob)

    # A program runs in Bob's reference copy while Alice publishes a newer version.
    db = await db_module.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO coding_run (project_id, uuid, label, status, last_activity_at) "
            "VALUES (?, ?, 'Copy run', 'running', datetime('now'))",
            (mirror["id"], str(uuid.uuid4())),
        )
        run_id = cursor.lastrowid
        await db.commit()
    finally:
        await db.close()
    use_data_dir(alice_data)
    await projects.update_project(alice["id"], projects.ProjectUpdate(description="Alice 2"))
    await sync_project(alice["id"])

    use_data_dir(bob_data)
    for _ in range(2):
        await sync_project(bob)
        status = (await project_row(bob))["shared_sync_error"]
        # Both are said: a concurrent version waits for a choice, and why it is not current.
        assert "Copy run" in status and "single local reference copy" in status
        assert (await project_row(mirror["id"]))["description"] == "Alice 1"

    # Once the run has ended, the next pass brings the reference copy up to date.
    db = await db_module.get_db()
    try:
        await db.execute("UPDATE coding_run SET status='finished' WHERE id=?", (run_id,))
        await db.commit()
    finally:
        await db.close()
    await sync_project(bob)
    assert (await project_row(mirror["id"]))["description"] == "Alice 2"
    assert "Copy run" not in (await project_row(bob))["shared_sync_error"]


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


# Two computers, one shared project, and Bob working beside Alice's newer version: the
# starting point of the tests below. Returns the folder, both data folders and project IDs.
async def diverged_pair(tmp_path, use_data_dir):
    shared_root = tmp_path / "Drive"
    alice_data = use_data_dir(tmp_path / "alice")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    alice = await projects.create_project(projects.ProjectCreate(name="Parallel study"))
    folder = Path((await share_project(alice["id"]))["folder"])

    bob_data = use_data_dir(tmp_path / "bob")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    bob = (await open_shared_project(str(folder)))["project_id"]

    use_data_dir(alice_data)
    await projects.update_project(alice["id"], projects.ProjectUpdate(description="Alice 1"))
    await sync_project(alice["id"])
    use_data_dir(bob_data)
    await projects.update_project(bob, projects.ProjectUpdate(description="Bob branch"))
    assert len((await sync_project(bob))["conflicts"]) == 1
    return folder, alice_data, alice["id"], bob_data, bob


# The notice about a colleague's concurrent version stays until a choice is made. Before,
# the next local edit that went out removed it, although nothing had been decided.
@pytest.mark.asyncio
async def test_the_concurrent_version_notice_survives_the_next_edit(tmp_path, use_data_dir):
    _, _, _, _, bob = await diverged_pair(tmp_path, use_data_dir)
    assert "single local reference copy" in (await project_row(bob))["shared_sync_error"]

    await projects.update_project(bob, projects.ProjectUpdate(description="Bob goes on"))
    assert (await sync_project(bob))["published"]["published"] is True
    assert "single local reference copy" in (await project_row(bob))["shared_sync_error"]

    # A reference copy that was edited by hand is named as such.
    mirror = next(row for row in await project_rows() if row["id"] != bob)
    await projects.update_project(mirror["id"], projects.ProjectUpdate(description="Touched"))
    await sync_project(bob)
    assert "was edited locally" in (await project_row(bob))["shared_sync_error"]


# A reference copy the researcher deleted for good is a decision taken: its version no
# longer counts as waiting for one, and the notice goes.
@pytest.mark.asyncio
async def test_a_deleted_reference_copy_no_longer_waits_for_a_choice(tmp_path, use_data_dir):
    _, _, _, _, bob = await diverged_pair(tmp_path, use_data_dir)
    mirror = next(row for row in await project_rows() if row["id"] != bob)

    await projects.delete_project(mirror["id"])
    await sync_project(bob)
    assert (await project_row(bob))["shared_sync_error"] is None

    await projects.delete_project_permanent(mirror["id"])
    await sync_project(bob)
    assert (await project_row(bob))["shared_sync_error"] is None
    db = await db_module.get_db()
    try:
        assert await shared_service._open_branches(db, bob) == []
    finally:
        await db.close()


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


# A project replaced by another version with the same revision number is a new version
# for the folder. Comparing only the numbers left this computer's file on the old one.
@pytest.mark.asyncio
async def test_a_version_of_the_same_revision_is_published(tmp_path, use_data_dir):
    folder, alice_data, alice, _, bob = await diverged_pair(tmp_path, use_data_dir)
    await sync_project(bob)
    bob_row = await project_row(bob)
    use_data_dir(alice_data)
    alice_row = await project_row(alice)
    assert alice_row["revision"] == bob_row["revision"]
    alice_file = next(
        path for path in (folder / "snapshots").glob("*.aqda")
        if shared_service._inspect_snapshot(path).head_snapshot_id
        == alice_row["head_snapshot_id"]
    )

    # Bob takes Alice's version by importing her file by hand.
    use_data_dir(tmp_path / "bob")
    await projects.import_package_bytes(
        alice_file.read_bytes(), mode="replace", target_lineage_id=bob_row["lineage_id"]
    )
    assert (await project_row(bob))["revision"] == bob_row["revision"]
    assert (await sync_project(bob))["published"]["published"] is True
    heads = {
        shared_service._inspect_snapshot(path).head_snapshot_id
        for path in (folder / "snapshots").glob("*.aqda")
    }
    assert heads == {alice_row["head_snapshot_id"]}
    # And only once: the next pass has nothing to do.
    assert (await sync_project(bob))["published"] is None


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


# A copy of the shared project in the Trash that holds work of its own is not overwritten
# without asking; one that the shared version already contains is simply brought back.
@pytest.mark.asyncio
@pytest.mark.parametrize("edited", [True, False])
async def test_opening_a_shared_project_over_a_copy_in_the_trash(
    tmp_path, use_data_dir, monkeypatch, edited
):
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
        await projects.update_project(bob, projects.ProjectUpdate(description="Bob's own"))
    await projects.delete_project(bob)

    opened = await open_shared_project(str(folder))
    if not edited:
        assert opened["project_id"] == bob
        row = await project_row(bob)
        assert row["deleted_at"] is None and row["description"] == "Alice 1"
        return
    assert opened["needs_local_newer_choice"] is True
    assert opened["local_trashed"] is True
    assert opened["local_relation"] == "divergent"
    row = await project_row(bob)
    assert row["deleted_at"] is not None and row["description"] == "Bob's own"

    # "Use the shared version" that cannot be applied leaves the copy in the Trash as it was.
    replace = projects.import_package_bytes

    async def refused(content, mode="auto", **options):
        if mode == "replace":
            raise HTTPException(409, "A model run is in progress")
        return await replace(content, mode=mode, **options)

    monkeypatch.setattr(projects, "import_package_bytes", refused)
    with pytest.raises(HTTPException):
        await open_shared_project(str(folder), "use_shared")
    row = await project_row(bob)
    assert row["deleted_at"] is not None and row["description"] == "Bob's own"
    monkeypatch.setattr(projects, "import_package_bytes", replace)

    kept = await open_shared_project(str(folder), "use_local")
    assert kept["project_id"] == bob
    row = await project_row(bob)
    assert row["deleted_at"] is None and row["description"] == "Bob's own"
    assert row["shared_folder"] == str(folder)


# "Use the reference version" sets the local version aside first. An edit made between
# that and the switch would be in neither version, so the switch is refused and nothing
# changes.
@pytest.mark.asyncio
async def test_use_reference_refuses_when_the_project_changed_meanwhile(
    tmp_path, use_data_dir, monkeypatch
):
    _, _, _, _, bob = await diverged_pair(tmp_path, use_data_dir)
    mirror = next(row for row in await project_rows() if row["id"] != bob)
    rename = shared_service._rename_as_local_archive

    async def edit_meanwhile(project_id, original_name):
        await projects.update_project(bob, projects.ProjectUpdate(description="Late edit"))
        return await rename(project_id, original_name)

    monkeypatch.setattr(shared_service, "_rename_as_local_archive", edit_meanwhile)
    with pytest.raises(HTTPException) as refused:
        await resolve_conflict_copy(mirror["id"], "use_reference")
    assert refused.value.status_code == 409
    assert (await project_row(bob))["description"] == "Late edit"
    # The archive copy made for the switch is gone again; the reference copy is still there.
    assert {row["id"] for row in await project_rows()} == {bob, mirror["id"]}

    monkeypatch.setattr(shared_service, "_rename_as_local_archive", rename)
    resolved = await resolve_conflict_copy(mirror["id"], "use_reference")
    assert (await project_row(bob))["description"] == "Alice 1"
    assert (await project_row(resolved["archived_project_id"]))["description"] == "Late edit"


# A researcher who took a colleague's version gave their own one up. That version still
# lies in the shared folder if the step that follows could not write there (the folder away
# for a moment). The next sync must not bring it back as a "collaborator reference": it is
# no colleague's work, and the decision about it has been made.
@pytest.mark.asyncio
async def test_a_version_given_up_does_not_come_back_as_a_reference(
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
    await projects.update_project(alice["id"], projects.ProjectUpdate(description="Alice"))
    await sync_project(alice["id"])
    use_data_dir(bob_data)
    await projects.update_project(bob, projects.ProjectUpdate(description="Bob"))
    assert len((await sync_project(bob))["conflicts"]) == 1
    given_up = (await project_row(bob))["head_snapshot_id"]
    mirror = next(row for row in await project_rows() if row["id"] != bob)

    # Bob takes Alice's version; writing it to the folder fails this once.
    real_publish = shared_service._publish_project

    async def folder_away(*args, **kwargs):
        raise OSError("The folder is away")

    monkeypatch.setattr(shared_service, "_publish_project", folder_away)
    with pytest.raises(OSError):
        await resolve_conflict_copy(mirror["id"], "use_reference")
    monkeypatch.setattr(shared_service, "_publish_project", real_publish)
    assert (await project_row(bob))["description"] == "Alice"
    # Bob's own file in the folder still holds the version he gave up.
    heads = {info.head_snapshot_id for info in await shared_service._snapshot_infos(folder)}
    assert given_up in heads
    count = await project_count()   # the project and the archive of the given-up version

    for _ in range(2):
        result = await sync_project(bob)
        assert result["conflicts"] == []
        assert await project_count() == count
        assert (await project_row(bob))["shared_sync_error"] is None
    # The pass also wrote Bob's current version over the one he gave up.
    heads = {info.head_snapshot_id for info in await shared_service._snapshot_infos(folder)}
    assert given_up not in heads



# Three researchers. Ben takes Cara's version over Alice's, which he had. For Ben, Alice's
# version is decided and does not come back while her file still holds it; what she builds
# on it later is new work and arrives. Cara never saw Alice's version: Ben's decision
# travels in the history of his file, but it is not hers, and she is shown Alice's work.
@pytest.mark.asyncio
async def test_only_the_researcher_who_gave_a_version_up_stops_seeing_it(tmp_path, use_data_dir):
    shared_root = tmp_path / "Drive"
    data = {}
    ids = {}
    data["alice"] = use_data_dir(tmp_path / "alice")
    await db_module.init_db()
    await set_shared_root(str(shared_root))
    ids["alice"] = (await projects.create_project(projects.ProjectCreate(name="Study")))["id"]
    folder = Path((await share_project(ids["alice"]))["folder"])
    for name in ("ben", "cara"):
        data[name] = use_data_dir(tmp_path / name)
        await db_module.init_db()
        await set_shared_root(str(shared_root))
        ids[name] = (await open_shared_project(str(folder)))["project_id"]

    async def edit(name: str, text: str) -> None:
        use_data_dir(data[name])
        await projects.update_project(ids[name], projects.ProjectUpdate(description=text))

    async def sync(name: str) -> dict:
        use_data_dir(data[name])
        return await sync_project(ids[name])

    # Alice's version reaches Ben. Cara works without a connection and writes hers later.
    await edit("alice", "Alice")
    await sync("alice")
    assert (await sync("ben"))["imported"]
    await edit("cara", "Cara")
    await shared_service._publish_project(ids["cara"], force=True)

    # Ben is shown Cara's version, takes it, and goes on from there.
    assert len((await sync("ben"))["conflicts"]) == 1
    mirror = next(row for row in await project_rows() if row["id"] != ids["ben"])
    await resolve_conflict_copy(mirror["id"], "use_reference")
    await edit("ben", "Ben after Cara")
    count = await project_count()
    for _ in range(2):
        # Alice's file still holds the version Ben gave up: no reference of it for him.
        assert (await sync("ben"))["conflicts"] == []
        assert await project_count() == count

    # Cara gets Ben's version, whose history names Alice's, and is still shown Alice's work.
    result = await sync("cara")
    assert [item["action"] for item in result["imported"]] == ["update"]
    assert len(result["conflicts"]) == 1
    use_data_dir(data["cara"])
    assert (await project_row(ids["cara"]))["description"] == "Ben after Cara"
    reference = next(row for row in await project_rows() if row["id"] != ids["cara"])
    assert reference["description"] == "Alice"

    # Alice goes on with her version. That is new work, and Ben is shown it, once.
    await edit("alice", "Alice, later")
    await sync("alice")
    result = await sync("ben")
    assert len(result["conflicts"]) == 1
    assert await project_count() == count + 1
    assert (await sync("ben"))["conflicts"] == []
    assert await project_count() == count + 1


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


# What "published" means, and what the status line says for several waiting versions.
def test_published_state_and_the_notice_for_several_versions():
    published = {
        "shared_last_published_revision": 3, "revision": 3,
        "head_snapshot_id": "v3", "shared_last_snapshot_id": "v3",
    }
    assert shared_service._is_published(published)
    assert not shared_service._is_published({**published, "revision": 4})
    assert not shared_service._is_published({**published, "head_snapshot_id": "other"})
    # Replaced by a file that was never exported: it has no version yet, so it must go out.
    assert not shared_service._is_published({**published, "head_snapshot_id": None})
    assert not shared_service._is_published({**published, "shared_last_published_revision": None})

    one = {"name": "Copy A", "revision": 5, "conflict_base_revision": 5}
    edited = {"name": "Copy B", "revision": 6, "conflict_base_revision": 5}
    assert shared_service._open_branches_message([]) is None
    assert "“Copy A” is the single local reference copy" in shared_service._open_branches_message([one])
    assert "was edited locally" in shared_service._open_branches_message([edited])
    assert shared_service._open_branches_message([one, edited]).startswith("2 concurrent versions")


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


# The reference copy is brought up to date only if nothing was written in it. That is
# looked at again in the step that replaces it: a memo saved while the colleague's file was
# being read stays.
@pytest.mark.asyncio
async def test_a_reference_edited_during_its_refresh_is_not_replaced(
    tmp_path, use_data_dir, monkeypatch
):
    _, alice_data, alice, bob_data, bob = await diverged_pair(tmp_path, use_data_dir)
    mirror = next(row for row in await project_rows() if row["id"] != bob)

    use_data_dir(alice_data)
    await projects.update_project(alice, projects.ProjectUpdate(description="Alice 2"))
    await sync_project(alice)

    use_data_dir(bob_data)
    read = shared_service._read_inspected

    async def edit_then_read(info):
        await projects.update_project(
            mirror["id"], projects.ProjectUpdate(description="Bob's note in the reference")
        )
        return await read(info)

    monkeypatch.setattr(shared_service, "_read_inspected", edit_then_read)
    await sync_project(bob)
    monkeypatch.setattr(shared_service, "_read_inspected", read)
    assert (await project_row(mirror["id"]))["description"] == "Bob's note in the reference"
    await sync_project(bob)
    assert (await project_row(mirror["id"]))["description"] == "Bob's note in the reference"
    assert "was edited locally" in (await project_row(bob))["shared_sync_error"]


# "Use this version" takes the version the reference shows. If the colleague has saved
# again and the reference has not caught up, the researcher is asked to look again.
@pytest.mark.asyncio
async def test_a_version_newer_than_the_reference_is_not_taken_over_unseen(
    tmp_path, use_data_dir
):
    _, alice_data, alice, bob_data, bob = await diverged_pair(tmp_path, use_data_dir)
    mirror = next(row for row in await project_rows() if row["id"] != bob)

    use_data_dir(alice_data)
    await projects.update_project(alice, projects.ProjectUpdate(description="Alice 2"))
    await sync_project(alice)

    use_data_dir(bob_data)
    with pytest.raises(HTTPException) as refused:
        await resolve_conflict_copy(mirror["id"], "use_reference")
    assert refused.value.status_code == 409 and "newer version" in refused.value.detail
    assert (await project_row(bob))["description"] == "Bob branch"

    await sync_project(bob)
    assert (await project_row(mirror["id"]))["description"] == "Alice 2"
    await resolve_conflict_copy(mirror["id"], "use_reference")
    assert (await project_row(bob))["description"] == "Alice 2"


# A reference in which something was written while collaboration switched to its version
# is kept as an ordinary project instead of being deleted with that text.
@pytest.mark.asyncio
async def test_a_reference_edited_while_it_is_taken_over_is_kept(
    tmp_path, use_data_dir, monkeypatch
):
    _, _, _, _, bob = await diverged_pair(tmp_path, use_data_dir)
    mirror = next(row for row in await project_rows() if row["id"] != bob)
    rename = shared_service._rename_as_local_archive

    async def edit_then_rename(project_id, original_name):
        await projects.update_project(
            mirror["id"], projects.ProjectUpdate(description="written meanwhile")
        )
        return await rename(project_id, original_name)

    monkeypatch.setattr(shared_service, "_rename_as_local_archive", edit_then_rename)
    await resolve_conflict_copy(mirror["id"], "use_reference")
    assert (await project_row(bob))["description"] == "Alice 1"
    kept = await project_row(mirror["id"])
    assert kept["description"] == "written meanwhile" and "was kept" in kept["shared_sync_error"]


# A version received from a colleague is in the folder through their file. When they stop
# sharing and their file goes, this computer writes the version itself; otherwise the
# folder would be left with its older file.
@pytest.mark.asyncio
async def test_a_received_version_is_written_when_its_file_leaves_the_folder(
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
    head = (await project_row(bob))["head_snapshot_id"]
    own_file = shared_service._writer_snapshot_path(folder, await shared_service._device_id())
    assert shared_service._inspect_snapshot(own_file).head_snapshot_id != head

    use_data_dir(alice_data)
    await unlink_shared_project(alice)
    use_data_dir(bob_data)
    shared_service._snapshot_cache.clear()
    await shared_service.sync_all_shared_projects()
    assert shared_service._inspect_snapshot(own_file).head_snapshot_id == head
    assert (await project_row(bob))["description"] == "Version 2"
