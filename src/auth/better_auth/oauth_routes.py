"""OAuth social login routes with signed CSRF state and safe redirects."""

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from typing import Any, Dict, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth.models import User
from src.auth.oauth_providers import oauth_providers
from src.auth.schemas import UserCreate
from src.auth.users import UserManager, get_user_manager
from src.common.config import settings
from src.common.security import get_current_active_user
from src.common.session import get_async_session

from .cookie_utils import set_auth_cookie
from .jwt_utils import create_better_auth_jwt

logger = logging.getLogger(__name__)
router = APIRouter()

OAUTH_STATE_TTL_SECONDS = 600


def safe_redirect_path(value: Optional[str], fallback: str = '/') -> str:
    """Allow only same-origin relative paths to prevent open redirects."""
    if not value:
        return fallback
    if not value.startswith('/') or value.startswith('//') or '\\' in value:
        return fallback
    return value


def _sign_state_payload(payload_b64: str) -> str:
    key = settings.SECRET_KEY.encode('utf-8')
    return hmac.new(
        key, payload_b64.encode('utf-8'), hashlib.sha256
    ).hexdigest()


def create_oauth_state(provider: str, redirect_url: Optional[str]) -> str:
    """Create a signed, time-limited OAuth CSRF state parameter."""
    payload = {
        'provider': provider,
        'redirect': safe_redirect_path(redirect_url, '/'),
        'nonce': secrets.token_urlsafe(16),
        'exp': int(time.time()) + OAUTH_STATE_TTL_SECONDS,
    }
    raw = json.dumps(payload, separators=(',', ':')).encode('utf-8')
    encoded = base64.urlsafe_b64encode(raw).decode('ascii')
    sig = _sign_state_payload(encoded)
    return f'{encoded}.{sig}'


def verify_oauth_state(
    state: Optional[str], expected_provider: str
) -> Optional[Dict[str, Any]]:
    """Verify HMAC signature, expiry, and provider of an OAuth state token."""
    if not state or '.' not in state:
        return None
    encoded, provided_sig = state.rsplit('.', 1)
    expected_sig = _sign_state_payload(encoded)
    if not hmac.compare_digest(provided_sig, expected_sig):
        return None
    try:
        payload = json.loads(
            base64.urlsafe_b64decode(encoded.encode('ascii')).decode('utf-8')
        )
    except Exception:
        return None
    if payload.get('provider') != expected_provider:
        return None
    if int(payload.get('exp', 0)) < int(time.time()):
        return None
    return payload


def _error_redirect(error_code: str) -> RedirectResponse:
    base = settings.FRONTEND_URL.rstrip('/')
    query = urlencode({'error': error_code})
    return RedirectResponse(url=f'{base}/sign-in?{query}', status_code=303)


def _get_configured_provider(provider: str):
    """Look up a configured OAuth provider synchronously."""
    oauth_provider = oauth_providers.providers.get(provider)
    if not oauth_provider:
        raise HTTPException(
            status_code=400,
            detail={
                'error': 'INVALID_PROVIDER',
                'message': f"OAuth provider '{provider}' is not configured",
            },
        )
    return oauth_provider


@router.get('/auth/oauth/{provider}/authorize')
async def oauth_authorize(
    provider: str, request: Request, redirect_url: Optional[str] = None
) -> Dict[str, str]:
    """Get OAuth authorization URL with signed CSRF state."""
    oauth_provider = _get_configured_provider(provider)
    state = create_oauth_state(provider, redirect_url)

    authorization_url = await oauth_provider.get_authorization_url(
        redirect_uri=f'{str(request.base_url)}api/v1/auth/oauth/{provider}/callback',
        scope=oauth_providers.get_scopes(provider),
        state=state,
    )

    return {'authorization_url': authorization_url}


async def _handle_existing_user(
    user: User, provider: str, user_info: Dict[str, Any], session: AsyncSession
) -> User:
    """Handle OAuth callback for existing user."""
    avatar = user_info.get('avatar_url') or user_info.get('picture')
    if user.oauth_provider and user.oauth_provider != provider:
        raise HTTPException(
            status_code=400,
            detail={
                'error': 'OAUTH_ACCOUNT_CONFLICT',
                'message': f'This email is already linked to {user.oauth_provider}. Please use {user.oauth_provider} to sign in or unlink that account first.',
            },
        )
    elif not user.oauth_provider:
        user.oauth_provider = provider
        user.oauth_provider_id = user_info['id']
        if avatar and not user.avatar_url:
            user.avatar_url = avatar
        if user_info.get('name') and not user.name:
            user.name = user_info['name']
        if user_info.get('email_verified') and not user.is_verified:
            user.is_verified = True
        await session.commit()
    else:
        user.oauth_provider_id = user_info['id']
        if avatar:
            user.avatar_url = avatar
        if user_info.get('name'):
            user.name = user_info['name']
        await session.commit()
    return user


async def _create_new_oauth_user(
    provider: str,
    user_info: Dict[str, Any],
    session: AsyncSession,
    user_manager: UserManager,
) -> User:
    """Create new user from OAuth provider."""
    user_create = UserCreate(
        email=user_info['email'],
        password=secrets.token_urlsafe(32),
        name=user_info.get('name', ''),
        is_verified=user_info.get('email_verified', True),
    )
    user = await user_manager.create(user_create, safe=False)

    user.oauth_provider = provider
    user.oauth_provider_id = user_info['id']
    avatar = user_info.get('avatar_url') or user_info.get('picture')
    if avatar:
        user.avatar_url = avatar
    await session.commit()
    return user


@router.get('/auth/oauth/{provider}/callback')
async def oauth_callback(
    provider: str,
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    session: AsyncSession = Depends(get_async_session),
    user_manager: UserManager = Depends(get_user_manager),
) -> RedirectResponse:
    """Handle OAuth callback with state verification and safe redirect."""
    if error:
        return _error_redirect('access_denied')

    oauth_provider = oauth_providers.providers.get(provider)
    if not oauth_provider:
        return _error_redirect('provider_unavailable')

    verified_state = verify_oauth_state(state, provider)
    if not verified_state or not code:
        return _error_redirect('invalid_state')

    try:
        token = await oauth_provider.get_access_token(
            code,
            redirect_uri=f'{str(request.base_url)}api/v1/auth/oauth/{provider}/callback',
        )
    except Exception as exc:
        logger.error('OAuth token exchange failed for %s: %s', provider, exc)
        return _error_redirect('exchange_failed')

    try:
        user_info = await oauth_providers.get_user_info(
            provider, token['access_token']
        )
    except Exception as exc:
        logger.error('OAuth profile fetch failed for %s: %s', provider, exc)
        return _error_redirect('profile_failed')

    if not user_info.get('email') or not user_info.get('email_verified'):
        return _error_redirect('email_not_verified')

    try:
        result = await session.execute(
            select(User).where(User.email == user_info['email'])  # type: ignore[arg-type]
        )
        user = result.scalar_one_or_none()

        if user:
            if not user.is_active:
                return _error_redirect('account_disabled')
            user = await _handle_existing_user(
                user, provider, user_info, session
            )
        else:
            user = await _create_new_oauth_user(
                provider, user_info, session, user_manager
            )

        access_token = create_better_auth_jwt(user)
        safe_path = safe_redirect_path(verified_state.get('redirect'), '/')
        destination = f'{settings.FRONTEND_URL.rstrip("/")}{safe_path}'

        response = RedirectResponse(url=destination, status_code=303)
        set_auth_cookie(response, key='ba_session', value=access_token)
        set_auth_cookie(response, key='access_token', value=access_token)
        return response

    except HTTPException:
        return _error_redirect('server_error')
    except Exception as exc:
        logger.error('OAuth callback failed for %s: %s', provider, exc)
        return _error_redirect('server_error')


@router.post('/auth/oauth/{provider}/link')
async def link_oauth_account(
    provider: str,
    request: Request,
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, str]:
    """Link OAuth account to existing user account."""
    oauth_provider = _get_configured_provider(provider)
    state = create_oauth_state(provider, '/settings/security')

    authorization_url = await oauth_provider.get_authorization_url(
        redirect_uri=f'{str(request.base_url)}api/v1/auth/oauth/{provider}/link-callback',
        scope=oauth_providers.get_scopes(provider),
        state=state,
    )

    return {'authorization_url': authorization_url}


@router.get('/auth/oauth/{provider}/link-callback')
async def oauth_link_callback(
    provider: str,
    request: Request,
    code: str,
    state: Optional[str] = None,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_async_session),
) -> RedirectResponse:
    """Handle OAuth link callback."""
    oauth_provider = _get_configured_provider(provider)
    if not verify_oauth_state(state, provider):
        raise HTTPException(
            status_code=400,
            detail={
                'error': 'INVALID_STATE',
                'message': 'Invalid or expired OAuth state parameter',
            },
        )

    try:
        token = await oauth_provider.get_access_token(
            code,
            redirect_uri=f'{str(request.base_url)}api/v1/auth/oauth/{provider}/link-callback',
        )

        user_info = await oauth_providers.get_user_info(
            provider, token['access_token']
        )

        result = await session.execute(
            select(User).where(
                User.oauth_provider == provider,  # type: ignore[arg-type]
                User.oauth_provider_id == user_info['id'],  # type: ignore[arg-type]
            )
        )
        existing_user = result.scalar_one_or_none()

        if existing_user and existing_user.id != current_user.id:
            raise HTTPException(
                status_code=400,
                detail={
                    'error': 'OAUTH_ACCOUNT_LINKED',
                    'message': 'This OAuth account is already linked to another user',
                },
            )

        current_user.oauth_provider = provider
        current_user.oauth_provider_id = user_info['id']
        avatar = user_info.get('avatar_url') or user_info.get('picture')
        if avatar and not current_user.avatar_url:
            current_user.avatar_url = avatar

        await session.commit()

        return RedirectResponse(
            url=f'{settings.FRONTEND_URL.rstrip("/")}/settings/security',
            status_code=303,
        )

    except HTTPException:
        raise
    except Exception as exc:
        logger.error('OAuth link failed for %s: %s', provider, exc)
        raise HTTPException(
            status_code=400,
            detail={
                'error': 'OAUTH_LINK_FAILED',
                'message': f'OAuth account linking failed: {str(exc)}',
            },
        )


@router.post('/auth/oauth/{provider}/unlink')
async def unlink_oauth_account(
    provider: str,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_async_session),
) -> Dict[str, Any]:
    """Unlink OAuth account from user."""
    if (
        not hasattr(current_user, 'hashed_password')
        or not current_user.hashed_password
    ) and current_user.oauth_provider == provider:
        raise HTTPException(
            status_code=400,
            detail={
                'error': 'CANNOT_UNLINK_ONLY_AUTH',
                'message': 'Cannot unlink the only authentication method. Set a password first.',
            },
        )

    if current_user.oauth_provider == provider:
        current_user.oauth_provider = None
        current_user.oauth_provider_id = None
        await session.commit()

        return {
            'success': True,
            'message': f'{provider.title()} account unlinked successfully',
        }
    else:
        raise HTTPException(
            status_code=400,
            detail={
                'error': 'OAUTH_NOT_LINKED',
                'message': f'No {provider.title()} account is linked to this user',
            },
        )


@router.get('/auth/oauth/connected')
async def get_connected_oauth_accounts(
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Return OAuth accounts linked to the current user."""
    connected = []
    if current_user.oauth_provider:
        connected.append({
            'provider': current_user.oauth_provider,
            'connected': True,
        })
    return {
        'connected': connected,
        'has_password': bool(current_user.hashed_password),
    }


def _provider_flags() -> list[dict[str, Any]]:
    return [
        {
            'id': 'google',
            'name': 'Google',
            'enabled': bool(
                settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET
            ),
        },
        {
            'id': 'github',
            'name': 'GitHub',
            'enabled': bool(
                settings.GITHUB_CLIENT_ID and settings.GITHUB_CLIENT_SECRET
            ),
        },
        {
            'id': 'microsoft',
            'name': 'Microsoft',
            'enabled': bool(
                settings.MICROSOFT_CLIENT_ID
                and settings.MICROSOFT_CLIENT_SECRET
            ),
        },
        {
            'id': 'apple',
            'name': 'Apple',
            'enabled': bool(
                settings.APPLE_CLIENT_ID and settings.APPLE_CLIENT_SECRET
            ),
        },
    ]


@router.get('/auth/oauth/providers')
async def get_oauth_providers() -> Dict[str, Any]:
    """Get list of available OAuth providers with enabled flags."""
    return {'providers': _provider_flags()}


@router.get('/auth/social-providers')
async def get_social_providers() -> Dict[str, list[str]]:
    """Return configured social provider IDs for the login UI."""
    return {
        'providers': [p['id'] for p in _provider_flags() if p['enabled']]
    }
