#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "mcp>=1.2.0,<2",
#   "httpx>=0.27.0",
# ]
# ///

import json
import os
import platform
from typing import Any, Optional

import httpx
from mcp.server.fastmcp import FastMCP

def _load_client_env() -> dict[str, str]:
    """Read ~/.config/mem0-nano/client.env (written by scripts/client-config.py)."""
    values: dict[str, str] = {}
    try:
        with open(os.path.expanduser("~/.config/mem0-nano/client.env"), encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return values


_CLIENT_ENV = _load_client_env()


def _cfg(name: str, fallback: str = "") -> str:
    return (os.getenv(name) or _CLIENT_ENV.get(name) or fallback).strip()


MEM0_URL = _cfg("MEM0_URL", "http://127.0.0.1:8000").rstrip("/")


def _load_api_key() -> str:
    key = _cfg("MEM0_API_KEY")
    if key:
        return key
    for path in (
        os.path.expanduser("~/.config/mem0/token"),
        os.path.expanduser("~/.local/share/mem0/token"),
    ):
        try:
            with open(path, "r", encoding="utf-8") as f:
                key = f.read().strip()
            if key:
                return key
        except (FileNotFoundError, OSError):
            continue
    return ""


MEM0_API_KEY = _load_api_key()
MEM0_HOST = _cfg("MEM0_HOST", platform.node() or "unknown-host")
MEM0_OS = _cfg("MEM0_OS", platform.system().lower())
MEM0_AGENT = _cfg("MEM0_AGENT", "unknown-agent")
DEFAULT_USER_ID = _cfg("MEM0_DEFAULT_USER", "me")

mcp = FastMCP("mem0-bridge")


def _headers() -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "X-Client-Host": MEM0_HOST,
        "X-Client-Agent": MEM0_AGENT,
    }
    if MEM0_API_KEY and MEM0_API_KEY.lower() != "none":
        headers["Authorization"] = f"Bearer {MEM0_API_KEY}"
    return headers


def _resolve_scope(scope: str) -> tuple[str, dict[str, Any]]:
    """Map scope to (user_id, metadata). proj-* is kept as project metadata (not a separate user)."""
    scope = (scope or DEFAULT_USER_ID).strip() or DEFAULT_USER_ID
    if scope.startswith("proj-"):
        return DEFAULT_USER_ID, {"project": scope}
    return scope, {}


@mcp.tool()
async def add_memory(
    text: str,
    scope: str = DEFAULT_USER_ID,
    tags: Optional[list[str]] = None,
    infer: bool = False,
) -> str:
    """Guarda un hecho atómico o decisión importante en la memoria persistente compartida.

    Args:
        text: Resumen claro y conciso (1-2 oraciones) del hecho, preferencia o solución a recordar.
        scope: 'xharlse' para preferencias globales/personales, o 'proj-<nombre>' para un proyecto.
        tags: Etiquetas opcionales (ej. ['cad', 'freecad']).
        infer: Si True, el servidor extrae/normaliza con LLM (EXTRACT_MODE del server). Default False (guardado literal), compatible con el flujo existente.
    """
    user_id, extra = _resolve_scope(scope)
    metadata: dict[str, Any] = {"host": MEM0_HOST, "os": MEM0_OS, "agent": MEM0_AGENT, **extra}
    if tags:
        metadata["tags"] = ",".join(tags)

    payload: dict[str, Any] = {
        "text": text,
        "user_id": user_id,
        "agent_id": MEM0_AGENT,
        "metadata": metadata,
        "infer": infer,
    }

    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            resp = await client.post(f"{MEM0_URL}/add", json=payload, headers=_headers())
            resp.raise_for_status()
            data = resp.json() if resp.content else {}
        except httpx.HTTPError as exc:
            return f"Error al guardar memoria en {MEM0_URL}: {exc}"

    task_id = data.get("task_id") if isinstance(data, dict) else None
    status = data.get("status") if isinstance(data, dict) else None
    detail = f"task_id={task_id}" if task_id else "sin task_id"
    if status:
        detail = f"status={status}, {detail}"
    return f"Memoria enviada (scope='{scope}', host='{MEM0_HOST}', agent='{MEM0_AGENT}', infer={infer}, {detail})."


@mcp.tool()
async def get_task(task_id: str) -> str:
    """Consulta el estado de una escritura encolada en Mem0 (POST /add devuelve task_id).

    Args:
        task_id: ID de tarea devuelto por add_memory.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            resp = await client.get(f"{MEM0_URL}/tasks/{task_id}", headers=_headers())
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            return f"Error al consultar tarea {task_id} en {MEM0_URL}: {exc}"

    if not isinstance(data, dict):
        return str(data)
    task = data.get("task") if isinstance(data.get("task"), dict) else data
    status = task.get("status", data.get("status", "?"))
    parts = [f"task_id={task_id}", f"status={status}"]
    for k in ("result_count", "chunk_count", "latency_ms", "error", "detail", "memory_ids"):
        v = task.get(k, data.get(k))
        if v not in (None, "", []):
            parts.append(f"{k}={v}")
    # show memory ids from events if present
    events = task.get("events")
    if isinstance(events, list) and events:
        ids = [e.get("id") for e in events if isinstance(e, dict) and e.get("id")]
        if ids:
            parts.append(f"ids={ids[:5]}")
    return " ".join(parts)


@mcp.tool()
async def list_memories(
    scope: str = DEFAULT_USER_ID,
    local_only: bool = False,
    limit: int = 20,
    offset: int = 0,
    as_of: Optional[str] = None,
    include_superseded: bool = False,
) -> str:
    """Lista memorias almacenadas en Mem0 para un scope (útil para auditar o limpiar).

    Args:
        scope: user_id/scope a listar ('xharlse' o 'proj-<nombre>').
        local_only: Si True, filtra por este host (MEM0_HOST).
        limit: Máximo de memorias a devolver (por defecto 20).
        offset: Desplazamiento sobre el listado ya filtrado (por defecto 0).
        as_of: Fecha ISO8601; devuelve solo las filas válidas en ese instante.
        include_superseded: Si True, incluye las revisiones ya superseded.
    """
    user_id, extra = _resolve_scope(scope)
    params: dict[str, Any] = {"user_id": user_id, "limit": limit}
    if local_only:
        params["host"] = MEM0_HOST
    if extra.get("project"):
        params["project"] = extra["project"]
    if offset:
        params["offset"] = offset
    if as_of:
        params["as_of"] = as_of
    if include_superseded:
        params["include_superseded"] = "true"
    async with httpx.AsyncClient(timeout=20.0) as client:
        try:
            resp = await client.get(f"{MEM0_URL}/memories", params=params, headers=_headers())
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            return f"Error al listar memorias en {MEM0_URL}: {exc}"

    mems = []
    if isinstance(data, dict):
        mems = data.get("memories") or data.get("results") or []
        if not mems and isinstance(data.get("result"), dict):
            mems = data["result"].get("memories") or data["result"].get("results") or []
        if not mems and isinstance(data.get("result"), list):
            mems = data["result"]
    elif isinstance(data, list):
        mems = data
    if not mems:
        return f"Sin memorias en scope='{scope}' (local_only={local_only})."

    lines = [f"{len(mems)} memoria(s) en scope='{scope}':"]
    for m in mems:
        if not isinstance(m, dict):
            lines.append(f"- {m}")
            continue
        mid = m.get("id") or m.get("memory_id") or "?"
        text = (m.get("memory") or m.get("text") or "").strip()
        meta = m.get("metadata") or {}
        origin = f"{meta.get('host', '?')}/{meta.get('agent', m.get('agent_id', '?'))}"
        project = meta.get('project')
        suffix = f" project={project}" if project else ""
        if meta.get("status"):
            suffix += f" status={meta['status']} rev={meta.get('rev', '?')}"
        lines.append(f"- [{mid}] {text} (origen: {origin}{suffix})")
    return "\n".join(lines)


@mcp.tool()
async def get_memory(memory_id: str) -> str:
    """Obtiene una memoria por ID (incluye metadata/provenance)."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            resp = await client.get(f"{MEM0_URL}/memories/{memory_id}", headers=_headers())
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            return f"Error al obtener memoria {memory_id} en {MEM0_URL}: {exc}"
    result = data.get("result") if isinstance(data, dict) else data
    if not isinstance(result, dict):
        return str(result)
    meta = result.get("metadata") or {}
    prov_keys = {k: v for k, v in meta.items() if str(k).startswith("prov_") or k in ("project", "tags", "host", "os", "agent")}
    return "id=" + str(result.get('id')) + "\nmemory=" + str(result.get('memory')) + "\nmetadata=" + json.dumps(prov_keys, ensure_ascii=False)


@mcp.tool()
async def update_memory(memory_id: str, text: Optional[str] = None, project: Optional[str] = None, tags: Optional[list[str]] = None, supersedes: Optional[str] = None) -> str:
    """Actualiza una memoria existente (texto y/o metadata). Usar para corregir/superseder hechos."""
    payload: dict[str, Any] = {"metadata": {}}
    if text:
        payload["text"] = text
    if project:
        payload["metadata"]["project"] = project
    if tags:
        payload["metadata"]["tags"] = ",".join(tags)
    if supersedes:
        payload["supersedes"] = supersedes
    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            resp = await client.patch(f"{MEM0_URL}/memories/{memory_id}", json=payload, headers=_headers())
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            return f"Error al actualizar memoria {memory_id} en {MEM0_URL}: {exc}"
    return f"updated id={memory_id} result={(data.get('result') if isinstance(data, dict) else data)}"


@mcp.tool()
async def memory_history(memory_id: str) -> str:
    """Muestra historial de cambios de una memoria (ADD/UPDATE/DELETE)."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            resp = await client.get(f"{MEM0_URL}/memories/{memory_id}/history", headers=_headers())
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            return f"Error al obtener historial {memory_id} en {MEM0_URL}: {exc}"
    result = data.get("result") if isinstance(data, dict) else data
    return json.dumps(result, ensure_ascii=False, indent=2)[:8000]


@mcp.tool()
async def delete_memories(ids: list[str]) -> str:
    """Borra memorias por id en Mem0 (usa POST /memories/delete). Pide confirmación al usuario antes de usarla.

    Args:
        ids: Lista de IDs de memoria a borrar (obtenidos de list_memories o get_task).
    """
    if not ids:
        return "No se borró nada: lista de ids vacía."
    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            resp = await client.post(f"{MEM0_URL}/memories/delete", json={"ids": ids}, headers=_headers())
            resp.raise_for_status()
            data = resp.json() if resp.content else {}
        except httpx.HTTPError as exc:
            return f"Error al borrar memorias en {MEM0_URL}: {exc}"

    if isinstance(data, dict):
        deleted = data.get("deleted") or []
        errors = data.get("errors") or []
        parts = [f"borradas={len(deleted)}"]
        if errors:
            parts.append(f"errores={errors}")
        return " ".join(parts)
    return str(data)


@mcp.tool()
async def get_lineage(memory_id: str) -> str:
    """Muestra la cadena de revisiones de una memoria (supersedes/superseded_by, rev, validez)."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            resp = await client.get(f"{MEM0_URL}/memories/{memory_id}/lineage", headers=_headers())
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            return f"Error al obtener lineage de {memory_id} en {MEM0_URL}: {exc}"
    result = data.get("result") if isinstance(data, dict) else data
    return json.dumps(result, ensure_ascii=False, indent=2)[:8000]


@mcp.tool()
async def search_memory(
    query: str,
    scope: str = DEFAULT_USER_ID,
    local_only: bool = False,
    limit: int = 5,
    as_of: Optional[str] = None,
    include_superseded: bool = False,
) -> str:
    """Busca recuerdos relevantes en la memoria persistente compartida entre equipos y agentes.

    Args:
        query: Consulta semántica en lenguaje natural.
        scope: 'xharlse' para el perfil global, o 'proj-<nombre>' para un proyecto.
        local_only: Si es True, filtra solo memorias guardadas desde este equipo (MEM0_HOST).
        limit: Número máximo de resultados (por defecto 5).
        as_of: Fecha ISO8601; busca solo entre las filas válidas en ese instante.
        include_superseded: Si True, incluye resultados ya superseded.
    """
    user_id, extra = _resolve_scope(scope)
    payload: dict[str, Any] = {"query": query, "user_id": user_id, "limit": limit}
    if local_only:
        payload["host"] = MEM0_HOST
    if extra.get("project"):
        payload["project"] = extra["project"]
    if as_of:
        payload["as_of"] = as_of
    if include_superseded:
        payload["include_superseded"] = True

    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            resp = await client.post(f"{MEM0_URL}/search", json=payload, headers=_headers())
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            return f"Error al consultar memoria en {MEM0_URL}: {exc}"

    results = data
    if isinstance(data, dict):
        if isinstance(data.get("results"), list):
            results = data["results"]
        elif isinstance(data.get("result"), dict) and isinstance(data["result"].get("results"), list):
            results = data["result"]["results"]
        elif isinstance(data.get("result"), list):
            results = data["result"]
    if not isinstance(results, list) or not results:
        return f"Sin memorias relevantes en scope='{scope}' (local_only={local_only})."

    lines = []
    for idx, item in enumerate(results, 1):
        if not isinstance(item, dict):
            lines.append(f"{idx}. {item}")
            continue
        mem_text = item.get("memory") or item.get("text") or str(item)
        meta = item.get("metadata") or {}
        origin = f"{meta.get('host', '?')}/{meta.get('agent', item.get('agent_id', '?'))}"
        project = meta.get('project')
        mid = item.get('id') or item.get('memory_id')
        score = item.get("score")
        score_str = f" [score: {score:.2f}]" if isinstance(score, (int, float)) else ""
        if item.get("entity_hits"):
            score_str += f" [entities: {item['entity_hits']}]"
        proj_str = f" [project: {project}]" if project else ""
        id_str = f" [id: {mid}]" if mid else ""
        lines.append(f"{idx}. {mem_text} (origen: {origin}){proj_str}{id_str}{score_str}")

    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run(transport="stdio")
