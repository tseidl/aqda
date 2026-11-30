"""Where a new code lands among its siblings."""

import pytest

import aqda.db as db_module
from aqda.routers import codes, projects


async def names(project_id: int) -> list[str]:
    return [code["name"] for code in await codes.list_codes(project_id)]


# Codes nobody has put into an own order are listed by name, so a new one sorts in. Once
# siblings were dragged into an order, a new code goes to the end instead of into the middle.
@pytest.mark.asyncio
async def test_new_code_goes_to_the_end_of_an_own_order(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "order")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Order")))["id"]
    created = {}
    for name in ["Trust", "Emotions", "Actors"]:
        created[name] = (await codes.create_code(codes.CodeCreate(project_id=project, name=name)))["id"]
    assert await names(project) == ["Actors", "Emotions", "Trust"]

    # The researcher drags them into the order Trust, Emotions, Actors.
    for position, name in enumerate(["Trust", "Emotions", "Actors"]):
        await codes.update_code(created[name], codes.CodeUpdate(sort_order=position))
    new = await codes.create_code(codes.CodeCreate(project_id=project, name="Housing"))
    assert new["sort_order"] == 3
    assert await names(project) == ["Trust", "Emotions", "Actors", "Housing"]

    # Child codes of one parent have their own order; untouched, they stay sorted by name.
    for name in ["Zorn", "Anger"]:
        child = await codes.create_code(
            codes.CodeCreate(project_id=project, name=name, parent_id=created["Emotions"])
        )
        assert child["sort_order"] == 0


# A code made without a colour (the window for coding a passage does that) gets the next
# colour of the chosen colour scheme, not always the same one.
@pytest.mark.asyncio
async def test_a_code_without_a_colour_gets_the_next_of_the_scheme(tmp_path, use_data_dir):
    from aqda.routers import settings
    from aqda.services.coding_runs import CODE_COLOR_SCHEMES

    use_data_dir(tmp_path / "colours")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Colours")))["id"]
    await settings.update_settings(
        [settings.SettingUpdate(key="color_scheme", value="Color-blind safe")]
    )
    scheme = CODE_COLOR_SCHEMES["Color-blind safe"]
    made = [
        (await codes.create_code(codes.CodeCreate(project_id=project, name=name)))["color"]
        for name in ["One", "Two", "Three"]
    ]
    assert made == scheme[:3]
    chosen = await codes.create_code(
        codes.CodeCreate(project_id=project, name="Four", color="#123456")
    )
    assert chosen["color"] == "#123456"


# Dragging a code saves its new parent and the order of its new siblings as one change.
@pytest.mark.asyncio
async def test_codes_are_reordered_in_one_step(tmp_path, use_data_dir):
    from fastapi import HTTPException

    use_data_dir(tmp_path / "reorder")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Order")))["id"]
    ids = {}
    for name in ["A", "B", "C", "D"]:
        ids[name] = (await codes.create_code(codes.CodeCreate(project_id=project, name=name)))["id"]
    for name in ["C", "B"]:
        await codes.update_code(ids[name], codes.CodeUpdate(parent_id=ids["A"]))
    before = (await projects.get_project(project))["revision"]

    # D is dragged under A, between C and B.
    result = await codes.reorder_codes(codes.CodeOrder(
        project_id=project, parent_id=ids["A"], moved_id=ids["D"],
        ordered_ids=[ids["C"], ids["D"], ids["B"]],
    ))
    assert result == {"changed": True}
    listed = [(c["name"], c["parent_id"], c["sort_order"]) for c in await codes.list_codes(project)]
    assert listed == [("A", None, 0), ("C", ids["A"], 0), ("D", ids["A"], 1), ("B", ids["A"], 2)]
    assert (await projects.get_project(project))["revision"] == before + 1

    # The same order again changes nothing and does not count as a change.
    again = await codes.reorder_codes(codes.CodeOrder(
        project_id=project, parent_id=ids["A"], moved_id=ids["D"],
        ordered_ids=[ids["C"], ids["D"], ids["B"]],
    ))
    assert again == {"changed": False}
    assert (await projects.get_project(project))["revision"] == before + 1

    # A code cannot be put under one of its own child codes, and nothing is half saved.
    with pytest.raises(HTTPException):
        await codes.reorder_codes(codes.CodeOrder(
            project_id=project, parent_id=ids["C"], moved_id=ids["A"],
            ordered_ids=[ids["A"]],
        ))
    after = [(c["name"], c["parent_id"]) for c in await codes.list_codes(project)]
    assert after == [("A", None), ("C", ids["A"]), ("D", ids["A"]), ("B", ids["A"])]


# A code restored while its parent is still in the trash is shown at the top level, but it
# still belongs to that parent. Reordering the top level must leave that link alone, so the
# code returns under its parent when the parent is restored.
@pytest.mark.asyncio
async def test_reordering_keeps_the_link_to_a_parent_in_the_trash(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "orphan")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Order")))["id"]
    a = (await codes.create_code(codes.CodeCreate(project_id=project, name="A")))["id"]
    b = (await codes.create_code(codes.CodeCreate(project_id=project, name="B")))["id"]
    parent = (await codes.create_code(codes.CodeCreate(project_id=project, name="Parent")))["id"]
    child = (await codes.create_code(
        codes.CodeCreate(project_id=project, name="Child", parent_id=parent)
    ))["id"]
    await codes.delete_code(child)
    await codes.delete_code(parent)
    await codes.restore_code(child)

    # A is dragged below B; the child is listed among the top-level codes.
    await codes.reorder_codes(codes.CodeOrder(
        project_id=project, parent_id=None, moved_id=a, ordered_ids=[b, a, child],
    ))
    listed = {c["name"]: c for c in await codes.list_codes(project)}
    assert listed["Child"]["parent_id"] == parent
    assert [listed[n]["sort_order"] for n in ("B", "A", "Child")] == [0, 1, 2]


# A parent loop among codes (possible only in a damaged database) must not make deleting a
# code, or counting what a deletion takes along, run for ever.
@pytest.mark.asyncio
async def test_a_parent_loop_does_not_hang_deleting(tmp_path, use_data_dir):
    import asyncio

    use_data_dir(tmp_path / "loop")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Loop")))["id"]
    a = (await codes.create_code(codes.CodeCreate(project_id=project, name="A")))["id"]
    b = (await codes.create_code(codes.CodeCreate(project_id=project, name="B", parent_id=a)))["id"]
    db = await db_module.get_db()
    try:
        await db.execute("UPDATE code SET parent_id=? WHERE id=?", (b, a))  # A under B under A
        await db.commit()
    finally:
        await db.close()
    impact = await asyncio.wait_for(codes.code_delete_impact(a), timeout=5)
    assert impact["code_count"] == 2
    await asyncio.wait_for(codes.delete_code(a), timeout=5)
    assert await codes.list_codes(project) == []
