"""Unit tests for Cloudflare Turnstile dependency and OAuth state helpers."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from src.auth.better_auth.oauth_routes import (
    create_oauth_state,
    safe_redirect_path,
    verify_oauth_state,
)
from src.auth.turnstile import require_auth_turnstile
from src.auth.turnstile import router as turnstile_router
from src.common.config import settings


def _build_app() -> FastAPI:
    app = FastAPI()
    app.include_router(turnstile_router, prefix='/api/v1')

    @app.post(
        '/api/v1/protected',
        dependencies=[Depends(require_auth_turnstile)],
    )
    def protected():
        return {'ok': True}

    return app


def test_turnstile_passes_through_when_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, 'TURNSTILE_SITE_KEY', '')
    monkeypatch.setattr(settings, 'TURNSTILE_SECRET_KEY', '')
    client = TestClient(_build_app())

    cfg = client.get('/api/v1/auth/turnstile')
    assert cfg.status_code == 200
    assert cfg.json() == {'siteKey': None}

    res = client.post('/api/v1/protected')
    assert res.status_code == 200


def test_turnstile_fails_closed_on_partial_config(monkeypatch):
    monkeypatch.setattr(settings, 'TURNSTILE_SITE_KEY', 'site-key-only')
    monkeypatch.setattr(settings, 'TURNSTILE_SECRET_KEY', '')
    client = TestClient(_build_app())

    res = client.post('/api/v1/protected')
    assert res.status_code == 503
    assert res.json()['detail']['error'] == 'TURNSTILE_UNAVAILABLE'


def test_turnstile_rejects_missing_token_when_configured(monkeypatch):
    monkeypatch.setattr(settings, 'TURNSTILE_SITE_KEY', 'site-key')
    monkeypatch.setattr(settings, 'TURNSTILE_SECRET_KEY', 'secret-key')
    client = TestClient(_build_app())

    cfg = client.get('/api/v1/auth/turnstile')
    assert cfg.json() == {'siteKey': 'site-key'}

    res = client.post('/api/v1/protected')
    assert res.status_code == 400
    assert res.json()['detail']['error'] == 'TURNSTILE_FAILED'


def test_turnstile_accepts_valid_siteverify_response(monkeypatch):
    monkeypatch.setattr(settings, 'TURNSTILE_SITE_KEY', 'site-key')
    monkeypatch.setattr(settings, 'TURNSTILE_SECRET_KEY', 'secret-key')
    monkeypatch.setattr(settings, 'FRONTEND_URL', 'https://app.example.com')

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        'success': True,
        'hostname': 'app.example.com',
        'action': 'auth',
    }
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.post.return_value = mock_response

    with patch('src.auth.turnstile.httpx.AsyncClient', return_value=mock_client):
        client = TestClient(_build_app())
        res = client.post(
            '/api/v1/protected',
            headers={'x-captcha-response': 'valid-token'},
        )
        assert res.status_code == 200


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        ('/dashboard', '/dashboard'),
        ('/settings/billing?plan=pro', '/settings/billing?plan=pro'),
        ('https://evil.com', '/'),
        ('//evil.com/path', '/'),
        ('/\\evil.com', '/'),
        ('', '/'),
        (None, '/'),
    ],
)
def test_safe_redirect_path(raw, expected):
    assert safe_redirect_path(raw) == expected


def test_oauth_state_sign_and_verify():
    state = create_oauth_state('google', '/settings/billing?plan=pro')
    payload = verify_oauth_state(state, 'google')
    assert payload is not None
    assert payload['redirect'] == '/settings/billing?plan=pro'
    assert verify_oauth_state(state, 'github') is None
    assert verify_oauth_state(f'{state}tampered', 'google') is None
