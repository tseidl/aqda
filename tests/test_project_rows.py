"""Reading a project as rows by permanent identity and writing rows back are opposites."""

import copy
import sqlite3

import pytest

import aqda.db as db_module
from aqda.services import project_rows
from aqda.services.project_rows import apply_rows, fingerprint, read_rows

TEXT = "Alice agrees with Bob. Bob hesitates."


async def execute(sql: str, params=()) -> int:
    db = await db_module.get_db()
    try:
        cursor = await db.execute(sql, params)
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


# A project that uses every table: returns its ID.
async def full_project(name: str = "Study") -> int:
    project = await execute("INSERT INTO project (name, description) VALUES (?, 'about')", (name,))
    doc = await execute(
        "INSERT INTO document (project_id, name, content, label) VALUES (?, 'interview', ?, 'A')",
        (project, TEXT),
    )
    audio = await execute(
        "INSERT INTO document (project_id, name, content, source_type, transcript, "
        "transcript_info) VALUES (?, 'talk', 'data:audio/mp3;base64,AAAA', 'audio', "
        "'Hello there.', '{\"speakers\": {}}')",
        (project,),
    )
    await execute(
        "INSERT INTO document_variable (document_id, key, value) VALUES (?, 'age', '34')", (doc,)
    )
    top = await execute("INSERT INTO code (project_id, name) VALUES (?, 'Top')", (project,))
    trust = await execute(
        "INSERT INTO code (project_id, name, parent_id, description, sort_order) "
        "VALUES (?, 'Trust', ?, 'a definition', 2)",
        (project, top),
    )
    old = await execute(
        "INSERT INTO code (project_id, name, deleted_at, deletion_batch_id) "
        "VALUES (?, 'Old', '2026-01-02 10:00:00', 'batch-1')",
        (project,),
    )
    await execute(
        "INSERT INTO code_deletion_batch (id, project_id, root_code_id, deleted_at) "
        "VALUES ('batch-1', ?, ?, '2026-01-02 10:00:00')",
        (project, old),
    )
    run = await execute(
        "INSERT INTO coding_run (project_id, uuid, label, model, status, proposed_parent_code_id) "
        "VALUES (?, 'run-uuid-1', 'Run 1', 'llama', 'finished', ?)",
        (project, top),
    )
    await execute(
        "INSERT INTO coding_run_document (run_id, document_id, text_hash, submitted, accepted) "
        "VALUES (?, ?, 'h', 2, 1)",
        (run, doc),
    )
    coding = await execute(
        "INSERT INTO coding (document_id, code_id, start_pos, end_pos, selected_text, coder, "
        "accepted_from_run_id) VALUES (?, ?, 0, 5, 'Alice', 'Anna', ?)",
        (doc, trust, run),
    )
    await execute(
        "INSERT INTO coding (document_id, code_id, start_pos, end_pos, selected_text, coder, "
        "run_id, deleted_at, deletion_batch_id) "
        "VALUES (?, ?, 6, 12, 'agrees', 'llama', ?, '2026-01-02 10:00:00', 'batch-1')",
        (doc, old, run),
    )
    await execute(
        "INSERT INTO coding (document_id, code_id, start_pos, end_pos, selected_text) "
        "VALUES (?, ?, 0, 5, 'Hello')",
        (audio, trust),
    )
    field = await execute(
        "INSERT INTO coding_field (project_id, name, kind) VALUES (?, 'Position', 'text')",
        (project,),
    )
    await execute(
        "INSERT INTO coding_field_value (coding_id, field_id, value) VALUES (?, ?, 'pro')",
        (coding, field),
    )
    await execute(
        "INSERT INTO memo (project_id, document_id, coding_id, code_id, start_pos, end_pos, "
        "title, content) VALUES (?, ?, ?, ?, 0, 5, 'On Alice', 'She agrees.')",
        (project, doc, coding, trust),
    )
    await execute("INSERT INTO memo (project_id, title) VALUES (?, 'Loose thought')", (project,))
    return project


async def rows_of(project: int) -> dict:
    db = await db_module.get_db()
    try:
        rows, _ = await read_rows(db, project)
        await db.commit()
        return rows
    finally:
        await db.close()


# Make project `target` hold `rows`, taking texts from project `source`; check the result.
async def write(target: int, rows: dict, source: int) -> None:
    db = await db_module.get_db()
    try:
        async def texts(uid: str, kind: str):
            row = await (
                await db.execute(
                    f"SELECT {kind} FROM document WHERE project_id=? AND uid=?", (source, uid)
                )
            ).fetchone()
            return row[0]

        await db.execute("BEGIN IMMEDIATE")
        await apply_rows(db, target, rows, texts)
        after, _ = await read_rows(db, target)
        assert after == rows
        violations = await (await db.execute("PRAGMA foreign_key_check")).fetchall()
        assert not violations
        await db.commit()
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_a_project_written_into_an_empty_one_reads_back_the_same(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "data")
    await db_module.init_db()
    source = await full_project()
    rows = await rows_of(source)
    tables = {row["table"] for row in rows.values()}
    assert tables == {"project", "document", "code", "batch", "coding", "memo", "field", "run",
                      "run_document"}
    empty = await execute("INSERT INTO project (name) VALUES ('Empty')")
    await write(empty, rows, source)
    # And back to nothing but the project itself.
    await write(empty, {"project": rows["project"]}, source)


@pytest.mark.asyncio
async def test_changes_are_made_in_place_and_ids_stay(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "data")
    await db_module.init_db()
    project = await full_project()
    rows = await rows_of(project)
    by_name = {
        row["groups"]["name"]: uid for uid, row in rows.items() if row["table"] == "code"
    }
    target = copy.deepcopy(rows)
    # Trust moves to the top level and is renamed; Top (its parent, with a run pointing at
    # it) goes; the trashed code comes back; a memo's text changes; a field is renamed.
    target[by_name["Trust"]]["groups"].update(name="Confidence", parent=None)
    del target[by_name["Top"]]
    target["run-uuid-1"]["groups"]["provenance"]["proposed_parent"] = None
    target[by_name["Old"]]["groups"]["trash"] = None
    batch = next(uid for uid, row in rows.items() if row["table"] == "batch")
    del target[batch]
    for uid, row in target.items():
        if row["table"] == "coding" and row["groups"]["trash"]:
            row["groups"]["trash"] = None
        if row["table"] == "memo" and row["groups"]["title"] == "On Alice":
            row["groups"]["content"] = "She agrees, at first."
        if row["table"] == "field":
            row["groups"]["definition"]["name"] = "Stance"
    db = await db_module.get_db()
    try:
        before = dict(await (await db.execute("SELECT uid, id FROM coding")).fetchall())
    finally:
        await db.close()
    await write(project, target, project)
    db = await db_module.get_db()
    try:
        after = dict(await (await db.execute("SELECT uid, id FROM coding")).fetchall())
        names = [r[0] for r in await (await db.execute("SELECT name FROM code")).fetchall()]
    finally:
        await db.close()
    assert after == before  # every coding kept its ID, although its code's parent went
    assert sorted(names) == ["Confidence", "Old"]


@pytest.mark.asyncio
async def test_a_changed_text_is_fetched_and_two_fields_can_swap_names(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "data")
    await db_module.init_db()
    project = await full_project()
    await execute(
        "INSERT INTO coding_field (project_id, name, kind) VALUES (?, 'Tone', 'text')", (project,)
    )
    rows = await rows_of(project)
    target = copy.deepcopy(rows)
    fields = [uid for uid, row in rows.items() if row["table"] == "field"]
    first, second = (target[uid]["groups"]["definition"] for uid in fields)
    first["name"], second["name"] = second["name"], first["name"]
    talk = next(u for u, r in rows.items() if r["groups"].get("name") == "talk")
    target[talk]["groups"]["transcript"]["text"] = fingerprint("A new transcript.")
    db = await db_module.get_db()
    try:
        async def texts(uid: str, kind: str):
            assert (uid, kind) == (talk, "transcript")
            return "A new transcript."

        await db.execute("BEGIN IMMEDIATE")
        await apply_rows(db, project, target, texts)
        after, _ = await read_rows(db, project)
        assert after == target
        await db.commit()
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_every_column_is_shared_or_declared_local(tmp_path, use_data_dir):
    path = use_data_dir(tmp_path / "data")
    await db_module.init_db()
    connection = sqlite3.connect(path / "aqda.db")
    try:
        for table in project_rows.SHARED_COLUMNS:
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            declared = project_rows.SHARED_COLUMNS[table] | project_rows.LOCAL_COLUMNS[table]
            assert columns == declared, (
                f"{table}: decide for {sorted(columns ^ declared)} whether collaborators "
                "share it (a group in project_rows.py) or it stays on this computer"
            )
    finally:
        connection.close()
