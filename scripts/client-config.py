#!/usr/bin/env python3
"""Write ~/.config/mem0-nano/client.env for local MCP clients.

Resolves the server URL automatically: on the server itself it uses
http://127.0.0.1:<port>; for a production profile with Tailscale enabled it
uses the tailnet DNS name from `tailscale status --json`. The bearer token
comes from the configured secret file (production) or the managed .env
block and is never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config as deploy_config  # noqa: E402


def tailscale_dns() -> tuple[str, str]:
    binary = shutil.which("tailscale")
    if not binary:
        return "", ""
    try:
        proc = subprocess.run(
            [binary, "status", "--json"], capture_output=True, text=True, timeout=15, check=False
        )
        data = json.loads(proc.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return "", ""
    self_info = data.get("Self") or {}
    dns = str(self_info.get("DNSName") or "").rstrip(".")
    host = str(self_info.get("HostName") or "")
    return dns, host


def resolve_url(cfg: dict, root: Path, override: str = "") -> str:
    if override:
        return override.rstrip("/")
    net = cfg.get("network") or {}
    mode = str(net.get("mode", "local")).strip().lower()
    port = int(net.get("port", 8000))
    if "tailscale" in mode:
        dns, host = tailscale_dns()
        local_name = (os.uname().nodename if hasattr(os, "uname") else "").lower()
        is_this_server = bool(local_name) and (
            host.lower() == local_name or dns.split(".", 1)[0].lower() == local_name
        )
        if dns and not is_this_server:
            return f"https://{dns}:{int(net.get('tailscale_port', 8443))}"
    return f"http://127.0.0.1:{port}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument("--out", default="~/.config/mem0-nano/client.env")
    parser.add_argument("--stdout", action="store_true", help="print the URL and masked summary only")
    parser.add_argument("--url", default="", help="force MEM0_URL instead of auto-resolving")
    args = parser.parse_args(argv)
    root = Path(args.root)
    cfg = deploy_config.load_config(root)
    errors = deploy_config.validate(cfg)
    if errors:
        for err in errors:
            print(f"error: {err}", file=sys.stderr)
        return 1
    token, source = deploy_config.resolve_token(cfg, root, migrate=False)
    url = resolve_url(cfg, root, args.url)
    default_user = str((cfg.get("deployment") or {}).get("default_user", "me"))
    values = {
        "MEM0_URL": url,
        "MEM0_API_KEY": token,
        "MEM0_DEFAULT_USER": default_user,
        "MEM0_HOST": os.uname().nodename if hasattr(os, "uname") else "unknown-host",
    }
    out_path = Path(os.path.expanduser(args.out))
    if not args.stdout:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        text = "".join(f"{key}={value}\n" for key, value in values.items())
        tmp = out_path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        tmp.replace(out_path)
    print(f"url={url} user={default_user} token_present={bool(token)} ({source}) -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
