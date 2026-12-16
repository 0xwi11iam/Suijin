"""console_api's domain modules, assembled.

console_api.py is the facade: the shared core, the module state and the
router. This package holds the domains MOVED out of it (one module per
domain, each reading the facade lazily via ``_facade``). The router is
assembled here from the facade's own and every domain's routes, so each
route keeps its exact path, response shape and handler.
"""

from __future__ import annotations

import importlib
import sys

from fastapi import APIRouter

#: every domain module, in assembly order (the facade's own routes come first)
DOMAINS = (
    "addressing",
    "agents_sessions",
    "attachments",
    "chat_runtime",
    "chat_tool",
    "console_misc2",
    "devconsole",
    "engagement_access",
    "events_ring",
    "findings",
    "intents",
    "knowledge",
    "metrics_health",
    "misc_routes",
    "models_providers",
    "scans",
    "search",
    "session_actions",
    "sessions_chat",
    "settings",
    "skills_plugins",
    "team",
    "tools_meta",
    "workflows",
)


def build_router(facade_router: APIRouter) -> APIRouter:
    """The one console router: the facade's routes plus every domain's.

    Called from the facade's last lines. A domain may already be in
    ``sys.modules`` from an early import (a route module loading while the
    facade is still half-built) whose ``router`` object did not exist yet;
    reloading it now, when the facade is complete, finishes it cleanly and
    gives the router it declares.
    """
    router = APIRouter()
    router.include_router(facade_router)
    for name in DOMAINS:
        full = f"suijin.server.web.console.{name}"
        module = sys.modules.get(full)
        if module is not None and not hasattr(module, "router"):
            module = importlib.reload(module)
        else:
            module = importlib.import_module(full)
        domain_router = getattr(module, "router", None)
        if domain_router is not None:
            router.include_router(domain_router)
    return router
