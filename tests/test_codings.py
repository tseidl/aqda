"""Single codings: who they are signed by, and taking back a removal."""

import pytest
from fastapi import HTTPException

import aqda.db as db_module
from aqda.routers import coding_fields, codes, codings, documents, memos, projects, settings
from aqda.services.project_rows import fingerprint


# Run one statement on the temporary database and return its rows.
async def sql(statement: str, params=()) -> list[dict]:
    db = await db_module.get_db()
    try:
        rows = await (await db.execute(statement, params)).fetchall()
        await db.commit()
        return [dict(row) for row in rows]
    finally:
        await db.close()


# A project with one document and one code; returns their IDs.
async def setup(tmp_path, use_data_dir) -> tuple[int, int, int]:
    use_data_dir(tmp_path / "codings")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Codings"))
    db = await db_module.get_db()
    try:
        document = await db.execute(
            "INSERT INTO document (project_id, name, content) VALUES (?, 'doc', 'hello world')",
            (project["id"],),
        )
        await db.commit()
    finally:
        await db.close()
    code = await codes.create_code(codes.CodeCreate(project_id=project["id"], name="Greeting"))
    return project["id"], document.lastrowid, code["id"]


async def apply(document: int, code: int) -> dict:
    return await codings.create_coding(codings.CodingCreate(
        document_id=document, code_id=code, start_pos=0, end_pos=5, selected_text="hello",
    ))


# A space typed after the name must not make another coder of the same person, neither in
# the settings nor where a coding is signed.
@pytest.mark.asyncio
async def test_a_coder_name_is_stored_without_spaces_around_it(tmp_path, use_data_dir):
    _, document, code = await setup(tmp_path, use_data_dir)
    saved = await settings.update_settings([
        settings.SettingUpdate(key="coder_name", value="  Anna Maria ")
    ])
    assert saved["coder_name"] == "Anna Maria"
    assert (await apply(document, code))["coder"] == "Anna Maria"


@pytest.mark.asyncio
async def test_a_removed_coding_can_be_taken_back(tmp_path, use_data_dir):
    project, document, code = await setup(tmp_path, use_data_dir)
    coding = await apply(document, code)
    await codings.delete_coding(coding["id"])
    assert await codings.list_codings(document_id=document) == []

    back = await codings.restore_coding(coding["id"])
    assert back == coding
    assert [c["id"] for c in await codings.list_codings(document_id=document)] == [coding["id"]]
    # Asked a second time (a double click), nothing changes.
    revision = (await sql("SELECT revision FROM project WHERE id=?", (project,)))[0]
    assert await codings.restore_coding(coding["id"]) == coding
    assert (await sql("SELECT revision FROM project WHERE id=?", (project,)))[0] == revision


# What happened in the meantime counts: the passage coded again, the code deleted, or the
# document gone.
@pytest.mark.asyncio
async def test_a_removal_is_not_taken_back_over_later_changes(tmp_path, use_data_dir):
    _, document, code = await setup(tmp_path, use_data_dir)
    first = await apply(document, code)
    await codings.delete_coding(first["id"])
    again = await apply(document, code)
    with pytest.raises(HTTPException) as twice:
        await codings.restore_coding(first["id"])
    assert twice.value.status_code == 409
    await codings.delete_coding(again["id"])

    await codes.delete_code(code)
    with pytest.raises(HTTPException) as without_code:
        await codings.restore_coding(first["id"])
    assert without_code.value.status_code == 409
    assert "Deleted codes" in without_code.value.detail
    await codes.restore_code(code)
    assert (await codings.restore_coding(first["id"]))["id"] == first["id"]

    await codings.delete_coding(first["id"])
    await documents.delete_document(document)
    with pytest.raises(HTTPException) as gone:
        await codings.restore_coding(first["id"])
    assert gone.value.status_code == 404


# A colleague may have transcribed a recording again: the old place holds other words now.
@pytest.mark.asyncio
async def test_a_coding_does_not_come_back_onto_another_text(tmp_path, use_data_dir):
    _, document, code = await setup(tmp_path, use_data_dir)
    await sql(
        "UPDATE document SET source_type='audio', content='', transcript='hello world' WHERE id=?",
        (document,),
    )
    coding = await apply(document, code)
    await sql("UPDATE coding SET text_version=?", (fingerprint("hello world"),))
    await codings.delete_coding(coding["id"])
    await sql("UPDATE document SET transcript='Hello, world.' WHERE id=?", (document,))
    with pytest.raises(HTTPException) as replaced:
        await codings.restore_coding(coding["id"])
    assert replaced.value.status_code == 409 and "was replaced" in replaced.value.detail
    await sql("UPDATE document SET transcript='hello world' WHERE id=?", (document,))
    assert (await codings.restore_coding(coding["id"]))["id"] == coding["id"]


# With the coding, its answers and the memos linked to it are back; a coding suggested by a
# model comes back only while its run is there.
@pytest.mark.asyncio
async def test_what_belongs_to_a_removed_coding_comes_back_with_it(tmp_path, use_data_dir):
    project, document, code = await setup(tmp_path, use_data_dir)
    await coding_fields.create_coding_field(coding_fields.CodingFieldCreate(
        project_id=project, name="Certainty",
    ))
    coding = await codings.create_coding(codings.CodingCreate(
        document_id=document, code_id=code, start_pos=0, end_pos=5, selected_text="hello",
        fields={"Certainty": "high"},
    ))
    memo = await memos.create_memo(memos.MemoCreate(
        project_id=project, coding_id=coding["id"], title="Why", content="A greeting.",
    ))
    await codings.delete_coding(coding["id"])
    assert (await codings.restore_coding(coding["id"]))["fields"] == {"Certainty": "high"}
    assert [m["id"] for m in await memos.list_memos(project_id=project)] == [memo["id"]]

    await sql(
        "INSERT INTO coding_run (project_id, uuid, label) VALUES (?, 'r1', 'Run 1')", (project,)
    )
    await sql("UPDATE coding SET run_id=(SELECT id FROM coding_run)")
    await codings.delete_coding(coding["id"])
    await sql("UPDATE coding_run SET deleted_at=datetime('now')")
    with pytest.raises(HTTPException) as without_run:
        await codings.restore_coding(coding["id"])
    assert without_run.value.status_code == 409 and "Run 1" in without_run.value.detail
