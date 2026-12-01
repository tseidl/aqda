"""Application lifecycle routes for the local AQDA server."""

import asyncio
import logging

from fastapi import APIRouter, Request

from aqda.services.shared_projects import (
    sync_all_shared_projects,
    unpublished_shared_projects,
)

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/shutdown")
async def shutdown_aqda(request: Request):
    """Sync shared projects, answer, then ask Uvicorn for a graceful lifespan shutdown.

    The final sync runs before the answer, so the closing page can say which shared
    projects, if any, did not reach their folder (folder unavailable, a recording still
    being transcribed, a model run in progress). They sync when AQDA runs again.
    """
    server = getattr(request.app.state, "uvicorn_server", None)
    if server is None:
        return {"closing": False, "message": "Shutdown is managed by the host process"}
    try:
        await sync_all_shared_projects(publish=True, force_publish=True)
    except Exception:
        # Closing must not depend on the shared folder; the list below says what is left.
        logger.exception("Final sync before closing failed")
    not_synced = await unpublished_shared_projects()
    asyncio.get_running_loop().call_later(0.25, setattr, server, "should_exit", True)
    return {
        "closing": True,
        "message": "AQDA is shutting down.",
        "not_synced": not_synced,
    }
