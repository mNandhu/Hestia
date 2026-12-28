"""Process settings (env / .env). Service definitions live in the registry YAML, not here."""

import re
from ipaddress import IPv4Network, IPv6Network, ip_network
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

IPNetwork = IPv4Network | IPv6Network

API_PREFIX = "/api/v1"
PROXY_PREFIX = "/services"
MIN_API_KEY_LENGTH = 32


_HOST = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*")


def _host(value: str) -> str:
    name = value.strip().lower().removesuffix(".")
    if not _HOST.fullmatch(name):
        raise ValueError(
            f"{value.strip()!r} is not a host name (no scheme, port or wildcard)"
        )
    return name


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HESTIA_", env_file=".env", extra="ignore"
    )

    # Root for relative paths below. Defaults to the working directory.
    home: Path = Field(default_factory=Path.cwd)
    # Service registry YAML. Relative paths resolve against `home`.
    config_file: Path = Path("hestia.yml")
    # Proxy listener (`/services/...`), open to the tailnet (D3).
    host: str = "0.0.0.0"
    port: int = 8080
    # Management listener (`/api/...` and the dashboard). Separate port so
    # proxied apps never share an origin with it (D3, D16). None = `host`.
    admin_host: str | None = None
    admin_port: int = 8081
    # Built dashboard. Relative overrides resolve against `home`.
    web_dir: Path = Path(__file__).resolve().parents[1] / "web"
    # Management API key (D26). Required: `hestia serve` refuses to start
    # without it. An app built without one (tests, embedding) answers 503
    # `auth_not_configured` on every management route (fail closed).
    api_key: SecretStr | None = None
    # Dashboard session lifetime (D26).
    session_ttl_s: float = Field(default=7 * 24 * 3600, gt=0, allow_inf_nan=False)
    # Which config fields the API may change (D27): exec > routing > tuning > off.
    config_edits: Literal["exec", "routing", "tuning", "off"] = "exec"
    # Root log level (DEBUG, INFO, WARNING, ...).
    log_level: str = "INFO"
    # Max start/stop/status commands running at once, across all services. One
    # slot is kept for stops so a burst of wakes can't block shutdowns (D20).
    max_commands: int = Field(default=4, ge=2)
    # How often the idle monitor looks for services to stop (D8).
    idle_check_interval_s: float = Field(default=5.0, gt=0)

    # Seconds of silence on the SSE stream before a `: ping` comment (D23).
    sse_heartbeat_s: float = Field(default=15.0, gt=0)
    # Peers whose `X-Forwarded-*` headers the proxy keeps and extends, as a
    # comma-separated list of IPs and CIDRs (`HESTIA_TRUSTED_PROXIES`). For any
    # other peer they are ignored and replaced (D28).
    trusted_proxies: Annotated[tuple[IPNetwork, ...], NoDecode] = ()

    # The names Hestia's proxy is reached under, comma-separated and without
    # ports (`HESTIA_PUBLIC_HOSTS=hestia,hestia.<tailnet>.ts.net`). Once set, the
    # proxy refuses other names, apart from IP addresses and localhost (D35).
    public_hosts: Annotated[tuple[str, ...], NoDecode] = ()
    # Serve each service at the root of `<id>.<domain>` on the proxy's port
    # (D35). The names must resolve to Hestia (a wildcard DNS record).
    service_domain: str | None = None

    @field_validator("public_hosts", mode="before")
    @classmethod
    def _parse_public_hosts(cls, v: object) -> object:
        if not isinstance(v, str):
            return v
        return tuple(_host(part) for part in v.split(",") if part.strip())

    @field_validator("service_domain", mode="before")
    @classmethod
    def _parse_service_domain(cls, v: object) -> object:
        if not isinstance(v, str):
            return v
        return _host(v) if v.strip() else None

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def _parse_trusted_proxies(cls, v: object) -> object:
        if not isinstance(v, str):
            return v
        networks = []
        for item in (part.strip() for part in v.split(",")):
            if not item:
                continue
            try:
                networks.append(ip_network(item, strict=False))
            except ValueError:
                raise ValueError(
                    f"{item!r} is not an IP address or CIDR network"
                ) from None
        return tuple(networks)

    def api_key_error(self) -> str | None:
        """Why the gateway can't start for want of an API key, if it can't."""
        key = self.api_key.get_secret_value() if self.api_key is not None else ""
        if not key.strip():
            return (
                "HESTIA_API_KEY is not set; the dashboard and management API"
                " need it. Generate one with `openssl rand -hex 32` and set it"
                " in the environment or in .env"
            )
        if key != key.strip():
            # Bearer auth trims the key it's sent, so a padded key could never match.
            return (
                "HESTIA_API_KEY starts or ends with whitespace; remove it"
                " (check the quoting in .env)"
            )
        return None

    def api_key_warning(self) -> str | None:
        """Why the API key is weak, if it is."""
        key = self.api_key.get_secret_value() if self.api_key is not None else ""
        if key.strip() and len(key) < MIN_API_KEY_LENGTH:
            return (
                f"HESTIA_API_KEY is shorter than {MIN_API_KEY_LENGTH} characters;"
                " use a random one (e.g. `openssl rand -hex 32`)"
            )
        return None

    @property
    def admin_bind_host(self) -> str:
        return self.admin_host if self.admin_host is not None else self.host

    @property
    def config_path(self) -> Path:
        p = self.config_file.expanduser()
        return p if p.is_absolute() else self.home / p

    @field_validator("web_dir", mode="before")
    @classmethod
    def _web_dir_not_empty(cls, v: object) -> object:
        # Path("") is ".": an empty HESTIA_WEB_DIR would serve all of `home`.
        if isinstance(v, str) and not v.strip():
            raise ValueError("must not be empty")
        return v

    @property
    def web_path(self) -> Path:
        p = self.web_dir.expanduser()
        return p if p.is_absolute() else self.home / p
