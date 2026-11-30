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
