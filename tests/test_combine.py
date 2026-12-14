"""The rules for combining versions, tested without a database.

A `Desk` stands for one computer: it holds a state, the rows derived from it, and the rows
"in the database" that a researcher changes. The decisive property: whatever order versions
arrive in, every desk ends with the same state, and combining again changes nothing.
"""

import copy
import itertools
import random

from aqda.services.combine import (
    coded_text_version,
    combine,
    contains,
    derive,
    empty_state,
    is_removed,
    seal,
)


class Desk:
    def __init__(self, writer: str, state: dict | None = None):
        self.writer = writer
        self.state = copy.deepcopy(state) if state else empty_state("start")
        self.view, self.points = derive(self.state)
        self.rows = copy.deepcopy(self.view)
        self.forced: set = set()
        self.merged: dict = {}

    # Record what was changed in `rows` since the last sealing.
    def seal(self) -> None:
        self.state, _ = seal(
            self.state, self.view, self.rows, self.writer, self.writer, self.forced,
            self.merged,
        )
        self.forced, self.merged = set(), {}
        self.view, self.points = derive(self.state)
        self.rows = copy.deepcopy(self.view)

    def receive(self, other: "Desk | dict") -> None:
        self.seal()
        incoming = other.state if isinstance(other, Desk) else other
        self.state = combine(self.state, copy.deepcopy(incoming))
        self.view, self.points = derive(self.state)
        self.rows = copy.deepcopy(self.view)

    def published(self) -> dict:
        self.seal()
        return copy.deepcopy(self.state)


def code(name: str, parent: str | None = None, definition: str = "") -> dict:
    return {
        "table": "code",
        "groups": {"name": name, "definition": definition, "colour": "#111", "parent": parent,
                   "order": 0, "trash": None, "made": {"created_at": "2026-01-01"}},
    }


def document(name: str) -> dict:
    return {
        "table": "document",
        "groups": {"name": name, "label": "", "material": {"content": "hash-" + name},
                   "exclude_from_ai": False, "made": {"created_at": "2026-01-01"}},
    }


def coding(doc: str, code_uid: str, start: int = 0) -> dict:
    return {
        "table": "coding",
        "groups": {"code": code_uid,
                   "passage": {"document": doc, "start": start, "end": start + 5},
                   "origin": {"run": None, "accepted_from": None, "coder": "x"},
                   "trash": None, "made": {"created_at": "2026-01-01"}},
    }


def memo(title: str, content: str = "") -> dict:
    return {
        "table": "memo",
        "groups": {"title": title, "content": content,
                   "link": {"document": None, "code": None, "coding": None,
                            "start": None, "end": None},
                   "touched": "2026-01-01", "made": {"created_at": "2026-01-01"}},
    }


# Combine the given states in every possible order; all orders must agree.
def all_orders_agree(states: list[dict]) -> dict:
    results = []
    for order in itertools.permutations(states):
        result = copy.deepcopy(order[0])
        for state in order[1:]:
            result = combine(result, copy.deepcopy(state))
        results.append(result)
    for result in results[1:]:
        assert result == results[0]
    assert combine(results[0], copy.deepcopy(results[0])) == results[0]
    return results[0]


def shared_start(rows: dict) -> dict:
    desk = Desk("origin")
    desk.rows.update(copy.deepcopy(rows))
    return desk.published()


def test_work_on_different_things_is_combined_without_a_point():
    start = shared_start({"d1": document("Interview 1"), "c1": code("Trust")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    anna.rows["k1"] = coding("d1", "c1", 0)
    ben.rows["k2"] = coding("d1", "c1", 40)
    ben.rows["m1"] = memo("An idea")
    final = all_orders_agree([anna.published(), ben.published()])
    rows, points = derive(final)
    assert {"k1", "k2", "m1"} <= set(rows)
    assert points == []


def test_same_memo_edited_by_both_is_an_open_point_that_one_choice_closes_everywhere():
    start = shared_start({"m1": memo("Trust", "first thoughts")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    anna.rows["m1"]["groups"]["content"] = "Anna's text"
    ben.rows["m1"]["groups"]["content"] = "Ben's text"
    anna.receive(ben.published())
    ben.receive(anna.published())
    assert anna.state == ben.state
    assert anna.rows == ben.rows  # both see the same text meanwhile
    assert [p["group"] for p in anna.points] == ["content"]
    assert {a["value"] for a in anna.points[0]["alternatives"]} == {"Anna's text", "Ben's text"}
    # Ben edits the text that is shown, in the ordinary editor. That replaces the shown
    # version only: the other one, which he may never have looked at, stays to choose.
    shown = ben.rows["m1"]["groups"]["content"]
    other = ({"Anna's text", "Ben's text"} - {shown}).pop()
    ben.rows["m1"]["groups"]["content"] = "Both texts, joined"
    anna.receive(ben.published())
    assert anna.rows["m1"]["groups"]["content"] == "Both texts, joined"
    assert {a["value"] for a in anna.points[0]["alternatives"]} == {"Both texts, joined", other}
    # His choice in "To look at" closes the point for Anna too.
    ben.forced.add(("m1", "content"))
    anna.receive(ben.published())
    assert anna.points == []
    assert anna.rows["m1"]["groups"]["content"] == "Both texts, joined"


def test_choosing_the_shown_value_closes_the_point_although_nothing_changes():
    start = shared_start({"m1": memo("Trust", "first")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    anna.rows["m1"]["groups"]["content"] = "A"
    ben.rows["m1"]["groups"]["content"] = "B"
    anna.receive(ben.published())
    assert anna.points
    anna.forced.add(("m1", "content"))  # "keep what is shown"
    shown = anna.rows["m1"]["groups"]["content"]
    ben.receive(anna.published())
    assert ben.points == []
    assert ben.rows["m1"]["groups"]["content"] == shown


def test_equal_values_written_apart_do_not_make_the_result_depend_on_the_order():
    # Astra's counterexample: both write X, then Anna writes Y without having seen Ben's.
    start = shared_start({"m1": memo("Trust", "first")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    anna.rows["m1"]["groups"]["content"] = "X"
    ben.rows["m1"]["groups"]["content"] = "X"
    anna_1, ben_1 = anna.published(), ben.published()
    anna.rows["m1"]["groups"]["content"] = "Y"
    anna_2 = anna.published()
    final = all_orders_agree([anna_1, ben_1, anna_2])
    _, points = derive(final)
    # Ben's X was never seen by Anna, so it still stands beside her Y.
    assert {a["value"] for a in points[0]["alternatives"]} == {"X", "Y"}


def test_codes_moved_under_each_other_end_the_same_in_every_order():
    # Astra's counterexample: Anna moves X under Y, Ben Y under X, Cara (after Ben's) moves
    # Y back to the top. Anna's valid move must survive in every order of arrival.
    start = shared_start({"x": code("X"), "y": code("Y")})
    anna, ben, cara = Desk("anna", start), Desk("ben", start), Desk("cara", start)
    anna.rows["x"]["groups"]["parent"] = "y"
    ben.rows["y"]["groups"]["parent"] = "x"
    ben_state = ben.published()
    cara.receive(ben_state)
    cara.rows["y"]["groups"]["parent"] = None
    final = all_orders_agree([anna.published(), ben_state, cara.published()])
    rows, _ = derive(final)
    assert rows["x"]["groups"]["parent"] == "y"
    assert rows["y"]["groups"]["parent"] is None


def test_a_loop_in_the_tree_is_opened_the_same_way_everywhere_and_stays_a_point():
    start = shared_start({"x": code("X"), "y": code("Y")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    anna.rows["x"]["groups"]["parent"] = "y"
    ben.rows["y"]["groups"]["parent"] = "x"
    final = all_orders_agree([anna.published(), ben.published()])
    rows, _ = derive(final)
    assert rows["x"]["groups"]["parent"] is None
    assert rows["y"]["groups"]["parent"] == "x"
    # The repair is not recorded as anybody's decision.
    anna.receive(final)
    before = copy.deepcopy(anna.state)
    anna.seal()
    assert anna.state == before


def test_a_removed_document_goes_with_the_codings_a_colleague_made_meanwhile():
    start = shared_start({"d1": document("Interview 1"), "c1": code("Trust")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    del anna.rows["d1"]
    ben.rows["k1"] = coding("d1", "c1")
    final = all_orders_agree([anna.published(), ben.published()])
    rows, _ = derive(final)
    assert "d1" not in rows and "k1" not in rows
    # Nothing of the document's text stays in what is shared.
    assert "hash-Interview 1" not in str(final["records"]["d1"])


def test_a_code_trashed_while_a_colleague_rewrote_its_definition_stays():
    start = shared_start({"c1": code("Trust", definition="short")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    anna.rows["c1"]["groups"]["trash"] = {"at": "2026-02-01", "batch": "b1"}
    ben.rows["c1"]["groups"]["definition"] = "A long and careful definition"
    final = all_orders_agree([anna.published(), ben.published()])
    rows, points = derive(final)
    assert rows["c1"]["groups"]["trash"] is None
    assert rows["c1"]["groups"]["definition"] == "A long and careful definition"
    assert [(p["uid"], p["group"]) for p in points] == [("c1", "removed")]


def test_a_code_trashed_knowingly_after_a_colleagues_change_goes_to_the_trash():
    start = shared_start({"c1": code("Trust")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    ben.rows["c1"]["groups"]["definition"] = "A definition"
    anna.receive(ben.published())
    anna.rows["b1"] = {"table": "batch", "groups": {"made": {"root": "c1", "at": "2026-02-01"}}}
    anna.rows["c1"]["groups"]["trash"] = {"at": "2026-02-01", "batch": "b1"}
    ben.receive(anna.published())
    assert ben.rows["c1"]["groups"]["trash"] == {"at": "2026-02-01", "batch": "b1"}
    assert ben.rows["c1"]["groups"]["definition"] == "A definition"  # still there to restore
    assert ben.points == []


def test_a_code_in_the_trash_comes_back_with_its_codings_when_a_colleague_used_it():
    start = shared_start(
        {"d1": document("I1"), "top": code("Top"), "c1": code("Trust", parent="top"),
         "k0": coding("d1", "c1")}
    )
    anna, ben = Desk("anna", start), Desk("ben", start)
    trash = {"at": "2026-02-01", "batch": "b1"}
    for uid in ("top", "c1", "k0"):
        anna.rows[uid]["groups"]["trash"] = trash
    ben.rows["k1"] = coding("d1", "c1", 30)
    final = all_orders_agree([anna.published(), ben.published()])
    rows, _ = derive(final)
    assert rows["c1"]["groups"]["trash"] is None
    assert rows["top"]["groups"]["trash"] is None  # the code above it as well
    assert rows["k0"]["groups"]["trash"] is None and rows["k1"]["groups"]["trash"] is None


def test_a_code_removed_for_good_comes_back_when_a_colleague_coded_with_it():
    start = shared_start({"d1": document("I1"), "c1": code("Trust", definition="kept text")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    del anna.rows["c1"]
    ben.rows["k1"] = coding("d1", "c1")
    final = all_orders_agree([anna.published(), ben.published()])
    rows, points = derive(final)
    assert rows["c1"]["groups"]["definition"] == "kept text"
    assert "k1" in rows
    assert ("c1", "removed") in [(p["uid"], p["group"]) for p in points]
    # "Keep it" closes the point for everyone.
    anna.receive(final)
    anna.forced.add(("c1", "removed"))
    ben.receive(final)
    ben.receive(anna.published())
    assert ben.points == [] and "c1" in ben.rows


def test_codings_follow_a_code_that_was_merged_into_another():
    start = shared_start({"d1": document("I1"), "a": code("Trust"), "b": code("Confidence")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    # Anna merges Trust into Confidence; sealing sees only that Trust is gone, so the merge
    # is told to the state by hand here, as the application will.
    del anna.rows["a"]
    anna.seal()
    entry = anna.state["records"]["a"]["groups"]["removed"][0]
    entry[2] = {"into": "b"}
    ben.rows["k1"] = coding("d1", "a")
    final = all_orders_agree([copy.deepcopy(anna.state), ben.published()])
    rows, _ = derive(final)
    assert "a" not in rows
    assert rows["k1"]["groups"]["code"] == "b"


def test_two_fields_with_one_name_stay_two():
    start = shared_start({})
    anna, ben = Desk("anna", start), Desk("ben", start)
    field = {"table": "field", "groups": {"definition": {"name": "Position", "kind": "number"},
                                           "order": 0, "made": {"created_at": "x"}}}
    anna.rows["f-a"] = copy.deepcopy(field)
    ben.rows["f-b"] = copy.deepcopy(field)
    rows, _ = derive(all_orders_agree([anna.published(), ben.published()]))
    assert sorted(rows[uid]["groups"]["definition"]["name"] for uid in ("f-a", "f-b")) == [
        "Position", "Position (2)"]


def test_a_version_already_contained_brings_nothing_new():
    start = shared_start({"c1": code("Trust")})
    anna = Desk("anna", start)
    anna.rows["c2"] = code("Doubt")
    newer = anna.published()
    assert contains(newer, start) and not contains(start, newer)
    assert combine(newer, start) == newer


# --- invented histories -----------------------------------------------------------------

def _random_edit(rng: random.Random, desk: Desk, serial: list[int]) -> None:
    rows = desk.rows
    by_table: dict[str, list[str]] = {}
    for uid, row in rows.items():
        by_table.setdefault(row["table"], []).append(uid)
    codes, docs = sorted(by_table.get("code", [])), sorted(by_table.get("document", []))
    codings, memos = sorted(by_table.get("coding", [])), sorted(by_table.get("memo", []))
    serial[0] += 1
    new = f"{desk.writer}-{serial[0]}"
    choice = rng.randrange(12)
    if choice == 0:
        rows[new] = code(new, parent=rng.choice(codes) if codes and rng.random() < 0.5 else None)
    elif choice == 1 and codes and docs:
        rows[new] = coding(rng.choice(docs), rng.choice(codes), rng.randrange(50))
    elif choice == 2:
        rows[new] = memo(new, "text")
    elif choice == 3 and memos:
        rows[rng.choice(memos)]["groups"]["content"] = f"text by {new}"
    elif choice == 4 and codes:
        rows[rng.choice(codes)]["groups"]["definition"] = f"definition by {new}"
    elif choice == 5 and len(codes) > 1:
        moved, target = rng.sample(codes, 2)
        # The application refuses a move under a code's own descendant.
        above, current = set(), target
        while current is not None and current not in above:
            above.add(current)
            current = rows[current]["groups"]["parent"] if current in rows else None
        if moved not in above:
            rows[moved]["groups"]["parent"] = target
    elif choice == 6 and codes:
        target = rng.choice(codes)
        trash = {"at": new, "batch": new}
        rows[target]["groups"]["trash"] = trash
        for uid in codings:
            if rows[uid]["groups"]["code"] == target and not rows[uid]["groups"]["trash"]:
                rows[uid]["groups"]["trash"] = trash
    elif choice == 7 and codes:
        target = rng.choice(codes)
        if rows[target]["groups"]["trash"]:
            batch = rows[target]["groups"]["trash"]["batch"]
            for uid in [target, *codings]:
                if (rows[uid]["groups"]["trash"] or {}).get("batch") == batch:
                    rows[uid]["groups"]["trash"] = None
    elif choice == 8 and docs and rng.random() < 0.4:
        gone = rng.choice(docs)
        del rows[gone]
        for uid in codings:
            if rows[uid]["groups"]["passage"]["document"] == gone:
                del rows[uid]
    elif choice == 9 and memos:
        del rows[rng.choice(memos)]
    elif choice == 10 and codings:
        rows[rng.choice(codings)]["groups"]["code"] = rng.choice(codes)
    elif choice == 11:
        rows[new] = document(new)


def _valid(rows: dict) -> None:
    for uid, row in rows.items():
        groups = row["groups"]
        if row["table"] == "coding":
            assert groups["code"] in rows and groups["passage"]["document"] in rows
            if not groups["trash"]:
                assert not rows[groups["code"]]["groups"]["trash"]
        if row["table"] == "code":
            seen, current = set(), uid
            while current is not None:
                assert current not in seen, "loop in the code tree"
                seen.add(current)
                current = rows[current]["groups"]["parent"]
                assert current is None or current in rows


def test_invented_histories_on_three_desks_settle_in_every_order():
    for seed in range(400):
        rng = random.Random(seed)
        start = shared_start({"d1": document("I1"), "c1": code("Trust"), "m1": memo("M")})
        desks = [Desk(name, start) for name in ("anna", "ben", "cara")]
        serial = [0]
        for _ in range(rng.randrange(5, 40)):
            desk = rng.choice(desks)
            if rng.random() < 0.3:
                other = rng.choice([d for d in desks if d is not desk])
                desk.receive(other.published())
                _valid(desk.rows)
            else:
                _random_edit(rng, desk, serial)
                if rng.random() < 0.5:
                    desk.seal()
        states = [desk.published() for desk in desks]
        final = all_orders_agree(states)
        rows, points = derive(final)
        _valid(rows)
        # Everyone receives everything: all hold the same, and nobody has more to write.
        for desk in desks:
            for state in states:
                desk.receive(state)
            assert desk.state == final, seed
            assert desk.rows == rows and desk.points == points
            before = copy.deepcopy(desk.state)
            desk.seal()
            assert desk.state == before, f"seed {seed}: a repair was recorded as an edit"


def test_a_code_kept_after_deletion_brings_back_what_was_deleted_with_it():
    # Ben deletes a code with the code below it and their codings (one batch); Anna, not
    # knowing, rewrites the definition of the upper code. It stays, and so does the rest:
    # nothing may end up neither in the project nor among the deleted codes.
    start = shared_start({
        "d1": document("Interview"), "c1": code("Trust"), "c2": code("Distrust", parent="c1"),
        "k1": coding("d1", "c1", 0), "k2": coding("d1", "c2", 20),
    })
    anna, ben = Desk("anna", start), Desk("ben", start)
    trash = {"at": "2026-12-14 10:00:00", "batch": "b1"}
    ben.rows["b1"] = {"table": "batch", "groups": {"made": {"root": "c1", "at": trash["at"]}}}
    for uid in ("c1", "c2", "k1", "k2"):
        ben.rows[uid]["groups"]["trash"] = dict(trash)
    anna.rows["c1"]["groups"]["definition"] = "Rewritten with care"
    final = all_orders_agree([anna.published(), ben.published()])
    rows, _ = derive(final)
    assert all(rows[uid]["groups"]["trash"] is None for uid in ("c1", "c2", "k1", "k2"))
    assert "b1" not in rows


def test_an_ordinary_edit_does_not_remove_a_version_nobody_looked_at():
    # Both rewrote a definition. Before Anna has opened "To look at", she fixes a typo in
    # the version on her screen. Ben's version must still be there to choose.
    start = shared_start({"c1": code("Trust", definition="first")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    anna.rows["c1"]["groups"]["definition"] = "Anna's definition"
    ben.rows["c1"]["groups"]["definition"] = "Ben's long and careful definition"
    anna.receive(ben.published())
    shown = anna.rows["c1"]["groups"]["definition"]
    other = ({"Anna's definition", "Ben's long and careful definition"} - {shown}).pop()
    anna.rows["c1"]["groups"]["definition"] = shown + ", typo fixed"
    ben.receive(anna.published())
    for desk in (anna, ben):
        assert desk.rows["c1"]["groups"]["definition"] == shown + ", typo fixed"
        assert {a["value"] for a in desk.points[0]["alternatives"]} == {
            shown + ", typo fixed", other}


def test_a_document_brought_back_while_a_third_person_deleted_it_too_is_whole():
    # Neon's case: Anna deletes a document, Ben brings it back, and Cara, who has not
    # seen that, deletes it as well. The document stays, with its name and text, and
    # nothing of the deletions shows up as a version to choose.
    start = shared_start({"d1": document("Interview")})
    anna, ben, cara = Desk("anna", start), Desk("ben", start), Desk("cara", start)
    whole = copy.deepcopy(ben.rows["d1"])
    del anna.rows["d1"]
    ben.receive(anna.published())
    cara.receive(anna.published())
    assert "d1" not in ben.rows
    ben.rows["d1"] = copy.deepcopy(whole)          # Bring back
    cara_alone = Desk("cara2", start)               # a computer that deletes without knowing
    del cara_alone.rows["d1"]
    final = all_orders_agree([anna.published(), ben.published(), cara_alone.published()])
    rows, points = derive(final)
    assert rows["d1"] == whole
    # It is listed once, as kept although removed, and not as versions to choose from.
    assert [(point["uid"], point["group"]) for point in points] == [("d1", "removed")]


def test_a_group_of_deleted_codes_whose_top_code_was_merged_away_comes_back():
    # Anna deletes Top with Child below it; Ben merges Top into Other at the same time.
    start = shared_start({"c1": code("Top"), "c2": code("Child", parent="c1"), "c3": code("Other")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    trash = {"at": "2026-12-14 10:00:00", "batch": "b1"}
    anna.rows["b1"] = {"table": "batch", "groups": {"made": {"root": "c1", "at": trash["at"]}}}
    anna.rows["c1"]["groups"]["trash"] = dict(trash)
    anna.rows["c2"]["groups"]["trash"] = dict(trash)
    del ben.rows["c1"]
    ben.merged = {"c1": "c3"}
    ben.rows["c2"]["groups"]["parent"] = "c3"
    final = all_orders_agree([anna.published(), ben.published()])
    rows, _ = derive(final)
    assert "c1" not in rows and "b1" not in rows
    assert rows["c2"]["groups"]["trash"] is None and rows["c2"]["groups"]["parent"] == "c3"


# --- sequences from the review of 2026-12-14 (second pass) ---------------------------------

def recording(name: str, transcript: str) -> dict:
    return {
        "table": "document",
        "groups": {"name": name, "source": {"type": "audio", "content": "audio-" + name},
                   "transcript": {"text": transcript}, "exclude_from_ai": False,
                   "made": {"created_at": "2026-01-01"}},
    }


def coding_on(doc: str, code_uid: str, of: str, run: str | None = None) -> dict:
    row = coding(doc, code_uid)
    row["groups"]["passage"].update(of=of, text="Alice", repair=None)
    row["groups"]["origin"]["run"] = run
    return row


def field(name: str) -> dict:
    return {"table": "field", "groups": {"definition": {"name": name, "kind": "text"},
                                         "order": 0, "made": {"created_at": "2026-01-01"}}}


def trash(desk: Desk, batch: str, root: str, members: list[str]) -> None:
    desk.rows[batch] = {"table": "batch", "groups": {"made": {"root": root}}}
    for uid in members:
        desk.rows[uid]["groups"]["trash"] = {"at": "2026-02-01", "batch": batch}


def settle(*desks: Desk) -> None:
    for _ in range(2):
        for desk in desks:
            for other in desks:
                if other is not desk:
                    desk.receive(other.published())
    for desk in desks[1:]:
        assert desk.state == desks[0].state


def test_an_edit_of_a_value_that_derive_repaired_leaves_no_point():
    start = shared_start({"c1": code("Trust"), "c2": code("Doubt"), "c3": code("Third"),
                          "f1": field("Actor")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    anna.rows["c1"]["groups"]["parent"] = "c2"
    ben.rows["c2"]["groups"]["parent"] = "c1"
    anna.rows["f2"] = field("Actor")
    settle(anna, ben)
    assert anna.rows["c1"]["groups"]["parent"] is None        # the loop, opened by derive
    assert anna.rows["f2"]["groups"]["definition"]["name"] == "Actor (2)"
    anna.rows["c1"]["groups"]["parent"] = "c3"
    anna.rows["f2"]["groups"]["definition"]["name"] = "Speaker"
    settle(anna, ben)
    assert ben.rows["c1"]["groups"]["parent"] == "c3"
    assert ben.rows["f2"]["groups"]["definition"]["name"] == "Speaker"
    assert ben.points == []


def test_a_coding_moved_by_a_merge_and_merged_on_leaves_no_point():
    start = shared_start({"d1": document("I1"), "c1": code("Trust"), "c2": code("Doubt"),
                          "c3": code("Final")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    ben.rows["k1"] = coding("d1", "c1")
    del anna.rows["c1"]
    anna.merged["c1"] = "c2"
    settle(anna, ben)
    assert ben.rows["k1"]["groups"]["code"] == "c2"
    ben.rows["k1"]["groups"]["code"] = "c3"       # Doubt merged into Final
    del ben.rows["c2"]
    ben.merged["c2"] = "c3"
    settle(anna, ben)
    assert anna.rows["k1"]["groups"]["code"] == "c3"
    assert anna.points == []


def test_a_code_both_deleted_and_one_restores_is_back_without_a_point():
    start = shared_start({"c1": code("Trust")})
    anna, ben = Desk("anna", start), Desk("ben", start)
    trash(anna, "b1", "c1", ["c1"])
    trash(ben, "b2", "c1", ["c1"])
    settle(anna, ben)
    assert anna.rows["c1"]["groups"]["trash"]
    ben.rows["c1"]["groups"]["trash"] = None
    for batch in [uid for uid, row in ben.rows.items() if row["table"] == "batch"]:
        del ben.rows[batch]
    settle(anna, ben)
    assert anna.rows["c1"]["groups"]["trash"] is None
    assert anna.points == []


def test_choosing_empty_for_a_variable_closes_the_point():
    start = shared_start({"d1": document("I1")})
    origin = Desk("origin", start)
    origin.rows["d1"]["groups"]["var:city"] = "Munich"
    start = origin.published()
    anna, ben = Desk("anna", start), Desk("ben", start)
    anna.rows["d1"]["groups"]["var:city"] = "Berlin"
    del ben.rows["d1"]["groups"]["var:city"]
    settle(anna, ben)
    assert [p["group"] for p in anna.points] == ["var:city"]
    # "(empty)" is what is shown (written by the writer that sorts last), so choosing it
    # changes nothing in the rows: the decision alone must close the point.
    assert "var:city" not in anna.rows["d1"]["groups"]
    anna.forced.add(("d1", "var:city"))
    settle(anna, ben)
    assert "var:city" not in ben.rows["d1"]["groups"]
    assert ben.points == [] and anna.points == []


def test_a_coding_field_removed_again_stays_removed():
    start = shared_start({"d1": document("I1"), "c1": code("Trust"), "f1": field("Actor")})
    origin = Desk("origin", start)
    origin.rows["k1"] = coding("d1", "c1")
    origin.rows["k1"]["groups"]["field:f1"] = "Old"
    start = origin.published()
    # Removed while a colleague changed an answer: the field comes back, to look at.
    anna, ben = Desk("anna", start), Desk("ben", start)
    ben.rows["k1"]["groups"]["field:f1"] = "New"
    del anna.rows["f1"]
    del anna.rows["k1"]["groups"]["field:f1"]
    settle(anna, ben)
    assert "f1" in anna.rows
    # Removed again, knowing of the answer: now it stays removed, for both.
    del anna.rows["f1"]
    anna.rows["k1"]["groups"].pop("field:f1", None)
    settle(anna, ben)
    anna.seal()
    assert "f1" not in anna.rows and "f1" not in ben.rows
    # The same when two answers to it were waiting in "To look at".
    cara, dan = Desk("cara", start), Desk("dan", start)
    cara.rows["k1"]["groups"]["field:f1"] = "Alice"
    dan.rows["k1"]["groups"]["field:f1"] = "Bob"
    settle(cara, dan)
    assert [p["group"] for p in cara.points] == ["field:f1"]
    del cara.rows["f1"]
    del cara.rows["k1"]["groups"]["field:f1"]
    settle(cara, dan)
    assert "f1" not in cara.rows and "f1" not in dan.rows and dan.points == []


def test_a_coding_back_from_a_deleted_group_waits_when_its_transcript_was_replaced():
    start = shared_start({"d1": recording("Audio 1", "T1"), "c1": code("Trust")})
    origin = Desk("origin", start)
    origin.rows["k1"] = coding_on("d1", "c1", "T1")
    start = origin.published()
    anna, ben = Desk("anna", start), Desk("ben", start)
    trash(anna, "b1", "c1", ["c1", "k1"])
    ben.rows["c1"]["groups"]["definition"] = "Reliance on others"
    ben.rows["d1"]["groups"]["transcript"] = {"text": "T2"}
    settle(anna, ben)
    assert anna.rows["c1"]["groups"]["trash"] is None          # kept: Ben worked on it
    assert anna.rows["k1"]["groups"]["trash"]                  # not active on the new text
    assert anna.rows["k1"]["groups"]["passage"]["repair"] == "text_changed"
    assert ("k1", "set_aside") in {(p["uid"], p["group"]) for p in anna.points}


def test_a_coding_back_from_a_deleted_group_keeps_the_code_it_was_merged_into():
    start = shared_start({"d1": document("I1"), "c1": code("Trust"), "c2": code("Doubt")})
    anna, ben, cara = Desk("anna", start), Desk("ben", start), Desk("cara", start)
    anna.rows["k1"] = coding("d1", "c1")
    anna.seal()
    trash(anna, "b1", "c1", ["c1", "k1"])
    del ben.rows["c1"]
    ben.merged["c1"] = "c2"
    trash(cara, "b2", "c2", ["c2"])
    settle(anna, ben, cara)
    assert "c1" not in anna.rows
    assert anna.rows["k1"]["groups"]["code"] == "c2"
    assert anna.rows["k1"]["groups"]["trash"] is None
    assert anna.rows["c2"]["groups"]["trash"] is None          # never an active coding on a deleted code


def test_a_coding_of_a_removed_run_neither_keeps_a_code_nor_waits_to_be_placed():
    run = {"table": "run", "groups": {"label": "Run 1", "provenance": {}, "trash": None}}
    start = shared_start({"d1": recording("Audio 1", "T1"), "c1": code("Trust"), "r1": run})
    anna, ben, cara = Desk("anna", start), Desk("ben", start), Desk("cara", start)
    trash(anna, "b1", "c1", ["c1"])
    ben.rows["k1"] = coding_on("d1", "c1", "T1", run="r1")
    cara.rows["r1"]["groups"]["trash"] = {"at": "2026-03-01"}
    cara.rows["d1"]["groups"]["transcript"] = {"text": "T2"}
    settle(anna, ben, cara)
    assert anna.rows["c1"]["groups"]["trash"]
    assert anna.rows["k1"]["groups"]["trash"]
    assert anna.points == []


# --- invented histories with everything the rules of `derive` depend on --------------------

def _tables(rows: dict) -> dict[str, list[str]]:
    by_table: dict[str, list[str]] = {}
    for uid, row in rows.items():
        by_table.setdefault(row["table"], []).append(uid)
    return {table: sorted(uids) for table, uids in by_table.items()}


# One thing a researcher (or the application for them) does, as the application does it.
def _rich_edit(rng: random.Random, desk: Desk, serial: list[int]) -> None:
    rows = desk.rows
    have = _tables(rows)
    codes = [u for u in have.get("code", []) if not rows[u]["groups"]["trash"]]
    codings = have.get("coding", [])
    active = [u for u in codings if not rows[u]["groups"]["trash"]]
    docs, fields, runs = have.get("document", []), have.get("field", []), have.get("run", [])
    serial[0] += 1
    new = f"{desk.writer}-{serial[0]}"
    choice = rng.randrange(16)
    if choice == 0:
        rows[new] = code(new, parent=rng.choice(codes) if codes and rng.random() < 0.5 else None)
    elif choice in (1, 2) and codes and docs:
        doc = rng.choice(docs)
        run = rng.choice(runs) if runs and rng.random() < 0.3 else None
        if run and rows[run]["groups"]["trash"]:
            run = None
        row = coding(doc, rng.choice(codes), rng.randrange(50))
        row["groups"]["passage"].update(
            of=coded_text_version(rows[doc]["groups"]), text="Alice", repair=None)
        row["groups"]["origin"]["run"] = run
        rows[new] = row
    elif choice == 3 and codes:
        rows[rng.choice(codes)]["groups"]["definition"] = f"definition by {new}"
    elif choice == 4 and codes:
        # Delete a code: it goes to the trash with the codes below it and their codings.
        target = rng.choice(codes)
        members, grew = {target}, True
        while grew:
            grew = False
            for uid in codes:
                if uid not in members and rows[uid]["groups"]["parent"] in members:
                    members.add(uid)
                    grew = True
        members |= {u for u in active if rows[u]["groups"]["code"] in members}
        rows[new] = {"table": "batch", "groups": {"made": {"root": target}}}
        for uid in members:
            rows[uid]["groups"]["trash"] = {"at": new, "batch": new}
    elif choice == 5 and have.get("batch"):
        batch = rng.choice(have["batch"])
        for uid, row in rows.items():
            if row["table"] in ("code", "coding") and (
                (row["groups"]["trash"] or {}).get("batch") == batch
            ):
                row["groups"]["trash"] = None
        del rows[batch]
        # As the application does: a restored code whose parent is still deleted moves
        # to the top level.
        for row in rows.values():
            if row["table"] == "code" and not row["groups"]["trash"] and (
                row["groups"]["parent"] in rows and rows[row["groups"]["parent"]]["groups"]["trash"]
            ):
                row["groups"]["parent"] = None
    elif choice == 6 and len(codes) > 1:
        source, target = rng.sample(codes, 2)
        above, current = set(), target
        while current is not None and current not in above:
            above.add(current)
            current = rows[current]["groups"]["parent"] if current in rows else None
        if source not in above:
            for uid, row in rows.items():
                if row["table"] == "coding" and row["groups"]["code"] == source:
                    row["groups"]["code"] = target
                if row["table"] == "code" and row["groups"]["parent"] == source:
                    row["groups"]["parent"] = target
            del rows[source]
            desk.merged[source] = target
    elif choice == 7 and docs:
        # A new transcript: the codings on the old one are deleted with it.
        doc = rng.choice(docs)
        if rows[doc]["groups"].get("source", {}).get("type") == "audio":
            rows[doc]["groups"]["transcript"] = {"text": f"text-{new}"}
            for uid in codings:
                if rows[uid]["groups"]["passage"]["document"] == doc:
                    del rows[uid]
    elif choice == 8:
        rows[new] = field(new)
    elif choice == 9 and fields and active:
        rows[rng.choice(active)]["groups"][f"field:{rng.choice(fields)}"] = f"answer {new}"
    elif choice == 10 and fields and rng.random() < 0.5:
        gone = rng.choice(fields)
        del rows[gone]
        for uid in codings:
            rows[uid]["groups"].pop(f"field:{gone}", None)
    elif choice == 11 and rng.random() < 0.5:
        rows[new] = {"table": "run", "groups": {"label": new, "provenance": {}, "trash": None}}
    elif choice == 12 and runs:
        run = rng.choice(runs)
        removed = not rows[run]["groups"]["trash"]
        rows[run]["groups"]["trash"] = {"at": new} if removed else None
        for uid in codings:
            groups = rows[uid]["groups"]
            if groups["origin"]["run"] != run:
                continue
            if removed and not groups["trash"]:
                groups["trash"] = {"at": new, "batch": None}
            elif not removed and groups["trash"] and groups["trash"].get("batch") is None:
                if not rows[groups["code"]]["groups"]["trash"] and (
                    groups["passage"].get("repair") != "text_changed"
                ):
                    groups["trash"] = None
    elif choice == 13 and docs and rng.random() < 0.3:
        gone = rng.choice(docs)
        del rows[gone]
        for uid in codings:
            if rows[uid]["groups"]["passage"]["document"] == gone:
                del rows[uid]
    elif choice == 14 and active:
        rows[rng.choice(active)]["groups"]["trash"] = {"at": new, "batch": None}
    elif choice == 15:
        rows[new] = recording(new, "T1") if rng.random() < 0.6 else document(new)


# What must hold for any rows that `derive` hands out.
def _sound(rows: dict) -> None:
    _valid(rows)
    names = [row["groups"]["definition"]["name"].casefold()
             for row in rows.values() if row["table"] == "field"]
    assert len(names) == len(set(names))
    for uid, row in rows.items():
        groups = row["groups"]
        batch = (groups.get("trash") or {}).get("batch") if row["table"] in (
            "code", "coding") else None
        if batch is not None:
            assert batch in rows, f"{uid} is in the trash with a group that is gone"
        if row["table"] == "batch":
            root = groups["made"]["root"]
            assert root in rows and (rows[root]["groups"]["trash"] or {}).get("batch") == uid
        if row["table"] != "coding":
            continue
        for name in groups:
            assert not name.startswith("field:") or name[6:] in rows
        if groups["trash"]:
            continue
        passage = groups["passage"]
        version = coded_text_version(rows[passage["document"]]["groups"])
        assert passage.get("of") is None or passage["of"] == version, f"{uid} on another text"
        run = groups["origin"]["run"]
        assert run is None or not rows[run]["groups"]["trash"], f"{uid} of a removed run"


# Decide every open point the way the interface would.
def _decide_all(desk: Desk) -> None:
    for point in list(desk.points):
        uid, name = point["uid"], point["group"]
        if uid not in desk.rows:
            continue
        if name == "removed":
            desk.forced |= {(uid, "removed"), (uid, "trash")}
        elif name == "set_aside":
            del desk.rows[uid]
        else:
            value = point["alternatives"][-1]["value"]
            if value is None and name.startswith(("var:", "field:")):
                desk.rows[uid]["groups"].pop(name, None)
            else:
                desk.rows[uid]["groups"][name] = copy.deepcopy(value)
            desk.forced.add((uid, name))
        desk.seal()


# Record a desk's own work and check that it brought nothing back: what was in the trash
# or removed before, and what the researcher did not restore, is still so afterwards.
# (The application changes deleted things too: a merge moves a deleted coding to the other
# code, a removed field takes its answers along. That must not look like someone still
# working with them.)
def _seal_keeping_deletions(desk: Desk) -> None:
    in_trash = {
        uid for uid, row in desk.rows.items()
        if row["groups"].get("trash") and (desk.view.get(uid) or {"groups": {}})["groups"].get(
            "trash")
    }
    # Removed, that is; not merely left out by a rule (a group of deleted codes whose
    # top code is in use counts again once nothing uses that code any more).
    gone = {
        uid for uid in set(desk.state["records"]) - set(desk.view) - set(desk.rows)
        if is_removed(desk.state, uid)
    }
    # A coding the researcher restores can hold an answer given without knowing that its
    # field was removed: that field then comes back, as the rule for fields says.
    if any(
        row["table"] == "coding" and not row["groups"]["trash"]
        and (desk.view.get(uid) or {"groups": {}})["groups"].get("trash")
        for uid, row in desk.rows.items()
    ):
        gone = {uid for uid in gone if desk.state["records"][uid]["table"] != "field"}
    desk.seal()
    for uid in in_trash:
        assert uid not in desk.rows or desk.rows[uid]["groups"]["trash"], (
            f"{uid} came out of the trash by itself")
    assert not gone & set(desk.rows), f"{sorted(gone & set(desk.rows))} came back by itself"


def test_invented_histories_with_trash_merges_transcripts_fields_and_runs():
    for seed in range(300):
        rng = random.Random(seed)
        start = shared_start({"d1": recording("A1", "T1"), "d2": document("I2"),
                              "c1": code("Trust"), "c2": code("Doubt"), "f1": field("Actor")})
        desks = [Desk(name, start) for name in ("anna", "ben", "cara")]
        serial = [0]
        for _ in range(rng.randrange(5, 45)):
            desk = rng.choice(desks)
            if rng.random() < 0.3:
                other = rng.choice([d for d in desks if d is not desk])
                desk.receive(other.published())
                _sound(desk.rows)
            else:
                _rich_edit(rng, desk, serial)
                if rng.random() < 0.5:
                    _seal_keeping_deletions(desk)
                    _sound(desk.rows)
        states = [desk.published() for desk in desks]
        final = all_orders_agree(states)
        rows, points = derive(final)
        _sound(rows)
        for desk in desks:
            for state in states:
                desk.receive(state)
            assert desk.state == final, seed
            assert desk.rows == rows and desk.points == points
            before = copy.deepcopy(desk.state)
            desk.seal()
            assert desk.state == before, f"seed {seed}: a repair was recorded as an edit"
        # Every open point can be closed, and closing them opens no endless row of others.
        for turn in range(12):
            if not any(desk.points for desk in desks):
                break
            _decide_all(desks[turn % 3])
            settle(*desks)
            for desk in desks:
                _sound(desk.rows)
        assert not any(desk.points for desk in desks), (seed, desks[0].points)
