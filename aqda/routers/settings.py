"""Settings routes and Ollama model discovery / lifecycle."""

import asyncio
import importlib.util
import re
import shutil
import subprocess

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
import httpx

import aqda.db as db_module
from aqda import __version__
from aqda.db import get_db
from aqda.services.recordings import compression_available
from aqda.services.transcription import (
    COHERE_MODELS,
    SPEECH_MODELS,
    WHISPER_MODELS,
    cohere_model_file,
    speaker_labels_installed,
)

router = APIRouter()

ALLOWED_SETTINGS = {
    "ollama_url", "llm_model", "embedding_model", "chunk_size", "chunk_overlap",
    "filename_pattern", "filename_variables", "whisper_model", "color_scheme",
    "coder_name", "think_mode", "shared_update_backups", "chunk_mode", "passage_background",
}


class SettingUpdate(BaseModel):
    key: str
    value: str


# The address of Ollama as AQDA uses it: without spaces around it and without a slash at
# the end ("http://localhost:11434/" would make every request go to "//api/…", which Ollama
# answers with a redirect that is not followed). Empty means the usual local address.
def clean_ollama_url(value: str | None) -> str:
    return (value or "").strip().rstrip("/") or DEFAULT_OLLAMA_URL


DEFAULT_OLLAMA_URL = "http://localhost:11434"


def _validate_setting(key: str, value: str) -> str | None:
    """Return an error message if the setting value is invalid, else None."""
    if key == "ollama_url" and value.strip():
        address = value.strip()
        if not re.match(r"^https?://[^\s/?#]+(/[^\s?#]*)?$", address, re.IGNORECASE):
            return "The Ollama address must look like http://localhost:11434"
    if key == "filename_pattern" and value.strip():
        if len(value) > 500:
            return "Regex pattern too long (max 500 characters)"
        try:
            re.compile(value)
        except re.error as e:
            return f"Invalid regex: {e}"
    if key == "chunk_size":
        try:
            v = int(value)
            if v < 100 or v > 10000:
                return "Chunk size must be between 100 and 10000"
        except ValueError:
            return "Chunk size must be a number"
    if key == "chunk_overlap":
        try:
            v = int(value)
            if v < 0 or v > 500:
                return "Chunk overlap must be between 0 and 500"
        except ValueError:
            return "Chunk overlap must be a number"
    if key == "chunk_mode" and value not in {"fixed", "paragraph"}:
        return "Chunking must be 'fixed' or 'paragraph'"
    if key == "passage_background" and value not in {"grey", "code"}:
        return "The background of coded passages must be 'grey' or 'code'"
    if key == "whisper_model" and value not in SPEECH_MODELS:
        return "Transcription model must be one of: " + ", ".join(SPEECH_MODELS)
    if key == "shared_update_backups":
        try:
            v = int(value)
            if v < 1 or v > 100:
                return "Keep between 1 and 100 collaboration backups"
        except ValueError:
            return "Collaboration backups must be a number"
    return None


async def _get_ollama_url() -> str:
    db = await get_db()
    try:
        cursor = await db.execute("SELECT value FROM setting WHERE key='ollama_url'")
        row = await cursor.fetchone()
        return clean_ollama_url(row["value"] if row else None)
    finally:
        await db.close()


# The offered speech models that the installed transcription extension can run (an older one
# lacks the newest), or None when the extension is not installed or cannot be loaded (a
# broken or mismatched build). The library for Cohere's models is only looked for, because
# loading it takes a moment and starts the graphics chip.
def _usable_speech_models() -> list[str] | None:
    try:
        from faster_whisper.utils import available_models
    except Exception:
        return None
    known = set(available_models())
    if importlib.util.find_spec("transcribe_cpp"):
        known.update(COHERE_MODELS)
    return [name for name in SPEECH_MODELS if name in known]


# The offered speech models that are already on this computer (downloaded before), so the
# interface can say which ones work without an internet connection.
def _downloaded_speech_models() -> list[str]:
    folder = db_module.DATA_DIR / "models"
    found = [name for name in COHERE_MODELS if cohere_model_file(name, folder).exists()]
    try:
        from faster_whisper.utils import _MODELS
        from huggingface_hub import try_to_load_from_cache
    except Exception:
        return found
    for name in WHISPER_MODELS:
        repository = _MODELS.get(name)
        try:
            if repository and isinstance(try_to_load_from_cache(repository, "model.bin"), str):
                found.append(name)
        except Exception:
            continue
    return found


# Tells the Settings page whether transcription is installed and which models can be chosen.
@router.get("/speech-models")
async def speech_models():
    # Importing faster-whisper takes a moment the first time; keep it off the event loop.
    usable = await asyncio.to_thread(_usable_speech_models)
    return {
        "installed": usable is not None,
        "models": usable or [],
        "downloaded": await asyncio.to_thread(_downloaded_speech_models) if usable else [],
        # Speaker turns need one more library; older installations of the extension lack it.
        "speaker_labels": usable is not None
        and await asyncio.to_thread(speaker_labels_installed),
        # Making a recording smaller uses the audio library that comes with the extension.
        "compression": await asyncio.to_thread(compression_available),
    }


@router.get("")
async def get_settings():
    db = await get_db()
    try:
        cursor = await db.execute("SELECT key, value FROM setting")
        rows = await cursor.fetchall()
        return {r["key"]: r["value"] for r in rows}
    finally:
        await db.close()


@router.put("")
async def update_settings(items: list[SettingUpdate]):
    # Only accept known settings keys — ignores internal keys (e.g. schema_version)
    # that the frontend round-trips, so they can't be clobbered.
    items = [item for item in items if item.key in ALLOWED_SETTINGS]
    errors = {}
    for item in items:
        err = _validate_setting(item.key, item.value)
        if err:
            errors[item.key] = err
    if errors:
        raise HTTPException(422, detail=errors)

    db = await get_db()
    try:
        for item in items:
            value = item.value
            if item.key == "ollama_url":
                value = clean_ollama_url(value)
            elif item.key == "coder_name":
                # A space typed after the name would make another coder of the same person.
                value = value.strip()
            await db.execute(
                "INSERT OR REPLACE INTO setting (key, value) VALUES (?, ?)",
                (item.key, value),
            )
        await db.commit()
        cursor = await db.execute("SELECT key, value FROM setting")
        rows = await cursor.fetchall()
        return {r["key"]: r["value"] for r in rows}
    finally:
        await db.close()


@router.get("/data-dir")
async def get_data_dir():
    """Return the data folder and version of this AQDA (a second start asks for them too)."""
    folder = db_module.DATA_DIR.resolve()  # in full, also when it was given relative to some folder
    return {"path": str(folder), "db_file": str(folder / "aqda.db"), "version": __version__}


@router.get("/ollama/models")
async def list_ollama_models():
    """Discover available models from the local Ollama instance."""
    ollama_url = await _get_ollama_url()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{ollama_url}/api/tags")
            resp.raise_for_status()
            data = resp.json()
            models = [m["name"] for m in data.get("models", [])]
            return {"available": True, "models": models}
    except Exception:
        return {"available": False, "models": []}


@router.get("/ollama/status")
async def ollama_status():
    """Check if Ollama is running and reachable."""
    ollama_url = await _get_ollama_url()
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(ollama_url)
            return {"running": resp.status_code == 200}
    except Exception:
        return {"running": False}


@router.get("/ollama/loaded")
async def loaded_ollama_models():
    """The models Ollama has in memory, with the share of each that runs on the processor.

    A model that does not fit into graphics memory is split between graphics card and
    processor and answers many times more slowly; the AI panel warns about that.
    """
    ollama_url = await _get_ollama_url()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{ollama_url}/api/ps")
            resp.raise_for_status()
            models = resp.json().get("models", [])
    except Exception:
        return {"models": []}
    loaded = []
    for model in models:
        size = model.get("size") or 0
        in_graphics_memory = min(model.get("size_vram") or 0, size)
        loaded.append({
            "name": model.get("name", ""),
            "cpu_share": round(1 - in_graphics_memory / size, 2) if size else 0.0,
            "context_length": model.get("context_length"),
        })
    return {"models": loaded}


@router.post("/ollama/start")
async def start_ollama():
    """Attempt to start Ollama in the background."""
    ollama_path = shutil.which("ollama")
    if not ollama_path:
        raise HTTPException(404, "Ollama binary not found on PATH. Install from ollama.com/download")

    # Check if already running
    ollama_url = await _get_ollama_url()
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(ollama_url)
            if resp.status_code == 200:
                return {"started": False, "message": "Ollama is already running"}
    except Exception:
        pass

    try:
        subprocess.Popen(
            [ollama_path, "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {"started": True, "message": "Ollama started"}
    except Exception as e:
        raise HTTPException(500, f"Failed to start Ollama: {e}")
