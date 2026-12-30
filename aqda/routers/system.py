"""Application lifecycle routes for the local AQDA server."""

import asyncio
import logging

from fastapi import APIRouter, Request

from aqda.services.shared_projects import (
    sync_all_shared_projects,
    unpublished_shared_projects,
)
from aqda.services.transcription import transcription_in_progress

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/shutdown")
async def shutdown_aqda(request: Request, stop_transcription: bool = False):
    """Sync shared projects, answer, then ask Uvicorn for a graceful lifespan shutdown.

    A running transcription ends with AQDA, and nothing of it is stored. So the answer is no
    until the researcher has agreed to that (``stop_transcription``).

    The final sync runs before the answer, so the closing page can say which shared
    projects, if any, did not reach their folder (folder unavailable, a recording still
    being transcribed, a model run in progress). They sync when AQDA runs again. If that
    cannot be found out, the page says so; AQDA closes in every case.
    """
    server = getattr(request.app.state, "uvicorn_server", None)
    if server is None:
        return {"closing": False, "message": "Shutdown is managed by the host process"}
    if transcription_in_progress() and not stop_transcription:
        return {
            "closing": False,
            "transcribing": True,
            "message": "A recording is still being transcribed. Stop that first, or wait for it.",
        }
    # Closing must not depend on the shared folder, nor on the question what reached it:
    # whatever goes wrong here, AQDA still closes, and the closing page says what is known.
    not_synced: list[str] = []
    sync_checked = True
    try:
        await sync_all_shared_projects(publish=True, force_publish=True)
    except Exception:
        logger.exception("Final sync before closing failed")
    try:
        not_synced = await unpublished_shared_projects()
    except Exception:
        logger.exception("Could not check the shared projects before closing")
        sync_checked = False
    asyncio.get_running_loop().call_later(0.25, setattr, server, "should_exit", True)
    return {
        "closing": True,
        "message": "AQDA is shutting down.",
        "not_synced": not_synced,
        # False if AQDA could not find out whether the shared projects reached their folders.
        "sync_checked": sync_checked,
    }
