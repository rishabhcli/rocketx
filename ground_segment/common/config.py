"""Settings come from environment variables only (research/13 section 2).

The supervisor starts every child with ONLY its allowlist below, so a process
that shouldn't hold a secret never sees it (agents never get the Space Race
token; nothing but agents gets the Anthropic key).
"""
from __future__ import annotations

import os

PROCESS_ENV_ALLOWLIST: dict[str, tuple[str, ...]] = {
    "ingest": ("SPACERACE_API_URL", "SPACERACE_API_TOKEN", "DB_URL", "AZURE_STORAGE_CONNECTION_STRING"),
    "world": ("SPACERACE_API_URL", "SPACERACE_API_TOKEN", "DB_URL"),
    "daemon": ("SPACERACE_API_URL", "SPACERACE_API_TOKEN", "DB_URL", "ADMIN_LISTEN", "DISPATCH_ENABLED",
               "DURABLE_WORKFLOW_MODE", "DURABLE_API_KEY", "DURABLE_ENDPOINT", "DURABLE_PROJECT_ID", "DURABLE_MCP_URL",
               "COMPANY_NAME"),
    "agents": ("ANTHROPIC_API_KEY", "DB_URL", "COMPANY_NAME", "DURABLE_GATEWAY_MODE",
               "DURABLE_API_KEY", "DURABLE_ENDPOINT"),
    "twin": ("DB_URL",),
    "pricer": ("DB_URL",),
    "supervisor": ("DB_URL",),
    "web": ("DB_URL",),
    "sandbox": (),
}

# Every child (except the twin sandbox, which gets an empty env) also gets these.
BASE_ENV = ("PATH", "HOME")
FIXED_ENV = {"PYTHONUNBUFFERED": "1", "TZ": "UTC"}

DEFAULTS = {
    "DB_URL": "sqlite:///data/gs.db",
    "DURABLE_WORKFLOW_MODE": "sql",
    "DURABLE_GATEWAY_MODE": "direct",
    "ADMIN_LISTEN": "127.0.0.1:8081",
    "DISPATCH_ENABLED": "0",
}


def child_env(process: str, source: dict[str, str] | None = None) -> dict[str, str]:
    """The exact environment a child process starts with."""
    if process not in PROCESS_ENV_ALLOWLIST:
        raise KeyError(f"unknown process {process!r}")
    src = os.environ if source is None else source
    if process == "sandbox":
        return {}
    env = {k: src[k] for k in BASE_ENV if k in src}
    for k in PROCESS_ENV_ALLOWLIST[process]:
        if k in src:
            env[k] = src[k]
    env.update(FIXED_ENV)
    return env


def get(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name, DEFAULTS.get(name, default))


def db_url() -> str:
    return get("DB_URL")  # type: ignore[return-value]


def dispatch_enabled() -> bool:
    """One live actor (research/13 section 2): HTTP to the sim only when this is exactly '1'."""
    return get("DISPATCH_ENABLED") == "1"


def workflow_mode() -> str:
    mode = get("DURABLE_WORKFLOW_MODE")
    if mode not in ("sql", "durable"):
        raise ValueError(f"DURABLE_WORKFLOW_MODE must be sql or durable, got {mode!r}")
    return mode


def gateway_mode() -> str:
    mode = get("DURABLE_GATEWAY_MODE")
    if mode not in ("direct", "durable"):
        raise ValueError(f"DURABLE_GATEWAY_MODE must be direct or durable, got {mode!r}")
    return mode
