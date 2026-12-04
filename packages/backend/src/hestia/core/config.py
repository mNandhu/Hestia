"""Process settings (env / .env). Service definitions live in the registry YAML, not here."""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

API_PREFIX = "/api/v1"
PROXY_PREFIX = "/services"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HESTIA_", env_file=".env", extra="ignore"
    )

    # Root for relative paths below. Defaults to the working directory.
    home: Path = Field(default_factory=Path.cwd)
    # Service registry YAML. Relative paths resolve against `home`.
    config_file: Path = Path("hestia.yml")
    # Bind address for `hestia serve`.
    host: str = "0.0.0.0"
    port: int = 8080
    # Root log level (DEBUG, INFO, WARNING, ...).
    log_level: str = "INFO"
    # Max start/stop/status commands running at once, across all services. One
    # slot is kept for stops so a burst of wakes can't block shutdowns (D20).
    max_commands: int = Field(default=4, ge=2)
    # How often the idle monitor looks for services to stop (D8).
    idle_check_interval_s: float = Field(default=5.0, gt=0)

    @property
    def config_path(self) -> Path:
        p = self.config_file.expanduser()
        return p if p.is_absolute() else self.home / p
