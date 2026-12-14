import io
import sqlite3

import pytest
from starlette.datastructures import UploadFile

import aqda.db as db_module
from aqda.routers import codes, codings, documents, export, memos, projects


async def response_bytes(response) -> bytes:
    chunks = []
    async for chunk in response.body_iterator:
        chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode())
    return b"".join(chunks)


def upload(data: bytes, name: str = "shared.aqda") -> UploadFile:
    return UploadFile(filename=name, file=io.BytesIO(data))


async def project_row(project_id: int):
    db = await db_module.get_db()
    try:
        return await (await db.execute("SELECT * FROM project WHERE id=?", (project_id,))).fetchone()
    finally:
        await db.close()


async def project_count() -> int:
    db = await db_module.get_db()
    try:
        return (await (await db.execute("SELECT COUNT(*) AS n FROM project")).fetchone())["n"]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_shared_snapshot_fast_forwards_clean_project_and_creates_backup(
    tmp_path, use_data_dir
):
    alice = use_data_dir(tmp_path / "alice")
    await db_module.init_db()
    created = await projects.create_project(projects.ProjectCreate(name="Study"))
    alice_id = created["id"]

    first_snapshot = await response_bytes(await export.export_aqda(alice_id))
    alice_after_export = await project_row(alice_id)
    first_snapshot_id = alice_after_export["head_snapshot_id"]
    lineage_id = alice_after_export["lineage_id"]

    use_data_dir(tmp_path / "bob")
    await db_module.init_db()
    first_import = await projects.import_from_db(upload(first_snapshot), mode="auto")
    assert first_import["imported"][0]["action"] == "create"
    bob_id = first_import["imported"][0]["id"]
    bob_project = await project_row(bob_id)
    assert bob_project["lineage_id"] == lineage_id
    assert bob_project["head_snapshot_id"] == first_snapshot_id

    await projects.update_project(
        bob_id,
        projects.ProjectUpdate(description="Bob added analysis"),
    )
    second_snapshot = await response_bytes(await export.export_aqda(bob_id))

    use_data_dir(alice)
    update_result = await projects.import_from_db(upload(second_snapshot), mode="auto")
    assert update_result["conflicts"] == []
    arrived = update_result["imported"][0]
    assert (arrived["id"], arrived["name"], arrived["action"], arrived["lineage_id"]) == (
        alice_id, "Study", "update", lineage_id)
    assert arrived["combined"] is True
    assert update_result["backup_path"]
    assert list((alice / "backups").glob("aqda-before-shared-update-*.db"))
    backup = sqlite3.connect(update_result["backup_path"])
    try:
        assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert backup.execute("SELECT description FROM project WHERE id=?", (alice_id,)).fetchone()[0] == ""
    finally:
        backup.close()

    updated = await project_row(alice_id)
    assert updated["description"] == "Bob added analysis"
    assert await project_count() == 1

    duplicate = await projects.import_from_db(upload(second_snapshot), mode="auto")
    assert duplicate["count"] == 0
    assert duplicate["unchanged"][0]["reason"] == "unchanged"


@pytest.mark.asyncio
async def test_divergent_snapshot_never_overwrites_and_can_be_kept_as_copy(
    tmp_path, use_data_dir
):
    alice = use_data_dir(tmp_path / "alice")
    await db_module.init_db()
    created = await projects.create_project(projects.ProjectCreate(name="Interviews"))
    alice_id = created["id"]
    shared_base = await response_bytes(await export.export_aqda(alice_id))
    lineage_id = (await project_row(alice_id))["lineage_id"]

    use_data_dir(tmp_path / "bob")
    await db_module.init_db()
    imported = await projects.import_from_db(upload(shared_base), mode="auto")
    bob_id = imported["imported"][0]["id"]
    await projects.update_project(bob_id, projects.ProjectUpdate(description="Bob branch"))
    bob_snapshot = await response_bytes(await export.export_aqda(bob_id))

    use_data_dir(alice)
    await projects.update_project(alice_id, projects.ProjectUpdate(description="Alice branch"))
    # Work on both sides is combined; where both changed the same thing, both are kept
    # for a decision (see tests/test_shared_combining.py). Nothing becomes a second project.
    combined = await projects.import_from_db(upload(bob_snapshot), mode="auto")
    assert combined["conflicts"] == [] and combined["imported"][0]["combined"]
    assert combined["imported"][0]["note"]["points"] == 1
    assert await project_count() == 1

    kept = await projects.import_from_db(
        upload(bob_snapshot),
        mode="copy",
        target_lineage_id=lineage_id,
    )
    assert kept["imported"][0]["action"] == "copy"
    assert "separate copy" in kept["imported"][0]["name"]
    assert kept["imported"][0]["lineage_id"] != lineage_id
    assert await project_count() == 2

    replaced = await projects.import_from_db(
        upload(bob_snapshot),
        mode="replace",
        target_lineage_id=lineage_id,
    )
    assert replaced["imported"][0]["action"] == "update"
    assert replaced["backup_path"]
    assert (await project_row(alice_id))["description"] == "Bob branch"


@pytest.mark.asyncio
async def test_exporting_without_edits_does_not_create_a_false_conflict(tmp_path, use_data_dir):
    alice = use_data_dir(tmp_path / "alice")
    await db_module.init_db()
    created = await projects.create_project(projects.ProjectCreate(name="Field notes"))
    alice_id = created["id"]
    shared_base = await response_bytes(await export.export_aqda(alice_id))

    use_data_dir(tmp_path / "bob")
    await db_module.init_db()
    imported = await projects.import_from_db(upload(shared_base), mode="auto")
    bob_id = imported["imported"][0]["id"]

    # Alice downloading another identical snapshot is metadata activity, not an edit.
    use_data_dir(alice)
    head_before = (await project_row(alice_id))["head_snapshot_id"]
    await response_bytes(await export.export_aqda(alice_id))
    assert (await project_row(alice_id))["head_snapshot_id"] == head_before
    db = await db_module.get_db()
    try:
        snapshot_count = await (
            await db.execute(
                "SELECT COUNT(*) FROM project_snapshot WHERE project_id=?", (alice_id,)
            )
        ).fetchone()
        assert snapshot_count[0] == 1
    finally:
        await db.close()

    use_data_dir(tmp_path / "bob")
    await projects.update_project(bob_id, projects.ProjectUpdate(description="Bob's notes"))
    bob_snapshot = await response_bytes(await export.export_aqda(bob_id))

    use_data_dir(alice)
    result = await projects.import_from_db(upload(bob_snapshot), mode="auto")
    assert result["conflicts"] == []
    assert result["imported"][0]["action"] == "update"
    assert (await project_row(alice_id))["description"] == "Bob's notes"


@pytest.mark.asyncio
async def test_snapshot_round_trip_preserves_relationships_and_variables(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "source")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Linked memo"))
    db = await db_module.get_db()
    try:
        doc = await db.execute(
            "INSERT INTO document (project_id, name, content) VALUES (?, 'doc.txt', 'hello')",
            (project["id"],),
        )
        await db.execute(
            "INSERT INTO document_variable (document_id, key, value) "
            "VALUES (?, 'participant', 'P01')",
            (doc.lastrowid,),
        )
        parent = await db.execute(
            "INSERT INTO code (project_id, name) VALUES (?, 'Language')", (project["id"],)
        )
        code = await db.execute(
            "INSERT INTO code (project_id, parent_id, name) VALUES (?, ?, 'Greeting')",
            (project["id"], parent.lastrowid),
        )
        coding = await db.execute(
            "INSERT INTO coding (document_id, code_id, start_pos, end_pos, selected_text) "
            "VALUES (?, ?, 0, 5, 'hello')",
            (doc.lastrowid, code.lastrowid),
        )
        await db.execute(
            "INSERT INTO memo (project_id, document_id, code_id, coding_id, title) "
            "VALUES (?, ?, ?, ?, 'Linked')",
            (project["id"], doc.lastrowid, code.lastrowid, coding.lastrowid),
        )
        await db.commit()
    finally:
        await db.close()

    package = await response_bytes(await export.export_aqda(project["id"]))
    exported = sqlite3.connect(":memory:")
    try:
        exported.deserialize(package)
        coding_id = exported.execute("SELECT id FROM coding").fetchone()[0]
        memo_coding_id = exported.execute("SELECT coding_id FROM memo").fetchone()[0]
        assert memo_coding_id == coding_id
    finally:
        exported.close()

    use_data_dir(tmp_path / "destination")
    await db_module.init_db()
    imported = await projects.import_from_db(upload(package), mode="auto")
    imported_id = imported["imported"][0]["id"]
    db = await db_module.get_db()
    try:
        row = await (
            await db.execute(
                "SELECT m.coding_id AS memo_coding_id, cg.id AS coding_id, "
                "child.parent_id, parent.name AS parent_name, dv.value AS participant "
                "FROM memo m JOIN coding cg ON cg.id=m.coding_id "
                "JOIN code child ON child.id=cg.code_id "
                "JOIN code parent ON parent.id=child.parent_id "
                "JOIN document d ON d.id=cg.document_id "
                "JOIN document_variable dv ON dv.document_id=d.id AND dv.key='participant' "
                "WHERE m.project_id=?",
                (imported_id,),
            )
        ).fetchone()
        assert row["memo_coding_id"] == row["coding_id"]
        assert row["parent_id"] is not None
        assert row["parent_name"] == "Language"
        assert row["participant"] == "P01"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_migration_assigns_lineage_to_legacy_projects(tmp_path, use_data_dir):
    data_dir = use_data_dir(tmp_path / "legacy")
    legacy = sqlite3.connect(data_dir / "aqda.db")
    try:
        legacy.executescript(
            """
            CREATE TABLE project (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                created_at TEXT DEFAULT (datetime('now')),
                modified_at TEXT DEFAULT (datetime('now')),
                deleted_at TEXT DEFAULT NULL
            );
            CREATE TABLE setting (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO project (id, name) VALUES (1, 'Legacy');
            INSERT INTO setting (key, value) VALUES ('schema_version', '7');
            """
        )
        legacy.commit()
    finally:
        legacy.close()

    await db_module.init_db()
    migrated = await project_row(1)
    assert migrated["lineage_id"]
    assert migrated["revision"] == 0
    version = db_module.LATEST_SCHEMA_VERSION
    assert list((data_dir / "backups").glob(f"aqda-before-migration-v{version}-*.db"))


@pytest.mark.asyncio
async def test_substantive_resource_mutations_advance_project_revision(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "revisions")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Revision tracking"))
    project_id = project["id"]

    doc = await documents.upload_document(
        project_id=project_id,
        file=upload(b"hello world", "doc.txt"),
    )
    code = await codes.create_code(codes.CodeCreate(project_id=project_id, name="Greeting"))
    coding = await codings.create_coding(
        codings.CodingCreate(
            document_id=doc["id"],
            code_id=code["id"],
            start_pos=0,
            end_pos=5,
            selected_text="hello",
        )
    )
    memo = await memos.create_memo(
        memos.MemoCreate(project_id=project_id, document_id=doc["id"], title="Note")
    )
    await documents.set_variables(
        doc["id"], [documents.VariableUpdate(key="source", value="interview")]
    )
    await memos.update_memo(memo["id"], memos.MemoUpdate(content="Analysis"))
    await codings.delete_coding(coding["id"])

    assert (await project_row(project_id))["revision"] == 7


# A file that is not a database at all gets the prepared explanation, not a server error.
@pytest.mark.asyncio
@pytest.mark.parametrize("content", [b"just some text, not a database" * 20, b"PK\x03\x04" + b"\0" * 300])
async def test_importing_a_file_that_is_no_project_explains_itself(tmp_path, use_data_dir, content):
    from fastapi import HTTPException

    use_data_dir(tmp_path / "wrong-file")
    await db_module.init_db()
    with pytest.raises(HTTPException) as refused:
        await projects.import_from_db(upload(content, "project.qdpx"), mode="auto")
    assert refused.value.status_code == 400
    assert "Not an AQDA project file" in refused.value.detail
    assert await project_count() == 0


# A collaborator's version re-creates every document; embeddings of unchanged text are kept.
@pytest.mark.asyncio
async def test_update_keeps_embeddings_of_unchanged_documents(tmp_path, use_data_dir):
    from aqda.routers.ai import _chunk_id

    data_dir = use_data_dir(tmp_path / "embeddings")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Study"))
    same = await documents.upload_document(
        project_id=project["id"], file=upload(b"Unchanged interview text.", "same.txt")
    )
    gone = await documents.upload_document(
        project_id=project["id"], file=upload(b"Text only the old version has.", "gone.txt")
    )
    con = sqlite3.connect(data_dir / "aqda.db")
    for doc, text in [(same, "Unchanged interview text."), (gone, "Text only the old")]:
        con.execute(
            "INSERT INTO embedding_cache (id, document_id, project_id, model, start_pos, "
            "end_pos, chunk_text, embedding) VALUES (?, ?, ?, 'm', 0, ?, ?, x'0000803f')",
            (_chunk_id(doc["id"], 0, len(text), "m", text), doc["id"], project["id"],
             len(text), text),
        )
    con.commit()

    # The incoming version lacks one document and adds another.
    await documents.delete_document(gone["id"])
    await documents.upload_document(
        project_id=project["id"], file=upload(b"A new interview.", "new.txt")
    )
    snapshot = await response_bytes(await export.export_aqda(project["id"]))
    lineage_id = (await project_row(project["id"]))["lineage_id"]
    con.execute(
        "INSERT INTO embedding_cache (id, document_id, project_id, model, start_pos, end_pos, "
        "chunk_text, embedding) VALUES ('other-model', ?, ?, 'm2', 0, 9, 'Unchanged', x'00')",
        (same["id"], project["id"]),
    )
    con.commit()
    result = await projects.import_from_db(
        upload(snapshot), mode="replace", target_lineage_id=lineage_id
    )
    assert result["imported"][0]["action"] == "update"

    rows = con.execute(
        "SELECT e.id, e.document_id, e.model, e.chunk_text, e.embedding, d.name "
        "FROM embedding_cache e JOIN document d ON d.id=e.document_id ORDER BY e.model"
    ).fetchall()
    con.close()
    assert [(row[2], row[3], row[5]) for row in rows] == [
        ("m", "Unchanged interview text.", "same.txt"), ("m2", "Unchanged", "same.txt"),
    ]
    new_id = rows[0][1]
    assert new_id != same["id"]  # the document was re-created under a new ID
    assert rows[0][0] == _chunk_id(new_id, 0, 25, "m", "Unchanged interview text.")
    assert rows[0][4] == bytes.fromhex("0000803f")
