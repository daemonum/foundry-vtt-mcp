"""Bounded dependency health and aggregate metrics without campaign content."""

import asyncio
from collections import Counter, deque
from time import monotonic
from typing import Any

import psycopg
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from foundry_mcp import __version__
from foundry_mcp.config import Settings
from foundry_mcp.gameplay import verify_world
from foundry_mcp.relay import RelayClient, RelayError
from foundry_mcp.workflow_store import WorkflowStore

COUNTERS: Counter[str] = Counter()
STARTED = monotonic()


class RequestBudget:
    """One authenticated service-wide sliding window; no caller-address storage."""

    def __init__(self, app: ASGIApp, limit: int):
        self.app, self.limit = app, limit
        self.arrivals: deque[float] = deque()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in ("/healthz", "/readyz"):
            await self.app(scope, receive, send)
            return
        now = monotonic()
        while self.arrivals and self.arrivals[0] <= now - 60:
            self.arrivals.popleft()
        if len(self.arrivals) >= self.limit:
            COUNTERS["rate_limited"] += 1
            await JSONResponse(
                {"error": "Request limit reached"},
                status_code=429,
                headers={"Retry-After": "60"},
            )(scope, receive, send)
            return
        self.arrivals.append(now)
        COUNTERS["requests"] += 1
        await self.app(scope, receive, send)


async def health(settings: Settings, client_id: str) -> dict[str, Any]:
    value: dict[str, Any] = {
        "version": __version__,
        "ready": False,
        "relay": False,
        "compatible_world": False,
        "ledger": False,
        "uptime_seconds": int(monotonic() - STARTED),
        "requests": dict(COUNTERS),
    }
    relay = RelayClient(settings)
    try:
        async with asyncio.timeout(5):
            sessions = await relay.list_connected_sessions()
            value["relay"] = True
            if any(s.client_id == client_id and s.is_online for s in sessions):
                await verify_world(relay, settings, client_id)
                value["compatible_world"] = True
    except (TimeoutError, ValueError, RelayError):
        pass
    try:
        if settings.foundry_workflow_database_url:
            ledger = WorkflowStore(
                settings.foundry_workflow_database_url.get_secret_value()
            )
            value["ledger"] = ledger.ready()
            value["operations"] = ledger.counts()
    except (ValueError, OSError, psycopg.Error):
        pass
    value["ready"] = all(value[k] for k in ("relay", "compatible_world", "ledger"))
    return value
