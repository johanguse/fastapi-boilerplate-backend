import os
from functools import lru_cache
from typing import Any, Union

from dotenv import load_dotenv
from pydantic import PostgresDsn
from pydantic_settings import BaseSettings, SettingsConfigDict

load_dotenv()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file='.env',
        case_sensitive=True,
        extra='ignore',
    )
    PROJECT_NAME: str = os.getenv('PROJECT_NAME', 'FastAPI SaaS Boilerplate')
    PROJECT_VERSION: str = os.getenv('PROJECT_VERSION', '0.0.1')
    PROJECT_DESCRIPTION: str = os.getenv(
        'PROJECT_DESCRIPTION',
        'Boilerplate API for SaaS apps with auth, teams, projects, payments, logs, and uploads',
    )
    API_V1_STR: str = os.getenv('API_V1_STR', '/api/v1')

    DEFAULT_PAGE_SIZE: int = int(os.getenv('DEFAULT_PAGE_SIZE', '30'))

    SECRET_KEY: str = os.getenv('SECRET_KEY', 'change-me-secret-key')
    JWT_SECRET: str = os.getenv('JWT_SECRET', 'your-secret-key')
    JWT_LIFETIME_SECONDS: int = int(os.getenv('JWT_LIFETIME_SECONDS', '3600'))

    ALGORITHM: str = os.getenv('ALGORITHM', 'HS256')
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(
        os.getenv('ACCESS_TOKEN_EXPIRE_MINUTES', '30')
    )
    REFRESH_TOKEN_EXPIRE_MINUTES: int = int(
        os.getenv('REFRESH_TOKEN_EXPIRE_MINUTES', '10080')
    )

    FRONTEND_URL: str = os.getenv('FRONTEND_URL', 'http://localhost:5173')
    ALLOWED_ORIGINS: list[str] = [
        FRONTEND_URL,
        'http://localhost:5173',
        'http://127.0.0.1:5173',
        # Expo / React Native dev servers
        'http://localhost:8081',
        'http://127.0.0.1:8081',
        'http://localhost:19006',
        'http://localhost:19000',
    ]

    DATABASE_URL: Union[str, PostgresDsn] = os.getenv(
        'DATABASE_URL', 'postgresql://user:password@localhost/dbname'
    )

    # Better Auth (optional) JWT acceptance alongside FastAPI Users
    BETTER_AUTH_ENABLED: bool = bool(os.getenv('BETTER_AUTH_ENABLED', ''))
    BETTER_AUTH_ALGORITHM: str = os.getenv('BETTER_AUTH_ALGORITHM', 'RS256')
    BETTER_AUTH_JWKS_URL: str | None = os.getenv('BETTER_AUTH_JWKS_URL')
    BETTER_AUTH_SHARED_SECRET: str | None = os.getenv(
        'BETTER_AUTH_SHARED_SECRET'
    )
    BETTER_AUTH_ISSUER: str | None = os.getenv('BETTER_AUTH_ISSUER')
    BETTER_AUTH_AUDIENCE: str | None = os.getenv('BETTER_AUTH_AUDIENCE')
    BETTER_AUTH_EMAIL_CLAIM: str = os.getenv(
        'BETTER_AUTH_EMAIL_CLAIM', 'email'
    )
    BETTER_AUTH_SUB_IS_EMAIL: bool = (
        os.getenv('BETTER_AUTH_SUB_IS_EMAIL', 'false').lower() == 'true'
    )

    RESEND_API_KEY: str = os.getenv('RESEND_API_KEY', '')
    RESEND_FROM_EMAIL: str = os.getenv('RESEND_FROM_EMAIL', '')
    FROM_EMAIL: str = os.getenv(
        'FROM_EMAIL', os.getenv('RESEND_FROM_EMAIL', 'noreply@example.com')
    )

    R2_ENDPOINT_URL: str = os.getenv('R2_ENDPOINT_URL', '')
    R2_ACCESS_KEY_ID: str = os.getenv('R2_ACCESS_KEY_ID', '')
    R2_SECRET_ACCESS_KEY: str = os.getenv('R2_SECRET_ACCESS_KEY', '')
    R2_BUCKET_NAME: str = os.getenv('R2_BUCKET_NAME', '')

    # Stripe
    STRIPE_SECRET_KEY: str = ''
    STRIPE_WEBHOOK_SECRET: str = ''
    STRIPE_PUBLIC_KEY: str = ''
    STRIPE_PLANS: dict[str, Any] = {
        # Free
        'price_free': {
            'name': 'free',
            'price': 0,
            'interval': 'month',
            'max_projects': 1,
            'max_users': 1,
            'max_storage_gb': 1,
            'max_ai_credits_monthly': 10,
            'ai_features_enabled': ['documents'],
        },
        # Starter
        'price_1M': {
            'name': 'starter',
            'price': 990,
            'interval': 'month',
            'max_projects': 1,
            'max_users': 3,
            'max_storage_gb': 5,
            'max_ai_credits_monthly': 1000,
            'ai_features_enabled': ['documents', 'content'],
        },
        'price_1Y': {
            'name': 'starter',
            'price': 9900,
            'interval': 'year',
            'max_projects': 1,
            'max_users': 3,
            'max_storage_gb': 5,
            'max_ai_credits_monthly': 1000,
            'ai_features_enabled': ['documents', 'content'],
        },
        # Pro
        'price_2M': {
            'name': 'pro',
            'price': 2990,
            'interval': 'month',
            'max_projects': 5,
            'max_users': 10,
            'max_storage_gb': 20,
            'max_ai_credits_monthly': 5000,
            'ai_features_enabled': ['documents', 'content', 'analytics'],
        },
        'price_2Y': {
            'name': 'pro',
            'price': 29900,
            'interval': 'year',
            'max_projects': 5,
            'max_users': 10,
            'max_storage_gb': 20,
            'max_ai_credits_monthly': 5000,
            'ai_features_enabled': ['documents', 'content', 'analytics'],
        },
        # Business
        'price_3M': {
            'name': 'business',
            'price': 9990,
            'interval': 'month',
            'max_projects': 20,
            'max_users': 50,
            'max_storage_gb': 100,
            'max_ai_credits_monthly': 25000,
            'ai_features_enabled': ['documents', 'content', 'analytics'],
        },
        'price_3Y': {
            'name': 'business',
            'price': 99900,
            'interval': 'year',
            'max_projects': 20,
            'max_users': 50,
            'max_storage_gb': 100,
            'max_ai_credits_monthly': 25000,
            'ai_features_enabled': ['documents', 'content', 'analytics'],
        },
    }
    PAYMENT_SUCCESS_URL: str = 'https://yourapp.com/success'
    PAYMENT_CANCEL_URL: str = 'https://yourapp.com/cancel'

    # OAuth Providers
    GOOGLE_CLIENT_ID: str = os.getenv('GOOGLE_CLIENT_ID', '')
    GOOGLE_CLIENT_SECRET: str = os.getenv('GOOGLE_CLIENT_SECRET', '')

    GITHUB_CLIENT_ID: str = os.getenv('GITHUB_CLIENT_ID', '')
    GITHUB_CLIENT_SECRET: str = os.getenv('GITHUB_CLIENT_SECRET', '')

    MICROSOFT_CLIENT_ID: str = os.getenv('MICROSOFT_CLIENT_ID', '')
    MICROSOFT_CLIENT_SECRET: str = os.getenv('MICROSOFT_CLIENT_SECRET', '')

    APPLE_CLIENT_ID: str = os.getenv('APPLE_CLIENT_ID', '')
    APPLE_CLIENT_SECRET: str = os.getenv('APPLE_CLIENT_SECRET', '')
    APPLE_TEAM_ID: str = os.getenv('APPLE_TEAM_ID', '')
    APPLE_KEY_ID: str = os.getenv('APPLE_KEY_ID', '')
    APPLE_PRIVATE_KEY: str = os.getenv('APPLE_PRIVATE_KEY', '')

    # Uploads
    ALLOWED_FILE_TYPES: list[str] = [
        'text/plain',
        'application/pdf',
        'application/msword',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        'image/png',
        'image/jpeg',
    ]

    ALLOWED_IMAGE_TYPES: list[str] = [
        'image/jpeg',
        'image/jpg',
        'image/png',
        'image/webp',
    ]

    # AI Configuration
    OPENAI_API_KEY: str = os.getenv('OPENAI_API_KEY', '')
    ANTHROPIC_API_KEY: str = os.getenv('ANTHROPIC_API_KEY', '')
    OPENROUTER_API_KEY: str = os.getenv('OPENROUTER_API_KEY', '')
    AI_PROVIDER: str = os.getenv(
        'AI_PROVIDER', 'openai'
    )  # openai, anthropic, or openrouter
    AI_MODEL_TEXT: str = os.getenv('AI_MODEL_TEXT', 'gpt-4-turbo')
    AI_MODEL_EMBEDDINGS: str = os.getenv(
        'AI_MODEL_EMBEDDINGS', 'text-embedding-3-small'
    )
    AI_MAX_TOKENS: int = int(os.getenv('AI_MAX_TOKENS', '4096'))

    # Cloudflare Turnstile (optional; when both are set, auth endpoints enforce verification)
    TURNSTILE_SITE_KEY: str = os.getenv('TURNSTILE_SITE_KEY', '')
    TURNSTILE_SECRET_KEY: str = os.getenv('TURNSTILE_SECRET_KEY', '')

    # NFS-e Configuration (optional - only needed if you use an NFS-e provider)
    FISCAL_NACIONAL_API_KEY: str = os.getenv('FISCAL_NACIONAL_API_KEY', '')
    NFSE_API_BASE_URL: str = os.getenv('NFSE_API_BASE_URL', '')
    NFSE_ADMIN_EMAIL: str = os.getenv('NFSE_ADMIN_EMAIL', '')


settings = Settings()


@lru_cache()
def get_settings() -> Settings:
    """
    Cached settings instance to avoid re-creating the settings object.
    This provides significant performance improvement for dependency injection.
    """
    return Settings()
