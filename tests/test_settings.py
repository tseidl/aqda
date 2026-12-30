"""Settings that are checked or tidied when they are saved."""

import pytest
from fastapi import HTTPException

import aqda.db as db_module
from aqda.routers import settings


# The Ollama address is stored without a slash at the end (with one, every request went to
# "//api/…" and failed while the status still looked fine); empty means the local default;
# something that is not a web address is refused.
@pytest.mark.asyncio
async def test_ollama_address_is_tidied_and_checked(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "ollama")
    await db_module.init_db()

    async def save(value: str) -> str:
        await settings.update_settings([settings.SettingUpdate(key="ollama_url", value=value)])
        return await settings._get_ollama_url()

    assert await save(" http://localhost:11434/ ") == "http://localhost:11434"
    assert await save("http://192.168.1.20:11434//") == "http://192.168.1.20:11434"
    assert await save("") == "http://localhost:11434"
    for wrong in ("localhost:11434", "ftp://host", "http://host/path?query=1", "http://host/#part"):
        with pytest.raises(HTTPException) as refused:
            await save(wrong)
        assert refused.value.status_code == 422
    # An address stored by an older version with a slash at the end is read without it.
    db = await db_module.get_db()
    try:
        await db.execute("UPDATE setting SET value='http://localhost:11434/' WHERE key='ollama_url'")
        await db.commit()
    finally:
        await db.close()
    assert await settings._get_ollama_url() == "http://localhost:11434"


# The background of coded passages is one of two; anything else is refused and changes nothing.
@pytest.mark.asyncio
async def test_background_of_coded_passages_is_checked(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "background")
    await db_module.init_db()

    async def save(value: str) -> str:
        stored = await settings.update_settings(
            [settings.SettingUpdate(key="passage_background", value=value)]
        )
        return stored["passage_background"]

    assert await save("code") == "code"
    with pytest.raises(HTTPException) as refused:
        await save("rainbow")
    assert refused.value.status_code == 422
    assert (await settings.get_settings())["passage_background"] == "code"
    assert await save("grey") == "grey"
