"""Runs the HTTP server and (optionally) the EPICS server in one asyncio event loop."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Optional

import uvicorn

log = logging.getLogger(__name__)


async def serve(
    app: Any = None,
    host: str = "127.0.0.1",
    port: int = 8000,
    *,
    epics_pvdb: Optional[dict] = None,
    epics_interfaces: Optional[list[str]] = None,
    background: Optional[list[Awaitable]] = None,
    log_level: str = "info",
) -> None:
    """Serve ``app`` with uvicorn until it stops (Ctrl-C / SIGTERM); run the extras alongside.

    ``app=None`` runs without HTTP (EPICS only). With neither, the function returns at once.
    """
    tasks: list[asyncio.Task] = []

    if epics_pvdb is not None:
        from caproto.asyncio.server import start_server

        async def run_epics() -> None:
            try:
                await start_server(epics_pvdb, interfaces=epics_interfaces)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("EPICS server stopped; REST and WebSocket keep running")

        tasks.append(asyncio.create_task(run_epics(), name="epics"))
    for coro in background or []:
        tasks.append(asyncio.create_task(coro))

    try:
        if app is not None:
            config = uvicorn.Config(app, host=host, port=port, log_level=log_level.lower())
            await uvicorn.Server(config).serve()
        elif tasks:
            await asyncio.gather(*tasks)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
