"""Deployment-profile helpers shared by app.py and the test suite.

Pure standard-library logic (no FastAPI, no Mem0) so it can be unit-tested
without a running router: token-file loading, deployment env validation and
the first-run bootstrap eligibility guards.
"""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

PROFILES = {"standalone", "production", "bench"}
AUTH_MODES = {"bootstrap", "required", "disabled"}
NETWORK_MODES = {"local", "lan", "tailscale", "lan+tailscale"}

# Headers that mean the request arrived through a proxy (Tailscale Serve,
# a reverse proxy, ...). Bootstrap must never accept those: a proxied
# request cannot prove it came from the local operator.
PROXY_HEADERS = (
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
    "forwarded",
    "tailscale-user-login",
    "tailscale-user-name",
)

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


def parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def load_token_file(path: Optional[str]) -> str:
    """Read a persisted bootstrap token, tolerating a missing file."""
    if not path:
        return ""
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def host_without_port(host_header: Optional[str]) -> str:
    host = (host_header or "").strip().lower()
    if host.startswith("["):
        end = host.find("]")
        return host[: end + 1] if end >= 0 else host
    return host.split(":", 1)[0]


def is_local_host(host_header: Optional[str]) -> bool:
    return host_without_port(host_header) in LOCAL_HOSTS


def is_loopback_or_private(client_ip: Optional[str]) -> bool:
    """True for loopback and RFC1918/link-local clients.

    Docker's published-port NAT presents the host's loopback connections to
    the container with a bridge-gateway source address, so a strict
    loopback-only check would refuse every legitimate local request. The
    host-side bind (127.0.0.1 in local mode) plus the local-Host and
    no-proxy-header guards are what keep LAN/tailnet callers out; this
    check additionally refuses anything from a public address.
    """
    if not client_ip:
        return False
    try:
        ip = ipaddress.ip_address(client_ip.strip())
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def has_proxy_headers(headers: Mapping[str, str]) -> bool:
    lowered = {str(k).lower() for k in headers.keys()}
    return any(name in lowered for name in PROXY_HEADERS)


@dataclass(frozen=True)
class DeployEnv:
    profile: str
    auth_mode: str
    bootstrap_allowed: bool
    network_mode: str
    default_user: str


def deploy_env_from_environ(environ: Optional[Mapping[str, str]] = None) -> DeployEnv:
    env = os.environ if environ is None else environ
    profile = (env.get("DEPLOY_PROFILE") or "standalone").strip().lower()
    auth_mode = (env.get("MEM0_AUTH_MODE") or "").strip().lower()
    if not auth_mode:
        auth_mode = "required" if profile == "production" else "bootstrap"
    bootstrap_allowed = parse_bool(
        env.get("MEM0_BOOTSTRAP_ALLOWED"),
        default=(profile == "standalone" and auth_mode == "bootstrap"),
    )
    return DeployEnv(
        profile=profile,
        auth_mode=auth_mode,
        bootstrap_allowed=bootstrap_allowed,
        network_mode=(env.get("MEM0_NETWORK_MODE") or "local").strip().lower(),
        default_user=(env.get("MEM0_DEFAULT_USER") or "me").strip() or "me",
    )


def validate_deploy_env(deploy: DeployEnv, has_token: bool) -> list[str]:
    """Runtime fail-fast rules. Returns a list of problems (empty = ok)."""
    errors: list[str] = []
    if deploy.profile not in PROFILES:
        errors.append(f"DEPLOY_PROFILE={deploy.profile!r} (expected standalone|production|bench)")
    if deploy.auth_mode not in AUTH_MODES:
        errors.append(f"MEM0_AUTH_MODE={deploy.auth_mode!r} (expected bootstrap|required|disabled)")
    if deploy.network_mode not in NETWORK_MODES:
        errors.append(f"MEM0_NETWORK_MODE={deploy.network_mode!r} (expected local|lan|tailscale|lan+tailscale)")
    if deploy.auth_mode == "required" and not has_token:
        errors.append("MEM0_AUTH_MODE=required but no token is configured (MEM0_API_KEY or token file)")
    if deploy.profile == "production" and not has_token:
        errors.append("production profile requires a bearer token")
    if deploy.network_mode in {"lan", "tailscale", "lan+tailscale"} and not has_token:
        errors.append(f"network mode {deploy.network_mode!r} requires a bearer token")
    return errors


def bootstrap_unavailable_reason(
    deploy: DeployEnv,
    *,
    has_token: bool,
    memory_count: Optional[int],
    client_ip: Optional[str],
    host_header: Optional[str],
    headers: Mapping[str, str],
) -> Optional[str]:
    """None when first-run token bootstrap is allowed, else a reason code."""
    if has_token:
        return "auth_already_enabled"
    if deploy.profile != "standalone":
        return "profile_not_standalone"
    if deploy.auth_mode != "bootstrap":
        return "auth_mode_not_bootstrap"
    if not deploy.bootstrap_allowed:
        return "bootstrap_not_allowed"
    if deploy.network_mode != "local":
        return "network_not_local"
    if has_proxy_headers(headers):
        return "proxied_request"
    if not is_local_host(host_header):
        return "host_not_local"
    if not is_loopback_or_private(client_ip):
        return "not_loopback"
    if memory_count is None:
        return "memory_count_unknown"
    if memory_count > 0:
        return "memories_exist"
    return None
