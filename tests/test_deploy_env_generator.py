"""Offline tests for scripts/amra_deploy_env.py (Oracle/sslip.io env generator)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import amra_deploy_env as gen  # noqa: E402


def test_normalize_site_converts_ipv4_to_sslip():
    assert gen.normalize_site("203.0.113.10") == "203-0-113-10.sslip.io"
    assert gen.normalize_site("https://203.0.113.10/") == "203-0-113-10.sslip.io"
    assert gen.normalize_site("203-0-113-10.sslip.io") == "203-0-113-10.sslip.io"
    assert gen.normalize_site("APP.Example.com.") == "app.example.com"
    assert gen.normalize_site("localhost") == "localhost"


@pytest.mark.parametrize(
    "bad_site",
    [
        "",
        "   ",
        "hello world",
        "203.0.113.10; rm -rf /",
        "user@example.com",
        "http://example.com/path?x=1",
        "singlelabel",
        "-bad.example.com",
        "bad_label.example.com",
        "2001:db8::1",
        "[2001:db8::1]",
        "*.example.com",
    ],
)
def test_normalize_site_rejects_invalid_inputs(bad_site):
    with pytest.raises(gen.DeployEnvError):
        gen.normalize_site(bad_site)


def test_build_env_values_byok_mode_blank_keys_and_strong_secrets():
    values = gen.build_env_values(site="203.0.113.10", mode="byok")
    assert values["AMRA_SITE_ADDRESS"] == "203-0-113-10.sslip.io"
    assert values["APP_BASE_URL"] == "https://203-0-113-10.sslip.io"
    assert values["BACKEND_BASE_URL"] == "https://203-0-113-10.sslip.io"
    assert values["CORS_ALLOWED_ORIGINS"] == "https://203-0-113-10.sslip.io"
    assert values["NEXT_PUBLIC_API_URL"] == ""
    assert values["ENVIRONMENT"] == "production"
    assert values["AUTH_ENABLED"] == "true"
    assert values["ALLOW_DEV_OAUTH"] == "false"
    assert values["DEMO_MODE"] == "false"
    assert values["GEMINI_API_KEY"] == ""
    assert values["GROQ_API_KEY"] == ""
    assert values["RATE_LIMIT_CHAT_RPM"] == "30"
    assert len(values["JWT_SECRET_KEY"]) == 64
    assert len(values["API_AUTH_KEY"]) == 48
    assert values["JWT_SECRET_KEY"] != values["API_AUTH_KEY"]


def test_build_env_values_shared_gemini_and_groq():
    gem = gen.build_env_values(
        site="198.51.100.20",
        mode="shared",
        shared_provider="gemini",
        gemini_key="AIza_test_shared_key_123456",
    )
    assert gem["MODEL_PROVIDER"] == "gemini"
    assert gem["GEMINI_API_KEY"] == "AIza_test_shared_key_123456"
    assert gem["GROQ_API_KEY"] == ""
    assert gem["RATE_LIMIT_CHAT_RPM"] == "15"

    groq = gen.build_env_values(
        site="198.51.100.20",
        mode="shared",
        shared_provider="groq",
        groq_key="gsk_test_shared_key_123456",
    )
    assert groq["MODEL_PROVIDER"] == "groq"
    assert groq["GROQ_API_KEY"] == "gsk_test_shared_key_123456"
    assert groq["GEMINI_API_KEY"] == ""


def test_shared_mode_uses_env_shared_key_and_validates(monkeypatch):
    monkeypatch.setenv("AMRA_SHARED_KEY", "AIza_env_shared_key_123456")
    values = gen.build_env_values(site="203.0.113.10", mode="shared", shared_provider="gemini")
    assert values["GEMINI_API_KEY"] == "AIza_env_shared_key_123456"

    with pytest.raises(gen.DeployEnvError):
        gen.build_env_values(site="203.0.113.10", mode="shared", shared_provider="gemini", gemini_key="short")
    with pytest.raises(gen.DeployEnvError):
        gen.build_env_values(
            site="203.0.113.10",
            mode="shared",
            shared_provider="gemini",
            gemini_key="REPLACE_WITH_YOUR_KEY",
        )
    with pytest.raises(gen.DeployEnvError):
        gen.build_env_values(
            site="203.0.113.10",
            mode="byok",
            gemini_key="AIza_should_not_be_set_in_byok",
        )


def test_shared_mode_rejects_key_for_other_provider():
    with pytest.raises(gen.DeployEnvError):
        gen.build_env_values(
            site="203.0.113.10",
            mode="shared",
            shared_provider="gemini",
            groq_key="gsk_wrong_provider_key_123456",
        )
    with pytest.raises(gen.DeployEnvError):
        gen.build_env_values(
            site="203.0.113.10",
            mode="shared",
            shared_provider="groq",
            gemini_key="AIza_wrong_provider_key_123456",
        )


def test_force_preserves_secrets_and_shared_key_unless_rotated(tmp_path):
    target = tmp_path / ".env.production"
    first = gen.build_env_values(site="203.0.113.10", mode="shared", gemini_key="AIza_first_key_123456")
    gen.write_env_file(target, first)
    parsed_first = gen.parse_env_file(target)
    assert parsed_first["JWT_SECRET_KEY"] == first["JWT_SECRET_KEY"]
    assert parsed_first["GEMINI_API_KEY"] == "AIza_first_key_123456"
    assert parsed_first["AMRA_SITE_ADDRESS"] == "203-0-113-10.sslip.io"

    # Simulate --force upgrade without supplying the shared key: existing key is reused.
    existing = gen.parse_env_file(target)
    second = gen.build_env_values(
        site="203.0.113.25",
        mode="shared",
        gemini_key=None,
        existing=existing,
    )
    assert second["JWT_SECRET_KEY"] == first["JWT_SECRET_KEY"]
    assert second["API_AUTH_KEY"] == first["API_AUTH_KEY"]
    assert second["GEMINI_API_KEY"] == "AIza_first_key_123456"
    assert second["AMRA_SITE_ADDRESS"] == "203-0-113-25.sslip.io"

    rotated = gen.build_env_values(
        site="203.0.113.25",
        mode="shared",
        gemini_key="AIza_second_key_123456",
        existing=existing,
        rotate_secrets=True,
    )
    assert rotated["JWT_SECRET_KEY"] != first["JWT_SECRET_KEY"]
    assert rotated["API_AUTH_KEY"] != first["API_AUTH_KEY"]
    assert rotated["GEMINI_API_KEY"] == "AIza_second_key_123456"


def test_cli_writes_valid_env_and_refuses_overwrite(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("AMRA_SHARED_KEY", raising=False)
    target = tmp_path / ".env.production"
    rc = gen.main(["--site", "203.0.113.10", "--mode", "byok", "--output", str(target)])
    assert rc == 0
    text = target.read_text(encoding="utf-8")
    assert "AMRA_SITE_ADDRESS=203-0-113-10.sslip.io" in text
    assert "ENVIRONMENT=production" in text
    assert "GEMINI_API_KEY=\n" in text
    assert "GROQ_API_KEY=\n" in text
    assert "REPLACE_WITH_" not in text
    assert "JWT_SECRET_KEY=REPLACE" not in text
    summary = capsys.readouterr().out
    assert "https://203-0-113-10.sslip.io" in summary
    assert parse_secret_from_text(text, "JWT_SECRET_KEY") not in summary

    # Second run without --force must refuse and leave the file untouched.
    before = target.read_text(encoding="utf-8")
    rc2 = gen.main(["--site", "203.0.113.10", "--mode", "byok", "--output", str(target)])
    assert rc2 == 2
    assert target.read_text(encoding="utf-8") == before
    assert "already exists" in capsys.readouterr().err


def test_cli_refuses_to_overwrite_template(tmp_path, capsys):
    template = tmp_path / ".env.production.example"
    template.write_text("ENVIRONMENT=development\n", encoding="utf-8")
    rc = gen.main(["--site", "203.0.113.10", "--output", str(template), "--template", str(template), "--force"])
    assert rc == 2
    assert "Refusing to overwrite" in capsys.readouterr().err


def test_rendered_template_has_no_template_placeholders_in_required_fields(tmp_path, monkeypatch):
    monkeypatch.delenv("AMRA_SHARED_KEY", raising=False)
    target = tmp_path / ".env.production"
    rc = gen.main(["--site", "203-0-113-10.sslip.io", "--mode", "byok", "--output", str(target)])
    assert rc == 0
    env_map = gen.parse_env_file(target)
    for required in (
        "AMRA_SITE_ADDRESS",
        "APP_BASE_URL",
        "BACKEND_BASE_URL",
        "CORS_ALLOWED_ORIGINS",
        "JWT_SECRET_KEY",
        "API_AUTH_KEY",
        "ENVIRONMENT",
        "AUTH_ENABLED",
        "ALLOW_DEV_OAUTH",
        "DEMO_MODE",
    ):
        assert env_map.get(required), f"Missing {required}"
    # Template included other placeholder domains; production generator updates them.
    assert env_map["CORS_ALLOWED_ORIGINS"] == "https://203-0-113-10.sslip.io"
    assert "yourdomain" not in env_map["APP_BASE_URL"]
    assert "yourdomain" not in env_map["CORS_ALLOWED_ORIGINS"]


def parse_secret_from_text(text: str, key: str) -> str:
    for line in text.splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1]
    raise AssertionError(f"{key} not found")
