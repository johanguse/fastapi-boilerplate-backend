"""Unit tests for Origin-based CSRF middleware."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.common.csrf import CSRFOriginMiddleware


def _build_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(CSRFOriginMiddleware)

    @app.get('/api/v1/items')
    def list_items():
        return {'ok': True}

    @app.post('/api/v1/items')
    def create_item():
        return {'created': True}

    @app.post('/api/v1/webhooks/stripe')
    def stripe_webhook():
        return {'received': True}

    return app


def test_get_requests_pass_without_origin():
    client = TestClient(_build_app())
    res = client.get('/api/v1/items', headers={'cookie': 'ba_session=abc'})
    assert res.status_code == 200


def test_cookie_post_without_origin_is_rejected():
    client = TestClient(_build_app())
    res = client.post('/api/v1/items', headers={'cookie': 'ba_session=abc'})
    assert res.status_code == 403


def test_cookie_post_with_untrusted_origin_is_rejected():
    client = TestClient(_build_app())
    res = client.post(
        '/api/v1/items',
        headers={
            'cookie': 'ba_session=abc',
            'origin': 'https://evil.example.com',
        },
    )
    assert res.status_code == 403


def test_cookie_post_with_trusted_frontend_origin_passes():
    client = TestClient(_build_app())
    res = client.post(
        '/api/v1/items',
        headers={
            'cookie': 'ba_session=abc',
            'origin': 'http://localhost:5173',
        },
    )
    assert res.status_code == 200


def test_bearer_token_post_is_exempt():
    client = TestClient(_build_app())
    res = client.post(
        '/api/v1/items',
        headers={
            'cookie': 'ba_session=abc',
            'authorization': 'Bearer test-token',
            'origin': 'https://evil.example.com',
        },
    )
    assert res.status_code == 200


def test_webhook_post_is_exempt():
    client = TestClient(_build_app())
    res = client.post(
        '/api/v1/webhooks/stripe',
        headers={'cookie': 'ba_session=abc'},
    )
    assert res.status_code == 200
