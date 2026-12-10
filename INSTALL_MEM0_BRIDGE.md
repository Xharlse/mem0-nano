# Task: Install and Configure the Unified mem0-nano MCP Client for OpenCode and Hermes

Configure this client machine to connect centrally to the self-hosted Mem0
server (`https://<host>.ts.net:8443`), leaving a local MCP bridge
(`mem0-bridge`) ready that exposes the `add_memory` and `search_memory`
tools.

> **Prerequisite:** This guide requires an accessible mem0-nano server
> (at `https://<host>.ts.net:8443`, or `http://127.0.0.1:8000` on the
> server itself) and its `MEM0_API_KEY` (Bearer token), or `"none"` if
> the server has authentication disabled.

Hermes is **optional**: if it is not installed, the installation ends at
step 4 and Hermes can be added later with the same command from step 5.

> **Shipped bridge (preferred):** the repository now includes
> `clients/mem0_mcp_bridge.py` (same tools, plus `client.env` support).
> On the server, run `python3 scripts/client-config.py` to resolve the
> tailnet URL and write `~/.config/mem0-nano/client.env` (mode 600) with
> `MEM0_URL`, `MEM0_API_KEY` and `MEM0_DEFAULT_USER`; copy that bridge to
> `~/.local/bin/mem0_mcp_bridge.py`. Environment variables still override
> `client.env`, and no server hostname or token is baked into the repo
> bridge. The inline listing in step 3 below is kept as a fallback.

## 0. Requirements

- Linux/macOS with Python >= 3.11 available (uv manages it) or Windows with
  PowerShell.
- `curl` and access to PyPI (so that uv can resolve `mcp` and `httpx`).
- The Mem0 server accessible over Tailscale. If the client does not resolve
  the tailnet name, see the `MEM0_URL` note in step 4.

## 1. Gather This Machine's Parameters

Before writing any files, check whether the `MEM0_HOST` and `MEM0_API_KEY`
variables already exist in the environment:

```bash
printenv | grep -E '^MEM0_(HOST|API_KEY)=' || echo "not configured"
```

If they do not exist, stop and ask the user:

1. What unique identifier should be assigned to this machine for `MEM0_HOST`?
   (e.g. `my-laptop`, `workstation-win`, `laptop`).
2. What is the server's `MEM0_API_KEY` (Bearer token)? If the server does
   not have a token enabled yet, use `"none"`.

Automatically detect the operating system and the user's `HOME`:

```bash
. /etc/os-release 2>/dev/null && echo "OS=$ID"      # cachyos / arch / ubuntu...
echo "HOME=$HOME"
echo "HOSTNAME=$(hostname)"
python3 -c 'import platform; print("platform.node()=", platform.node())'
```

## 2. Verify the `uv` Dependency

```bash
uv --version || echo "uv not installed"
```

- **Linux/macOS** (official Astral installer, no sudo):

  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"     # uv ends up in ~/.local/bin
  ```

- **Arch/CachyOS** (alternative with pacman, if the user prefers it):

  ```bash
  sudo pacman -S --needed uv
  ```

- **Windows** (PowerShell):

  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```

Verify again with `uv --version`. Note the absolute path to the binary
(`command -v uv`, normally `~/.local/bin/uv`); it is used in the client
configuration so as not to depend on the service's `PATH`.

## 3. Create the MCP Bridge (`mem0_mcp_bridge.py`)

Create the `~/.local/bin` directory (or `%USERPROFILE%\.local\bin` on
Windows) and write the `mem0_mcp_bridge.py` file with this exact code. The
inline PEP 723 metadata lets `uv` manage the dependencies automatically:

```python
#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "mcp>=2.0.0,<3",
#   "httpx>=0.27.0",
# ]
# ///

import os
import platform
from typing import Any, Optional
import httpx
from mcp.server.mcpserver import MCPServer

MEM0_URL = os.getenv("MEM0_URL", "https://<host>.ts.net:8443").rstrip("/")
MEM0_API_KEY = os.getenv("MEM0_API_KEY", "").strip()
MEM0_HOST = os.getenv("MEM0_HOST", platform.node() or "unknown-host").strip()
MEM0_OS = os.getenv("MEM0_OS", platform.system().lower()).strip()
MEM0_AGENT = os.getenv("MEM0_AGENT", "unknown-agent").strip()
DEFAULT_USER_ID = os.getenv("MEM0_DEFAULT_USER", "me").strip()

mcp = MCPServer("mem0-bridge")


def _headers() -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "X-Client-Host": MEM0_HOST,
        "X-Client-Agent": MEM0_AGENT,
    }
    if MEM0_API_KEY and MEM0_API_KEY.lower() != "none":
        headers["Authorization"] = f"Bearer {MEM0_API_KEY}"
    return headers


@mcp.tool()
async def add_memory(
    text: str,
    scope: str = DEFAULT_USER_ID,
    tags: Optional[list[str]] = None,
) -> str:
    """Store an atomic fact or important decision in the shared persistent memory.

    Args:
        text: Clear, concise summary (1-2 sentences) of the fact, preference, or solution to remember. Do not send raw logs or extensive code.
        scope: Scope of the memory. Use the default user ID for global/personal preferences or 'proj-<name>' for the context of a specific project.
        tags: Optional tags to classify the memory (e.g. ['cad', 'freecad']).
    """
    metadata: dict[str, Any] = {
        "host": MEM0_HOST,
        "os": MEM0_OS,
        "agent": MEM0_AGENT,
    }
    if tags:
        metadata["tags"] = ",".join(tags)

    payload = {
        "text": text,
        "user_id": scope,
        "agent_id": MEM0_AGENT,
        "metadata": metadata,
    }

    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            resp = await client.post(f"{MEM0_URL}/add", json=payload, headers=_headers())
            resp.raise_for_status()
            return f"Memory stored successfully (scope='{scope}', host='{MEM0_HOST}', agent='{MEM0_AGENT}')."
        except httpx.HTTPError as exc:
            return f"Error saving memory to {MEM0_URL}: {exc}"


@mcp.tool()
async def search_memory(
    query: str,
    scope: str = DEFAULT_USER_ID,
    local_only: bool = False,
    limit: int = 5,
) -> str:
    """Search for relevant memories in the persistent memory shared across all machines and agents.

    Args:
        query: Natural-language semantic query about what you need to remember.
        scope: Scope to search in (the default user ID for the global profile, or 'proj-<name>' for a project).
        local_only: If True, filter to memories saved only from this physical machine (MEM0_HOST). Use it only for local paths, hardware, or services specific to this machine.
        limit: Maximum number of results (default 5).
    """
    payload: dict[str, Any] = {
        "query": query,
        "user_id": scope,
        "limit": limit,
    }
    if local_only:
        payload["host"] = MEM0_HOST

    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            resp = await client.post(f"{MEM0_URL}/search", json=payload, headers=_headers())
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            return f"Error querying memory at {MEM0_URL}: {exc}"

    body = data
    if isinstance(body, dict) and isinstance(body.get("result"), dict):
        body = body["result"]
    results = body.get("results", body) if isinstance(body, dict) else body
    if not isinstance(results, list):
        results = []
    if not results:
        return f"No relevant memories in scope='{scope}' (local_only={local_only})."

    lines = []
    for idx, item in enumerate(results, 1):
        mem_text = item.get("memory") or item.get("text") or str(item)
        meta = item.get("metadata") or {}
        origin = f"{meta.get('host', '?')}/{meta.get('agent', item.get('agent_id', '?'))}"
        score = item.get("score")
        score_str = f" [score: {score:.2f}]" if isinstance(score, (int, float)) else ""
        lines.append(f"{idx}. {mem_text} (origin: {origin}){score_str}")

    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run(transport="stdio")
```

On Linux/macOS make it executable and validate the syntax:

```bash
mkdir -p ~/.local/bin
chmod 755 ~/.local/bin/mem0_mcp_bridge.py
python3 -m py_compile ~/.local/bin/mem0_mcp_bridge.py && echo "syntax OK"
```

Smoke test (installs the dependencies the first time; ends with EOF on stdin):

```bash
printf '' | timeout 180 ~/.local/bin/uv run --script ~/.local/bin/mem0_mcp_bridge.py
```

## 4. Configure OpenCode (Global MCP)

### 4.1 Store the Token Outside the Config

The configuration file is readable by other users; store the secret in a
separate file with 600 permissions. If you obtained the token by asking the
user, export it first (`export MEM0_API_KEY='...'`):

```bash
mkdir -p ~/.secrets && chmod 700 ~/.secrets
printf '%s' "$MEM0_API_KEY" > ~/.secrets/mem0-api-key
chmod 600 ~/.secrets/mem0-api-key
```

### 4.2 Register the Server

OpenCode V2 recommends the CLI, which preserves the rest of the configuration
and writes to `~/.config/opencode/opencode.json`:

```bash
opencode mcp add mem0 --global \
  --env MEM0_URL=https://<host>.ts.net:8443 \
  --env MEM0_HOST="$MEM0_HOST" \
  --env MEM0_OS=linux \
  --env MEM0_AGENT=opencode \
  --env 'MEM0_API_KEY={file:~/.secrets/mem0-api-key}' \
  --env MEM0_DEFAULT_USER=me \
  -- "$HOME/.local/bin/uv" run --script "$HOME/.local/bin/mem0_mcp_bridge.py"
```

Replace `$HOME` with the detected `HOME` and use the absolute path to `uv`.
On Windows the equivalent command is
`%USERPROFILE%\.local\bin\uv.exe run --script %USERPROFILE%\.local\bin\mem0_mcp_bridge.py`.

If you prefer to edit it by hand, the resulting block is:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "mem0": {
        "type": "local",
        "command": [
          "$HOME/.local/bin/uv",
          "run",
          "--script",
          "$HOME/.local/bin/mem0_mcp_bridge.py"
        ],
        "environment": {
          "MEM0_URL": "https://<host>.ts.net:8443",
          "MEM0_HOST": "machine-identifier",
          "MEM0_OS": "linux",
          "MEM0_AGENT": "opencode",
          "MEM0_API_KEY": "{file:~/.secrets/mem0-api-key}",
          "MEM0_DEFAULT_USER": "me"
        }
      }
    }
  }
}
```

In that JSON block, replace `$HOME` with the detected absolute home
directory.

> **Note on `MEM0_URL`:**
> - Remote client over Tailscale: use `https://<host>.ts.net:8443`
>   (requires MagicDNS/`CorpDNS` enabled on the client).
> - **On the server itself** with MagicDNS disabled, the tailnet name does
>   not resolve; use `MEM0_URL=http://127.0.0.1:8000` (the API listens on
>   `127.0.0.1:8000` and Tailscale Serve publishes it on `:8443`).
> - The `none` token (or an empty one) disables the `Authorization` header.

### 4.3 Verify

```bash
opencode mcp list        # should show: mem0  connected
```

The configuration reloads live; there is no need to restart OpenCode.

## 5. Hermes (Optional, Only if Installed)

This step only applies if `hermes` exists on this machine. Configure the same
bridge as a **stdio** MCP server, with the same binary/arguments from step 4
and adding `MEM0_AGENT=hermes`:

| Variable | Value |
| --- | --- |
| `MEM0_URL` | `https://<host>.ts.net:8443` (or `http://127.0.0.1:8000` on the server) |
| `MEM0_API_KEY` | token, or `none` |
| `MEM0_HOST` | machine identifier |
| `MEM0_OS` | `linux` / `windows` / `darwin` |
| `MEM0_AGENT` | `hermes` |
| `MEM0_DEFAULT_USER` | `me` |

```text
command: $HOME/.local/bin/uv run --script $HOME/.local/bin/mem0_mcp_bridge.py
transport: stdio
```

If this machine does not have Hermes, skip this step and register it when it
is installed.

## 6. End-to-End Verification

```bash
# 1) Direct API (auth enabled)
curl -s http://127.0.0.1:8000/health
# {"status":"ok","auth_enabled":true}

TOKEN=$(cat ~/.secrets/mem0-api-key)
curl -s -X POST http://127.0.0.1:8000/search \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"query":"mem0 bridge","user_id":"me","limit":3}'

# 2) From OpenCode
opencode mcp list
```

Inside OpenCode, ask the agent to use `mem0_add_memory` /
`mem0_search_memory` (or `tools.mem0.*` in Code Mode) with a simple query.
A response with memories or `No relevant memories...` confirms that the
bridge, the authentication, and the server are working.

## 7. Notes on This Version of the Installer (v2)

Corrections relative to the original document, which was truncated and broken:

1. **Complete document**: the original ended in the middle of the Python
   block; here are the OpenCode steps, optional Hermes, and verification.
2. **Working code**: artifacts were removed (URL with a Markdown link,
   growing indentation, extra closings) that prevented it from running.
3. **`mcp` 2.x**: `mcp.server.fastmcp.FastMCP` was renamed to `MCPServer`
   (`mcp.server.mcpserver`). Dependency pinned to `mcp>=2.0.0,<3`.
4. **`/search` response**: the API responds with
   `{"status":"ok","result":{"results":[...]}}`; the code now unwraps the
   `result` envelope before reading `results` (the original failed with
   *"Error executing tool"*).
5. **Secret in a 600 file** with `{file:...}` substitution: the token is no
   longer written to the configuration JSON (644).
6. **Absolute path to `uv`**: the OpenCode service does not inherit
   `~/.local/bin` in its `PATH`.
