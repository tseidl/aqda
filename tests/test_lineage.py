"""Which incoming version counts as an update of a project, and which as a conflict."""

import pytest

import aqda.db as db_module
from aqda.routers import projects


async def classify(project_id: int, head: str, revision: int, incoming: list[dict]) -> str:
    db = await db_module.get_db()
    try:
        local = await (await db.execute("SELECT * FROM project WHERE id=?", (project_id,))).fetchone()
        return await projects._classify_same_lineage(db, local, head, revision, incoming)
    finally:
        await db.close()


def snapshot(snapshot_id: str, parent: str | None, revision: int) -> dict:
    return {"snapshot_id": snapshot_id, "parent_snapshot_id": parent, "revision": revision}


# A project that took over a colleague's version in a conflict still holds the snapshots of
# the version it gave up. A later version built on the given-up one is a conflict with the
# current version, not an update of it.
@pytest.mark.asyncio
async def test_a_version_built_on_an_abandoned_one_is_a_conflict(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "lineage")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Shared")))["id"]
    db = await db_module.get_db()
    try:
        # S1 is the common start; S2 was this researcher's own version, given up for the
        # colleague's S3, which is the current one. Both have revision 2.
        for snapshot_id, parent, revision in [("S1", None, 1), ("S2", "S1", 2), ("S3", "S1", 2)]:
            await db.execute(
                "INSERT INTO project_snapshot (snapshot_id, project_id, parent_snapshot_id, "
                "revision, created_at) VALUES (?, ?, ?, ?, '2026-01-01 00:00:00')",
                (snapshot_id, project, parent, revision),
            )
        await db.execute(
            "UPDATE project SET revision=2, head_snapshot_id='S3' WHERE id=?", (project,)
        )
        await db.commit()
    finally:
        await db.close()

    start = snapshot("S1", None, 1)
    # Built on the current version: an update.
    assert await classify(project, "S5", 3, [start, snapshot("S3", "S1", 2), snapshot("S5", "S3", 3)]) == "update"
    # Built on the given-up version: a conflict.
    assert await classify(project, "S4", 3, [start, snapshot("S2", "S1", 2), snapshot("S4", "S2", 3)]) == "conflict"
    # The given-up version itself is not "already here".
    assert await classify(project, "S2", 2, [start, snapshot("S2", "S1", 2)]) == "conflict"
    # The current version and its ancestors are.
    assert await classify(project, "S3", 2, [start, snapshot("S3", "S1", 2)]) == "unchanged"
    assert await classify(project, "S1", 1, [start]) == "local_newer"


# A project file that holds a view or trigger was not written by AQDA and is refused: a view
# named like a table could make reading the file run any query, also one that never ends.
@pytest.mark.asyncio
async def test_a_project_file_with_a_view_is_refused(tmp_path, use_data_dir):
    import sqlite3

    from fastapi import HTTPException

    from aqda.routers import export

    use_data_dir(tmp_path / "unsafe")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Honest")))["id"]
    package, _, _ = await export.build_aqda_snapshot(project)
    crafted = tmp_path / "crafted.aqda"
    crafted.write_bytes(package)
    con = sqlite3.connect(crafted)
    con.execute("CREATE VIEW sneaky AS SELECT 1")
    con.commit()
    con.close()

    use_data_dir(tmp_path / "receiver")
    await db_module.init_db()
    with pytest.raises(HTTPException) as refused:
        await projects.import_package_bytes(crafted.read_bytes())
    assert refused.value.status_code == 400 and "not a project file" in refused.value.detail
    # The untouched file is still welcome.
    assert (await projects.import_package_bytes(package))["imported"]


# Codes whose parents form a loop in an imported file come in at the top level, and steps
# that walk through child codes (deleting a code) end.
@pytest.mark.asyncio
async def test_codes_in_a_parent_loop_are_imported_at_the_top_level(tmp_path, use_data_dir):
    import sqlite3

    from aqda.routers import codes, export

    use_data_dir(tmp_path / "loop")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Loop")))["id"]
    a = (await codes.create_code(codes.CodeCreate(project_id=project, name="A")))["id"]
    b = (await codes.create_code(codes.CodeCreate(project_id=project, name="B", parent_id=a)))["id"]
    await codes.create_code(codes.CodeCreate(project_id=project, name="C", parent_id=b))
    package, _, _ = await export.build_aqda_snapshot(project)
    crafted = tmp_path / "loop.aqda"
    crafted.write_bytes(package)
    con = sqlite3.connect(crafted)
    ids = dict(con.execute("SELECT name, id FROM code").fetchall())
    con.execute("UPDATE code SET parent_id=? WHERE id=?", (ids["B"], ids["A"]))  # A under B under A
    con.commit()
    con.close()
    assert projects._codes_in_parent_loops(
        [{"id": 1, "parent_id": 2}, {"id": 2, "parent_id": 1}, {"id": 3, "parent_id": 2}]
    ) == {1, 2}

    use_data_dir(tmp_path / "receiver")
    await db_module.init_db()
    imported = (await projects.import_package_bytes(crafted.read_bytes()))["imported"][0]["id"]
    listed = {c["name"]: c for c in await codes.list_codes(imported)}
    assert listed["A"]["parent_id"] is None and listed["B"]["parent_id"] is None
    assert listed["C"]["parent_id"] == listed["B"]["id"]  # C was not part of the loop
    await codes.delete_code(listed["B"]["id"])  # ends; takes C along
    assert [c["name"] for c in await codes.list_codes(imported)] == ["A"]


# A virtual table in a project file is refused like a view.
@pytest.mark.asyncio
async def test_a_project_file_with_a_virtual_table_is_refused(tmp_path, use_data_dir):
    import sqlite3

    from fastapi import HTTPException

    from aqda.routers import export

    use_data_dir(tmp_path / "virtual")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Honest")))["id"]
    package, _, _ = await export.build_aqda_snapshot(project)
    crafted = tmp_path / "crafted.aqda"
    crafted.write_bytes(package)
    con = sqlite3.connect(crafted)
    try:
        con.execute("CREATE VIRTUAL TABLE sneaky USING fts5(body)")
    except sqlite3.OperationalError:
        pytest.skip("this SQLite has no FTS5 to build a virtual table with")
    con.commit()
    con.close()
    use_data_dir(tmp_path / "receiver")
    await db_module.init_db()
    with pytest.raises(HTTPException) as refused:
        await projects.import_package_bytes(crafted.read_bytes())
    assert refused.value.status_code == 400


# The backup before a colleague's version replaces a project is taken before the write
# step. A project edited in the moment between is, in an update, no longer replaced at all;
# when it is replaced on request, the backup is taken again so that it holds the edit.
@pytest.mark.asyncio
@pytest.mark.parametrize("mode,meanwhile", [
    ("auto", "nothing"), ("auto", "edit"), ("replace", "edit"), ("replace", "other version"),
])
async def test_the_update_backup_is_taken_before_the_write_step(
    tmp_path, use_data_dir, monkeypatch, mode, meanwhile
):
    from aqda.routers import projects
    from aqda.routers.export import build_aqda_snapshot

    alice_data = use_data_dir(tmp_path / "alice")
    await db_module.init_db()
    alice = await projects.create_project(projects.ProjectCreate(name="Study"))
    baseline, _, _ = await build_aqda_snapshot(alice["id"])
    bob_data = use_data_dir(tmp_path / "bob")
    await db_module.init_db()
    bob = (await projects.import_package_bytes(baseline))["imported"][0]
    use_data_dir(alice_data)
    await projects.update_project(alice["id"], projects.ProjectUpdate(description="Alice 1"))
    newer, _, _ = await build_aqda_snapshot(alice["id"])
    use_data_dir(bob_data)

    backup = projects.create_shared_update_backup
    calls = []

    def backup_with_an_edit_meanwhile(keep):
        import sqlite3

        other = sqlite3.connect(bob_data / "aqda.db", timeout=0)
        try:
            # A write step in progress keeps every other connection from writing.
            other.execute("BEGIN IMMEDIATE")
            if not calls and meanwhile == "edit":
                other.execute(
                    "UPDATE project SET revision=revision+1, description='Late edit' WHERE id=?",
                    (bob["id"],),
                )
            elif not calls and meanwhile == "other version":
                # Replaced by another version that carries the same revision number.
                other.execute(
                    "UPDATE project SET head_snapshot_id='another-version', "
                    "description='Late edit' WHERE id=?",
                    (bob["id"],),
                )
            other.execute("COMMIT")
            calls.append("outside the write step")
        except sqlite3.OperationalError:
            calls.append("inside the write step")
        finally:
            other.close()
        return backup(keep)

    monkeypatch.setattr(projects, "create_shared_update_backup", backup_with_an_edit_meanwhile)
    result = await projects.import_package_bytes(
        newer, mode=mode, target_lineage_id=bob["lineage_id"] if mode == "replace" else None
    )
    db = await db_module.get_db()
    try:
        row = await (
            await db.execute("SELECT description FROM project WHERE id=?", (bob["id"],))
        ).fetchone()
    finally:
        await db.close()
    if meanwhile == "nothing":
        # The usual case: the one backup, taken before the write step, serves the update.
        assert calls == ["outside the write step"]
        assert row["description"] == "Alice 1" and result["backup_path"]
    elif mode == "auto":
        # Bob's edit turned the update into concurrent work: nothing is replaced.
        assert calls == ["outside the write step"]
        assert result["imported"] == [] and result["backup_path"] is None
        assert row["description"] == "Late edit"
    else:
        assert calls == ["outside the write step", "inside the write step"]
        assert row["description"] == "Alice 1"
        import sqlite3

        kept = sqlite3.connect(result["backup_path"])
        try:
            assert kept.execute("SELECT description FROM project").fetchone()[0] == "Late edit"
        finally:
            kept.close()
