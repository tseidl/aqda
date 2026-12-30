"""Two and three computers working on one project through a shared folder.

Each "computer" is a data directory of its own; `at` switches between them. The folder is
an ordinary directory. What is tested is what researchers rely on: work done at the same
time is combined, nothing is lost without a way back, and when everyone has everything,
nobody writes any more.
"""

import json
from pathlib import Path

import pytest

import aqda.db as db_module
from aqda.routers import codes, codings, projects
from aqda.routers import shared as shared_router
from aqda.routers.export import build_aqda_snapshot
from aqda.services import shared_state
from aqda.services.project_rows import read_rows
from aqda.services.shared_projects import (
    OLDER_AQDA_MESSAGE,
    discover_shared_projects,
    open_shared_project,
    set_shared_root,
    share_project,
    sync_project,
)

TEXT = "Alice agrees with Bob. Bob hesitates."


async def run(sql: str, params=(), project: int | None = None) -> int:
    db = await db_module.get_db()
    try:
        cursor = await db.execute(sql, params)
        if project is not None:
            await db_module.touch_project(db, project)
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def query(sql: str, params=()) -> list[dict]:
    db = await db_module.get_db()
    try:
        return [dict(row) for row in await (await db.execute(sql, params)).fetchall()]
    finally:
        await db.close()


async def rows_of(project: int) -> dict:
    db = await db_module.get_db()
    try:
        rows, _ = await read_rows(db, project, writable=False)
        return rows
    finally:
        await db.close()


class Team:
    """Computers that share one folder; `ids[name]` is the project's ID on each."""

    def __init__(self, tmp_path, use_data_dir):
        self.tmp_path, self.use = tmp_path, use_data_dir
        self.root = tmp_path / "Dropbox" / "Team"
        self.ids: dict[str, int] = {}
        self.folder: Path | None = None

    async def at(self, name: str) -> int | None:
        path = self.tmp_path / name
        fresh = not path.exists()
        self.use(path)
        if fresh:
            await db_module.init_db()
            await run("UPDATE setting SET value=? WHERE key='coder_name'", (name.capitalize(),))
            await set_shared_root(str(self.root))
        return self.ids.get(name)

    # Anna creates a project with one document and two codes and shares it.
    async def start(self) -> int:
        await self.at("anna")
        project = (await projects.create_project(projects.ProjectCreate(name="Study")))["id"]
        await run(
            "INSERT INTO document (project_id, name, content) VALUES (?, 'Interview 1', ?)",
            (project, TEXT), project,
        )
        await run("INSERT INTO code (project_id, name) VALUES (?, 'Trust')", (project,), project)
        await run("INSERT INTO code (project_id, name) VALUES (?, 'Doubt')", (project,), project)
        self.folder = Path((await share_project(project))["folder"])
        self.ids["anna"] = project
        return project

    async def join(self, name: str) -> int:
        await self.at(name)
        found = await discover_shared_projects()
        opened = await open_shared_project(found[0]["folder"])
        self.ids[name] = opened["project_id"]
        return opened["project_id"]

    async def sync(self, name: str) -> dict:
        project = await self.at(name)
        return await sync_project(project)

    # Sync everyone in turn until a whole round writes nothing to the folder.
    async def settle(self, names: list[str], rounds: int = 6) -> int:
        for count in range(1, rounds + 1):
            before = self.stamps()
            for name in names:
                await self.sync(name)
            if self.stamps() == before:
                return count
        raise AssertionError("the computers keep writing to the folder")

    def stamps(self) -> dict:
        return {
            path.name: (path.stat().st_mtime_ns, path.stat().st_size)
            for path in (self.folder / "snapshots").glob("*.aqda")
        }


async def coding(project: int, code: str, start: int, end: int, coder: str) -> int:
    doc = (await query("SELECT id FROM document WHERE project_id=?", (project,)))[0]["id"]
    code_id = (
        await query("SELECT id FROM code WHERE project_id=? AND name=?", (project, code))
    )[0]["id"]
    return await run(
        "INSERT INTO coding (document_id, code_id, start_pos, end_pos, selected_text, coder) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (doc, code_id, start, end, TEXT[start:end], coder), project,
    )


async def arrivals(project: int) -> dict:
    return await shared_router.project_arrivals(project)


@pytest.mark.asyncio
async def test_work_done_at_the_same_time_is_combined(tmp_path, use_data_dir):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    ben = await team.join("ben")
    assert len(await query("SELECT id FROM code")) == 2

    # Both code while the other's work has not arrived.
    await team.at("anna")
    await coding(anna, "Trust", 0, 5, "Anna")
    await team.at("ben")
    await coding(ben, "Doubt", 27, 36, "Ben")
    await run("INSERT INTO memo (project_id, title, content) VALUES (?, 'Idea', 'x')", (ben,), ben)

    assert await team.settle(["anna", "ben"]) <= 3
    await team.at("anna")
    anna_rows = await rows_of(anna)
    assert sorted(c["coder"] for c in await query("SELECT coder FROM coding")) == ["Anna", "Ben"]
    assert len(await query("SELECT id FROM project")) == 1  # no second project appears
    note = (await arrivals(anna))["notes"][0]
    assert note["from"] == ["Ben"] and note["added"] == {"coding": 1, "memo": 1}
    assert (await arrivals(anna))["points"] == []
    await team.at("ben")
    assert await rows_of(ben) == anna_rows


@pytest.mark.asyncio
async def test_records_keep_their_ids_when_a_colleagues_work_arrives(tmp_path, use_data_dir):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    mine = await coding(anna, "Trust", 0, 5, "Anna")
    ben = await team.join("ben")
    await coding(ben, "Doubt", 27, 36, "Ben")
    await team.settle(["ben", "anna"])
    await team.at("anna")
    assert (await query("SELECT selected_text FROM coding WHERE id=?", (mine,)))[0][
        "selected_text"] == "Alice"


@pytest.mark.asyncio
async def test_a_memo_edited_by_both_is_an_open_point_and_one_choice_settles_it(
    tmp_path, use_data_dir
):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    await run(
        "INSERT INTO memo (project_id, title, content) VALUES (?, 'Trust', 'first')", (anna,), anna
    )
    await team.sync("anna")
    ben = await team.join("ben")
    await run("UPDATE memo SET content='Ben thinks' WHERE project_id=?", (ben,), ben)
    await team.at("anna")
    await run("UPDATE memo SET content='Anna thinks' WHERE project_id=?", (anna,), anna)
    await team.settle(["anna", "ben"])

    points = (await arrivals(anna := await team.at("anna")))["points"]
    assert len(points) == 1 and points[0]["kind"] == "both_changed"
    assert points[0]["record"] == "Memo" and points[0]["what"] == "text"
    assert {(a["by"], a["text"]) for a in points[0]["alternatives"]} == {
        ("Anna", "Anna thinks"), ("Ben", "Ben thinks")}
    shown_at_anna = (await query("SELECT content FROM memo"))[0]["content"]
    await team.at("ben")
    assert (await query("SELECT content FROM memo"))[0]["content"] == shown_at_anna

    # Anna keeps Ben's text; the point closes on both computers.
    await team.at("anna")
    bens = next(a for a in points[0]["alternatives"] if a["by"] == "Ben")
    await shared_router.decide_point(
        anna,
        shared_router.PointDecision(
            uid=points[0]["uid"], group="content", choice=bens["index"], token=points[0]["token"]
        ),
    )
    await team.settle(["anna", "ben"])
    for name in ("anna", "ben"):
        project = await team.at(name)
        assert (await query("SELECT content FROM memo"))[0]["content"] == "Ben thinks"
        assert (await arrivals(project))["points"] == []


@pytest.mark.asyncio
async def test_a_document_a_colleague_deleted_can_be_brought_back_with_the_codings(
    tmp_path, use_data_dir
):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    ben = await team.join("ben")
    await coding(ben, "Trust", 0, 5, "Ben")
    await team.at("anna")
    await run("DELETE FROM document WHERE project_id=?", (anna,), anna)
    await team.settle(["anna", "ben"])

    ben = await team.at("ben")
    assert await query("SELECT id FROM document") == []
    info = await arrivals(ben)
    assert info["notes"][-1]["removed"] == [{"kind": "document", "name": "Interview 1"}]
    removed = info["removed"]
    assert [(r["kind"], r["name"], r["detail"], r["removed_by"]) for r in removed] == [
        ("document", "Interview 1", "1 coding", "Anna")]

    restored = await shared_router.restore_removed(ben, removed[0]["id"])
    assert restored == {"kind": "document", "name": "Interview 1", "codings": 1}
    assert (await query("SELECT content FROM document"))[0]["content"] == TEXT
    await team.settle(["ben", "anna"])
    await team.at("anna")
    assert (await query("SELECT content FROM document"))[0]["content"] == TEXT
    assert [c["coder"] for c in await query("SELECT coder FROM coding")] == ["Ben"]


@pytest.mark.asyncio
async def test_a_code_trashed_while_a_colleague_wrote_its_definition_stays(tmp_path, use_data_dir):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    ben = await team.join("ben")
    await run(
        "UPDATE code SET description='A long and careful definition' "
        "WHERE project_id=? AND name='Trust'", (ben,), ben,
    )
    await team.at("anna")
    await run(
        "UPDATE code SET deleted_at='2026-12-14 10:00:00' WHERE project_id=? AND name='Trust'",
        (anna,), anna,
    )
    await team.settle(["anna", "ben"])
    for name in ("anna", "ben"):
        project = await team.at(name)
        code = (await query("SELECT * FROM code WHERE name='Trust'"))[0]
        assert code["deleted_at"] is None
        assert code["description"] == "A long and careful definition"
        points = (await arrivals(project))["points"]
        assert [(p["kind"], p["name"]) for p in points] == [("kept", "Trust")]
    # "Keep it" settles it for both.
    anna = await team.at("anna")
    await shared_router.decide_point(
        anna, shared_router.PointDecision(
            uid=points[0]["uid"], group="removed", choice="keep", token=points[0]["token"])
    )
    await team.settle(["anna", "ben"])
    assert (await arrivals(await team.at("ben")))["points"] == []


@pytest.mark.asyncio
async def test_three_computers_settle_and_then_stop_writing(tmp_path, use_data_dir):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    ben = await team.join("ben")
    cara = await team.join("cara")
    await team.settle(["anna", "ben", "cara"])
    for name, project, span in (("anna", anna, (0, 5)), ("ben", ben, (6, 12)),
                                ("cara", cara, (27, 36))):
        await team.at(name)
        await coding(project, "Trust", *span, name.capitalize())
    # An awkward order of arrival: each sees only one other before the next round.
    await team.sync("anna")
    await team.sync("ben")
    await team.sync("cara")
    assert await team.settle(["cara", "ben", "anna"]) <= 4
    reference = None
    for name in ("anna", "ben", "cara"):
        project = await team.at(name)
        rows = await rows_of(project)
        assert sum(row["table"] == "coding" for row in rows.values()) == 3
        reference = reference or rows
        assert rows == reference


@pytest.mark.asyncio
async def test_a_file_passed_by_hand_is_combined_the_same_way(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "anna")
    await db_module.init_db()
    anna = (await projects.create_project(projects.ProjectCreate(name="Study")))["id"]
    await run("INSERT INTO document (project_id, name, content) VALUES (?, 'I1', ?)",
              (anna, TEXT), anna)
    await run("INSERT INTO code (project_id, name) VALUES (?, 'Trust')", (anna,), anna)
    first, _, _ = await build_aqda_snapshot(anna)

    use_data_dir(tmp_path / "ben")
    await db_module.init_db()
    ben = (await projects.import_package_bytes(first))["imported"][0]["id"]
    await coding(ben, "Trust", 6, 12, "Ben")
    from_ben, _, _ = await build_aqda_snapshot(ben)

    use_data_dir(tmp_path / "anna")
    await coding(anna, "Trust", 0, 5, "Anna")
    result = await projects.import_package_bytes(from_ben)
    assert result["imported"][0]["combined"] is True and result["conflicts"] == []
    assert result["backup_path"]
    assert sorted(c["coder"] for c in await query("SELECT coder FROM coding")) == ["Anna", "Ben"]
    # The same file again, and Anna's own first file, bring nothing new.
    for data in (from_ben, first):
        again = await projects.import_package_bytes(data)
        assert again["imported"] == [] and again["unchanged"][0]["reason"] == "local_newer"
    # Ben takes Anna's combined version in; her file then holds exactly what he has.
    back, _, _ = await build_aqda_snapshot(anna)
    use_data_dir(tmp_path / "ben")
    await projects.import_package_bytes(back)
    assert (await projects.import_package_bytes(back))["unchanged"][0]["reason"] == "unchanged"


@pytest.mark.asyncio
async def test_a_copy_from_before_sharing_started_anew_is_set_aside_not_combined(
    tmp_path, use_data_dir
):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    # Ben has the same project from an earlier time, without a history of changes (as after
    # an update of AQDA), and with work of his own.
    await team.at("ben")
    lineage = "shared-lineage"
    await team.at("anna")
    await run("UPDATE project SET lineage_id=? WHERE id=?", (lineage, anna))
    await sync_project(anna)
    await team.at("ben")
    old = await run("INSERT INTO project (name, lineage_id) VALUES ('Study', ?)", (lineage,))
    await run("INSERT INTO memo (project_id, title) VALUES (?, 'Mine')", (old,), old)

    ben = await team.join("ben")
    assert ben != old
    names = {p["id"]: p["name"] for p in await query("SELECT id, name FROM project")}
    assert names[ben] == "Study" and names[old].startswith("Study (my earlier copy")
    assert [m["project_id"] for m in await query("SELECT project_id FROM memo")] == [old]


@pytest.mark.asyncio
async def test_a_version_from_an_older_aqda_in_the_folder_is_named_not_combined(
    tmp_path, use_data_dir
):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    own = next((team.folder / "snapshots").glob("*.aqda"))
    older = team.folder / "snapshots" / "writer-old.aqda"
    older.write_bytes(own.read_bytes())
    import sqlite3

    connection = sqlite3.connect(older)
    connection.execute("DROP TABLE shared_state")
    connection.execute("UPDATE setting SET value='2' WHERE key='snapshot_format'")
    connection.commit()
    connection.close()
    await sync_project(anna)
    status = (await query("SELECT shared_sync_error FROM project WHERE id=?", (anna,)))[0]
    # The status says what is the matter and which file it is.
    assert status["shared_sync_error"].startswith(OLDER_AQDA_MESSAGE)
    assert "writer-old.aqda" in status["shared_sync_error"]


@pytest.mark.asyncio
async def test_what_is_stored_never_differs_from_the_tables(tmp_path, use_data_dir):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    ben = await team.join("ben")
    await coding(ben, "Trust", 0, 5, "Ben")
    await team.settle(["ben", "anna"])
    for name in ("anna", "ben"):
        project = await team.at(name)
        db = await db_module.get_db()
        try:
            known = await shared_state.load(db, project)
        finally:
            await db.close()
        assert known["view"] == await rows_of(project)
        assert json.dumps(known["state"])  # plain data all the way down
    assert anna and ben


@pytest.mark.asyncio
async def test_a_coding_on_a_code_merged_elsewhere_follows_to_where_the_code_went(
    tmp_path, use_data_dir
):
    from aqda.routers import codes

    team = Team(tmp_path, use_data_dir)
    await team.start()
    ben = await team.join("ben")
    await coding(ben, "Doubt", 27, 36, "Ben")
    await team.at("anna")
    by_name = {c["name"]: c["id"] for c in await query("SELECT id, name FROM code")}
    await codes.merge_code(by_name["Doubt"], codes.CodeMerge(target_id=by_name["Trust"]))
    await team.settle(["anna", "ben"])
    for name in ("anna", "ben"):
        await team.at(name)
        assert [c["name"] for c in await query("SELECT name FROM code")] == ["Trust"]
        joined = await query(
            "SELECT c.name FROM coding cg JOIN code c ON c.id=cg.code_id WHERE cg.coder='Ben'"
        )
        assert joined == [{"name": "Trust"}]


@pytest.mark.asyncio
async def test_updating_aqda_ends_sharing_once_with_a_note(tmp_path, use_data_dir):
    path = use_data_dir(tmp_path / "data")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Study")))["id"]
    await run("UPDATE project SET shared_folder='/somewhere/Study.aqda-project' WHERE id=?",
              (project,))
    await run("UPDATE setting SET value='14' WHERE key='schema_version'")
    await db_module.init_db()
    row = (await query("SELECT * FROM project WHERE id=?", (project,)))[0]
    assert row["shared_folder"] is None
    assert row["shared_previous_folder"] == "/somewhere/Study.aqda-project"
    assert row["shared_sync_error"] == db_module.SHARING_RENEWED_NOTE
    # The note is put away with OK; the status line of a shared project is not (it is
    # worked out by every sync pass).
    await shared_router.project_note_read(project)
    assert (await query("SELECT shared_sync_error FROM project"))[0]["shared_sync_error"] is None
    await run("UPDATE project SET shared_folder='/x', shared_sync_error='busy' WHERE id=?",
              (project,))
    await shared_router.project_note_read(project)
    assert (await query("SELECT shared_sync_error FROM project"))[0]["shared_sync_error"] == "busy"
    # Only once: a later start leaves a project that was shared again alone.
    await run("UPDATE project SET shared_folder='/x', shared_sync_error=NULL WHERE id=?",
              (project,))
    await db_module.init_db()
    assert (await query("SELECT shared_folder FROM project"))[0]["shared_folder"] == "/x"
    assert path


# From the review of December 14 (Gemini Neon; Astra's interrupted review pointed the same
# way): cases in which something was lost or left where nobody finds it.

@pytest.mark.asyncio
async def test_an_ordinary_save_leaves_the_colleagues_version_to_choose(tmp_path, use_data_dir):
    from aqda.routers import codes

    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    ben = await team.join("ben")
    texts = {"anna": "Anna's short draft", "ben": "Ben's long and careful definition"}
    for name, project in (("anna", anna), ("ben", ben)):
        await team.at(name)
        code = (await query("SELECT id FROM code WHERE name='Trust'"))[0]["id"]
        await codes.update_code(code, codes.CodeUpdate(description=texts[name]))
    await team.settle(["anna", "ben"])
    # Whoever sees their own text fixes a typo in it, in the ordinary editor.
    for name in ("anna", "ben"):
        await team.at(name)
        code = (await query("SELECT id, description FROM code WHERE name='Trust'"))[0]
        shown = code["description"]
        await codes.update_code(
            code["id"], codes.CodeUpdate(description=shown + ".", base_description=shown)
        )
        break
    await team.settle(["anna", "ben"])
    other = (set(texts.values()) - {shown}).pop()
    for name in ("anna", "ben"):
        project = await team.at(name)
        assert (await query("SELECT description FROM code WHERE name='Trust'"))[0][
            "description"] == shown + "."
        points = (await arrivals(project))["points"]
        assert {a["text"] for a in points[0]["alternatives"]} == {shown + ".", other}


@pytest.mark.asyncio
async def test_bringing_back_does_not_undo_what_happened_since(tmp_path, use_data_dir):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    ben = await team.join("ben")
    cara = await team.join("cara")
    await team.at("ben")
    by_hand = await coding(ben, "Trust", 0, 5, "Ben")
    await coding(ben, "Doubt", 23, 26, "Ben")
    await run("UPDATE coding SET deleted_at=datetime('now') WHERE id=?", (by_hand,), ben)
    await run("INSERT INTO memo (project_id, title, content) VALUES (?, 'Idea', 'v1')",
              (ben,), ben)
    await team.settle(["ben", "anna", "cara"])
    await team.at("anna")
    await run("DELETE FROM memo WHERE project_id=?", (anna,), anna)
    await run("DELETE FROM document WHERE project_id=?", (anna,), anna)
    await team.settle(["anna", "ben", "cara"])

    # Ben brings both back and goes on writing the memo.
    await team.at("ben")
    for item in (await arrivals(ben))["removed"]:
        await shared_router.restore_removed(ben, item["id"])
    # The coding he had removed by hand stays removed.
    assert [(row["selected_text"], row["deleted_at"] is None) for row in await query(
        "SELECT selected_text, deleted_at FROM coding ORDER BY start_pos")] == [
        ("Alice", False), ("Bob", True)]
    await run("UPDATE memo SET content='v2 important' WHERE project_id=?", (ben,), ben)
    await team.settle(["ben", "anna", "cara"])

    # Cara still has both in her list. Bringing them back now changes nothing.
    await team.at("cara")
    assert (await query("SELECT content FROM memo"))[0]["content"] == "v2 important"
    for item in (await arrivals(cara))["removed"]:
        await shared_router.restore_removed(cara, item["id"])
    assert (await query("SELECT content FROM memo"))[0]["content"] == "v2 important"
    assert (await arrivals(cara))["removed"] == []
    assert len(await query("SELECT id FROM document")) == 1


@pytest.mark.asyncio
async def test_a_code_kept_after_deletion_keeps_what_was_deleted_with_it(tmp_path, use_data_dir):
    from aqda.routers import codes

    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    await run(
        "INSERT INTO code (project_id, name, parent_id) SELECT ?, 'Deep trust', id FROM code "
        "WHERE name='Trust'", (anna,), anna,
    )
    await coding(anna, "Trust", 0, 5, "Anna")
    await coding(anna, "Deep trust", 23, 26, "Anna")
    await team.sync("anna")
    ben = await team.join("ben")
    await team.at("anna")
    trust = (await query("SELECT id FROM code WHERE name='Trust'"))[0]["id"]
    await codes.delete_code(trust)
    await team.at("ben")
    trust_at_ben = (await query("SELECT id FROM code WHERE name='Trust'"))[0]["id"]
    await codes.update_code(trust_at_ben, codes.CodeUpdate(description="Ben's definition"))
    await team.settle(["anna", "ben"])
    for name in ("anna", "ben"):
        project = await team.at(name)
        active = await query("SELECT name FROM code WHERE deleted_at IS NULL ORDER BY name")
        assert [row["name"] for row in active] == ["Deep trust", "Doubt", "Trust"]
        assert len(await query("SELECT id FROM coding WHERE deleted_at IS NULL")) == 2
        assert await codes.list_deleted_codes(project) == []
        assert [p["kind"] for p in (await arrivals(project))["points"]] == ["kept"]
    # "Keep it" settles it for both.
    point = (await arrivals(ben))["points"][0]
    await shared_router.decide_point(ben, shared_router.PointDecision(
        uid=point["uid"], group=point["group"], choice="keep", token=point["token"]))
    await team.settle(["ben", "anna"])
    for name in ("anna", "ben"):
        project = await team.at(name)
        assert (await arrivals(project))["points"] == []
        assert len(await query("SELECT id FROM code WHERE deleted_at IS NULL")) == 3


@pytest.mark.asyncio
async def test_a_project_name_taken_on_this_computer_stays_as_it_was_given_here(
    tmp_path, use_data_dir
):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    await team.at("ben")
    await projects.create_project(projects.ProjectCreate(name="Study"))
    ben = await team.join("ben")
    assert (await query("SELECT name FROM project WHERE id=?", (ben,)))[0]["name"] != "Study"
    await team.at("anna")
    await coding(anna, "Trust", 0, 5, "Anna")
    await team.settle(["anna", "ben"])
    await team.at("ben")
    names = sorted(row["name"] for row in await query("SELECT name FROM project"))
    assert len(set(names)) == 2 and len(await query("SELECT id FROM coding")) == 1
    # And Anna's project is not renamed by Ben's computer.
    await team.at("anna")
    assert (await query("SELECT name FROM project"))[0]["name"] == "Study"


@pytest.mark.asyncio
async def test_a_shared_project_that_fails_to_open_leaves_the_local_copy_alone(
    tmp_path, use_data_dir, monkeypatch
):
    team = Team(tmp_path, use_data_dir)
    await team.start()
    package = next((team.folder / "snapshots").glob("*.aqda")).read_bytes()
    await team.at("ben")
    own = (await projects.import_package_bytes(package))["imported"][0]["id"]
    await run("DELETE FROM shared_state")  # a copy from before sharing was started anew
    before = (await query("SELECT name, lineage_id FROM project WHERE id=?", (own,)))[0]

    async def refused(*args, **kwargs):
        raise projects.HTTPException(409, "A model run is in progress")

    monkeypatch.setattr(projects, "import_package_bytes", refused)
    found = await discover_shared_projects()
    assert found[0]["local_joins"] is False
    with pytest.raises(projects.HTTPException):
        await open_shared_project(found[0]["folder"])
    assert (await query("SELECT name, lineage_id FROM project WHERE id=?", (own,)))[0] == before


# The line "New from Ben: …" can be opened: each thing that arrived is named.
@pytest.mark.asyncio
async def test_the_arrival_note_lists_what_arrived(tmp_path, use_data_dir):
    from aqda.routers import codes

    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    ben = await team.join("ben")
    await coding(ben, "Trust", 0, 5, "Ben")
    code = (await query("SELECT id FROM code WHERE name='Doubt'"))[0]["id"]
    await codes.update_code(code, codes.CodeUpdate(description="Hesitation, in words"))
    await run("INSERT INTO code (project_id, name) VALUES (?, 'Hope')", (ben,), ben)
    await team.settle(["ben", "anna"])
    await team.at("anna")
    details = [d for note in (await arrivals(anna))["notes"] for d in note["details"]]
    lines = {(d["what"], d["kind"], d["name"], d.get("code", ""), d["text"]) for d in details}
    assert lines == {
        ("added", "coding", "Alice", "Trust", ""),
        ("added", "code", "Hope", "", ""),
        ("changed", "code", "Doubt", "", "definition"),
    }
    assert next(d for d in details if d["kind"] == "coding")["document"] == "Interview 1"


# --- sequences from the second review of 2026-12-14 ----------------------------------------

async def recording_with_coding(team: Team, project: int) -> None:
    await run(
        "INSERT INTO document (project_id, name, content, source_type, transcript) "
        "VALUES (?, 'Audio 1', 'data:audio/mp3;base64,AAAA', 'audio', 'Alice speaks first.')",
        (project,), project,
    )
    doc = (await query("SELECT id FROM document WHERE name='Audio 1'"))[0]["id"]
    code = (await query("SELECT id FROM code WHERE name='Trust'"))[0]["id"]
    await run(
        "INSERT INTO coding (document_id, code_id, start_pos, end_pos, selected_text, coder) "
        "VALUES (?, ?, 0, 5, 'Alice', 'Anna')", (doc, code), project,
    )


# A new transcript on one computer, the recording deleted on a second and brought back
# on a third: the transcript named by the history is on no computer any more. Everyone
# ends with the one that is there, and its coding stands on it.
@pytest.mark.asyncio
async def test_a_transcript_that_no_computer_holds_any_more_does_not_stop_the_exchange(
    tmp_path, use_data_dir
):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    await recording_with_coding(team, anna)
    ben = await team.join("ben")
    cara = await team.join("cara")
    await team.settle(["anna", "ben", "cara"])

    # Anna transcribes anew (codings on the old text go, as the real step does) and
    # works on, without the folder.
    await team.at("anna")
    audio = (await query("SELECT id FROM document WHERE name='Audio 1'"))[0]["id"]
    for number in range(4):
        await run("UPDATE document SET label=? WHERE id=?", (f"take {number}", audio), anna)
        await arrivals(anna)          # records the change in the history
    await run("DELETE FROM coding WHERE document_id=?", (audio,), anna)
    await run("UPDATE document SET transcript='Alice talks at the start.' WHERE id=?",
              (audio,), anna)
    await arrivals(anna)
    # Ben deletes the recording; Cara and Anna receive that.
    await team.at("ben")
    await run("DELETE FROM document WHERE name='Audio 1'", (), ben)
    await team.sync("ben")
    await team.sync("cara")
    await team.sync("anna")
    # Cara brings it back, with the transcript and the coding she had.
    await team.at("cara")
    item = next(i for i in (await arrivals(cara))["removed"] if i["kind"] == "document")
    await shared_router.restore_removed(cara, item["id"])
    await team.settle(["cara", "ben", "anna"])

    seen = []
    for name in ("anna", "ben", "cara"):
        await team.at(name)
        project = (await query("SELECT shared_sync_error FROM project"))[0]
        assert project["shared_sync_error"] is None, (name, project["shared_sync_error"])
        seen.append((
            (await query("SELECT transcript FROM document WHERE name='Audio 1'"))[0]["transcript"],
            [(r["selected_text"], r["deleted_at"] is None, r["repair_status"]) for r in await query(
                "SELECT c.selected_text, c.deleted_at, c.repair_status FROM coding c "
                "JOIN document d ON d.id=c.document_id WHERE d.name='Audio 1'")],
        ))
    assert seen[0] == seen[1] == seen[2]
    transcript, codings = seen[0]
    # A coding is active only on the text it was made on.
    for text, active, repair in codings:
        assert not active or transcript.startswith(text), seen[0]


# Bringing back from a list that is out of date does not undo a later removal.
@pytest.mark.asyncio
async def test_bringing_back_late_leaves_out_codings_removed_since(tmp_path, use_data_dir):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    ben = await team.join("ben")
    cara = await team.join("cara")
    await team.at("ben")
    await coding(ben, "Trust", 0, 5, "Ben")
    await team.settle(["ben", "anna", "cara"])
    await team.at("anna")
    await run("DELETE FROM document WHERE project_id=?", (anna,), anna)
    await team.settle(["anna", "ben", "cara"])
    # Ben brings the document back and then removes its coding for good.
    await team.at("ben")
    await shared_router.restore_removed(ben, (await arrivals(ben))["removed"][0]["id"])
    await run("DELETE FROM coding", (), ben)
    await team.settle(["ben", "anna", "cara"])
    # Cara's list still has the document with that coding.
    await team.at("cara")
    revision = (await query("SELECT revision FROM project"))[0]["revision"]
    await shared_router.restore_removed(cara, (await arrivals(cara))["removed"][0]["id"])
    assert await query("SELECT id FROM coding") == []
    assert (await query("SELECT revision FROM project"))[0]["revision"] == revision
    assert (await arrivals(cara))["points"] == []


# The note says what a researcher would say: a coding removed is a coding removed, and
# what was made and removed again before it arrived is not news.
@pytest.mark.asyncio
async def test_the_arrival_note_counts_removed_codings_and_leaves_out_what_never_arrived(
    tmp_path, use_data_dir
):
    from aqda.routers import codes, codings

    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    ben = await team.join("ben")
    await team.at("ben")
    first = await coding(ben, "Trust", 0, 5, "Ben")
    await coding(ben, "Doubt", 6, 12, "Ben")
    await coding(ben, "Doubt", 13, 17, "Ben")
    await team.settle(["ben", "anna"])
    await team.at("anna")
    await shared_router.notes_seen(anna)

    await team.at("ben")
    await codings.delete_coding(first)                       # one coding, by hand
    gone = await coding(ben, "Trust", 23, 26, "Ben")         # made and removed again
    await codings.delete_coding(gone)
    doubt = (await query("SELECT id FROM code WHERE name='Doubt'"))[0]["id"]
    await codes.delete_code(doubt)                           # a code with two codings
    await team.settle(["ben", "anna"])
    await team.at("anna")
    notes = (await arrivals(anna))["notes"]
    assert sum(note["removed_codings"] for note in notes) == 1
    assert sum(note["changed"] for note in notes) == 0
    assert [name for note in notes for name in note["trashed"]] == ["Doubt"]
    assert not any(note["added"] for note in notes)
    lines = sorted((d["what"], d["kind"], d["name"]) for note in notes for d in note["details"])
    assert lines == [("removed", "code", "Doubt"), ("removed", "coding", "Alice")]


# A file whose history of changes is not what AQDA writes is refused with a message.
@pytest.mark.asyncio
async def test_a_project_file_with_a_damaged_history_is_refused(tmp_path, use_data_dir):
    import sqlite3

    from fastapi import HTTPException

    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    data, _, _ = await build_aqda_snapshot(anna)
    path = tmp_path / "damaged.aqda"
    path.write_bytes(data)
    file = sqlite3.connect(path)
    state = shared_state.unpack(file.execute("SELECT state FROM shared_state").fetchone()[0])
    state["vector"]["someone"] = 99
    state["records"]["x"] = "not a record"
    file.execute("UPDATE shared_state SET state=?", (shared_state.pack(state),))
    file.commit()
    file.close()
    with pytest.raises(HTTPException) as refused:
        await projects.import_package_bytes(path.read_bytes(), mode="auto")
    assert refused.value.status_code == 400


# Opening a shared project that then fails leaves the local copy with its history.
@pytest.mark.asyncio
async def test_a_failed_opening_gives_the_local_copy_its_history_back(
    tmp_path, use_data_dir, monkeypatch
):
    from fastapi import HTTPException

    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    ben = await team.join("ben")
    # Ben stops sharing; Anna starts sharing anew (another start), so Ben's copy would
    # be set aside when he opens the project again.
    await team.at("ben")
    await shared_router.unlink_project(ben)
    was = await query("SELECT epoch, sealed_revision FROM shared_state")
    assert len(was) == 1
    await team.at("anna")
    await run("DELETE FROM shared_state", ())
    await run("UPDATE project SET shared_last_published_revision=NULL WHERE id=?", (anna,), anna)
    await team.sync("anna")
    await team.at("ben")

    async def fails(*args, **kwargs):
        raise HTTPException(409, "not now")

    monkeypatch.setattr(projects, "import_package_bytes", fails)
    found = await discover_shared_projects()
    assert found[0]["local_joins"] is False
    with pytest.raises(HTTPException):
        await open_shared_project(found[0]["folder"])
    assert await query("SELECT epoch, sealed_revision FROM shared_state") == was
    assert (await query("SELECT name FROM project WHERE id=?", (ben,)))[0]["name"] == "Study"


# --- sequences from the third review of 2026-12-14 -----------------------------------------

# What the application changes on something deleted (a merge moves a deleted coding to
# the other code, a removed field takes its answers along) does not bring it back.
@pytest.mark.asyncio
async def test_deleted_things_stay_deleted_when_a_field_is_removed_or_codes_are_merged(
    tmp_path, use_data_dir
):
    from aqda.routers import codes, coding_fields, codings

    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    field = (await coding_fields.create_coding_field(
        coding_fields.CodingFieldCreate(project_id=anna, name="Actor", kind="text")))["id"]
    by_hand = await coding(anna, "Trust", 0, 5, "Anna")
    with_code = await coding(anna, "Doubt", 23, 26, "Anna")
    for coding_id in (by_hand, with_code):
        await run("INSERT INTO coding_field_value (coding_id, field_id, value) VALUES (?, ?, 'Old')",
                  (coding_id, field), anna)
    await run("INSERT INTO code (project_id, name) VALUES (?, 'Third')", (anna,), anna)
    await team.sync("anna")
    ids = {row["name"]: row["id"] for row in await query("SELECT id, name FROM code")}
    await codings.delete_coding(by_hand)
    await codes.delete_code(ids["Doubt"])
    await team.sync("anna")

    async def deleted() -> dict:
        return {
            "codings": [row["deleted_at"] is not None for row in await query(
                "SELECT deleted_at FROM coding ORDER BY id")],
            "doubt": (await query("SELECT deleted_at FROM code WHERE name='Doubt'"))[0][
                "deleted_at"] is not None,
            "points": (await arrivals(anna))["points"],
        }

    assert await deleted() == {"codings": [True, True], "doubt": True, "points": []}
    await coding_fields.delete_coding_field(field)
    assert await deleted() == {"codings": [True, True], "doubt": True, "points": []}
    await codes.merge_code(ids["Trust"], codes.CodeMerge(target_id=ids["Third"]))
    await team.sync("anna")
    assert await deleted() == {"codings": [True, True], "doubt": True, "points": []}


# Choosing a version that points at a code which was merged away meanwhile works.
@pytest.mark.asyncio
async def test_choosing_a_version_whose_code_was_merged_away_meanwhile(tmp_path, use_data_dir):
    from aqda.routers import codes

    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    for name in ("Third", "Fourth"):
        await run("INSERT INTO code (project_id, name) VALUES (?, ?)", (anna, name), anna)
    await coding(anna, "Trust", 0, 5, "Anna")
    await team.sync("anna")
    ben = await team.join("ben")
    # Both move the coding to another code at the same time.
    for name, project, target in (("anna", anna, "Doubt"), ("ben", ben, "Third")):
        await team.at(name)
        code = (await query("SELECT id FROM code WHERE name=?", (target,)))[0]["id"]
        await run("UPDATE coding SET code_id=?", (code,), project)
    await team.settle(["anna", "ben"])
    await team.at("anna")
    point = next(p for p in (await arrivals(anna))["points"] if p["kind"] == "both_changed")
    other = next(a for a in point["alternatives"] if not a["shown"])
    # Before she chooses, the code of the version not shown is merged into another.
    ids = {row["name"]: row["id"] for row in await query("SELECT id, name FROM code")}
    await codes.merge_code(ids[other["text"]], codes.CodeMerge(target_id=ids["Fourth"]))
    point = next(p for p in (await arrivals(anna))["points"] if p["kind"] == "both_changed")
    other = next(a for a in point["alternatives"] if not a["shown"])
    await shared_router.decide_point(anna, shared_router.PointDecision(
        uid=point["uid"], group=point["group"], choice=other["index"], token=point["token"]))
    assert (await query("SELECT c.name FROM coding k JOIN code c ON c.id=k.code_id"))[0][
        "name"] == "Fourth"
    await team.settle(["anna", "ben"])
    assert [p for p in (await arrivals(anna))["points"] if p["kind"] == "both_changed"] == []


# This computer's own file in the folder is not written over while it holds work that
# the project here does not have (a backup was put back and the file cannot be read yet).
@pytest.mark.asyncio
async def test_the_own_file_is_not_written_over_while_it_holds_more(
    tmp_path, use_data_dir, monkeypatch
):
    from aqda.services import shared_projects

    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    before = await shared_state_row()
    await coding(anna, "Trust", 0, 5, "Anna")
    await team.sync("anna")
    own = next((team.folder / "snapshots").glob("*.aqda"))
    held = own.read_bytes()
    # The database goes back to before that coding (as when a backup is restored).
    await run("DELETE FROM coding", ())
    await run("UPDATE shared_state SET state=?, view=?, sealed_revision=?",
              (before["state"], before["view"], None))
    shared_state.new_writer(anna)       # AQDA was started again in between
    await run("UPDATE document SET label='x'", (), anna)

    async def unreadable(info):
        return None

    monkeypatch.setattr(shared_projects, "_read_inspected", unreadable)
    await team.sync("anna")
    assert own.read_bytes() == held
    assert "does not write over it" in (await query("SELECT shared_sync_error FROM project"))[0][
        "shared_sync_error"]
    monkeypatch.undo()
    await team.at("anna")
    await team.sync("anna")
    assert len(await query("SELECT id FROM coding")) == 1      # taken in from the own file
    assert (await query("SELECT shared_sync_error FROM project"))[0]["shared_sync_error"] is None


async def shared_state_row() -> dict:
    return (await query("SELECT state, view FROM shared_state"))[0]


@pytest.mark.asyncio
async def test_a_saved_location_that_cannot_be_reached_can_be_taken_off_the_list(
    tmp_path, use_data_dir
):
    """A moved folder shows as not reachable in the chooser and can be removed there."""
    use_data_dir(tmp_path / "data")
    await db_module.init_db()
    gone = tmp_path / "moved-away"
    gone.mkdir()
    await set_shared_root(str(gone))
    gone.rmdir()

    status = await shared_router.shared_status()
    (root,) = status["roots"]
    assert root["available"] is False and root["linked_project_count"] == 0

    await shared_router.delete_shared_folder(shared_router.FolderUpdate(path=root["path"]))
    assert (await shared_router.shared_status())["roots"] == []


@pytest.mark.asyncio
async def test_sharing_again_uses_the_projects_folder_also_when_its_path_has_changed(
    tmp_path, use_data_dir
):
    """No second folder "Study (2)" when the remembered path no longer leads there."""
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    # As after the cloud folder moved on this computer, or after sharing elsewhere.
    await run(
        "UPDATE project SET shared_folder=NULL, shared_previous_folder=? WHERE id=?",
        (str(tmp_path / "OldDropbox" / "Team" / "Study.aqda-project"), anna),
    )
    again = await share_project(anna)
    assert Path(again["folder"]) == team.folder
    assert [path.name for path in team.root.glob("*.aqda-project")] == [team.folder.name]


@pytest.mark.asyncio
async def test_a_folder_with_only_older_files_is_passed_over_once_the_project_moved_on(
    tmp_path, use_data_dir
):
    import shutil
    import sqlite3

    team = Team(tmp_path, use_data_dir)
    await team.start()
    left_behind = team.root / "Study (old).aqda-project"
    shutil.copytree(team.folder, left_behind)
    for older in (left_behind / "snapshots").glob("*.aqda"):
        connection = sqlite3.connect(older)
        connection.execute("DROP TABLE shared_state")
        connection.execute("UPDATE setting SET value='2' WHERE key='snapshot_format'")
        connection.commit()
        connection.close()

    await team.at("ben")
    found = await discover_shared_projects()
    assert [Path(item["folder"]) for item in found] == [team.folder]

    # With nothing newer anywhere, the old folder is still named, as needing an update.
    shutil.rmtree(team.folder)
    (only,) = await discover_shared_projects()
    assert Path(only["folder"]) == left_behind and only["needs_update"] is True


# "Undo" after removing a coding counts for the colleague as well, also when the removal had
# reached them already.
@pytest.mark.asyncio
async def test_a_removal_taken_back_reaches_the_colleague(tmp_path, use_data_dir):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    kept = await coding(anna, "Trust", 0, 5, "Anna")
    await team.sync("anna")
    await team.join("ben")
    await team.settle(["anna", "ben"])

    await team.at("anna")
    await codings.delete_coding(kept)
    await team.settle(["anna", "ben"])
    await team.at("ben")
    assert await query("SELECT id FROM coding WHERE deleted_at IS NULL") == []

    await team.at("anna")
    assert (await codings.restore_coding(kept))["deleted_at"] is None
    await team.settle(["anna", "ben"])
    ben = await team.at("ben")
    assert len(await query("SELECT id FROM coding WHERE deleted_at IS NULL")) == 1
    assert (await arrivals(ben))["points"] == []


# An older AQDA recorded a space typed after the name in Settings. Each computer corrects the
# names when it is updated, and when it reads a version from one that is not. The correction
# is not work on the codings: what a colleague removed stays removed, nobody gets a note.
@pytest.mark.asyncio
@pytest.mark.parametrize("updated", [["anna", "ben"], ["anna"], ["ben"]])
async def test_coder_names_lose_their_spaces_and_nothing_else_happens(
    tmp_path, use_data_dir, updated
):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    removed = await coding(anna, "Trust", 0, 5, "Anna ")
    await coding(anna, "Trust", 6, 12, "Anna\u3000")
    await coding(anna, "Doubt", 0, 5, "Anna")
    await coding(anna, "Doubt", 6, 12, " Anna\u00a0")
    await team.sync("anna")
    await team.join("ben")
    await team.settle(["anna", "ben"])
    # Ben's AQDA was an older one as well: it has the names as Anna's computer recorded them.
    await team.at("anna")
    (history,) = await query("SELECT state, view FROM shared_state")
    names = await query("SELECT coder, uid FROM coding")
    await team.at("ben")
    await run("UPDATE shared_state SET state=?, view=?", (history["state"], history["view"]))
    for row in names:
        await run("UPDATE coding SET coder=? WHERE uid=?", (row["coder"], row["uid"]))

    await codings.delete_coding((await query("SELECT id FROM coding WHERE coder='Anna '"))[0]["id"])
    await codes.delete_code((await query("SELECT id FROM code WHERE name='Doubt'"))[0]["id"])

    async def update(name: str) -> None:
        project = await team.at(name)
        revision = await query("SELECT revision FROM project WHERE id=?", (project,))
        await run("UPDATE setting SET value='15' WHERE key='schema_version'")
        await run("UPDATE setting SET value='Anna\u00a0 ' WHERE key='coder_name'")
        await db_module.init_db()
        assert await query("SELECT revision FROM project WHERE id=?", (project,)) == revision
        assert (await query("SELECT value FROM setting WHERE key='coder_name'"))[0]["value"] == "Anna"

    for name in updated:
        await update(name)
    await team.settle(["anna", "ben"])
    for name in ("anna", "ben"):
        project = await team.at(name)
        active = await query(
            "SELECT c.name, cg.coder FROM coding cg JOIN code c ON c.id=cg.code_id "
            "WHERE cg.deleted_at IS NULL AND c.deleted_at IS NULL"
        )
        assert [row["name"] for row in active] == ["Trust"]
        if name in updated:
            assert {row["coder"] for row in await query("SELECT coder FROM coding")} == {"Anna"}
        seen = await arrivals(project)
        assert seen["points"] == [] and all(note["changed"] == 0 for note in seen["notes"])

    # The other one follows, and work goes on.
    for name in {"anna", "ben"} - set(updated):
        await update(name)
    anna = await team.at("anna")
    await codings.restore_coding(removed)
    await coding(anna, "Trust", 13, 18, "Anna")
    await team.settle(["anna", "ben"])
    for name in ("anna", "ben"):
        project = await team.at(name)
        assert len(await query("SELECT id FROM coding WHERE deleted_at IS NULL")) == 3
        assert {row["coder"] for row in await query("SELECT coder FROM coding")} == {"Anna"}
        assert (await arrivals(project))["points"] == []


# A colleague's work is written into the project in place. What Topic Search has prepared for
# the documents, which is not shared and slow to make, stays.
@pytest.mark.asyncio
async def test_a_colleagues_work_keeps_the_embeddings(tmp_path, use_data_dir):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    (doc,) = await query("SELECT id FROM document")
    await run(
        "INSERT INTO embedding_cache (id, document_id, project_id, model, start_pos, end_pos, "
        "chunk_text, embedding) VALUES ('one', ?, ?, 'm', 0, 5, 'Alice', x'00')", (doc["id"], anna),
    )
    ben = await team.join("ben")
    await coding(ben, "Doubt", 27, 36, "Ben")
    await team.settle(["anna", "ben"])
    await team.at("anna")
    assert len(await query("SELECT id FROM coding WHERE coder='Ben'")) == 1
    kept = await query("SELECT id, document_id FROM embedding_cache")
    assert kept == [{"id": "one", "document_id": doc["id"]}]


# The history can hold such a name when no coding has it any more (its document was deleted).
# It is corrected as well: a colleague's work on the coding could bring it back.
@pytest.mark.asyncio
async def test_coder_names_are_corrected_in_a_history_without_the_coding(tmp_path, use_data_dir):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    await coding(anna, "Trust", 0, 5, "Anna ")
    await team.sync("anna")
    await run("DELETE FROM coding")
    await run("UPDATE setting SET value='15' WHERE key='schema_version'")

    async def history() -> str:
        (row,) = await query("SELECT state, view FROM shared_state")
        return json.dumps([shared_state.unpack(row["state"]), shared_state.unpack(row["view"])])

    assert '"Anna "' in await history()
    await db_module.init_db()
    assert '"Anna "' not in await history() and '"Anna"' in await history()


# Something removed by a colleague is kept as it was, with a name from before the correction.
@pytest.mark.asyncio
async def test_what_comes_back_from_the_list_of_removed_things_has_the_corrected_name(
    tmp_path, use_data_dir
):
    team = Team(tmp_path, use_data_dir)
    anna = await team.start()
    await coding(anna, "Trust", 0, 5, "Anna ")
    await team.sync("anna")
    ben = await team.join("ben")
    await run("DELETE FROM document WHERE project_id=?", (ben,), ben)
    await team.settle(["anna", "ben"])
    anna = await team.at("anna")
    assert await query("SELECT id FROM coding") == []
    (item,) = (await arrivals(anna))["removed"]
    await shared_router.restore_removed(anna, item["id"])
    assert [row["coder"] for row in await query("SELECT coder FROM coding")] == ["Anna"]
