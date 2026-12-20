from typing import Literal

from pydantic import BaseModel, Field

AuthMethod = Literal["session", "basic", "api_key"]


class AuthLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=512)
    turnstile_token: str | None = Field(default=None, max_length=2048)


class AuthSetupRequest(BaseModel):
    setup_token: str = Field(min_length=1, max_length=256)
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=8, max_length=512)
    turnstile_token: str | None = Field(default=None, max_length=2048)


class AuthSession(BaseModel):
    username: str
    created_at: str
    expires_at: str


class AuthStatusResponse(BaseModel):
    """Public authentication status returned to the neutral login page / SPA."""

    authenticated: bool = False
    username: str | None = None
    expires_at: str | None = None
    auth_method: AuthMethod | None = None
    setup_required: bool = False
    turnstile_enabled: bool = False
    turnstile_site_key: str | None = None


class RuntimeAuthConfig(BaseModel):
    """Admin auth configuration persisted from the dashboard (hashed password)."""

    enabled: bool = True
    username: str
    password_hash: str
    updated_at: str


SecuritySource = Literal["runtime", "env", "none"]


class SecuritySettingsResponse(BaseModel):
    username: str | None = None
    auth_source: SecuritySource = "none"
    configured: bool = False
    turnstile_enabled: bool = False


class SecuritySettingsUpdate(BaseModel):
    # Changing credentials always requires the current password.
    current_password: str = Field(min_length=1, max_length=512)
    username: str | None = Field(default=None, min_length=1, max_length=128)
    password: str | None = Field(default=None, min_length=8, max_length=512)
