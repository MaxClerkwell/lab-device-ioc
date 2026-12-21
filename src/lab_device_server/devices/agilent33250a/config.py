"""Configuration of the 33250A server: JSON file (``--config``) plus command line overrides.

Precedence, lowest to highest: built-in defaults, config file, command line options.
Unknown keys are rejected so that typos do not go unnoticed. Keys starting with "_" are
treated as comments and ignored, which lets example files document themselves.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError

BAUDS = (57600, 9600, 19200, 38400, 4800, 2400, 1200)
APP = "lab-device-server"
KEY = "33250A"


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InstrumentConfig(_Section):
    port: Optional[str] = Field(
        None, description="Serial port, e.g. /dev/ttyS0. null: search all serial ports for a 33250A."
    )
    baud: Optional[Literal[57600, 9600, 19200, 38400, 4800, 2400, 1200]] = Field(
        None, description="Baud rate (8N1). null: try all."
    )
    simulate: bool = Field(False, description="Use the built-in simulated instrument (no hardware).")
    poll_interval: float = Field(1.0, gt=0, description="Seconds between re-reads of the instrument state.")
    voltage_limit: float = Field(5.0, gt=0, le=10, description="Refuse high/low/offset above this magnitude in V.")
    keep_remote: bool = Field(False, description="Do not release the front panel when the server exits.")


class RestConfig(_Section):
    active: bool = Field(True, description="Serve REST, WebSocket and the live page.")
    host: Optional[str] = Field(
        None,
        description="Address to listen on. null: the lab network address 192.168.10.1 if this machine has it, "
        "else 127.0.0.1. Use 0.0.0.0 for all networks.",
    )
    port: int = Field(8000, ge=1, le=65535, description="TCP port.")
    token: Optional[str] = Field(
        None,
        description="Bearer token required for changing requests (POST, PUT, DELETE). null: none "
        "(then the environment variable LAB_DEVICE_TOKEN is used if set).",
    )
    profiles_dir: Optional[Path] = Field(
        None, description="Directory for user profiles. null: ~/.local/share/lab-device-server/33250A/profiles."
    )


class EpicsConfig(_Section):
    active: bool = Field(True, description="Serve the EPICS Channel Access PVs.")
    prefix: str = Field("PND:LMD:FG:", min_length=1, description="PV name prefix.")
    interfaces: Optional[list[str]] = Field(
        None,
        description="Local addresses the Channel Access server binds to, e.g. [\"192.168.10.1\"]. "
        "null: all interfaces.",
    )
    port: Optional[int] = Field(
        None, ge=1, le=65535, description="Channel Access server port. null: 5064 (EPICS default)."
    )


class LoggingConfig(_Section):
    level: Literal["debug", "info", "warning", "error"] = "info"


class ServerConfig(_Section):
    instrument: InstrumentConfig = InstrumentConfig()
    rest: RestConfig = RestConfig()
    epics: EpicsConfig = EpicsConfig()
    logging: LoggingConfig = LoggingConfig()

    def effective_profiles_dir(self) -> Path:
        if self.rest.profiles_dir:
            return self.rest.profiles_dir.expanduser()
        data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        return data_home / APP / KEY / "profiles"

    def effective_token(self) -> Optional[str]:
        return self.rest.token or os.environ.get("LAB_DEVICE_TOKEN") or None


class ConfigError(Exception):
    pass


def load_config(path: Optional[Path]) -> ServerConfig:
    """Read a JSON config file (or return the defaults for ``None``)."""
    if path is None:
        return ServerConfig()
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: the top level must be a JSON object")
    return validate_config(_strip_comments(data), str(path))


def _strip_comments(node: Any) -> Any:
    """JSON has no comments: keys starting with "_" (and "$schema") are documentation and are ignored."""
    if isinstance(node, dict):
        return {k: _strip_comments(v) for k, v in node.items() if not (k.startswith("_") or k == "$schema")}
    return node


def validate_config(data: dict[str, Any], origin: str = "config") -> ServerConfig:
    try:
        return ServerConfig.model_validate(data)
    except ValidationError as exc:
        problems = [f"  {'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
        raise ConfigError(f"invalid {origin}:\n" + "\n".join(problems)) from exc


def apply_overrides(cfg: ServerConfig, overrides: dict[str, Any]) -> ServerConfig:
    """Apply command line values given as ``{"section.key": value}`` on top of ``cfg``."""
    data = cfg.model_dump(mode="json")
    for dotted, value in overrides.items():
        section, key = dotted.split(".", 1)
        data[section][key] = value
    return validate_config(data, "command line options")


def config_json(cfg: ServerConfig) -> str:
    return json.dumps(cfg.model_dump(mode="json"), indent=2) + "\n"
