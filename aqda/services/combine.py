"""Combining two versions of a project, in any order, with the same result.

This module knows nothing about SQLite or files. It works on plain dictionaries, so that
the rules can be tested on their own with thousands of invented histories.

Three notions:

**Rows** are a project as the researcher sees it: `{uid: {"table": ..., "groups": {...}}}`.
A *group* is a set of columns that only make sense together (a code's name; a coding's
passage: document, positions and quotation). References are uids, never database IDs.

**The shared state** holds, for every group of every record, who wrote which value:
a list of entries `[writer, counter, value]` (a removal also lists what it had seen).
`vector` says how much of each writer's work the state contains. Usually a group has one
entry. It has several when two people changed it without knowing of each other; that is
an *open point*, and all of them are kept until someone decides.

**Sealing** turns local work into entries: it compares the rows now in the database with
the rows that were derived from the state last time, and every group that differs gets a
new entry. The application's save code therefore needs no knowledge of any of this.

`combine` is commutative, associative and idempotent: whatever order versions arrive in,
every computer ends with the same state. `derive` turns a state into rows by fixed rules
(what is shown for an open point, kept beats removed, a valid code tree). Repairs made by
`derive` are never written back as entries: only a person's change creates one.
"""

from __future__ import annotations

# Groups whose competing values are settled silently: nothing a researcher decides.
SILENT_GROUPS = {
    "colour", "order", "touched", "exclude_from_ai", "lifecycle", "made",
    # A document's recording and transcript: the state holds only their fingerprints, so
    # a version that is not shown could not be handed out for choosing. The one written
    # last is shown; codings made on another one are set aside (see `derive`).
    "source", "transcript",
}

# What every group of a removed document holds from then on (nothing of it stays in the
# shared state). Not a value: should the document come back (someone restored it while a
# third person deleted it as well), these entries are passed over.
GONE = {"gone": True}

# A removal or a move to the trash is undone when someone changed one of these groups
# without knowing of it ("kept beats removed"). Order and colour do not count: they change
# as a side effect of work on other records.
KEEP_GROUPS = {
    "code": ("name", "definition"),
    "memo": ("title", "content", "link"),
    "coding": ("code", "passage", "origin"),
    "field": ("definition",),
    "run": ("label", "provenance"),
}
# Groups of a record that come and go (one per variable, one per coding field).
DYNAMIC_PREFIXES = ("var:", "field:")
# Tables where a removal stands whatever a colleague did meanwhile.
REMOVAL_WINS = {"document", "batch", "run_document"}

REMOVED = "removed"
TRASH = "trash"


# The fingerprint of the text that codings of a document point into: the transcript of a
# recording, the content of a text, nothing for a picture.
def coded_text_version(groups: dict) -> str | None:
    source = groups.get("source") or {}
    if source.get("type") == "audio":
        return (groups.get("transcript") or {}).get("text")
    if source.get("type") == "image":
        return None
    return source.get("content")


# A state with nothing in it. `epoch` names one start of sharing; states of different
# epochs are never combined.
def empty_state(epoch: str) -> dict:
    return {"epoch": epoch, "vector": {}, "writers": {}, "records": {}}


def _dot(entry: list) -> tuple[str, int]:
    return (entry[0], entry[1])


def _covers(vector: dict, dot: tuple[str, int]) -> bool:
    return vector.get(dot[0], 0) >= dot[1]


# Whether two values are the same as JSON: unlike `==`, this tells 1 from true.
def _same(a, b) -> bool:
    if isinstance(a, dict):
        return isinstance(b, dict) and a.keys() == b.keys() and all(
            _same(value, b[key]) for key, value in a.items()
        )
    if isinstance(a, (list, tuple)):
        return isinstance(b, (list, tuple)) and len(a) == len(b) and all(map(_same, a, b))
    return type(a) is type(b) and a == b


# A copy of a value made of dictionaries, lists and plain values. States are nothing else;
# `copy.deepcopy`, which allows for anything, takes several times as long on a large one.
def _copied(value):
    if isinstance(value, dict):
        return {key: _copied(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_copied(item) for item in value]
    return value


# Take the spaces off the coder names in a history, or in rows. An older AQDA recorded a space
# typed after the name in Settings. An entry stays the one it was: as a new entry, the
# correction would count as work on the coding and bring back what a colleague has removed.
# Returns how many names were corrected.
def tidy_names(records: dict) -> int:
    corrected = 0
    for record in records.values():
        if record["table"] != "coding":
            continue
        origin = record["groups"].get("origin")
        for value in [entry[2] for entry in origin] if isinstance(origin, list) else [origin]:
            if isinstance(value, dict) and isinstance(value.get("coder"), str):
                tidy = value["coder"].strip()
                corrected += tidy != value["coder"]
                value["coder"] = tidy
    return corrected


def _keep_groups(record: dict) -> list[str]:
    names = list(KEEP_GROUPS.get(record["table"], ()))
    if record["table"] == "coding":
        names += [g for g in record["groups"] if g.startswith("field:")]
    return names


# The dots a removal has seen: every entry of the groups that could keep the record.
def _seen_now(record: dict) -> list[list]:
    seen = set()
    for group in _keep_groups(record):
        for entry in record["groups"].get(group, []):
            seen.add(_dot(entry))
    return [list(dot) for dot in sorted(seen)]


# Record local work as entries. `before` are the rows derived from `state` last time,
# `now` the rows read from the database. `forced` names (uid, group) pairs the researcher
# decided on although the value shown did not change. Returns the new state and whether
# anything was recorded; the given state is not altered.
def seal(
    state: dict,
    before: dict,
    now: dict,
    writer: str,
    coder: str = "",
    forced: set[tuple[str, str]] | None = None,
    merged: dict[str, str] | None = None,
    counter: int | None = None,
) -> tuple[dict, bool]:
    forced = forced or set()
    merged = merged or {}
    result = _copied(state)
    records = result["records"]
    # `counter` is given only for a copy of a whole database, whose later work is recorded
    # under the project's revision, so that a later copy of it counts as its successor.
    # Otherwise it is higher than every number this history has seen, so that what is
    # written now is what is shown, also beside an alternative it leaves standing.
    if counter is None:
        counter = max(result["vector"].values(), default=0) + 1
    counter = max(counter, result["vector"].get(writer, 0) + 1)
    late: list[tuple[dict, str, object]] = []
    changed = False
    # Records this step writes on, with whether they were removed or in the trash before,
    # and the removals this step writes itself (see the end of the function).
    was_removed: dict[int, tuple[dict, bool, bool]] = {}
    rewritten: set[tuple[int, str]] = set()

    # An `ordinary` edit (the researcher changed what was on screen) replaces only the
    # version that was shown, where two people had changed the same thing: the other one,
    # which the researcher may never have looked at, stays as an alternative until
    # someone decides in "To look at". Only where the history itself holds several
    # versions: a single stored value is replaced also when the screen showed a repaired
    # one (a code moved to the top level by `derive`, a second name given a number).
    def write(record: dict, group: str, value, ordinary: bool = False) -> None:
        nonlocal changed
        changed = True
        if group in (TRASH, REMOVED):
            rewritten.add((id(record), group))
        elif id(record) not in was_removed:
            was_removed[id(record)] = (
                record, _removal_stands(record, TRASH), _removal_stands(record, REMOVED)
            )
        if group in (TRASH, REMOVED) and value:
            late.append((record, group, value))
            return
        others = []
        if ordinary and group not in SILENT_GROUPS and group not in (TRASH, REMOVED):
            existing = [e for e in record["groups"].get(group, []) if not _same(e[2], GONE)]
            if len(_distinct(existing)) > 1:
                was_shown = _shown(existing, group)
                others = [
                    entry for entry in existing
                    if not _same(entry[2], was_shown) and not _same(entry[2], value)
                ]
        record["groups"][group] = sorted(others + [[writer, counter, value]], key=_dot)

    for uid, row in now.items():
        old = before.get(uid)
        record = records.get(uid)
        if record is None:
            record = records[uid] = {"table": row["table"], "groups": {}}
            for group, value in row["groups"].items():
                write(record, group, value)
            continue
        old_groups = old["groups"] if old else {}
        if old is None:
            # Known to the state as removed, and here again: the researcher restored it.
            write(record, REMOVED, False)
        if (uid, REMOVED) in forced:
            write(record, REMOVED, False)  # "keep it", said after a colleague removed it
        # A decision for "(empty)" on a variable or a field's answer: the group is in
        # neither set of rows, only in the history.
        decided = {
            group for decided_uid, group in forced
            if decided_uid == uid and group != REMOVED and group in record["groups"]
        }
        for group in sorted(set(old_groups) | set(row["groups"]) | decided):
            value = row["groups"].get(group)
            if old is None or (uid, group) in forced:
                write(record, group, value)
            elif not _same(old_groups.get(group), value):
                write(record, group, value, ordinary=True)
    for uid, old in before.items():
        if uid in now:
            continue
        record = records[uid]
        if record["table"] in REMOVAL_WINS:
            # Nothing of a removed document stays in the shared state.
            for group in list(record["groups"]):
                if group != REMOVED:
                    record["groups"][group] = [[writer, counter, GONE]]
        if record["table"] == "field":
            # A coding field is removed with every answer this computer knows of, also
            # one that waited in "To look at". Only an answer given elsewhere without
            # knowing of the removal brings the field back (see `derive`).
            name = f"field:{uid}"
            for other in records.values():
                if other["table"] == "coding" and any(
                    entry[2] is not None for entry in other["groups"].get(name, [])
                ):
                    write(other, name, None)
        # A code merged into another says where it went, so that what a colleague
        # attaches to it meanwhile follows.
        write(record, REMOVED, {"into": merged[uid]} if uid in merged else True)
    # A change that the application makes to something that is removed or in the trash
    # (a merge moves a deleted coding to the other code, a removed field takes its
    # answers along) is not a sign that someone was still working with it. The removal
    # is written again, so that it has seen this change and still stands.
    for record, in_trash, removed in was_removed.values():
        for group, stood in ((TRASH, in_trash), (REMOVED, removed)):
            if stood and (id(record), group) not in rewritten and (
                not _removal_stands(record, group)
            ):
                late.append((record, group, _shown(record["groups"][group], group)))
    # Removals last: they must list the entries written in this same step as seen.
    for record, group, value in late:
        record["groups"][group] = [[writer, counter, value, _seen_now(record)]]
    if changed:
        result["vector"][writer] = counter
        if coder:
            result["writers"][writer] = coder
    return result, changed


# Combine two states. An entry survives unless the other side has seen it and no longer
# holds it (it was replaced there). Every surviving entry is kept, also when two carry the
# same value: dropping one of them would make the result depend on the order of arrival.
def combine(a: dict, b: dict) -> dict:
    if a["epoch"] != b["epoch"]:
        raise ValueError("These versions do not belong to the same start of sharing")
    vector = {
        writer: max(a["vector"].get(writer, 0), b["vector"].get(writer, 0))
        for writer in sorted(set(a["vector"]) | set(b["vector"]))
    }
    records: dict = {}
    for uid in sorted(set(a["records"]) | set(b["records"])):
        ra, rb = a["records"].get(uid), b["records"].get(uid)
        if ra is None or rb is None:
            records[uid] = _copied(ra or rb)
            continue
        groups = {}
        for group in sorted(set(ra["groups"]) | set(rb["groups"])):
            ea, eb = ra["groups"].get(group, []), rb["groups"].get(group, [])
            dots_a, dots_b = {_dot(e) for e in ea}, {_dot(e) for e in eb}
            kept = [e for e in ea if _dot(e) in dots_b or not _covers(b["vector"], _dot(e))]
            kept += [
                e for e in eb if _dot(e) not in dots_a and not _covers(a["vector"], _dot(e))
            ]
            groups[group] = _copied(sorted(kept, key=_dot))
        records[uid] = {"table": ra["table"], "groups": groups}
    writers = {**b["writers"], **a["writers"]}
    for writer in set(a["writers"]) & set(b["writers"]):
        writers[writer] = max(a["writers"][writer], b["writers"][writer])
    return {
        "epoch": a["epoch"],
        "vector": vector,
        "writers": dict(sorted(writers.items())),
        "records": records,
    }


# Whether state `a` holds everything `b` holds (then `b` has nothing new for `a`).
def contains(a: dict, b: dict) -> bool:
    return all(a["vector"].get(writer, 0) >= n for writer, n in b["vector"].items())


# The entry shown while a group has several: the same on every computer. Nobody has
# priority; the rule only has to be stable.
def _shown(entries: list, group: str):
    if group == "exclude_from_ai":
        return any(e[2] for e in entries)  # when in doubt, do not send a text to a model
    if group == "touched":
        return max((e[2] for e in entries if e[2] is not None), default=None)
    return max(entries, key=lambda e: (e[1], e[0]))[2]


def _distinct(entries: list) -> list:
    values: list = []
    for entry in sorted(entries, key=lambda e: (e[1], e[0]), reverse=True):
        if not any(_same(entry[2], value["value"]) for value in values):
            values.append({"value": entry[2], "writer": entry[0]})
    return values


# Whether a removal (or a move to the trash) stands. It does not when someone restored
# the record at the same time, or changed it without having seen the removal.
def _removal_stands(record: dict, group: str) -> bool:
    entries = record["groups"].get(group, [])
    if not entries or any(not e[2] for e in entries):
        return False
    if record["table"] in REMOVAL_WINS:
        return True
    seen = {_dot(e) for e in entries}
    for entry in entries:
        seen.update(tuple(dot) for dot in (entry[3] if len(entry) > 3 else []))
    for keep in _keep_groups(record):
        if any(_dot(e) not in seen for e in record["groups"].get(keep, [])):
            return False
    return True


# Whether the history holds this record as removed (and nobody kept it since).
def is_removed(state: dict, uid: str) -> bool:
    record = state["records"].get(uid)
    return record is not None and _removal_stands(record, REMOVED)


def _is_dynamic(group: str) -> bool:
    return group.startswith(DYNAMIC_PREFIXES)


# Turn a state into the rows a researcher works with, and the list of open points.
# Everything here is a fixed rule applied to the whole state; nothing is written back.
def derive(state: dict) -> tuple[dict, list[dict]]:
    records = state["records"]
    rows: dict = {}
    points: list[dict] = []
    merged_into: dict[str, str] = {}
    kept_after_removal: set[str] = set()
    set_aside: list[str] = []

    # The row of one record: for each group the value shown, noting open points.
    def build(uid: str) -> dict:
        record = records[uid]
        groups = {}
        for group, entries in record["groups"].items():
            entries = [entry for entry in entries if not _same(entry[2], GONE)]
            if group == REMOVED or not entries:
                continue
            if group == TRASH:
                stands = _removal_stands(record, TRASH)
                value = _shown(entries, group) if stands else None
                if not stands and any(e[2] for e in entries):
                    kept_after_removal.add(uid)
            else:
                value = _shown(entries, group)
                alternatives = _distinct(entries)
                if len(alternatives) > 1 and group not in SILENT_GROUPS:
                    points.append(
                        {"uid": uid, "table": record["table"], "group": group,
                         "alternatives": alternatives}
                    )
            if value is None and _is_dynamic(group):
                continue
            groups[group] = _copied(value)
        return {"table": record["table"], "groups": groups}

    for uid, record in records.items():
        if _removal_stands(record, REMOVED):
            target = _shown(record["groups"][REMOVED], REMOVED)
            if isinstance(target, dict) and target.get("into"):
                merged_into[uid] = target["into"]
            continue
        if any(e[2] for e in record["groups"].get(REMOVED, [])):
            kept_after_removal.add(uid)
        rows[uid] = build(uid)

    # A code merged into another: what still points at it follows to where it went.
    def final_target(uid: str | None) -> str | None:
        hops = 0
        while uid in merged_into and uid not in rows and hops < 100:
            uid, hops = merged_into[uid], hops + 1
        return uid

    def group(uid: str, name: str):
        return rows[uid]["groups"].get(name)

    # Codings and run records of a removed document go with it; a memo loses the link.
    for uid in [u for u, row in rows.items() if row["table"] in ("coding", "run_document")]:
        holder = "passage" if rows[uid]["table"] == "coding" else "submission"
        value = group(uid, holder) or {}
        document = value.get("document")
        if document not in rows or (rows[uid]["table"] == "run_document"
                                    and value.get("run") not in rows):
            del rows[uid]
    for uid, row in rows.items():
        if row["table"] == "coding":
            target = final_target(group(uid, "code"))
            row["groups"]["code"] = target
    # A coding made on a text that was replaced meanwhile (a new transcript) is never
    # shown at the same position of the new text (see "set aside" below).
    def stale(uid: str) -> bool:
        passage = group(uid, "passage")
        version = coded_text_version(rows[passage["document"]]["groups"])
        return passage.get("of") is not None and passage["of"] != version

    # A coding counts as in use while it is neither removed nor waiting to be placed.
    def in_use(uid: str) -> bool:
        return not group(uid, TRASH) and not stale(uid)

    # The codings of a removed model run are removed with it, also one that came out of
    # the trash with its code meanwhile.
    def remove_with_runs() -> None:
        for uid, row in rows.items():
            if row["table"] != "coding" or group(uid, TRASH):
                continue
            run = (group(uid, "origin") or {}).get("run")
            if run in rows and group(run, TRASH):
                row["groups"][TRASH] = {"at": group(run, TRASH).get("at"), "batch": None}

    remove_with_runs()
    # A coding in use whose code was removed brings the code back (if the state still
    # holds it): coded by someone who did not know the code was being removed.
    for uid in sorted(u for u, row in rows.items() if row["table"] == "coding"):
        code = group(uid, "code")
        if code not in rows and in_use(uid) and records.get(code, {}).get("table") == "code":
            rows[code] = build(code)
            rows[code]["groups"][TRASH] = None
            kept_after_removal.add(code)
    # Only then: a coding whose code is still not there goes (whatever its uid).
    for uid in [u for u, row in rows.items() if row["table"] == "coding"]:
        if group(uid, "code") not in rows:
            del rows[uid]

    def untrash(code: str) -> None:
        batch = (group(code, TRASH) or {}).get("batch")
        rows[code]["groups"][TRASH] = None
        # Listed in "To look at": until someone says "Keep it", the code would go back
        # to the deleted codes as soon as nothing uses it any more.
        kept_after_removal.add(code)
        for uid, row in rows.items():
            if row["table"] == "coding" and group(uid, "code") == code:
                trash = group(uid, TRASH)
                if trash and batch and trash.get("batch") == batch:
                    row["groups"][TRASH] = None

    codes = sorted(u for u, row in rows.items() if row["table"] == "code")
    # A parent that no longer exists: the code moves to the top level.
    for uid in codes:
        if final_target(group(uid, "parent")) not in rows:
            rows[uid]["groups"]["parent"] = None
        else:
            rows[uid]["groups"]["parent"] = final_target(group(uid, "parent"))
    # A loop in the tree (two people moved codes under each other): the code with the
    # smallest uid in the loop moves to the top level.
    for uid in codes:
        trail, current = [], uid
        while current is not None and current not in trail:
            trail.append(current)
            current = group(current, "parent")
        if current is not None:
            loop = trail[trail.index(current):]
            rows[min(loop)]["groups"]["parent"] = None
    # A code is deleted together with the codes below it and their codings, as one batch
    # that is restored as a whole from the code it started at. A batch counts only while
    # that code is in the trash with it. When the code is back (someone was still working
    # with it) or gone (merged into another), the rest of the batch comes back too:
    # otherwise it would be neither in the project nor in the list of deleted codes.
    # These rules feed each other (a coding back from a batch keeps its code, a code
    # that is kept ends its batch), so they run until nothing changes any more.
    def trashed_with(uid: str):
        return (group(uid, TRASH) or {}).get("batch")

    changed = True
    while changed:
        changed = False
        for batch in [u for u, row in rows.items() if row["table"] == "batch"]:
            root = (group(batch, "made") or {}).get("root")
            if root in rows and trashed_with(root) == batch:
                continue
            del rows[batch]
            changed = True
        for uid, row in rows.items():
            if row["table"] in ("code", "coding") and trashed_with(uid) is not None and (
                trashed_with(uid) not in rows
            ):
                row["groups"][TRASH] = None
                changed = True
        remove_with_runs()
        # A coding in use keeps its code out of the trash, together with the codings
        # trashed along with that code.
        for uid in sorted(u for u, row in rows.items() if row["table"] == "coding"):
            code = group(uid, "code")
            if in_use(uid) and group(code, TRASH):
                untrash(code)
                changed = True
        # A code in use keeps the codes above it out of the trash.
        for uid in codes:
            if group(uid, TRASH):
                continue
            parent = group(uid, "parent")
            while parent is not None and group(parent, TRASH):
                untrash(parent)
                parent = group(parent, "parent")
                changed = True
    # A coding field that was removed while someone filled in an answer for it comes
    # back: every answer the remover knew of was emptied with the field, so an answer
    # that is still there was given without knowing. Answers of removed codings do not
    # count.
    for uid in sorted(u for u, row in rows.items() if row["table"] == "coding"):
        if group(uid, TRASH):
            continue
        for name in [g for g in records[uid]["groups"] if g.startswith("field:")]:
            field = name.split(":", 1)[1]
            if field in rows or records.get(field, {}).get("table") != "field":
                continue
            if any(entry[2] is not None for entry in records[uid]["groups"][name]):
                rows[field] = build(field)
                kept_after_removal.add(field)
    # Set aside: a coding on a replaced text waits, with its quotation, until someone
    # places it again or removes it. One that was removed before stays removed.
    for uid in sorted(u for u, row in rows.items() if row["table"] == "coding"):
        if not stale(uid):
            continue
        passage = group(uid, "passage")
        if group(uid, TRASH) and passage.get("repair") != "text_changed":
            continue
        rows[uid]["groups"]["passage"] = {**passage, "repair": "text_changed"}
        if not group(uid, TRASH):
            rows[uid]["groups"][TRASH] = {
                "at": (group(uid, "made") or {}).get("created_at"), "batch": None
            }
        set_aside.append(uid)
    # A code deleted on its own (no batch) is listed among the deleted codes by itself;
    # a coding without a batch was removed by hand.
    # Links that point at something gone are emptied, as the database does on deletion.
    for uid, row in rows.items():
        if row["table"] == "memo":
            link = dict(group(uid, "link") or {})
            for key in ("document", "code", "coding"):
                target = final_target(link.get(key)) if key == "code" else link.get(key)
                link[key] = target if target in rows else None
            document = link.get("document")
            if document is not None and link.get("of") is not None and (
                link["of"] != coded_text_version(rows[document]["groups"])
            ):
                # The passage it was written on is of a text that was replaced: the memo
                # stays with the document, without a position.
                link["start"] = link["end"] = None
            if link.get("document") is None or link.get("start") is None:
                link["start"] = link["end"] = link["of"] = None
            row["groups"]["link"] = link
        elif row["table"] == "coding":
            origin = dict(group(uid, "origin") or {})
            for key in ("run", "accepted_from"):
                if origin.get(key) not in rows:
                    origin[key] = None
            row["groups"]["origin"] = origin
            for name in [g for g in row["groups"] if g.startswith("field:")]:
                if name.split(":", 1)[1] not in rows:
                    del row["groups"][name]
        elif row["table"] == "run":
            provenance = dict(group(uid, "provenance") or {})
            parent = final_target(provenance.get("proposed_parent"))
            provenance["proposed_parent"] = parent if parent in rows else None
            row["groups"]["provenance"] = provenance
    # Two coding fields may not share a name: the later one (by uid) gets a number.
    taken: set[str] = set()
    for uid in sorted(u for u, row in rows.items() if row["table"] == "field"):
        definition = dict(group(uid, "definition") or {})
        name, number = definition.get("name") or "", 2
        while name.casefold() in taken:
            name = f"{definition.get('name') or ''} ({number})"
            number += 1
        taken.add(name.casefold())
        definition["name"] = name
        rows[uid]["groups"]["definition"] = definition

    points = [point for point in points if point["uid"] in rows]
    for uid in sorted(kept_after_removal & set(rows)):
        points.append({"uid": uid, "table": rows[uid]["table"], "group": REMOVED,
                       "alternatives": []})
    for uid in set_aside:
        if uid in rows:
            points.append({"uid": uid, "table": "coding", "group": "set_aside",
                           "alternatives": []})
    points.sort(key=lambda point: (point["table"], point["uid"], point["group"]))
    return rows, points
