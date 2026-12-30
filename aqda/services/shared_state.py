"""What this computer knows about a project that is shared or was passed on.

`services/combine.py` holds the rules, `services/project_rows.py` reads and writes the
tables. This module joins them for one project in the live database:

- `seal_project` records the researcher's work since last time (called before a version
  is written to a file and before another version is combined in);
- `receive_state` combines a colleague's version in, changes the tables to match, checks
  that they do, keeps what the colleague removed so that it can be brought back, and
  writes the note the researcher sees;
- the open points of a project and the decisions on them.

All functions that write expect the caller to hold the write slot (`BEGIN IMMEDIATE`).

Applying the rules to a large project, and packing its history, takes a moment (about half a
second with 20,000 codings). That is done in a thread, so that AQDA goes on answering; only
another save waits for its turn.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
import zlib

from fastapi import HTTPException

from aqda import db as db_module
from aqda.db import coder_name, touch_project
from aqda.services import combine
from aqda.services.project_rows import PROJECT_UID, apply_rows, read_rows

# One writer name per run of AQDA and project. A database restored from a backup or copied
# to another computer can therefore never sign a second, different piece of work with a
# name and number that were used before.
_SESSION = uuid.uuid4().hex[:10]
_WRITERS: dict[tuple[str, int], str] = {}
# The open points last worked out for a project, with the mark of the history they are of.
_POINTS: dict[tuple[str, int], tuple[tuple, list[dict]]] = {}


def _writer_key(project_id: int) -> tuple[str, int]:

    return (str(db_module.DATA_DIR), project_id)


def writer_for(project_id: int) -> str:
    return _WRITERS.setdefault(_writer_key(project_id), f"{_SESSION}{uuid.uuid4().hex[:6]}")


# After a project took over another version as a whole, this computer signs with a new name.
def new_writer(project_id: int) -> None:
    _WRITERS.pop(_writer_key(project_id), None)


def pack(value) -> bytes:
    return zlib.compress(json.dumps(value, sort_keys=True, separators=(",", ":")).encode(), 6)


def unpack(blob: bytes):
    return json.loads(zlib.decompress(blob).decode())


def digest(state: dict) -> str:
    return hashlib.sha256(
        json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


# What is stored for a project: the state, the rows derived from it, the fingerprints of
# its documents (see `read_rows`), and the project revision the state accounts for.
async def load(db, project_id: int) -> dict | None:
    row = await (
        await db.execute("SELECT * FROM shared_state WHERE project_id=?", (project_id,))
    ).fetchone()
    if row is None:
        return None
    view = await asyncio.to_thread(unpack, row["view"])
    return {
        "epoch": row["epoch"],
        "state": await asyncio.to_thread(unpack, row["state"]),
        # As stored: a file of the project carries the history in the same form.
        "packed_state": row["state"],
        "view": view["rows"],
        "hints": view["hints"],
        "sealed_revision": row["sealed_revision"],
        "published_digest": row["published_digest"],
    }


async def store(db, project_id: int, known: dict) -> None:
    revision = (
        await (await db.execute("SELECT revision FROM project WHERE id=?", (project_id,))).fetchone()
    )["revision"]
    known["sealed_revision"] = revision
    known["packed_state"] = await asyncio.to_thread(pack, known["state"])
    packed_view = await asyncio.to_thread(pack, {"rows": known["view"], "hints": known["hints"]})
    await db.execute(
        "INSERT INTO shared_state (project_id, epoch, state, view, sealed_revision, "
        "published_digest) VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(project_id) DO UPDATE SET epoch=excluded.epoch, state=excluded.state, "
        "view=excluded.view, sealed_revision=excluded.sealed_revision, "
        "published_digest=excluded.published_digest",
        (
            project_id, known["state"]["epoch"], known["packed_state"], packed_view, revision,
            known.get("published_digest"),
        ),
    )


# The text of a document as it is stored here (for `apply_rows`, when a row derived from
# the state differs from the tables only in what both already hold).
def _local_texts(db, project_id: int):
    async def texts(uid: str, kind: str):
        column = "content" if kind == "content" else "transcript"
        row = await (
            await db.execute(
                f"SELECT {column} FROM document WHERE project_id=? AND uid=?", (project_id, uid)
            )
        ).fetchone()
        if row is None:
            raise HTTPException(500, "A document's text is missing on this computer")
        return row[0]

    return texts


# Make the tables equal `view` and prove it; anything else is refused before it is saved.
# With `settle`, one difference is accepted and returned instead: a document whose text or
# recording is not the one the view names, because that version's bytes are on no file at
# hand (the state holds fingerprints only). The caller then records the text that is here
# as this computer's version, which the others receive with its file.
async def _write_view(
    db, project_id: int, view: dict, texts, hints: dict, settle: bool = False
) -> dict | None:
    await apply_rows(db, project_id, view, texts, hints)
    after, _ = await read_rows(db, project_id, hints)
    if after != view and settle and set(after) == set(view) and all(
        after[uid] == view[uid] or (
            view[uid]["table"] == "document"
            and {**after[uid]["groups"], "source": None, "transcript": None}
            == {**view[uid]["groups"], "source": None, "transcript": None}
            and after[uid]["groups"]["source"]["type"] == view[uid]["groups"]["source"]["type"]
        )
        for uid in view
    ):
        await touch_project(db, project_id)
        return after
    if after != view:
        differing = sorted(
            uid for uid in set(after) | set(view) if after.get(uid) != view.get(uid)
        )[:5]
        raise HTTPException(
            500,
            "AQDA could not bring this project into the combined state and left it as it "
            f"was. Please report this (records {', '.join(differing)}).",
        )
    await touch_project(db, project_id)
    return None


# The rows and open points a state stands for on this computer. The project's name is
# this computer's own while the shared name is taken here by another project (the import
# then called it "Study 2"); it must not be renamed back, nor passed on as a rename.
async def _derive_here(db, project_id: int, state: dict) -> tuple[dict, list[dict]]:
    view, points = await asyncio.to_thread(combine.derive, state)
    if PROJECT_UID in view:
        shared_name = view[PROJECT_UID]["groups"].get("name")
        row = await (
            await db.execute(
                "SELECT name, EXISTS(SELECT 1 FROM project o WHERE o.id<>p.id AND o.name=? "
                "AND o.deleted_at IS NULL) AS taken FROM project p WHERE p.id=?",
                (shared_name, project_id),
            )
        ).fetchone()
        if row and row["taken"] and row["name"] != shared_name:
            view[PROJECT_UID]["groups"]["name"] = row["name"]
            points = [p for p in points if (p["uid"], p["group"]) != (PROJECT_UID, "name")]
    return view, points


# Record the researcher's work since the last sealing. With `create`, a project that has
# no state yet gets one (it is being shared or exported for the first time). Returns what
# is known about the project afterwards, or None when it has no state.
async def seal_project(db, project_id: int, create: bool = False) -> dict | None:
    known = await load(db, project_id)
    if known is None:
        if not create:
            return None
        known = {
            "state": combine.empty_state(str(uuid.uuid4())), "view": {}, "hints": {},
            "sealed_revision": None, "published_digest": None,
        }
    project = await (
        await db.execute("SELECT revision FROM project WHERE id=?", (project_id,))
    ).fetchone()
    decisions = await (
        await db.execute("SELECT uid, grp FROM shared_decision WHERE project_id=?", (project_id,))
    ).fetchall()
    if known["sealed_revision"] == project["revision"] and not decisions:
        return known
    merged = {
        row["source_uid"]: row["target_uid"]
        for row in await (
            await db.execute(
                "SELECT source_uid, target_uid FROM shared_merge_hint WHERE project_id=?",
                (project_id,),
            )
        ).fetchall()
    }
    rows, _ = await read_rows(db, project_id, known["hints"])
    state, _ = await asyncio.to_thread(
        combine.seal, known["state"], known["view"], rows, writer_for(project_id),
        await coder_name(db, "AQDA User"),
        {(row["uid"], row["grp"]) for row in decisions}, merged,
    )
    view, _ = await _derive_here(db, project_id, state)
    if view != rows:
        # The researcher's change meets a rule (for example a code moved under its own
        # child by two people): the tables follow the rule.
        await _write_view(db, project_id, view, _local_texts(db, project_id), known["hints"])
    known.update(state=state, view=view)
    await db.execute("DELETE FROM shared_decision WHERE project_id=?", (project_id,))
    await db.execute("DELETE FROM shared_merge_hint WHERE project_id=?", (project_id,))
    await store(db, project_id, known)
    return known


# The most lines one note lists; the counts above them are always complete.
DETAILS_LIMIT = 300


def _name_of(row: dict) -> str:
    groups = row["groups"]
    if row["table"] == "memo":
        return groups.get("title") or "Untitled memo"
    if row["table"] == "field":
        return (groups.get("definition") or {}).get("name") or ""
    if row["table"] == "coding":
        return (groups.get("passage") or {}).get("text") or ""
    return groups.get("name") or groups.get("label") or ""


# What changed between two sets of rows, in the words of the note.
def _summary(before: dict, after: dict) -> dict:
    added: dict[str, int] = {}
    removed: list[dict] = []
    trashed: list[str] = []
    details: list[dict] = []
    changed = 0
    removed_codings = 0
    listed = ("document", "code", "coding", "memo", "field", "run", "project")

    def name(uid) -> str:
        return _name_of(after[uid]) if uid in after else ""

    def in_trash(row: dict | None) -> bool:
        return bool(row and row["groups"].get("trash"))

    # One line of the list the researcher can open: what it is, and where.
    def detail(what: str, row: dict, text: str = "") -> None:
        if len(details) >= DETAILS_LIMIT:
            return
        groups = row["groups"]
        item = {"what": what, "kind": row["table"], "name": _name_of(row), "text": text}
        if row["table"] == "coding":
            passage = groups.get("passage") or {}
            item.update(code=name(groups.get("code")), document=name(passage.get("document")),
                        by=(groups.get("origin") or {}).get("coder") or "")
        elif row["table"] == "memo":
            link = groups.get("link") or {}
            item["document"] = name(link.get("document")) or name(link.get("code"))
        details.append(item)

    # Codes and model runs that went to the trash now: their codings went with them and
    # are not counted one by one.
    went = {
        uid for uid, row in after.items()
        if row["table"] in ("code", "run") and in_trash(row) and uid in before
        and not in_trash(before[uid])
    }
    for uid, row in after.items():
        old = before.get(uid)
        table, groups = row["table"], row["groups"]
        if old is None:
            if in_trash(row):
                continue  # made and removed again before it arrived
            if table in listed:
                added[table] = added.get(table, 0) + 1
                detail("added", row)
            continue
        if old == row:
            continue
        was = old["groups"]
        if in_trash(row) != in_trash(old):
            if table == "coding" and in_trash(row):
                with_other = groups.get("code") in went or (
                    (groups.get("origin") or {}).get("run") in went
                )
                # One whose transcript was replaced is not removed: it waits in "To look at".
                waits = (groups.get("passage") or {}).get("repair") == "text_changed"
                if not with_other and not waits:
                    removed_codings += 1
                    detail("removed", row)
            elif in_trash(row):
                if table == "code":
                    trashed.append(groups["name"])
                if table in listed:
                    detail("removed", row)
            elif table in listed:
                changed += 1
                detail("restored", row)
            continue
        if in_trash(row) or table not in listed:
            continue  # a change to something that is removed is no news
        # Order, colour and the like change as a side effect and are not listed.
        differing = [
            group for group in sorted(set(groups) | set(was))
            if groups.get(group) != was.get(group)
            and (group not in combine.SILENT_GROUPS or group in ("source", "transcript"))
            and not (group.startswith("field:") and group[6:] not in after)
        ]
        if not differing:
            continue
        changed += 1
        words = []
        for group in differing:
            if group.startswith("var:"):
                words.append(f"variable “{group[4:]}”")
            elif group.startswith("field:"):
                field = after[group[6:]]["groups"].get("definition") or {}
                words.append(f"answer to “{field.get('name', '')}”")
            else:
                words.append(_GROUP_WORDS.get(group, group))
        detail("changed", row, ", ".join(words))
    for uid, row in before.items():
        if uid in after:
            continue
        if row["table"] in ("document", "code", "memo", "field"):
            removed.append({"kind": row["table"], "name": _name_of(row)})
        elif row["table"] == "coding" and not in_trash(row):
            # Counted on its own only when its document and its code are still there.
            groups = row["groups"]
            if groups.get("code") in after and (
                (groups.get("passage") or {}).get("document") in after
            ):
                removed_codings += 1
                detail("removed", row)
    return {"added": added, "removed": removed, "removed_codings": removed_codings,
            "trashed": sorted(trashed), "changed": changed, "details": details}


def _packed_item(item: dict) -> bytes:
    return zlib.compress(json.dumps(item).encode(), 1)


# Keep what a colleague's version removes here, so that it can be looked at and restored:
# a document with its codings and its text, a code with its codings, a memo.
async def _keep_removed(db, project_id: int, before: dict, after: dict, removed_by: str) -> None:
    gone = {uid: row for uid, row in before.items() if uid not in after}
    for uid, row in gone.items():
        if row["table"] not in ("document", "code", "memo"):
            continue
        rows = {uid: row}
        texts = {}
        detail = ""
        if row["table"] in ("document", "code"):
            holder = "document" if row["table"] == "document" else "code"
            for other_uid, other in gone.items():
                if other["table"] != "coding":
                    continue
                points_at = (
                    other["groups"]["passage"]["document"] if holder == "document"
                    else other["groups"]["code"]
                )
                if points_at == uid:
                    rows[other_uid] = other
            codings = len(rows) - 1
            detail = f"{codings} coding{'' if codings == 1 else 's'}" if codings else ""
        if row["table"] == "document":
            stored = await (
                await db.execute(
                    "SELECT content, transcript FROM document WHERE project_id=? AND uid=?",
                    (project_id, uid),
                )
            ).fetchone()
            texts = {"content": stored["content"], "transcript": stored["transcript"]}
        await db.execute(
            "INSERT INTO removed_item (project_id, kind, name, detail, removed_by, payload) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (project_id, row["table"], _name_of(row), detail, removed_by,
             # A recording can be 200 MB: packed in a thread, not in the server's loop.
             await asyncio.to_thread(_packed_item, {"uid": uid, "rows": rows, "texts": texts})),
        )


# Combine a colleague's version into the project. `texts(uid, kind)` reads a document's
# content or transcript from the colleague's file. Returns None when the version held
# nothing new, else the note about what arrived.
async def receive_state(db, project_id: int, incoming: dict, texts) -> dict | None:
    known = await seal_project(db, project_id)
    if known is None or known["state"]["epoch"] != incoming["epoch"]:
        raise HTTPException(409, "This version does not belong to the same shared project")
    if combine.contains(known["state"], incoming):
        return None
    state = await asyncio.to_thread(combine.combine, known["state"], incoming)
    view, points = await _derive_here(db, project_id, state)
    before = known["view"]
    senders = sorted({
        incoming["writers"].get(writer, "")
        for writer, counter in incoming["vector"].items()
        if counter > known["state"]["vector"].get(writer, 0)
    } - {""})
    note = None
    if view != before:
        await _keep_removed(db, project_id, before, view, ", ".join(senders))
        local = _local_texts(db, project_id)

        async def either(uid: str, kind: str):
            # A text new to this computer comes from the colleague's file. A document
            # that is new here has no other text: the file's is taken as it is.
            value = await texts(uid, kind)
            if value is not None or uid not in before:
                return value
            return await local(uid, kind)

        here = await _write_view(db, project_id, view, either, known["hints"], settle=True)
        if here is not None:
            # A text or recording the view names is on no file at hand: the one that is
            # here becomes this computer's version of it.
            state, _ = await asyncio.to_thread(
                combine.seal, state, view, here, writer_for(project_id),
                await coder_name(db, "AQDA User"),
            )
            view, points = await _derive_here(db, project_id, state)
            if view != here:
                # With the text that is here, codings and passage memos on it stand
                # differently (set aside, or no longer): the tables follow.
                await _write_view(
                    db, project_id, view, _local_texts(db, project_id), known["hints"]
                )
        note = {**_summary(before, view), "from": senders, "points": len(points)}
        await db.execute(
            "INSERT INTO shared_note (project_id, body) VALUES (?, ?)",
            (project_id, json.dumps(note)),
        )
    known.update(state=state, view=view)
    await store(db, project_id, known)
    return note or {"from": senders, "added": {}, "removed": [], "removed_codings": 0,
                    "trashed": [], "changed": 0, "details": [], "points": len(points)}


# Give a project the state that came with a file it was created from or replaced by.
async def adopt_state(db, project_id: int, state: dict | None) -> None:
    new_writer(project_id)
    await db.execute("DELETE FROM shared_decision WHERE project_id=?", (project_id,))
    await db.execute("DELETE FROM shared_merge_hint WHERE project_id=?", (project_id,))
    if state is None:
        await db.execute("DELETE FROM shared_state WHERE project_id=?", (project_id,))
        return
    hints: dict = {}
    rows, _ = await read_rows(db, project_id, hints)
    try:
        view, _ = await _derive_here(db, project_id, state)
    except Exception:
        view = None  # a history that cannot be read: treated like one that disagrees
    if view != rows:
        # The file's contents and its history of changes do not agree (a file changed
        # outside AQDA, or a damaged one that the import repaired). The project is taken
        # as it is, without a history: it works, and cannot be combined with others.
        await db.execute("DELETE FROM shared_state WHERE project_id=?", (project_id,))
        return
    await store(db, project_id, {"state": state, "view": rows, "hints": hints,
                                 "published_digest": None})


# --- open points -------------------------------------------------------------------------

_TABLE_WORDS = {"memo": "Memo", "code": "Code", "document": "Document", "coding": "Coding",
                "field": "Coding field", "project": "Project", "run": "Model run"}
_GROUP_WORDS = {"title": "title", "content": "text", "name": "name", "definition": "definition",
                "exclude_from_ai": "excluded from AI or not", "made": "date",
                "label": "label", "description": "description", "parent": "place in the code tree",
                "code": "code", "link": "what it is attached to", "passage": "passage",
                "source": "text or recording", "transcript": "transcript",
                "origin": "who coded it", "provenance": "settings", "trash": "trash"}


def _describe(group: str, value, rows: dict) -> str:
    if value is None:
        return "top level" if group == "parent" else "(empty)"
    if group in ("parent", "code"):
        return (rows.get(value, {}).get("groups", {}).get("name")) or "a code that is gone"
    if group == "definition" and isinstance(value, dict):
        return f"{value.get('name', '')} ({value.get('kind', '')})"
    if isinstance(value, str):
        return value
    name = lambda uid: (rows.get(uid, {}).get("groups", {}) or {}).get("name")  # noqa: E731
    if group == "passage" and isinstance(value, dict):
        return f"“{value.get('text') or ''}” in {name(value.get('document')) or 'a document'}"
    if group == "link" and isinstance(value, dict):
        if value.get("code"):
            return f"attached to the code {name(value['code']) or '(gone)'}"
        if value.get("document"):
            where = "a passage in " if value.get("start") is not None else ""
            return f"attached to {where}{name(value['document']) or 'a document'}"
        return "not attached to anything"
    if group == "origin" and isinstance(value, dict):
        return f"coded by {value.get('coder') or 'someone'}"
    return "another version"


# The open points of a project in words: where two people changed the same thing, what
# was kept although a colleague removed it, and codings whose text was replaced.
async def list_points(db, project_id: int) -> list[dict]:
    # The interface asks every few seconds while a shared project is open. Working the
    # points out means unpacking the whole history, so the answer is kept until the
    # stored history (or the project's name, see `_derive_here`) changes.
    stored = await (
        await db.execute(
            "SELECT s.state, p.name, (SELECT group_concat(o.name, char(10)) FROM project o "
            "WHERE o.id<>p.id AND o.deleted_at IS NULL) AS others "
            "FROM shared_state s JOIN project p ON p.id=s.project_id "
            "WHERE s.project_id=?", (project_id,),
        )
    ).fetchone()
    if stored is None:
        return []
    key = (str(db_module.DATA_DIR), project_id)
    mark = (hashlib.sha256(stored["state"]).hexdigest(), stored["name"], stored["others"])
    if _POINTS.get(key, (None, None))[0] == mark:
        return _POINTS[key][1]
    state = await asyncio.to_thread(unpack, stored["state"])
    rows, points = await _derive_here(db, project_id, state)
    writers = state["writers"]
    result = []
    for point in points:
        row = rows[point["uid"]]
        group = point["group"]
        item = {
            "uid": point["uid"], "group": group, "table": row["table"],
            "record": _TABLE_WORDS.get(row["table"], row["table"]),
            "name": _name_of(row), "id": None,
            "token": hashlib.sha256(json.dumps(point, sort_keys=True).encode()).hexdigest(),
        }
        if group == combine.REMOVED:
            item["kind"] = "kept"
        elif group == "set_aside":
            item["kind"] = "set_aside"
            item["document"] = rows[row["groups"]["passage"]["document"]]["groups"]["name"]
            item["code"] = rows[row["groups"]["code"]]["groups"]["name"]
        else:
            item["kind"] = "both_changed"
            if group.startswith("var:"):
                item["what"] = f"variable “{group[4:]}”"
            elif group.startswith("field:"):
                field = rows.get(group[6:], {}).get("groups", {}).get("definition", {})
                item["what"] = f"answer to “{field.get('name', '')}”"
            else:
                item["what"] = _GROUP_WORDS.get(group, group)
            shown = row["groups"].get(group)
            item["alternatives"] = [
                {
                    "index": index, "by": writers.get(alternative["writer"], ""),
                    "text": _describe(group, alternative["value"], rows),
                    "shown": json.dumps(alternative["value"], sort_keys=True)
                    == json.dumps(shown, sort_keys=True),
                }
                for index, alternative in enumerate(point["alternatives"])
            ]
        result.append(item)
    _POINTS[key] = (mark, result)
    return result


# Whether the project holds work that the history does not know yet.
async def has_unrecorded_work(db, project_id: int) -> bool:
    row = await (
        await db.execute(
            "SELECT s.sealed_revision IS NOT p.revision OR EXISTS(SELECT 1 FROM "
            "shared_decision d WHERE d.project_id=p.id) AS pending FROM shared_state s "
            "JOIN project p ON p.id=s.project_id WHERE s.project_id=?", (project_id,),
        )
    ).fetchone()
    return bool(row and row["pending"])


# Decide an open point. `choice` is the index of the alternative to keep (for a point of
# both having changed something), "keep" (for something kept although removed elsewhere),
# or "place" / "remove" (for a coding set aside). `token` is what the researcher saw.
async def decide_point(
    db, project_id: int, uid: str, group: str, choice, token: str
) -> None:
    known = await seal_project(db, project_id)
    if known is None:
        raise HTTPException(404, "This project has no open points")
    rows, points = await _derive_here(db, project_id, known["state"])
    point = next((p for p in points if p["uid"] == uid and p["group"] == group), None)
    if point is None or (
        hashlib.sha256(json.dumps(point, sort_keys=True).encode()).hexdigest() != token
    ):
        raise HTTPException(
            409, "This has changed in the meantime. Look at the list again."
        )
    target = json.loads(json.dumps(rows))
    decisions = [(uid, group)]
    if group == combine.REMOVED:
        if choice != "keep":
            raise HTTPException(400, "Unknown choice")
        decisions = [(uid, combine.REMOVED), (uid, combine.TRASH)]
    elif group == "set_aside":
        decisions = []
        if choice == "remove":
            del target[uid]
        elif choice == "place":
            passage = target[uid]["groups"]["passage"]
            document = target[passage["document"]]["groups"]
            text = await (
                await db.execute(
                    "SELECT CASE WHEN source_type='audio' THEN transcript ELSE content END "
                    "FROM document WHERE project_id=? AND uid=?",
                    (project_id, passage["document"]),
                )
            ).fetchone()
            text = (text[0] if text else "") or ""
            quotation = passage["text"] or ""
            if not quotation or text.count(quotation) != 1:
                raise HTTPException(
                    409,
                    "This passage does not occur exactly once in the text as it is now, so "
                    "AQDA cannot place it for you. Code the passage again by hand, then "
                    "remove this one.",
                )
            start = len(text[: text.index(quotation)])
            passage.update(start=start, end=start + len(quotation), unit="codepoint",
                           repair=None, of=combine.coded_text_version(document))
            target[uid]["groups"]["trash"] = None
        else:
            raise HTTPException(400, "Unknown choice")
    else:
        try:
            value = point["alternatives"][int(choice)]["value"]
        except (ValueError, IndexError, TypeError):
            raise HTTPException(400, "Unknown choice")
        if value is None and group.startswith(combine.DYNAMIC_PREFIXES):
            target[uid]["groups"].pop(group, None)
        else:
            target[uid]["groups"][group] = value
    # The choice is recorded first and the tables then follow what the rules make of it.
    # A chosen version can point at something that is gone meanwhile (a code merged into
    # another, a deleted document): written to the tables as it is, it would not fit.
    state, _ = await asyncio.to_thread(
        combine.seal, known["state"], rows, target, writer_for(project_id),
        await coder_name(db, "AQDA User"), set(decisions),
    )
    view, _ = await _derive_here(db, project_id, state)
    if view != rows:
        await _write_view(db, project_id, view, _local_texts(db, project_id), known["hints"])
    else:
        await touch_project(db, project_id)
    known.update(state=state, view=view)
    await store(db, project_id, known)


# --- what collaborators removed ------------------------------------------------------------

async def list_removed(db, project_id: int) -> list[dict]:
    rows = await (
        await db.execute(
            "SELECT id, kind, name, detail, removed_by, removed_at FROM removed_item "
            "WHERE project_id=? ORDER BY id DESC",
            (project_id,),
        )
    ).fetchall()
    return [dict(row) for row in rows]


# Bring back what a collaborator's version removed: the document, code or memo is put
# into the project again as it was, with the codings that went with it as far as their
# code and document still exist.
async def restore_removed(db, project_id: int, item_id: int) -> dict:
    item = await (
        await db.execute(
            "SELECT * FROM removed_item WHERE id=? AND project_id=?", (item_id, project_id)
        )
    ).fetchone()
    if item is None:
        raise HTTPException(404, "This is no longer in the list")
    # In a thread: a removed recording can be 200 MB.
    payload = await asyncio.to_thread(unpack, item["payload"])
    combine.tidy_names(payload["rows"])
    known = await seal_project(db, project_id)
    hints = known["hints"] if known else {}
    current, _ = await read_rows(db, project_id, hints)
    target = dict(current)
    main = payload["rows"][payload["uid"]]
    if main["table"] == "code":
        if main["groups"]["parent"] not in target:
            main["groups"]["parent"] = None
        main["groups"]["trash"] = None
    if main["table"] == "memo":
        link = main["groups"]["link"]
        for key in ("document", "code", "coding"):
            if link.get(key) not in target:
                link[key] = None
        if link["document"] is None:
            link["start"] = link["end"] = link["of"] = None
    # Bring back only what is missing. If it is in the project again (a colleague brought
    # it back, perhaps changed since), that newer one stays as it is; the codings kept
    # here are still added where they are missing.
    if payload["uid"] not in target:
        target[payload["uid"]] = main
    restored_codings = 0
    brought_back = payload["uid"] not in current
    for uid, row in payload["rows"].items():
        if row["table"] != "coding" or uid in target:
            continue
        if not brought_back and known and combine.is_removed(known["state"], uid):
            # It is in the project again through a colleague, and this coding was
            # removed after that (a new transcript, a decision): it stays removed.
            continue
        groups = row["groups"]
        if groups["code"] not in target or groups["passage"]["document"] not in target:
            continue
        for key in ("run", "accepted_from"):
            if groups["origin"].get(key) not in target:
                groups["origin"][key] = None
        for name in [g for g in groups if g.startswith("field:")]:
            if name[6:] not in target:
                del groups[name]
        # A coding removed by hand, or with its model run, stays removed. One deleted
        # together with a code whose batch is gone keeps its removal without the batch.
        if groups["trash"] and groups["trash"].get("batch") is not None and (
            groups["trash"]["batch"] not in target
        ):
            groups["trash"] = {**groups["trash"], "batch": None}
        target[uid] = row
        restored_codings += 1
    stored = payload.get("texts") or {}

    async def texts(uid: str, kind: str):
        return stored.get(kind) if uid == payload["uid"] and brought_back else None

    local = _local_texts(db, project_id)

    async def either(uid: str, kind: str):
        value = await texts(uid, kind)
        if value is not None or (uid == payload["uid"] and brought_back):
            return value
        return await local(uid, kind)

    if target != current:
        await _write_view(db, project_id, target, either, hints)
    await db.execute("DELETE FROM removed_item WHERE id=?", (item_id,))
    if known:
        await seal_project(db, project_id)
    return {"kind": item["kind"], "name": item["name"], "codings": restored_codings}


async def discard_removed(db, project_id: int, item_id: int) -> None:
    await db.execute(
        "DELETE FROM removed_item WHERE id=? AND project_id=?", (item_id, project_id)
    )


# --- the note about what arrived -----------------------------------------------------------

async def unseen_notes(db, project_id: int) -> list[dict]:
    rows = await (
        await db.execute(
            "SELECT id, created_at, body FROM shared_note WHERE project_id=? AND seen_at IS NULL "
            "ORDER BY id",
            (project_id,),
        )
    ).fetchall()
    return [{"id": r["id"], "created_at": r["created_at"], **json.loads(r["body"])} for r in rows]


async def mark_notes_seen(db, project_id: int) -> None:
    await db.execute(
        "UPDATE shared_note SET seen_at=datetime('now') WHERE project_id=? AND seen_at IS NULL",
        (project_id,),
    )
