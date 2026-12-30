#!/usr/bin/env python3
"""Generate a production-ready AMRA `.env.production` for no-domain deployments.

Builds `.env.production` from `.env.production.example` with:

* `AMRA_SITE_ADDRESS` and public URLs normalized for an IP / sslip.io / hostname
* strong random `JWT_SECRET_KEY` and `API_AUTH_KEY` (preserved on `--force` updates)
* production security flags (`ENVIRONMENT=production`, auth on, dev OAuth off)
* either strict BYOK mode (blank server LLM keys) or shared fallback demo mode

Examples:
  # BYOK only, public IP becomes 203-0-113-10.sslip.io
  python scripts/amra_deploy_env.py --site 203.0.113.10 --mode byok

  # Shared free-tier demo fallback key (reviewers can chat immediately)
  AMRA_SHARED_KEY=AIza... python scripts/amra_deploy_env.py \\
      --site 203.0.113.10 --mode shared --shared-provider gemini --force

Secrets are never printed. Existing JWT/API secrets and shared keys are preserved on
`--force` unless explicitly replaced or `--rotate-secrets` is passed.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import secrets
import sys
import tempfile
from pathlib import Path
from typing import Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = REPO_ROOT / ".env.production.example"
HOSTNAME_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
PLACEHOLDER_MARKERS = (
    "replace_with",
    "replace-with",
    "your_",
    "your-",
    "changeme",
    "change_me",
    "change-me",
    "placeholder",
)


class DeployEnvError(ValueError):
    """Raised for invalid deployment inputs."""


def normalize_site(raw: str) -> str:
    """Normalize an IP, sslip.io hostname, localhost, or domain into a Caddy site address."""
    value = (raw or "").strip()
    if not value:
        raise DeployEnvError("--site is required (public IP, sslip.io hostname, or domain).")
    if any(ch.isspace() for ch in value):
        raise DeployEnvError("--site must not contain whitespace.")
    lower = value.lower()
    for prefix in ("https://", "http://"):
        if lower.startswith(prefix):
            value = value[len(prefix):]
            lower = value.lower()
            break
    if "@" in value or "?" in value or "#" in value:
        raise DeployEnvError("--site must be a bare hostname or IP address (no credentials/query).")
    value = value.split("/", 1)[0]
    if value.startswith("[") or ":" in value:
        raise DeployEnvError("IPv6 addresses are not supported for sslip.io; use an IPv4 address or hostname.")
    low = value.lower().rstrip(".")
    if not low:
        raise DeployEnvError("--site resolved to an empty host.")

    try:
        ip = ipaddress.ip_address(low)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.version != 4:
            raise DeployEnvError("Only IPv4 addresses are supported for automatic sslip.io conversion.")
        return f"{str(ip).replace('.', '-')}.sslip.io"

    if low == "localhost":
        return "localhost"

    if len(low) > 253:
        raise DeployEnvError("--site hostname exceeds 253 characters.")
    labels = low.split(".")
    if len(labels) < 2:
        raise DeployEnvError("--site must be a full hostname (e.g. 203-0-113-10.sslip.io) or an IPv4 address.")
    for label in labels:
        if not HOSTNAME_LABEL_RE.match(label):
            raise DeployEnvError(f"--site contains an invalid hostname label: {label!r}")
    return low


def _validate_secret_value(name: str, value: str, min_len: int = 10) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise DeployEnvError(f"{name} is empty.")
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise DeployEnvError(f"{name} must not contain whitespace or control characters.")
    if len(cleaned) < min_len:
        raise DeployEnvError(f"{name} looks too short (minimum {min_len} chars).")
    low = cleaned.lower()
    if any(marker in low for marker in PLACEHOLDER_MARKERS):
        raise DeployEnvError(f"{name} still contains a placeholder value.")
    return cleaned


def parse_env_file(path: Path) -> Dict[str, str]:
    """Parse a simple KEY=VALUE env file without executing it."""
    values: Dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values[key] = val
    return values


def _safe_secret(value: str, min_len: int) -> bool:
    if not value or len(value) < min_len:
        return False
    low = value.lower()
    return not any(marker in low for marker in PLACEHOLDER_MARKERS)


def _upsert_env_text(template_text: str, overrides: Dict[str, str]) -> str:
    """Replace existing KEY= lines in the template and append any missing ones."""
    seen = set()
    out_lines = []
    for line in template_text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in overrides:
                out_lines.append(f"{key}={overrides[key]}")
                seen.add(key)
                continue
        out_lines.append(line)
    missing = [key for key in overrides if key not in seen]
    if missing:
        if out_lines and out_lines[-1].strip():
            out_lines.append("")
        out_lines.append("# Added by scripts/amra_deploy_env.py")
        for key in missing:
            out_lines.append(f"{key}={overrides[key]}")
    return "\n".join(out_lines) + "\n"


def _resolve_shared_key(
    provider: str,
    explicit_gemini: Optional[str],
    explicit_groq: Optional[str],
    existing: Dict[str, str],
) -> str:
    if provider == "gemini":
        candidate = explicit_gemini or os.getenv("AMRA_SHARED_KEY", "")
        if not candidate and explicit_groq:
            raise DeployEnvError("--groq-key was provided but --shared-provider is gemini.")
        if not candidate:
            candidate = existing.get("GEMINI_API_KEY", "")
        return _validate_secret_value("Gemini shared key", candidate)
    candidate = explicit_groq or os.getenv("AMRA_SHARED_KEY", "")
    if not candidate and explicit_gemini:
        raise DeployEnvError("--gemini-key was provided but --shared-provider is groq.")
    if not candidate:
        candidate = existing.get("GROQ_API_KEY", "")
    return _validate_secret_value("Groq shared key", candidate)


def build_env_values(
    *,
    site: str,
    mode: str,
    shared_provider: str = "gemini",
    gemini_key: Optional[str] = None,
    groq_key: Optional[str] = None,
    existing: Optional[Dict[str, str]] = None,
    rotate_secrets: bool = False,
    chat_rpm: Optional[int] = None,
) -> Dict[str, str]:
    """Return the env override map (without writing to disk)."""
    existing = existing or {}
    host = normalize_site(site)
    origin = f"https://{host}"

    if mode not in ("byok", "shared"):
        raise DeployEnvError("--mode must be 'byok' or 'shared'.")
    if shared_provider not in ("gemini", "groq"):
        raise DeployEnvError("--shared-provider must be 'gemini' or 'groq'.")

    env_key_present = bool(os.getenv("AMRA_SHARED_KEY", "").strip())
    if mode == "byok":
        if gemini_key or groq_key or env_key_present:
            raise DeployEnvError(
                "BYOK mode keeps server LLM keys blank; do not pass a shared key. "
                "Use --mode shared --shared-provider gemini|groq for a fallback key."
            )
        gemini_value = ""
        groq_value = ""
        model_provider = "gemini"
    elif shared_provider == "gemini":
        gemini_value = _resolve_shared_key("gemini", gemini_key, groq_key, existing)
        groq_value = ""
        model_provider = "gemini"
    else:
        groq_value = _resolve_shared_key("groq", gemini_key, groq_key, existing)
        gemini_value = ""
        model_provider = "groq"

    existing_jwt = existing.get("JWT_SECRET_KEY", "")
    existing_api = existing.get("API_AUTH_KEY", "")
    if rotate_secrets or not _safe_secret(existing_jwt, 24):
        jwt_secret = secrets.token_hex(32)
    else:
        jwt_secret = existing_jwt
    if rotate_secrets or not _safe_secret(existing_api, 16):
        api_key = secrets.token_hex(24)
    else:
        api_key = existing_api

    if chat_rpm is None:
        chat_rpm = 15 if mode == "shared" else 30
    if chat_rpm < 1 or chat_rpm > 300:
        raise DeployEnvError("--chat-rpm must be between 1 and 300.")

    return {
        "AMRA_SITE_ADDRESS": host,
        "ENVIRONMENT": "production",
        "APP_BASE_URL": origin,
        "BACKEND_BASE_URL": origin,
        "CORS_ALLOWED_ORIGINS": origin,
        "NEXT_PUBLIC_API_URL": "",
        "ALLOW_DEV_OAUTH": "false",
        "AUTH_ENABLED": "true",
        "JWT_SECRET_KEY": jwt_secret,
        "API_AUTH_KEY": api_key,
        "MODEL_PROVIDER": model_provider,
        "GEMINI_API_KEY": gemini_value,
        "GROQ_API_KEY": groq_value,
        "DEMO_MODE": "false",
        "USE_ARQ_WORKER": "false",
        "RATE_LIMIT_CHAT_RPM": str(chat_rpm),
    }


def write_env_file(
    output_path: Path,
    env_values: Dict[str, str],
    *,
    template_path: Path = TEMPLATE_PATH,
) -> None:
    """Render the env file atomically with restrictive permissions."""
    resolved_out = output_path.resolve()
    resolved_template = template_path.resolve()
    if resolved_out == resolved_template:
        raise DeployEnvError("Refusing to overwrite the tracked .env.production.example template.")
    if not template_path.exists():
        raise DeployEnvError(f"Template not found: {template_path}")
    template_text = template_path.read_text(encoding="utf-8")
    rendered = _upsert_env_text(template_text, env_values)
    resolved_out.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(prefix=".env.production.", dir=str(resolved_out.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(rendered)
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, resolved_out)
        try:
            os.chmod(resolved_out, 0o600)
        except OSError:
            pass
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate AMRA production .env.production for IP/sslip.io/domain deployments."
    )
    parser.add_argument(
        "--site",
        required=True,
        help="Public IPv4 (auto-converted to <ip-dashes>.sslip.io), sslip.io hostname, localhost, or domain.",
    )
    parser.add_argument(
        "--mode",
        choices=("byok", "shared"),
        default="byok",
        help="byok: blank server LLM keys (users add their own in Settings); shared: one server demo fallback key.",
    )
    parser.add_argument(
        "--shared-provider",
        choices=("gemini", "groq"),
        default="gemini",
        help="Provider for the shared fallback key when --mode shared (default: gemini).",
    )
    parser.add_argument("--gemini-key", default=None, help="Shared Gemini API key (or set AMRA_SHARED_KEY).")
    parser.add_argument("--groq-key", default=None, help="Shared Groq API key (or set AMRA_SHARED_KEY).")
    parser.add_argument(
        "--output",
        default=".env.production",
        help="Destination env file (default: .env.production in the current directory).",
    )
    parser.add_argument(
        "--template",
        default=str(TEMPLATE_PATH),
        help="Path to .env.production.example (default: repository template).",
    )
    parser.add_argument("--force", action="store_true", help="Overwrite an existing output file.")
    parser.add_argument(
        "--rotate-secrets",
        action="store_true",
        help="Generate new JWT/API secrets even when updating an existing env file.",
    )
    parser.add_argument(
        "--chat-rpm",
        type=int,
        default=None,
        help="Chat rate limit per user per minute (default: 15 shared, 30 BYOK).",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    output_path = Path(args.output)
    template_path = Path(args.template)
    if output_path.exists() and not args.force:
        print(
            f"[amra_deploy_env] ERROR: {output_path} already exists. "
            "Use --force to update it (existing secrets are preserved unless --rotate-secrets).",
            file=sys.stderr,
        )
        return 2

    existing = parse_env_file(output_path) if output_path.exists() else {}
    try:
        env_values = build_env_values(
            site=args.site,
            mode=args.mode,
            shared_provider=args.shared_provider,
            gemini_key=args.gemini_key,
            groq_key=args.groq_key,
            existing=existing,
            rotate_secrets=args.rotate_secrets,
            chat_rpm=args.chat_rpm,
        )
        write_env_file(output_path, env_values, template_path=template_path)
    except DeployEnvError as exc:
        print(f"[amra_deploy_env] ERROR: {exc}", file=sys.stderr)
        return 2

    host = env_values["AMRA_SITE_ADDRESS"]
    print(f"[amra_deploy_env] Wrote {output_path} (mode={args.mode}, site={host})")
    print(f"[amra_deploy_env] Public URL: https://{host}")
    if args.mode == "shared":
        print(f"[amra_deploy_env] Shared fallback provider: {args.shared_provider}")
        print("[amra_deploy_env] Users can still override with their own key in Settings.")
    else:
        print("[amra_deploy_env] Server LLM keys are blank (strict BYOK).")
    if existing and not args.rotate_secrets:
        print("[amra_deploy_env] Preserved existing JWT_SECRET_KEY / API_AUTH_KEY.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
