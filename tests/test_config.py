import pytest

from app.core.config import Settings


def test_settings_parse_csv_string_lists() -> None:
    settings = Settings(
        cors_allowed_origins="https://dashboard.example.com, https://admin.example.com",
        allowed_hosts="dashboard.example.com,api.example.com",
    )

    assert settings.cors_allowed_origins == [
        "https://dashboard.example.com",
        "https://admin.example.com",
    ]
    assert settings.allowed_hosts == [
        "dashboard.example.com",
        "api.example.com",
    ]


def test_settings_keep_json_list_env_inputs(monkeypatch) -> None:
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", '["https://dashboard.example.com"]')
    monkeypatch.setenv("ALLOWED_HOSTS", '["dashboard.example.com", "api.example.com"]')
    settings = Settings(_env_file=None)

    assert settings.cors_allowed_origins == ["https://dashboard.example.com"]
    assert settings.allowed_hosts == ["dashboard.example.com", "api.example.com"]


def test_settings_parse_csv_env_inputs(monkeypatch) -> None:
    monkeypatch.setenv(
        "CORS_ALLOWED_ORIGINS",
        "https://dashboard.example.com, https://admin.example.com",
    )
    monkeypatch.setenv("ALLOWED_HOSTS", "dashboard.example.com,api.example.com")
    settings = Settings(_env_file=None)

    assert settings.cors_allowed_origins == [
        "https://dashboard.example.com",
        "https://admin.example.com",
    ]
    assert settings.allowed_hosts == [
        "dashboard.example.com",
        "api.example.com",
    ]


def test_settings_require_turnstile_keys_when_enabled() -> None:
    with pytest.raises(
        ValueError,
        match="TURNSTILE_ENABLED requires both TURNSTILE_SITE_KEY and TURNSTILE_SECRET_KEY",
    ):
        Settings(_env_file=None, turnstile_enabled=True, turnstile_site_key="site")
    settings = Settings(
        _env_file=None,
        turnstile_enabled=True,
        turnstile_site_key="site",
        turnstile_secret_key="secret",
    )
    assert settings.turnstile_enabled is True


def test_default_session_cookie_name_is_neutral() -> None:
    settings = Settings(_env_file=None)
    assert settings.auth_session_cookie_name == "admin_session"
