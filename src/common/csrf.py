"""Origin-based CSRF protection middleware for cookie-authenticated mutations."""

import re
from urllib.parse import urlparse

from fastapi.responses import ORJSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from src.common.config import settings

UNSAFE_METHODS = frozenset({'POST', 'PUT', 'PATCH', 'DELETE'})
SESSION_COOKIE_RE = re.compile(r'(?:^|;\s*)(?:ba_session|access_token)=')
EXEMPT_PATH_PREFIXES = (
    '/api/v1/webhooks/',
    '/api/v1/payments/stripe-webhook',
)


def _extract_origin(url: str) -> str | None:
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return None
    return f'{parsed.scheme}://{parsed.netloc}'


def get_trusted_origins(request: Request) -> set[str]:
    """Build the set of trusted browser origins for CSRF verification."""
    origins: set[str] = set()
    for candidate in [settings.FRONTEND_URL, *settings.ALLOWED_ORIGINS]:
        origin = _extract_origin(candidate)
        if origin:
            origins.add(origin)

    own_origin = _extract_origin(str(request.url))
    if own_origin:
        origins.add(own_origin)

    return origins


class CSRFOriginMiddleware(BaseHTTPMiddleware):
    """Enforce Origin verification on cookie-authenticated unsafe requests.

    Bearer and API-key clients are not vulnerable to browser CSRF and are
    exempt. Webhook endpoints authenticate via cryptographic signatures and
    are also exempt.
    """

    async def dispatch(self, request: Request, call_next) -> Response:
        if request.method.upper() not in UNSAFE_METHODS:
            return await call_next(request)

        path = request.url.path
        if any(path.startswith(prefix) for prefix in EXEMPT_PATH_PREFIXES):
            return await call_next(request)

        if request.headers.get('authorization') or request.headers.get(
            'x-api-key'
        ):
            return await call_next(request)

        cookie_header = request.headers.get('cookie', '')
        if not SESSION_COOKIE_RE.search(cookie_header):
            return await call_next(request)

        trusted_origins = get_trusted_origins(request)
        if not trusted_origins:
            return ORJSONResponse(
                {'detail': 'Server origin configuration is invalid'},
                status_code=500,
            )

        origin = request.headers.get('origin')
        if not origin or origin not in trusted_origins:
            return ORJSONResponse(
                {'detail': 'Invalid request origin'},
                status_code=403,
            )

        return await call_next(request)
