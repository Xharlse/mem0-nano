#!/usr/bin/env python3
"""Deployment configuration for mem0-nano (standalone vs production).

Reads mem0-nano.toml plus the optional gitignored overlay
mem0-nano.local.toml, validates the merge, and writes the managed block
into .env (the file Docker Compose interpolates). Secrets stay in .env
(mode 600) and, for production, in the configured secret file.

Usage:
  python3 scripts/config.py check [--json] [--root DIR]
  python3 scripts/config.py apply [--root DIR]
  python3 scripts/config.py show  [--root DIR]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
    tomllib = None

BEGIN = "# BEGIN mem0-nano managed config (scripts/config.py) - edits inside are overwritten"
END = "# END mem0-nano managed config"

PROFILES = {"standalone", "production"}
AUTH_MODES = {"bootstrap", "required", "disabled"}
NETWORK_MODES = {"local", "lan", "tailscale", "lan+tailscale"}
DATA_DIR_BY_PROFILE = {"standalone": "mem0_data-standalone", "production": "mem0_data"}
USER_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")


def _load_toml(path: Path) -> dict:
    if not path.is_file():
        return {}
    with path.open("rb") as fh:
        return tomllib.load(fh)


def deep_merge(base: dict, overlay: dict) -> dict:
    out = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(root: Path) -> dict:
    if tomllib is None:
        raise RuntimeError("tomllib requires Python >= 3.11")
    cfg = _load_toml(root / "mem0-nano.toml")
    cfg = deep_merge(cfg, _load_toml(root / "mem0-nano.local.toml"))
    return cfg


def validate(cfg: dict) -> list[str]:
    errors: list[str] = []
    dep = cfg.get("deployment") or {}
    net = cfg.get("network") or {}
    auth = cfg.get("auth") or {}

    profile = str(dep.get("profile", "")).strip().lower()
    if profile not in PROFILES:
        errors.append(f"deployment.profile={profile!r} (expected standalone|production)")
    expected_data = DATA_DIR_BY_PROFILE.get(profile)
    data_dir = str(dep.get("data_dir", "")).strip()
    if expected_data and data_dir != expected_data:
        errors.append(f"deployment.data_dir={data_dir!r} (expected {expected_data!r} for profile {profile})")
    if ".." in Path(data_dir).parts or Path(data_dir).is_absolute():
        errors.append(f"deployment.data_dir={data_dir!r} must be a safe relative path")

    default_user = str(dep.get("default_user", "")).strip()
    if not USER_RE.match(default_user):
        errors.append(f"deployment.default_user={default_user!r} is not a valid user id")

    mode = str(net.get("mode", "")).strip().lower()
    if mode not in NETWORK_MODES:
        errors.append(f"network.mode={mode!r} (expected local|lan|tailscale|lan+tailscale)")
    bind = str(net.get("bind_host", "")).strip()
    if mode in {"lan", "lan+tailscale"} and bind not in {"0.0.0.0", "::"}:
        errors.append("network.bind_host must be 0.0.0.0 when LAN access is enabled")
    if mode in {"local", "tailscale"} and bind != "127.0.0.1":
        errors.append("network.bind_host must be 127.0.0.1 unless LAN access is enabled")
    try:
        port = int(net.get("port"))
        tailscale_port = int(net.get("tailscale_port"))
        if not (1 <= port <= 65535 and 1 <= tailscale_port <= 65535):
            errors.append("network ports must be in 1..65535")
        if tailscale_port == 443:
            errors.append("network.tailscale_port must not be 443 (reserved by other local services)")
        if "tailscale" in mode and port == tailscale_port:
            errors.append("network.port and network.tailscale_port must differ")
    except (TypeError, ValueError):
        errors.append("network.port / network.tailscale_port must be integers")

    auth_mode = str(auth.get("mode", "")).strip().lower()
    if auth_mode not in AUTH_MODES:
        errors.append(f"auth.mode={auth_mode!r} (expected bootstrap|required|disabled)")
    bootstrap_allowed = auth.get("bootstrap_allowed")
    if not isinstance(bootstrap_allowed, bool):
        errors.append("auth.bootstrap_allowed must be a boolean")
        bootstrap_allowed = False
    if bootstrap_allowed and not (profile == "standalone" and mode == "local" and auth_mode == "bootstrap"):
        errors.append("auth.bootstrap_allowed requires standalone profile, local network and bootstrap auth")
    if auth_mode == "bootstrap" and not bootstrap_allowed:
        errors.append("auth.mode=bootstrap requires auth.bootstrap_allowed=true")
    if mode in {"lan", "tailscale", "lan+tailscale"} and auth_mode != "required":
        errors.append("LAN/Tailscale network modes require auth.mode=required")
    if profile == "production" and auth_mode != "required":
        errors.append("production profile requires auth.mode=required")
    return errors


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _expand(path_str: str) -> Path:
    return Path(os.path.expanduser(path_str))


def resolve_token(cfg: dict, root: Path, migrate: bool = False) -> tuple[str, str]:
    """Return (token, source). Sources: secret_file|existing_env|none."""
    auth = cfg.get("auth") or {}
    secret_file = str(auth.get("secret_file") or "").strip()
    if secret_file:
        path = _expand(secret_file)
        if path.is_file():
            token = path.read_text(encoding="utf-8").strip()
            if token:
                return token, "secret_file"
    existing = _parse_env_file(root / ".env").get("MEM0_API_KEY", "").strip()
    profile = str((cfg.get("deployment") or {}).get("profile", "")).strip().lower()
    if existing and profile == "production":
        if migrate and secret_file:
            path = _expand(secret_file)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(existing + "\n", encoding="utf-8")
            try:
                tmp.chmod(0o600)
            except OSError:
                pass
            tmp.replace(path)
            return existing, "migrated_env_to_secret_file"
        return existing, "existing_env"
    return "", "none"


def token_problem(cfg: dict, root: Path) -> list[str]:
    dep = cfg.get("deployment") or {}
    auth = cfg.get("auth") or {}
    mode = str((cfg.get("network") or {}).get("mode", "")).strip().lower()
    needs_token = (
        str(dep.get("profile", "")).lower() == "production"
        or str(auth.get("mode", "")).lower() == "required"
        or mode in {"lan", "tailscale", "lan+tailscale"}
    )
    if not needs_token:
        return []
    token, _source = resolve_token(cfg, root, migrate=False)
    if token:
        return []
    secret = str(auth.get("secret_file") or "(none configured)")
    return [f"no bearer token available for this profile (secret_file={secret}, .env MEM0_API_KEY empty)"]


def managed_values(cfg: dict, token: str) -> dict[str, str]:
    dep = cfg["deployment"]
    net = cfg["network"]
    auth = cfg["auth"]
    profile = str(dep["profile"]).strip().lower()
    project = "mem0-nano" if profile == "production" else "mem0-nano-standalone"
    return {
        "DEPLOY_PROFILE": profile,
        "COMPOSE_PROJECT_NAME": project,
        "MEM0_DATA_DIR": str(dep["data_dir"]),
        "MEM0_BIND": str(net["bind_host"]),
        "MEM0_PORT": str(int(net["port"])),
        "MEM0_TAILSCALE_PORT": str(int(net["tailscale_port"])),
        "MEM0_NETWORK_MODE": str(net["mode"]).strip().lower(),
        "MEM0_DEFAULT_USER": str(dep["default_user"]).strip(),
        "MEM0_AUTH_MODE": str(auth["mode"]).strip().lower(),
        "MEM0_BOOTSTRAP_ALLOWED": "1" if auth.get("bootstrap_allowed") else "0",
        "MEM0_TOKEN_FILE": "/data/auth_token",
        "MEM0_API_KEY": token,
    }


def render_env(existing_text: str, values: dict[str, str]) -> str:
    block_lines = [BEGIN] + [f"{k}={v}" for k, v in values.items()] + [END]
    block = "\n".join(block_lines)
    if BEGIN in existing_text and END in existing_text:
        before, rest = existing_text.split(BEGIN, 1)
        _old, after = rest.split(END, 1)
        merged = (before.rstrip() + "\n\n" + block + after).strip() + "\n"
        return merged
    # Drop any unmanaged copies of managed keys so apply stays idempotent.
    kept = [
        line for line in existing_text.splitlines()
        if not any(line.startswith(f"{key}=") for key in values)
    ]
    body = "\n".join(kept).strip()
    return ((body + "\n\n") if body else "") + block + "\n"


def apply_config(root: Path) -> dict:
    cfg = load_config(root)
    errors = validate(cfg) + token_problem(cfg, root)
    if errors:
        raise ValueError("; ".join(errors))
    token, source = resolve_token(cfg, root, migrate=True)
    values = managed_values(cfg, token)
    env_path = root / ".env"
    existing_text = env_path.read_text(encoding="utf-8") if env_path.is_file() else ""
    env_path.write_text(render_env(existing_text, values), encoding="utf-8")
    try:
        env_path.chmod(0o600)
    except OSError:
        pass
    return {"values": {k: ("" if k == "MEM0_API_KEY" and v else v) for k, v in values.items()},
            "token_present": bool(token), "token_source": source}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["check", "apply", "show"])
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root)
    try:
        if args.command == "apply":
            result = apply_config(root)
            print(json.dumps(result, indent=2) if args.json else
                  f"applied profile={result['values']['DEPLOY_PROFILE']} data={result['values']['MEM0_DATA_DIR']} "
                  f"bind={result['values']['MEM0_BIND']}:{result['values']['MEM0_PORT']} "
                  f"network={result['values']['MEM0_NETWORK_MODE']} token_present={result['token_present']} ({result['token_source']})")
            return 0
        cfg = load_config(root)
        errors = validate(cfg) + token_problem(cfg, root)
        token, source = resolve_token(cfg, root, migrate=False)
        if args.command == "show":
            shown = {
                "deployment": cfg.get("deployment"),
                "network": cfg.get("network"),
                "auth": {k: v for k, v in (cfg.get("auth") or {}).items()},
                "token_present": bool(token),
                "token_source": source,
                "errors": errors,
            }
            print(json.dumps(shown, indent=2))
            return 1 if errors else 0
        if args.json:
            print(json.dumps({"ok": not errors, "errors": errors}, indent=2))
        elif errors:
            for err in errors:
                print(f"error: {err}", file=sys.stderr)
        else:
            print("config ok")
        return 1 if errors else 0
    except (ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
