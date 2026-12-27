"""Load optional project-level configuration from ``<project>/.ody.toml``."""

import re
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

CONFIG_FILENAME = ".ody.toml"
_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class CheckCommand(BaseModel):
    """One check command executed directly (without a shell) by the trusted runner."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    command: tuple[str, ...] = Field(min_length=1)
    timeout_seconds: int | None = Field(default=None, ge=1, le=3600)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        if not _NAME_PATTERN.fullmatch(value):
            raise ValueError(
                f"Invalid check name {value!r}; use lowercase letters, digits, '-' or '_'."
            )
        return value

    @field_validator("command")
    @classmethod
    def _validate_command(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not part or not part.strip() for part in value):
            raise ValueError("Every check command argument must be a non-empty string.")
        return value


class ChecksConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    commands: tuple[CheckCommand, ...] = ()
    timeout_seconds: int = Field(default=300, ge=1, le=3600)

    @field_validator("commands")
    @classmethod
    def _unique_names(cls, value: tuple[CheckCommand, ...]) -> tuple[CheckCommand, ...]:
        seen: set[str] = set()
        for item in value:
            if item.name in seen:
                raise ValueError(f"Duplicate check name {item.name!r} in {CONFIG_FILENAME}.")
            seen.add(item.name)
        return value


class LanesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    default: Literal["quick", "standard", "strict"] = "standard"


class ProjectConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    checks: ChecksConfig = ChecksConfig()
    lanes: LanesConfig = LanesConfig()


def load_project_config(project_root: Path) -> ProjectConfig:
    """Load ``.ody.toml`` from ``project_root``, returning defaults if absent."""
    root = project_root.resolve()
    config_path = root / CONFIG_FILENAME
    if not config_path.exists() and not config_path.is_symlink():
        return ProjectConfig()
    resolved = config_path.resolve()
    if resolved != config_path or not resolved.is_relative_to(root):
        raise ValueError(f"{CONFIG_FILENAME} must be a regular file inside the project root.")
    if not resolved.is_file():
        raise ValueError(f"{CONFIG_FILENAME} must be a regular file.")
    try:
        raw = tomllib.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"Cannot parse {CONFIG_FILENAME}: {error}") from error
    try:
        return ProjectConfig.model_validate(raw)
    except Exception as error:
        raise ValueError(f"Invalid {CONFIG_FILENAME}: {error}") from error
