"""What happens when the same project is open in two windows, and related safeguards.

One window acts on what it loaded a moment ago while another has changed it since. The
server is the place that knows the current state, so these tests call the routes in the
order the two windows would.
"""

import io
import sqlite3
import zipfile

import pytest
from fastapi import HTTPException
from starlette.datastructures import UploadFile

import aqda.db as db_module
from aqda.routers import codes, codings, documents, export, memos, projects
from aqda.routers import coding_fields as fields_router
from aqda.routers.export import build_aqda_snapshot
from aqda.services import tables
from aqda.services.offsets import repair_legacy_offsets

TEXT = "Alice agrees with Bob. Bob hesitates."


async def rows(sql: str, params=()) -> list[dict]:
    db = await db_module.get_db()
    try:
        return [dict(row) for row in await (await db.execute(sql, params)).fetchall()]
    finally:
        await db.close()


async def execute(sql: str, params=()) -> int:
    db = await db_module.get_db()
    try:
        cursor = await db.execute(sql, params)
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


# A project with one document; returns (project ID, document ID).
async def project_with_document(tmp_path, use_data_dir, text: str = TEXT) -> tuple[int, int]:
    use_data_dir(tmp_path / "data")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Study")))["id"]
    document = await execute(
        "INSERT INTO document (project_id, name, content) VALUES (?, 'interview', ?)",
        (project, text),
    )
    return project, document


async def add_run(project: int, label: str = "Run 1") -> int:
    return await execute(
        "INSERT INTO coding_run (project_id, uuid, label, model, status) "
        "VALUES (?, ?, ?, 'llama', 'finished')",
        (project, f"uuid-{label}", label),
    )


# Window A changes a memo's text, window B (still showing the old text) its title. B sends
# what it changed and what that started from: the text A saved stays.
@pytest.mark.asyncio
async def test_a_memo_edit_does_not_undo_another_windows_edit(tmp_path, use_data_dir):
    project, _ = await project_with_document(tmp_path, use_data_dir)
    memo = await memos.create_memo(
        memos.MemoCreate(project_id=project, title="Title", content="first")
    )

    await memos.update_memo(
        memo["id"], memos.MemoUpdate(content="first, and more", base_content="first")
    )
    saved = await memos.update_memo(
        memo["id"],
        memos.MemoUpdate(
            title="New title", content="first", base_title="Title", base_content="first"
        ),
    )
    assert (saved["title"], saved["content"]) == ("New title", "first, and more")

    # Both changed the text: the second is refused, and nothing is written.
    with pytest.raises(HTTPException) as refused:
        await memos.update_memo(
            memo["id"], memos.MemoUpdate(content="something else", base_content="first")
        )
    assert refused.value.status_code == 409
    assert (await rows("SELECT content FROM memo"))[0]["content"] == "first, and more"

    # Restoring a kept edit sends it without a base and replaces what is there.
    forced = await memos.update_memo(memo["id"], memos.MemoUpdate(content="something else"))
    assert forced["content"] == "something else"


# The note AQDA adds to a memo when its document is deleted is such a change from elsewhere.
@pytest.mark.asyncio
async def test_a_memo_edit_does_not_remove_the_note_about_a_deleted_document(
    tmp_path, use_data_dir
):
    project, document = await project_with_document(tmp_path, use_data_dir)
    memo = await memos.create_memo(
        memos.MemoCreate(project_id=project, document_id=document, title="T", content="mine")
    )
    await documents.delete_document(document)
    with pytest.raises(HTTPException) as refused:
        await memos.update_memo(
            memo["id"], memos.MemoUpdate(content="mine, edited", base_content="mine")
        )
    assert refused.value.status_code == 409
    kept = (await rows("SELECT content, document_id FROM memo"))[0]
    assert kept["document_id"] is None and "deleted on" in kept["content"]


# A passage memo names the words it is about. If the text at those positions is another by
# now (a recording transcribed again in another window), it is refused.
@pytest.mark.asyncio
async def test_a_passage_memo_is_refused_when_the_words_have_changed(tmp_path, use_data_dir):
    project, document = await project_with_document(tmp_path, use_data_dir)
    memo = memos.MemoCreate(
        project_id=project, document_id=document, start_pos=0, end_pos=5,
        title="On Alice", content="note", passage="Alice",
    )
    assert (await memos.create_memo(memo))["start_pos"] == 0

    await execute("UPDATE document SET content='Carol agrees with Dan.' WHERE id=?", (document,))
    with pytest.raises(HTTPException) as refused:
        await memos.create_memo(memo)
    assert refused.value.status_code == 409
    assert len(await rows("SELECT id FROM memo")) == 1


# Two windows choose documents to keep from AI features. Each saves what it changed; the
# second does not bring back a document the first excluded.
@pytest.mark.asyncio
async def test_excluding_documents_in_two_windows_keeps_both_choices(tmp_path, use_data_dir):
    project, first = await project_with_document(tmp_path, use_data_dir)
    second = await execute(
        "INSERT INTO document (project_id, name, content) VALUES (?, 'second', 'text')",
        (project,),
    )
    listed = [first, second]

    def choice(excluded: list[int]) -> documents.AiExclusionUpdate:
        # Both windows opened the chooser when nothing was excluded.
        return documents.AiExclusionUpdate(
            project_id=project, excluded_ids=excluded, listed_ids=listed, started_from_ids=[]
        )

    await documents.set_ai_exclusions(choice([first]))
    result = await documents.set_ai_exclusions(choice([second]))
    assert result["excluded_ids"] == sorted([first, second])

    # A window that started from both and unticks one changes only that one.
    result = await documents.set_ai_exclusions(
        documents.AiExclusionUpdate(
            project_id=project, excluded_ids=[second], listed_ids=listed,
            started_from_ids=[first, second],
        )
    )
    assert result["excluded_ids"] == [second]


# A document excluded while a model run is under way is refused in the write step too.
@pytest.mark.asyncio
async def test_the_text_route_says_when_a_document_is_excluded(tmp_path, use_data_dir):
    _, document = await project_with_document(tmp_path, use_data_dir)
    assert (await documents.get_document_text(document))["exclude_from_ai"] is False
    await execute("UPDATE document SET exclude_from_ai=1 WHERE id=?", (document,))
    assert (await documents.get_document_text(document))["exclude_from_ai"] is True


# A → B → C. C and then B are deleted, C is restored: it stands at the top level, under no
# visible code. Deleting A deletes what its confirmation counted, and not C.
@pytest.mark.asyncio
async def test_deleting_a_code_leaves_a_code_restored_from_under_a_trashed_child(
    tmp_path, use_data_dir
):
    project, document = await project_with_document(tmp_path, use_data_dir)
    a = await codes.create_code(codes.CodeCreate(project_id=project, name="A"))
    b = await codes.create_code(codes.CodeCreate(project_id=project, name="B", parent_id=a["id"]))
    c = await codes.create_code(codes.CodeCreate(project_id=project, name="C", parent_id=b["id"]))
    await codings.create_coding(
        codings.CodingCreate(
            document_id=document, code_id=c["id"], start_pos=0, end_pos=5, selected_text="Alice"
        )
    )
    await codes.delete_code(c["id"])
    await codes.delete_code(b["id"])
    await codes.restore_code(c["id"])

    impact = await codes.code_delete_impact(a["id"])
    assert (impact["code_count"], impact["coding_count"]) == (1, 0)
    await codes.delete_code(a["id"])
    state = {row["name"]: row["deleted_at"] for row in await rows("SELECT * FROM code")}
    assert state["A"] is not None and state["C"] is None
    assert len(await codings.list_codings(project_id=project)) == 1


# A suggestion accepted under one code and the same passage coded by hand under another:
# merging the codes keeps one coding, and it still says which run it was accepted from.
@pytest.mark.asyncio
async def test_merging_codes_keeps_where_an_accepted_coding_came_from(tmp_path, use_data_dir):
    project, document = await project_with_document(tmp_path, use_data_dir)
    source = await codes.create_code(codes.CodeCreate(project_id=project, name="Source"))
    target = await codes.create_code(codes.CodeCreate(project_id=project, name="Target"))
    run = await add_run(project)
    other_run = await add_run(project, "Run 2")

    async def coding(code: int, start: int, end: int, accepted_from: int | None) -> int:
        return await execute(
            "INSERT INTO coding (document_id, code_id, start_pos, end_pos, selected_text, "
            "coder, offset_unit, accepted_from_run_id) VALUES (?, ?, ?, ?, ?, 'Ana', "
            "'codepoint', ?)",
            (document, code, start, end, TEXT[start:end], accepted_from),
        )

    await coding(source["id"], 0, 5, run)          # accepted; the target has it by hand
    by_hand = await coding(target["id"], 0, 5, None)
    await coding(source["id"], 18, 21, run)        # accepted from two different runs:
    await coding(target["id"], 18, 21, other_run)  # both stay

    result = await codes.merge_code(source["id"], codes.CodeMerge(target_id=target["id"]))
    assert result["duplicates_dropped"] == 1
    kept = await rows("SELECT id, start_pos, accepted_from_run_id FROM coding ORDER BY id")
    assert [(row["start_pos"], row["accepted_from_run_id"]) for row in kept] == [
        (0, run), (18, run), (18, other_run),
    ]
    assert kept[0]["id"] == by_hand


# Deleting a document or a coding field also deletes what lies in the trash and could still
# be restored. The confirmations are told how much that is.
@pytest.mark.asyncio
async def test_deletion_previews_count_what_could_still_be_restored(tmp_path, use_data_dir):
    project, document = await project_with_document(tmp_path, use_data_dir)
    code = await codes.create_code(codes.CodeCreate(project_id=project, name="Stance"))
    field = await fields_router.create_coding_field(
        fields_router.CodingFieldCreate(project_id=project, name="Actor", kind="text")
    )
    await codings.create_coding(
        codings.CodingCreate(
            document_id=document, code_id=code["id"], start_pos=0, end_pos=5,
            selected_text="Alice", fields={"Actor": "Alice"},
        )
    )
    await codes.delete_code(code["id"])

    impact = await documents.documents_delete_impact(documents.BulkDeleteRequest(ids=[document]))
    assert (impact["coding_count"], impact["trashed_coding_count"]) == (0, 1)
    listed = (await fields_router.list_coding_fields(project_id=project))[0]
    assert listed["id"] == field["id"]
    assert (listed["value_count"], listed["trashed_value_count"]) == (0, 1)


# "😀aa" with a coding of "a" at 2–3: counted as the browser counts, that is the first a;
# counted in characters, the second. Both fit, so the coding is flagged, not called verified.
@pytest.mark.asyncio
async def test_an_old_position_that_fits_in_two_ways_is_flagged(tmp_path, use_data_dir):
    project, document = await project_with_document(tmp_path, use_data_dir, "😀aa")
    code = await codes.create_code(codes.CodeCreate(project_id=project, name="A"))
    coding = await execute(
        "INSERT INTO coding (document_id, code_id, start_pos, end_pos, selected_text, "
        "offset_unit) VALUES (?, ?, 2, 3, 'a', 'legacy_utf16')",
        (document, code["id"]),
    )
    db = await db_module.get_db()
    try:
        counts = await repair_legacy_offsets(db, [project])
        await db.commit()
    finally:
        await db.close()
    repaired = (await rows("SELECT * FROM coding WHERE id=?", (coding,)))[0]
    assert (repaired["start_pos"], repaired["end_pos"]) == (1, 2)
    assert repaired["repair_status"] == "review_two_readings"
    assert counts["flagged"] == 1


# Codings made before a coder name was set are not given to whoever exports.
@pytest.mark.asyncio
async def test_refi_export_does_not_give_unnamed_codings_to_the_exporter(tmp_path, use_data_dir):
    project, document = await project_with_document(tmp_path, use_data_dir)
    code = await codes.create_code(codes.CodeCreate(project_id=project, name="Stance"))
    await execute(
        "INSERT INTO coding (document_id, code_id, start_pos, end_pos, selected_text, coder, "
        "offset_unit) VALUES (?, ?, 0, 5, 'Alice', '', 'codepoint')",
        (document, code["id"]),
    )
    await execute("INSERT OR REPLACE INTO setting (key, value) VALUES ('coder_name', 'Bob')")
    response = await export.export_qdpx(project)
    chunks = [chunk async for chunk in response.body_iterator] if hasattr(
        response, "body_iterator"
    ) else [response.body]
    with zipfile.ZipFile(io.BytesIO(b"".join(chunks))) as archive:
        xml = archive.read("project.qde").decode("utf-8")
    users = dict(
        (part.split('name="')[1].split('"')[0], part.split('guid="')[1].split('"')[0])
        for part in xml.split("<User ")[1:]
    )
    assert set(users) == {"Bob", "Unknown coder"}
    selection = xml.split("<PlainTextSelection ")[1]
    assert f'creatingUser="{users["Unknown coder"]}"' in selection.split(">")[0]


# A sheet can be declared (or made by one stray cell) far larger than its data.
def test_a_table_with_too_many_cells_is_refused(monkeypatch):
    monkeypatch.setattr(tables, "MAX_TABLE_CELLS", 50)
    wide = "a,b\n1,2\n" + ",".join(["x"] * 60) + "\n"
    with pytest.raises(ValueError, match="too large"):
        tables.read_table("wide.csv", wide.encode(), lambda data: data.decode())
    # Ten rows, one of them with ten cells: a hundred cells once every row is filled up.
    ragged = "a,b\n" + "1,2\n" * 8 + ",".join(["x"] * 10) + "\n"
    with pytest.raises(ValueError, match="too large"):
        tables.read_table("ragged.csv", ragged.encode(), lambda data: data.decode())
    headers, data, _ = tables.read_table("ok.csv", b"a,b\n1,2\n", lambda data: data.decode())
    assert (headers, data) == (["a", "b"], [["1", "2"]])


def upload(data: bytes) -> UploadFile:
    return UploadFile(filename="project.aqda", file=io.BytesIO(data))


# A project file in which a model's coding refers to a run that is not there is damaged.
# Importing it must not turn the coding into one made by hand.
@pytest.mark.asyncio
async def test_a_file_with_a_model_coding_but_no_run_is_refused(tmp_path, use_data_dir):
    project, document = await project_with_document(tmp_path, use_data_dir)
    code = await codes.create_code(codes.CodeCreate(project_id=project, name="Stance"))
    run = await add_run(project)
    await execute(
        "INSERT INTO coding (document_id, code_id, start_pos, end_pos, selected_text, coder, "
        "offset_unit, run_id) VALUES (?, ?, 0, 5, 'Alice', 'Run 1', 'codepoint', ?)",
        (document, code["id"], run),
    )
    package, _, _ = await build_aqda_snapshot(project)

    damaged = tmp_path / "damaged.aqda"
    damaged.write_bytes(package)
    connection = sqlite3.connect(damaged)
    connection.execute("DELETE FROM coding_run")
    connection.commit()
    connection.close()

    use_data_dir(tmp_path / "other")
    await db_module.init_db()
    with pytest.raises(HTTPException) as refused:
        await projects.import_from_db(upload(damaged.read_bytes()), mode="auto")
    assert refused.value.status_code == 400 and "damaged" in refused.value.detail
    assert await rows("SELECT id FROM project") == []

    # The whole file imports as before.
    imported = await projects.import_from_db(upload(package), mode="auto")
    assert imported["count"] == 1
    assert (await rows("SELECT run_id FROM coding"))[0]["run_id"] is not None


# A copy of a whole database can hold work done after the project's last saved version.
# Imported where the project stands at that version, it is newer, not "already imported".
@pytest.mark.asyncio
async def test_a_database_copy_with_later_work_is_not_taken_for_an_older_version(
    tmp_path, use_data_dir
):
    home = use_data_dir(tmp_path / "home")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Study")))["id"]
    package, _, _ = await build_aqda_snapshot(project)

    # A second computer takes the project in, as it was saved.
    away = use_data_dir(tmp_path / "away")
    await db_module.init_db()
    await projects.import_from_db(upload(package), mode="auto")

    # At home the work goes on without another saved version; the database is copied.
    use_data_dir(home)
    await projects.update_project(project, projects.ProjectUpdate(description="later work"))
    database = (home / "aqda.db").read_bytes()

    # The copy holds work that no saved version of the project knows. It is neither
    # reported as "nothing new" nor quietly mixed in: AQDA asks, and either answer works.
    use_data_dir(away)
    result = await projects.import_from_db(upload(database), mode="auto")
    assert result["imported"] == [] and result["unchanged"] == []
    assert [item["relation"] for item in result["conflicts"]] == ["conflict"]
    lineage = result["conflicts"][0]["lineage_id"]
    kept = await projects.import_from_db(upload(database), mode="copy", target_lineage_id=lineage)
    assert kept["imported"][0]["action"] == "copy"
    await projects.import_from_db(upload(database), mode="replace", target_lineage_id=lineage)
    descriptions = {row["description"] for row in await rows("SELECT description FROM project")}
    assert descriptions == {"later work"}


# A code's definition is saved a moment after typing stops. A save that started from a
# text which has been replaced since (another window, a collaborator's version that
# arrived) is refused instead of silently taking that change away.
@pytest.mark.asyncio
async def test_a_definition_save_does_not_replace_a_change_it_never_saw(tmp_path, use_data_dir):
    project, _ = await project_with_document(tmp_path, use_data_dir)
    code = (await codes.create_code(codes.CodeCreate(project_id=project, name="Trust")))["id"]
    await codes.update_code(code, codes.CodeUpdate(description="Ben's careful definition"))
    with pytest.raises(HTTPException) as refused:
        await codes.update_code(
            code, codes.CodeUpdate(description="Anna's draft", base_description="")
        )
    assert refused.value.status_code == 409
    assert (await rows("SELECT description FROM code"))[0]["description"] == (
        "Ben's careful definition")
    # Started from the current text, or chosen knowingly over it, the save goes through.
    await codes.update_code(
        code,
        codes.CodeUpdate(description="Anna's draft", base_description="Ben's careful definition"),
    )
    assert (await rows("SELECT description FROM code"))[0]["description"] == "Anna's draft"
