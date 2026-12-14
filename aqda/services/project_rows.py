"""A project as rows by permanent identity: read from SQLite and written back to it.

`services/combine.py` works on rows `{uid: {"table": ..., "groups": {...}}}` in which every
reference is a uid. This module is the only place that knows how those rows lie in the
tables. `read_rows` and `apply_rows` are exact opposites: after `apply_rows(target)`,
`read_rows` returns `target`, and the caller checks that before it commits.

Every column of a project table is either part of a group here or named in
`LOCAL_COLUMNS` (kept on this computer only); a test compares both with the schema, so a
column added later cannot be forgotten silently.
"""

from __future__ import annotations

import hashlib
import json
import uuid

from aqda.db import ensure_uids
from aqda.services.combine import coded_text_version

PROJECT_UID = "project"

# Columns that are not shared: database IDs and references (shared as uids), and what
# only concerns this computer.
LOCAL_COLUMNS = {
    "project": {
        "id", "created_at", "modified_at", "deleted_at", "lineage_id", "revision",
        "head_snapshot_id", "shared_folder", "shared_previous_folder",
        "shared_last_published_revision", "shared_last_snapshot_id", "shared_last_sync_at",
        "shared_sync_error",
    },
    "document": {"id", "project_id", "uid", "modified_at"},
    "code": {"id", "project_id", "uid"},
    "coding": {"id", "uid"},
    "memo": {"id", "project_id", "uid"},
    "coding_field": {"id", "project_id", "uid"},
    "coding_run": {"id", "project_id"},
    "coding_run_document": set(),
    "coding_field_value": set(),
    "document_variable": {"id"},
    "code_deletion_batch": {"id", "project_id"},
}
# The columns each table shares, as they appear in the groups built below.
SHARED_COLUMNS = {
    "project": {"name", "description"},
    "document": {"name", "label", "exclude_from_ai", "source_type", "content", "transcript",
                 "transcript_info", "created_at"},
    "code": {"name", "description", "color", "parent_id", "sort_order", "deleted_at",
             "deletion_batch_id", "created_at"},
    "coding": {"code_id", "document_id", "start_pos", "end_pos", "selected_text",
               "offset_unit", "repair_status", "text_version", "run_id",
               "accepted_from_run_id", "coder", "deleted_at", "deletion_batch_id",
               "created_at"},
    "memo": {"title", "content", "document_id", "code_id", "coding_id", "start_pos",
             "end_pos", "offset_unit", "repair_status", "text_version", "modified_at",
             "created_at"},
    "coding_field": {"name", "kind", "sort_order", "created_at"},
    "coding_run": {"uuid", "label", "model", "instructions", "settings", "codebook",
                   "allow_new_codes", "proposed_parent_code_id", "started_at", "status",
                   "note", "last_activity_at", "finished_at", "deleted_at"},
    "coding_run_document": {"run_id", "document_id", "text_hash", "processed_at",
                            "submitted", "accepted", "refused", "raw_response"},
    "coding_field_value": {"coding_id", "field_id", "value"},
    "document_variable": {"document_id", "key", "value"},
    "code_deletion_batch": {"uid", "root_code_id", "deleted_at"},
}


# The fingerprint of a text or a recording as stored (None stays None).
def fingerprint(text: str | None) -> str | None:
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _trash(deleted_at, batch_uid) -> dict | None:
    return None if deleted_at is None else {"at": deleted_at, "batch": batch_uid}


# Read one project as rows. Returns the rows and, for each uid, the database ID (for a run
# record: the pair of IDs). `hints` remembers the fingerprints of documents between calls,
# so that a 200 MB recording is not read again while it has not changed. With `writable`,
# missing uids and text versions are filled in (inside the caller's transaction).
async def read_rows(
    db, project_id: int, hints: dict | None = None, writable: bool = True
) -> tuple[dict, dict]:
    hints = hints if hints is not None else {}
    if writable:
        await ensure_uids(db)
    rows: dict = {}
    ids: dict = {}

    async def fetch(sql: str, params=()) -> list:
        return await (await db.execute(sql, params)).fetchall()

    def uid_of(record, table: str) -> str:
        # A file that cannot be written to (a colleague's) has uids already; a row without
        # one there gets a stand-in that is stable for this read.
        return record["uid"] or f"local-{table}-{record['id']}"

    project = (await fetch("SELECT name, description FROM project WHERE id=?", (project_id,)))[0]
    rows[PROJECT_UID] = {
        "table": "project",
        "groups": {"name": project["name"], "description": project["description"] or ""},
    }
    ids[PROJECT_UID] = project_id

    doc_uid: dict[int, str] = {}
    text_version: dict[int, str | None] = {}
    for doc in await fetch(
        "SELECT id, uid, name, label, exclude_from_ai, source_type, transcript_info, "
        "created_at, modified_at, length(content) AS content_length, "
        "length(transcript) AS transcript_length FROM document WHERE project_id=? ORDER BY id",
        (project_id,),
    ):
        uid = uid_of(doc, "document")
        key = [doc["modified_at"], doc["content_length"], doc["transcript_length"]]
        hint = hints.get(uid)
        if not hint or hint.get("key") != key:
            texts = (
                await fetch("SELECT content, transcript FROM document WHERE id=?", (doc["id"],))
            )[0]
            hint = hints[uid] = {
                "key": key,
                "content": fingerprint(texts["content"]),
                "transcript": fingerprint(texts["transcript"]),
            }
        groups = {
            "name": doc["name"],
            "label": doc["label"] or "",
            "exclude_from_ai": bool(doc["exclude_from_ai"]),
            "source": {"type": doc["source_type"] or "text", "content": hint["content"]},
            "transcript": {"text": hint["transcript"], "info": doc["transcript_info"]},
            "made": {"created_at": doc["created_at"]},
        }
        rows[uid] = {"table": "document", "groups": groups}
        ids[uid] = doc["id"]
        doc_uid[doc["id"]] = uid
        text_version[doc["id"]] = coded_text_version(groups)
    for variable in await fetch(
        "SELECT dv.document_id, dv.key, dv.value FROM document_variable dv "
        "JOIN document d ON d.id=dv.document_id WHERE d.project_id=?",
        (project_id,),
    ):
        rows[doc_uid[variable["document_id"]]]["groups"][f"var:{variable['key']}"] = (
            variable["value"] or ""
        )

    code_uid: dict[int, str] = {}
    codes = await fetch("SELECT * FROM code WHERE project_id=? ORDER BY id", (project_id,))
    for code in codes:
        code_uid[code["id"]] = uid_of(code, "code")
    batch_uid: dict[str, str] = {}
    for batch in await fetch(
        "SELECT * FROM code_deletion_batch WHERE project_id=? ORDER BY id", (project_id,)
    ):
        uid = batch["uid"] or f"local-batch-{batch['id']}"
        batch_uid[batch["id"]] = uid
        rows[uid] = {
            "table": "batch",
            "groups": {"made": {"root": code_uid.get(batch["root_code_id"]),
                                "at": batch["deleted_at"]}},
        }
        ids[uid] = batch["id"]
    for code in codes:
        uid = code_uid[code["id"]]
        rows[uid] = {
            "table": "code",
            "groups": {
                "name": code["name"],
                "definition": code["description"] or "",
                "colour": code["color"] or "#6366f1",
                "parent": code_uid.get(code["parent_id"]),
                "order": code["sort_order"] or 0,
                "trash": _trash(code["deleted_at"], batch_uid.get(code["deletion_batch_id"])),
                "made": {"created_at": code["created_at"]},
            },
        }
        ids[uid] = code["id"]

    field_uid: dict[int, str] = {}
    for field in await fetch(
        "SELECT * FROM coding_field WHERE project_id=? ORDER BY id", (project_id,)
    ):
        uid = field_uid[field["id"]] = uid_of(field, "field")
        rows[uid] = {
            "table": "field",
            "groups": {"definition": {"name": field["name"], "kind": field["kind"]},
                       "order": field["sort_order"] or 0,
                       "made": {"created_at": field["created_at"]}},
        }
        ids[uid] = field["id"]

    run_uid: dict[int, str] = {}
    for run in await fetch("SELECT * FROM coding_run WHERE project_id=? ORDER BY id", (project_id,)):
        uid = run_uid[run["id"]] = run["uuid"]
        rows[uid] = {
            "table": "run",
            "groups": {
                "label": run["label"] or "",
                "provenance": {
                    "model": run["model"], "instructions": run["instructions"],
                    "settings": run["settings"], "codebook": run["codebook"],
                    "allow_new_codes": bool(run["allow_new_codes"]),
                    "proposed_parent": code_uid.get(run["proposed_parent_code_id"]),
                    "started_at": run["started_at"],
                },
                "lifecycle": {"status": run["status"], "note": run["note"] or "",
                              "last_activity_at": run["last_activity_at"],
                              "finished_at": run["finished_at"]},
                "trash": _trash(run["deleted_at"], None),
            },
        }
        ids[uid] = run["id"]
    for record in await fetch(
        "SELECT rd.* FROM coding_run_document rd JOIN coding_run r ON r.id=rd.run_id "
        "WHERE r.project_id=?",
        (project_id,),
    ):
        if record["document_id"] not in doc_uid:
            continue
        run, document = run_uid[record["run_id"]], doc_uid[record["document_id"]]
        uid = f"{run}|{document}"
        rows[uid] = {
            "table": "run_document",
            "groups": {"submission": {
                "run": run, "document": document, "text_hash": record["text_hash"],
                "processed_at": record["processed_at"], "submitted": record["submitted"],
                "accepted": record["accepted"], "refused": record["refused"],
                "raw_response": record["raw_response"],
            }},
        }
        ids[uid] = (record["run_id"], record["document_id"])

    coding_uid: dict[int, str] = {}
    for coding in await fetch(
        "SELECT cg.* FROM coding cg JOIN document d ON d.id=cg.document_id "
        "WHERE d.project_id=? ORDER BY cg.id",
        (project_id,),
    ):
        if coding["code_id"] not in code_uid:
            continue  # a coding with a code of another project: not this project's
        uid = coding_uid[coding["id"]] = uid_of(coding, "coding")
        version = coding["text_version"]
        if version is None:
            # Made since the last reading: it belongs to the text as it is now.
            version = text_version[coding["document_id"]]
            if writable and version is not None:
                await db.execute(
                    "UPDATE coding SET text_version=? WHERE id=?", (version, coding["id"])
                )
        rows[uid] = {
            "table": "coding",
            "groups": {
                "code": code_uid[coding["code_id"]],
                "passage": {
                    "document": doc_uid[coding["document_id"]],
                    "start": coding["start_pos"], "end": coding["end_pos"],
                    "text": coding["selected_text"], "unit": coding["offset_unit"],
                    "repair": coding["repair_status"], "of": version,
                },
                "origin": {"run": run_uid.get(coding["run_id"]),
                           "accepted_from": run_uid.get(coding["accepted_from_run_id"]),
                           "coder": coding["coder"] or ""},
                "trash": _trash(
                    coding["deleted_at"], batch_uid.get(coding["deletion_batch_id"])
                ),
                "made": {"created_at": coding["created_at"]},
            },
        }
        ids[uid] = coding["id"]
    for value in await fetch(
        "SELECT v.coding_id, v.field_id, v.value FROM coding_field_value v "
        "JOIN coding_field f ON f.id=v.field_id WHERE f.project_id=?",
        (project_id,),
    ):
        if value["coding_id"] in coding_uid:
            rows[coding_uid[value["coding_id"]]]["groups"][
                f"field:{field_uid[value['field_id']]}"
            ] = value["value"]

    for memo in await fetch("SELECT * FROM memo WHERE project_id=? ORDER BY id", (project_id,)):
        uid = uid_of(memo, "memo")
        document = doc_uid.get(memo["document_id"])
        has_passage = document is not None and memo["start_pos"] is not None
        version = memo["text_version"]
        if version is None and has_passage:
            version = text_version[memo["document_id"]]
            if writable and version is not None:
                await db.execute(
                    "UPDATE memo SET text_version=? WHERE id=?", (version, memo["id"])
                )
        rows[uid] = {
            "table": "memo",
            "groups": {
                "title": memo["title"] or "",
                "content": memo["content"] or "",
                "link": {
                    "document": document,
                    "code": code_uid.get(memo["code_id"]),
                    "coding": coding_uid.get(memo["coding_id"]),
                    "start": memo["start_pos"] if has_passage else None,
                    "end": memo["end_pos"] if has_passage else None,
                    "unit": memo["offset_unit"], "repair": memo["repair_status"],
                    "of": version if has_passage else None,
                },
                "touched": memo["modified_at"],
                "made": {"created_at": memo["created_at"]},
            },
        }
        ids[uid] = memo["id"]
    return rows, ids


def _differs(a, b) -> bool:
    return json.dumps(a, sort_keys=True) != json.dumps(b, sort_keys=True)


# Change the project in the database so that it equals `target`. `texts(uid, kind)` returns
# the content ("content") or transcript ("transcript") of a document whose fingerprint
# differs from what is stored here. Changed rows are updated in place and keep their IDs;
# rows are inserted before anything refers to them and deleted after nothing does.
async def apply_rows(db, project_id: int, target: dict, texts, hints: dict | None = None) -> None:
    hints = hints if hints is not None else {}
    current, ids = await read_rows(db, project_id, hints)

    def of_table(rows: dict, table: str) -> list[str]:
        return [uid for uid, row in rows.items() if row["table"] == table]

    def changed(uid: str) -> bool:
        return uid not in current or _differs(current[uid]["groups"], target[uid]["groups"])

    def ref(uid: str | None):
        return ids.get(uid) if uid is not None else None

    project = target[PROJECT_UID]["groups"]
    if changed(PROJECT_UID):
        await db.execute(
            "UPDATE project SET name=?, description=? WHERE id=?",
            (project["name"], project["description"], project_id),
        )

    for uid in of_table(target, "document"):
        g = target[uid]["groups"]
        old = current.get(uid, {}).get("groups")
        if old is None:
            cursor = await db.execute(
                "INSERT INTO document (project_id, uid, name, content, source_type, "
                "transcript, transcript_info, label, exclude_from_ai, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    project_id, uid, g["name"], await texts(uid, "content") or "",
                    g["source"]["type"],
                    await texts(uid, "transcript") if g["transcript"]["text"] else None,
                    g["transcript"]["info"], g["label"], int(g["exclude_from_ai"]),
                    g["made"]["created_at"],
                ),
            )
            ids[uid] = cursor.lastrowid
            hints.pop(uid, None)
            continue
        if not changed(uid):
            continue
        # A change of speaker names or times counts as a change of the document, so that
        # a window showing it loads it again (it goes by `modified_at`).
        info_changed = old["transcript"]["info"] != g["transcript"]["info"]
        await db.execute(
            "UPDATE document SET name=?, label=?, exclude_from_ai=?, source_type=?, "
            "transcript_info=?, created_at=?, "
            "modified_at=CASE WHEN ? THEN datetime('now') ELSE modified_at END WHERE id=?",
            (g["name"], g["label"], int(g["exclude_from_ai"]), g["source"]["type"],
             g["transcript"]["info"], g["made"]["created_at"], int(info_changed), ids[uid]),
        )
        if info_changed:
            hints.pop(uid, None)
        if old["source"]["content"] != g["source"]["content"]:
            await db.execute(
                "UPDATE document SET content=?, modified_at=datetime('now') WHERE id=?",
                (await texts(uid, "content") or "", ids[uid]),
            )
            hints.pop(uid, None)
        if old["transcript"]["text"] != g["transcript"]["text"]:
            await db.execute(
                "UPDATE document SET transcript=?, modified_at=datetime('now') WHERE id=?",
                (await texts(uid, "transcript") if g["transcript"]["text"] else None, ids[uid]),
            )
            hints.pop(uid, None)
    for uid in of_table(target, "document"):
        g, old = target[uid]["groups"], current.get(uid, {}).get("groups", {})
        new_vars = {k: v for k, v in g.items() if k.startswith("var:")}
        old_vars = {k: v for k, v in old.items() if k.startswith("var:")}
        if new_vars != old_vars:
            await db.execute("DELETE FROM document_variable WHERE document_id=?", (ids[uid],))
            for key, value in new_vars.items():
                await db.execute(
                    "INSERT INTO document_variable (document_id, key, value) VALUES (?, ?, ?)",
                    (ids[uid], key.split(":", 1)[1], value),
                )

    # Batches of trashed codes: the row is written once its root code exists (below).
    for uid in of_table(target, "batch"):
        if uid not in current:
            ids[uid] = str(uuid.uuid4())
    for uid in of_table(target, "code"):
        if uid not in current:
            g = target[uid]["groups"]
            cursor = await db.execute(
                "INSERT INTO code (project_id, uid, name, created_at) VALUES (?, ?, ?, ?)",
                (project_id, uid, g["name"], g["made"]["created_at"]),
            )
            ids[uid] = cursor.lastrowid
    for uid in of_table(target, "batch"):
        made = target[uid]["groups"]["made"]
        if uid not in current:
            await db.execute(
                "INSERT INTO code_deletion_batch (id, project_id, root_code_id, deleted_at, uid) "
                "VALUES (?, ?, ?, ?, ?)",
                (ids[uid], project_id, ref(made["root"]), made["at"], uid),
            )
        elif changed(uid):
            await db.execute(
                "UPDATE code_deletion_batch SET root_code_id=?, deleted_at=? WHERE id=?",
                (ref(made["root"]), made["at"], ids[uid]),
            )
    for uid in of_table(target, "code"):
        if not changed(uid):
            continue
        g = target[uid]["groups"]
        trash = g["trash"] or {}
        await db.execute(
            "UPDATE code SET name=?, description=?, color=?, parent_id=?, sort_order=?, "
            "deleted_at=?, deletion_batch_id=?, created_at=? WHERE id=?",
            (g["name"], g["definition"], g["colour"], ref(g["parent"]), g["order"],
             trash.get("at"), ref(trash.get("batch")), g["made"]["created_at"], ids[uid]),
        )

    # Two fields may swap names: changed ones get a name nobody has first.
    fields = of_table(target, "field")
    for uid in fields:
        g = target[uid]["groups"]
        if uid not in current:
            cursor = await db.execute(
                "INSERT INTO coding_field (project_id, uid, name, kind, sort_order, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (project_id, uid, f"\x00{uid}", g["definition"]["kind"], g["order"],
                 g["made"]["created_at"]),
            )
            ids[uid] = cursor.lastrowid
        elif changed(uid):
            await db.execute("UPDATE coding_field SET name=? WHERE id=?", (f"\x00{uid}", ids[uid]))
    # A field that goes frees its name before another takes it.
    for uid in of_table(current, "field"):
        if uid not in target:
            await db.execute("UPDATE coding_field SET name=? WHERE id=?", (f"\x00{uid}", ids[uid]))
    for uid in fields:
        if changed(uid):
            g = target[uid]["groups"]
            await db.execute(
                "UPDATE coding_field SET name=?, kind=?, sort_order=?, created_at=? WHERE id=?",
                (g["definition"]["name"], g["definition"]["kind"], g["order"],
                 g["made"]["created_at"], ids[uid]),
            )

    for uid in of_table(target, "run"):
        g = target[uid]["groups"]
        p, life = g["provenance"], g["lifecycle"]
        values = (
            g["label"], p["model"], p["instructions"], p["settings"], p["codebook"],
            int(p["allow_new_codes"]), ref(p["proposed_parent"]), p["started_at"],
            life["status"], life["note"], life["last_activity_at"], life["finished_at"],
            (g["trash"] or {}).get("at"),
        )
        if uid not in current:
            cursor = await db.execute(
                "INSERT INTO coding_run (label, model, instructions, settings, codebook, "
                "allow_new_codes, proposed_parent_code_id, started_at, status, note, "
                "last_activity_at, finished_at, deleted_at, project_id, uuid) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*values, project_id, uid),
            )
            ids[uid] = cursor.lastrowid
        elif changed(uid):
            await db.execute(
                "UPDATE coding_run SET label=?, model=?, instructions=?, settings=?, "
                "codebook=?, allow_new_codes=?, proposed_parent_code_id=?, started_at=?, "
                "status=?, note=?, last_activity_at=?, finished_at=?, deleted_at=? WHERE id=?",
                (*values, ids[uid]),
            )

    for uid in of_table(target, "coding"):
        if not changed(uid):
            continue
        g = target[uid]["groups"]
        passage, origin, trash = g["passage"], g["origin"], g["trash"] or {}
        values = (
            ref(passage["document"]), ref(g["code"]), passage["start"], passage["end"],
            passage["text"], origin["coder"], g["made"]["created_at"], trash.get("at"),
            ref(trash.get("batch")), passage["unit"], passage["repair"], passage["of"],
            ref(origin["run"]), ref(origin["accepted_from"]),
        )
        if uid not in current:
            cursor = await db.execute(
                "INSERT INTO coding (document_id, code_id, start_pos, end_pos, selected_text, "
                "coder, created_at, deleted_at, deletion_batch_id, offset_unit, repair_status, "
                "text_version, run_id, accepted_from_run_id, uid) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*values, uid),
            )
            ids[uid] = cursor.lastrowid
        else:
            await db.execute(
                "UPDATE coding SET document_id=?, code_id=?, start_pos=?, end_pos=?, "
                "selected_text=?, coder=?, created_at=?, deleted_at=?, deletion_batch_id=?, "
                "offset_unit=?, repair_status=?, text_version=?, run_id=?, "
                "accepted_from_run_id=? WHERE id=?",
                (*values, ids[uid]),
            )
        await db.execute("DELETE FROM coding_field_value WHERE coding_id=?", (ids[uid],))
        for key, value in g.items():
            if key.startswith("field:"):
                await db.execute(
                    "INSERT INTO coding_field_value (coding_id, field_id, value) VALUES (?, ?, ?)",
                    (ids[uid], ids[key.split(":", 1)[1]], value),
                )

    for uid in of_table(target, "memo"):
        if not changed(uid):
            continue
        g = target[uid]["groups"]
        link = g["link"]
        values = (
            ref(link["document"]), ref(link["code"]), ref(link["coding"]), link["start"],
            link["end"], g["title"], g["content"], g["made"]["created_at"], g["touched"],
            link["unit"], link["repair"], link["of"],
        )
        if uid not in current:
            cursor = await db.execute(
                "INSERT INTO memo (document_id, code_id, coding_id, start_pos, end_pos, title, "
                "content, created_at, modified_at, offset_unit, repair_status, text_version, "
                "project_id, uid) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*values, project_id, uid),
            )
            ids[uid] = cursor.lastrowid
        else:
            await db.execute(
                "UPDATE memo SET document_id=?, code_id=?, coding_id=?, start_pos=?, end_pos=?, "
                "title=?, content=?, created_at=?, modified_at=?, offset_unit=?, "
                "repair_status=?, text_version=? WHERE id=?",
                (*values, ids[uid]),
            )

    for uid in of_table(target, "run_document"):
        if not changed(uid):
            continue
        s = target[uid]["groups"]["submission"]
        if uid in current:
            await db.execute(
                "DELETE FROM coding_run_document WHERE run_id=? AND document_id=?", ids[uid]
            )
        await db.execute(
            "INSERT INTO coding_run_document (run_id, document_id, text_hash, processed_at, "
            "submitted, accepted, refused, raw_response) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ref(s["run"]), ref(s["document"]), s["text_hash"], s["processed_at"],
             s["submitted"], s["accepted"], s["refused"], s["raw_response"]),
        )

    # What is not in the target goes, in an order in which nothing still refers to it.
    gone = [uid for uid in current if uid not in target]
    for uid in gone:
        if current[uid]["table"] == "run_document":
            await db.execute(
                "DELETE FROM coding_run_document WHERE run_id=? AND document_id=?", ids[uid]
            )
    for table, sql in (
        ("memo", "DELETE FROM memo WHERE id=?"),
        ("coding", "DELETE FROM coding WHERE id=?"),
        ("run", "DELETE FROM coding_run WHERE id=?"),
        ("field", "DELETE FROM coding_field WHERE id=?"),
        ("code", "DELETE FROM code WHERE id=?"),
        ("document", "DELETE FROM document WHERE id=?"),
        ("batch", "DELETE FROM code_deletion_batch WHERE id=?"),
    ):
        for uid in gone:
            if current[uid]["table"] == table:
                await db.execute(sql, (ids[uid],))
                hints.pop(uid, None)
