"""Cloudflare Turnstile verification dependency and public config endpoint."""

import logging
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, HTTPException, Request

from src.common.config import settings

logger = logging.getLogger(__name__)

VERIFY_URL = 'https://challenges.cloudflare.com/turnstile/v0/siteverify'
UNAVAILABLE_ERROR_CODES = frozenset({
    'invalid-input-secret',
    'missing-input-secret',
    'internal-error',
})

router = APIRouter(prefix='/auth', tags=['auth'])


@router.get('/turnstile')
async def get_turnstile_config() -> dict[str, str | None]:
    """Return the public Turnstile site key when fully configured."""
    site_key = settings.TURNSTILE_SITE_KEY.strip()
    secret = settings.TURNSTILE_SECRET_KEY.strip()
    if site_key and secret:
        return {'siteKey': site_key}
    return {'siteKey': None}


def _raise_unavailable() -> None:
    raise HTTPException(
        status_code=503,
        detail={
            'error': 'TURNSTILE_UNAVAILABLE',
            'message': 'Security verification is unavailable. Please try again shortly.',
        },
    )


def _raise_rejected() -> None:
    raise HTTPException(
        status_code=400,
        detail={
            'error': 'TURNSTILE_FAILED',
            'message': 'Security verification failed. Please try again.',
        },
    )


async def require_auth_turnstile(request: Request) -> None:
    """Validate Cloudflare Turnstile `x-captcha-response` when configured.

    - If neither site key nor secret is set, passes through as a no-op so
      local development and tests work out of the box.
    - If only one of the pair is configured, fails closed with 503.
    - Otherwise verifies the token against Cloudflare `siteverify`, checking
      `success`, `hostname` (matching `FRONTEND_URL`), and `action == 'auth'`.
    """
    site_key = settings.TURNSTILE_SITE_KEY.strip()
    secret = settings.TURNSTILE_SECRET_KEY.strip()

    if not site_key and not secret:
        return

    if not site_key or not secret:
        _raise_unavailable()

    token = (request.headers.get('x-captcha-response') or '').strip()
    if not token or len(token) > 2048:
        _raise_rejected()

    payload: dict[str, str] = {'secret': secret, 'response': token}
    remote_ip = request.headers.get('cf-connecting-ip')
    if remote_ip:
        payload['remoteip'] = remote_ip

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(VERIFY_URL, json=payload)
        if response.status_code != 200:
            _raise_unavailable()
        result = response.json()
    except HTTPException:
        raise
    except Exception as exc:
        logger.error('[auth] Turnstile verification unavailable: %s', exc)
        _raise_unavailable()

    error_codes = result.get('error-codes') or []
    if not result.get('success') and any(
        code in UNAVAILABLE_ERROR_CODES for code in error_codes
    ):
        _raise_unavailable()

    expected_hostname = urlparse(settings.FRONTEND_URL).hostname
    if (
        result.get('success') is not True
        or result.get('hostname') != expected_hostname
        or result.get('action') != 'auth'
    ):
        _raise_rejected()
