"""Origin/Referer check for state-changing requests.

Control Center and Server Node panels can run on the same host on
different ports. Browsers treat that as *same-site* (the registrable
domain matches), so a ``SameSite=Lax`` cookie set by one panel is still
sent on a form POST aimed at the other panel's port. A page served by
one component could therefore submit a form to the other component's
API on the admin's behalf, using the admin's own cookie.

This middleware closes that gap without a token: for any state-changing
request it requires that the request's own origin (``Origin`` header,
falling back to the origin parsed out of ``Referer``) matches the host
the request was sent to. A browser always sets one of these headers on
cross-origin and same-site XHR/form submissions; a request with neither
header (most non-browser clients, and legitimate same-origin navigation
in older browsers) is allowed through, since there is nothing to
contradict the ``Host`` header of a request issued from a browser.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import Request
from starlette.responses import PlainTextResponse

_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _origin_host(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if not parts.hostname:
        return None
    return f"{parts.hostname}:{parts.port}" if parts.port else parts.hostname


async def enforce_same_origin(request: Request, call_next):
    if request.method in _UNSAFE_METHODS:
        candidate = request.headers.get("origin") or request.headers.get("referer")
        candidate_host = _origin_host(candidate)
        if candidate_host is not None:
            request_host = _origin_host(f"//{request.headers.get('host', '')}")
            if request_host is None or candidate_host != request_host:
                return PlainTextResponse(
                    "Запрос отклонён: не совпадает источник (Origin/Referer) и адрес назначения.",
                    status_code=403,
                )
    return await call_next(request)
