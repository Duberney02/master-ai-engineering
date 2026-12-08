"""Control previo al import del SDK en el arranque activo."""

import os
import tomllib
from pathlib import Path


class ObservabilityPolicyError(RuntimeError):
    def __init__(self, source: str):
        super().__init__(f"Fuente de telemetría no autorizada: {source}")


_SERVICE_ENV = {"LOGFIRE_TOKEN", "LOGFIRE_EXPORT_ENABLED"}
_DISABLED_SELECTORS = {"OTEL_TRACES_EXPORTER", "OTEL_LOGS_EXPORTER", "OTEL_METRICS_EXPORTER"}
_HTTP_ENV = {
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "NETRC",
}


def check_before_settings() -> bool:
    """Lee el interruptor con la precedencia de Settings antes de cargar sus plugins."""
    name = "langgraph_orchestration_enabled"
    value = {key.lower(): value for key, value in os.environ.items()}.get(name)
    if value is None and Path(".env").is_file():
        from dotenv import dotenv_values

        value = next((value for key, value in reversed(dotenv_values(".env").items()) if key.lower() == name), None)
    enabled = value is not None and value.lower() in {"1", "on", "t", "true", "y", "yes"}
    if enabled:
        check_environment()
    return enabled


def _present(path: Path, source: str) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        raise ObservabilityPolicyError(source) from None
    return True


def check_environment() -> None:
    for key, value in os.environ.items():
        if key.upper() in _HTTP_ENV:
            raise ObservabilityPolicyError(key.upper())
        if key.startswith(("OTEL_", "LOGFIRE_")) and key not in _SERVICE_ENV:
            if key not in _DISABLED_SELECTORS or value != "none":
                raise ObservabilityPolicyError(key)
    for filename in (".netrc", "_netrc"):
        if _present(Path.home() / filename, filename):
            raise ObservabilityPolicyError(filename)


def check_files(config_dir: Path, data_dir: Path) -> None:
    config = config_dir / "pyproject.toml"
    if _present(config, "[tool.logfire]"):
        try:
            with config.open("rb") as stream:
                tool = tomllib.load(stream).get("tool", {})
            if not isinstance(tool, dict) or "logfire" in tool:
                raise ObservabilityPolicyError("[tool.logfire]")
        except (OSError, ValueError, TypeError):
            raise ObservabilityPolicyError("[tool.logfire]") from None
    if _present(data_dir / "logfire_credentials.json", "logfire_credentials.json"):
        raise ObservabilityPolicyError("logfire_credentials.json")
