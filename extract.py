"""Own extraction/consolidation pipeline for Mem0.

Replaces mem0's 33k-char infer prompt with a short prompt + deterministic
dedupe. Stores facts via mem0's public API (infer=False) so Chroma/history
stay intact.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("mem0-nano-api")

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://llama-router:8080/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "lfm3-1.7b")
LLM_API_KEY = os.getenv("LLM_API_KEY", "llama.cpp")

EXTRACT_PROMPT_VERSION = os.getenv("EXTRACT_PROMPT_VERSION", "v6-bilingual")
EXTRACT_MAX_TOKENS = int(os.getenv("EXTRACT_MAX_TOKENS", "320"))
EXTRACT_TEMPERATURE = float(os.getenv("EXTRACT_TEMPERATURE", "0"))
EXTRACT_MAX_FACTS = int(os.getenv("EXTRACT_MAX_FACTS", "10"))
MAX_ADD_CHARS = int(os.getenv("MAX_ADD_CHARS", "6000"))
ADJUDICATE_MAX_TOKENS = int(os.getenv("ADJUDICATE_MAX_TOKENS", "180"))

# Similarity thresholds over mem0 search score (higher = closer). Calibrate.
SIM_NOOP = float(os.getenv("EXTRACT_SIM_NOOP", "0.92"))
SIM_RELATED = float(os.getenv("EXTRACT_SIM_RELATED", "0.70"))
MAX_ADJUDICATIONS = int(os.getenv("EXTRACT_MAX_ADJUDICATIONS", "3"))

# chain: supersede old rows (append-only revision graph, default).
# inplace: overwrite text in place (legacy/rollback behavior).
EXTRACT_SUPERSEDE = os.getenv("EXTRACT_SUPERSEDE", "chain").strip().lower()
TEMPORAL_RECONCILE = os.getenv("TEMPORAL_RECONCILE", "1").strip().lower() in {"1", "true", "yes", "on"}

# Prompt language for extraction/adjudication: auto (detect from the text),
# es or en to force one language's prompt for every call.
EXTRACT_PROMPT_LANG = os.getenv("EXTRACT_PROMPT_LANG", "auto").strip().lower()

EXTRACTION_PROMPT = """Extract durable, atomic facts from the text. Rules:
- Only what the text explicitly states; do not invent or complete anything.
- Ignore greetings, opinions, questions and ephemeral context.
- Do not extract small talk, thanks, or past activities with no operational value.
- One fact per entry, written in the same language as the source text (Spanish or English), at most 25 words.
- Each fact must be a complete sentence with an explicit subject: which entity and which value.
- Split compound sentences: one fact per claim (e.g. a version/port in one fact, how a job runs in another).
- Do not start with "now", "no longer", "ahora", "ya no" or extract fragments; include the subject from the text.
- Preserve literal paths, versions, ports, names and numbers.
- If the text corrects a value, extract only the corrected value, but with its subject.
- If there are no durable facts, return {"facts": []}.
- Small talk, greetings, thanks and ephemeral past activities are never facts.
Example: "The nightly backup runs at 03:30 UTC with restic from /srv/app." -> {"facts": ["The nightly backup runs at 03:30 UTC with restic from /srv/app."]}
Small talk is not a fact: "Hi, thanks for the help!" -> {"facts": []}."""

FACTS_SCHEMA = {
    "type": "object",
    "properties": {
        "facts": {
            "type": "array",
            "maxItems": EXTRACT_MAX_FACTS,
            "items": {"type": "string", "minLength": 5, "maxLength": 280},
        }
    },
    "required": ["facts"],
    "additionalProperties": False,
}

ADJUDICATE_PROMPT = """Compare an existing MEMORY with a NEW FACT.
Reply with JSON ONLY.
Rules:
- "NOOP": the NEW FACT is already contained in the MEMORY, or it is the same information worded differently. Do not add duplicates.
- "UPDATE": the NEW FACT corrects or replaces a concrete value in the MEMORY (number, path, version, status).
- "ADD": the NEW FACT adds information that the MEMORY does not contain.
If you are torn between ADD and NOOP, choose NOOP.
For UPDATE, "merged" must be ONE single canonical sentence with the correct final value (without mentioning the old value, without "NEW FACT", without copying the whole memory).
Write "merged" in the same language as the NEW FACT.
Fields: {"decision":"ADD|UPDATE|NOOP","merged":"final text or empty"}"""

# Spanish prompts (verbatim pre-bilingual versions). The small extraction
# model follows the Spanish prompt more reliably on Spanish text, so the
# pipeline picks the prompt language from the input text (EXTRACT_PROMPT_LANG).
EXTRACTION_PROMPT_ES = """Extrae hechos duraderos y atómicos del texto. Reglas:
- Solo lo que el texto afirma explícitamente; no inventes ni completes.
- Ignora saludos, opiniones, preguntas y contexto efímero.
- No extraigas charla social, agradecimientos, ni actividades pasadas sin valor operativo.
- Un hecho por entrada, en español, máximo 25 palabras.
- Cada hecho debe ser una frase completa con sujeto explícito: qué entidad y qué valor.
- No empieces con "ahora", "ya no" ni extraigas fragmentos; incluye el sujeto del texto.
- Conserva literales rutas, versiones, puertos, nombres y cifras.
- Si el texto corrige un dato, extrae solo el valor corregido, pero con su sujeto.
- Si no hay hechos duraderos, devuelve {"facts": []}."""

ADJUDICATE_PROMPT_ES = """Compara una MEMORIA existente con un HECHO NUEVO.
Responde SOLO JSON.
Reglas:
- "NOOP": el HECHO NUEVO ya está contenido en la MEMORIA, o es la misma información redactada distinto. No añadas duplicados.
- "UPDATE": el HECHO NUEVO corrige o reemplaza un valor concreto de la MEMORIA (número, ruta, versión, estado).
- "ADD": el HECHO NUEVO aporta información nueva que la MEMORIA no contiene.
Si dudas entre ADD y NOOP, elige NOOP.
Para UPDATE, "merged" debe ser UNA sola frase canónica con el valor final correcto (sin mencionar el valor viejo, sin "HECHO NUEVO", sin copiar la memoria entera).
Campos: {"decision":"ADD|UPDATE|NOOP","merged":"texto final o vacío"}"""

_BUILTIN_EXTRACTION_PROMPT = EXTRACTION_PROMPT
_BUILTIN_EXTRACTION_PROMPT_ES = EXTRACTION_PROMPT_ES
_BUILTIN_ADJUDICATE_PROMPT = ADJUDICATE_PROMPT
_BUILTIN_ADJUDICATE_PROMPT_ES = ADJUDICATE_PROMPT_ES

# --- prompts.json (customizable prompts, no extra dependencies) ----------
# Default: prompts.json next to this module. EXTRACT_PROMPTS_FILE overrides
# the path. An explicit file must exist and validate; when no file is found
# at the default path the builtin constants above act as fallback.
EXTRACT_PROMPTS_FILE = os.getenv("EXTRACT_PROMPTS_FILE", "").strip()


def _fallback_prompts_data() -> dict[str, Any]:
    return {
        "version": "v6-bilingual",
        "extraction": {"en": _BUILTIN_EXTRACTION_PROMPT, "es": _BUILTIN_EXTRACTION_PROMPT_ES},
        "adjudicate": {
            "en": _BUILTIN_ADJUDICATE_PROMPT,
            "es": _BUILTIN_ADJUDICATE_PROMPT_ES,
            "labels": {
                "en": {"memory": "MEMORY", "fact": "NEW FACT"},
                "es": {"memory": "MEMORIA", "fact": "HECHO NUEVO"},
            },
        },
    }


def _require_str(data: Any, *keys: str, source: str) -> str:
    cur: Any = data
    for key in keys:
        if not isinstance(cur, dict) or key not in cur:
            raise ValueError(
                f"prompts file {source}: missing required key {'.'.join(keys)!r}")
        cur = cur[key]
    if not isinstance(cur, str) or not cur.strip():
        raise ValueError(
            f"prompts file {source}: {'.'.join(keys)!r} must be a non-empty string")
    return cur


def _validate_prompts_data(data: Any, source: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError(f"prompts file {source}: top level must be a JSON object")
    if "version" in data and not isinstance(data["version"], str):
        raise ValueError(f"prompts file {source}: 'version' must be a string")
    for lang in ("en", "es"):
        _require_str(data, "extraction", lang, source=source)
        _require_str(data, "adjudicate", lang, source=source)
        _require_str(data, "adjudicate", "labels", lang, "memory", source=source)
        _require_str(data, "adjudicate", "labels", lang, "fact", source=source)
    return data


def _load_prompts_data(path: str | Path | None = None) -> dict[str, Any]:
    """Load and validate prompts.json.

    ``path`` (or EXTRACT_PROMPTS_FILE) makes the file explicit: it must
    exist and validate. Without either, a missing default file falls back
    to the builtin constants.
    """
    explicit = path is not None or bool(EXTRACT_PROMPTS_FILE)
    if path is not None:
        prompts_path = Path(path)
    elif EXTRACT_PROMPTS_FILE:
        prompts_path = Path(EXTRACT_PROMPTS_FILE)
    else:
        prompts_path = Path(__file__).resolve().parent / "prompts.json"
    if not prompts_path.is_file():
        if explicit:
            raise RuntimeError(f"prompts file not found: {prompts_path}")
        return _fallback_prompts_data()
    try:
        data = json.loads(prompts_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"invalid prompts JSON in {prompts_path}: {exc}") from exc
    try:
        return _validate_prompts_data(data, str(prompts_path))
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc


PROMPTS_DATA = _load_prompts_data()
EXTRACTION_PROMPT = PROMPTS_DATA["extraction"]["en"]
EXTRACTION_PROMPT_ES = PROMPTS_DATA["extraction"]["es"]
ADJUDICATE_PROMPT = PROMPTS_DATA["adjudicate"]["en"]
ADJUDICATE_PROMPT_ES = PROMPTS_DATA["adjudicate"]["es"]
# Env wins over the JSON version; see docs/CONFIGURATION.md.
EXTRACT_PROMPT_VERSION = os.getenv("EXTRACT_PROMPT_VERSION", "").strip() or str(
    PROMPTS_DATA.get("version") or "v6-bilingual")


ADJUDICATE_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["ADD", "UPDATE", "NOOP"]},
        "merged": {"type": "string"},
    },
    "required": ["decision", "merged"],
    "additionalProperties": False,
}

STOPWORDS = {
    "a", "al", "algo", "ante", "con", "de", "del", "el", "en", "es", "esta",
    "este", "fue", "ha", "la", "las", "lo", "los", "me", "mi", "muy", "no",
    "para", "por", "que", "se", "su", "un", "una", "y", "ya", "o", "u", "si",
    "son", "como", "mas", "más", "pero", "sin", "desde", "hasta", "ahora",
    "tambien", "también", "solo", "sólo", "hay", "fue", "ser", "the", "and",
    "to", "of", "in", "is", "it", "on", "with", "for", "at", "by",
    # English stopwords (mirrors the Spanish set above).
    "a", "an", "are", "as", "be", "been", "being", "was", "were", "has",
    "have", "had", "will", "would", "can", "could", "should", "may", "must",
    "does", "did", "do", "not", "no", "or", "but", "if", "then", "than",
    "that", "this", "these", "those", "there", "here", "now", "also",
    "only", "just", "very", "more", "most", "other", "some", "any", "each",
    "from", "into", "without", "over", "under", "after", "before", "when",
    "while", "where", "which", "who", "its", "per", "via",
}


def _post_chat(messages: list[dict[str, str]], *, schema: dict, name: str,
               max_tokens: int, temperature: float = 0) -> dict[str, Any]:
    body = {
        "model": LLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": name, "strict": True, "schema": schema},
        },
    }
    req = urllib.request.Request(
        f"{LLM_BASE_URL}/chat/completions",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {LLM_API_KEY}",
        },
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        return json.loads(resp.read())


def _chat_json(messages: list[dict[str, str]], *, schema: dict, name: str,
               max_tokens: int, stats: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    last_err: Exception | None = None
    content = ""
    for attempt in range(2):
        try:
            raw = _post_chat(messages, schema=schema, name=name,
                             max_tokens=max_tokens, temperature=EXTRACT_TEMPERATURE)
            if stats is not None:
                stats["llm_calls"] = int(stats.get("llm_calls", 0)) + 1
                usage = raw.get("usage") or {}
                stats["prompt_tokens"] = int(stats.get("prompt_tokens", 0)) + int(usage.get("prompt_tokens") or 0)
                stats["completion_tokens"] = int(stats.get("completion_tokens", 0)) + int(usage.get("completion_tokens") or 0)
            content = (raw.get("choices") or [{}])[0].get("message", {}).get("content") or ""
            data = json.loads(content)
            return data, raw.get("usage") or {}
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if attempt == 0:
                messages = messages + [
                    {"role": "assistant", "content": content},
                    {"role": "user", "content": "Reply with valid JSON only, following the schema."},
                ]
    raise RuntimeError(f"JSON parse failed: {last_err}")


def normalize(text: str) -> str:
    text = (text or "").lower().strip()
    text = re.sub(r"[`\"'']", "", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s*([:/=,])\s*", r"\1", text)
    return text.strip(" .")


def content_tokens(text: str) -> set[str]:
    # Tokenize the raw lowercased text (no normalize): removing spaces around
    # "/" fused tokens like "hacia" + "/mnt/..." into one content token.
    toks = re.findall(r"[a-z0-9áéíóúñü./:_-]+", (text or "").lower())
    out = set()
    for t in toks:
        t = t.rstrip(".,")
        if len(t) > 1 and t not in STOPWORDS:
            out.add(t)
    return out


def id_tokens(text: str) -> set[str]:
    # numbers, versions, ports, paths, uuids-like
    return set(re.findall(r"\b\d[\d.]*\b|/[^\s]+|[a-f0-9]{8,}", (text or "").lower()))


def exact_hash(text: str) -> str:
    return hashlib.md5(normalize(text).encode("utf-8")).hexdigest()


_HARD_TOKEN = re.compile(r'(?<![\w/])(?:https?://[^\s`"\']+|[A-Za-z0-9_.:-]*[/_.:-][A-Za-z0-9_.:/-]+|--?[A-Za-z][A-Za-z0-9_-]*|\d[\d.:]*[A-Za-z0-9_.:-]*)')
_NEGATION = re.compile(
    r"\b(?:ya no|no usa|no se usa|no es|no longer|not anymore|removed|deleted|disabled|"
    r"deprecated|dejó de|dejo de|desactiv\w*|elimin\w*|is no longer|are no longer|"
    r"was removed|were removed|has been removed|have been removed|is not|are not|"
    r"retired|decommissioned|shut\w*\s+down|no\s+longer\s+(?:runs|uses|listens|serves))\b",
    re.I,
)

def _hard_tokens(text: str) -> set[str]:
    out = set()

    def _add(t: str) -> None:
        t = t.strip(".,;:()[]\"'`").lower()
        # Plain two-digit numbers (versions, ports like 17/80) are literals
        # too; single digits from version fragments are not.
        if len(t) >= 3 or (len(t) == 2 and t.isdigit()):
            out.add(t)

    source = text or ""
    for m in _HARD_TOKEN.finditer(source):
        # Lowercased so literal comparisons (subset/conflict) do not depend
        # on the casing of model names, paths or hosts.
        _add(m.group(0))
    # Plain-word literals the separator-based pattern misses: camelcase /
    # acronym names (PostgreSQL, MinIO, CachyOS), alphanumeric codes
    # (lfm3) and dotted versions (2.5).
    for pat in (r"\b[A-ZÁÉ][a-záé]+\d[A-Za-z0-9_-]*\b",
                # Camelcase names not already part of a separated token
                # (PostgreSQL-17 is captured whole by the main pattern).
                r"\b[A-ZÁÉ][a-záé]+[A-Z][A-Za-z]*(?![\d-])\b",
                r"\b[A-Z]{3,}\b",
                r"\b\d+(?:\.\d+)+\b"):
        for m in re.finditer(pat, source):
            _add(m.group(0))
    return out

def _norm_token(t: str) -> str:
    return re.sub(r"[-_ ]+", " ", t.lower())


_ENTITY_URL = re.compile(r"\b(?:https?://|www\.)[^\s`\"']+")
_ENTITY_IPPORT = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d{1,5})?\b")
_ENTITY_CODE = re.compile(r"\b[A-Z][A-Za-z0-9]*\d[A-Za-z0-9]*\b")
_ENTITY_QUOTED = re.compile(r"[`'\"]([^`'\"\n]{2,60})[`'\"]")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def extract_entities(text: str) -> list[str]:
    """Deterministic entity/identifier extraction (no NER, no extra deps).

    Captures the literals that matter for dedupe/conflict: URLs, paths,
    host:port, IPv4, versions, model names, flags and quoted terms.
    """
    raw: set[str] = set(_hard_tokens(text))
    for rx in (_ENTITY_URL, _ENTITY_IPPORT, _ENTITY_CODE):
        for m in rx.finditer(text or ""):
            raw.add(m.group(0))
    for m in _ENTITY_QUOTED.finditer(text or ""):
        raw.add(m.group(1))
    out: set[str] = set()
    for token in raw:
        token = token.strip(".,;:()[]{}<>\"'`")
        token = re.sub(r"\s+", " ", token).strip().lower()
        if len(token) < 3 or token in STOPWORDS:
            continue
        out.add(token)
    return sorted(out, key=lambda s: (-len(s), s))[:12]


def entities_json(text: str) -> str:
    return json.dumps(extract_entities(text), ensure_ascii=False)


def memory_status(mem: dict[str, Any] | None) -> str:
    meta = (mem or {}).get("metadata") or {}
    return str(meta.get("status") or "active").strip().lower()


def is_superseded(mem: dict[str, Any] | None) -> bool:
    return memory_status(mem) == "superseded"


def _expand_entity_values(values: Any) -> set[str]:
    out: set[str] = set()
    for raw in values or []:
        value = str(raw).strip().lower().rstrip(".,;)")
        if not value:
            continue
        out.add(value)
        if "://" in value:
            after = value.split("://", 1)[1]
            host = after.split("/", 1)[0]
            if host:
                out.add(host)
            path = after[len(host):].strip("/")
            if path:
                out.add(path)
        elif ":" in value:
            host, _, port = value.rpartition(":")
            if host and port.isdigit():
                out.add(host)
                out.add(port)
    return {v for v in out if len(v) >= 3}


def _row_entities(row: dict[str, Any]) -> set[str]:
    raw = (row.get("metadata") or {}).get("entities")
    if raw:
        try:
            values = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            values = None
        if isinstance(values, list):
            return _expand_entity_values(values)
    return _expand_entity_values(extract_entities(row.get("memory") or ""))


def build_graph(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Honest graph payload: revision edges + memory<->entity bipartite edges.

    Only relationships already stored or deterministically derived from the
    memory text are emitted. No LLM-inferred relations. Entity edge weights
    decrease with document frequency (rare literals weigh more).
    """
    rows = [r for r in rows if isinstance(r, dict) and r.get("id")]
    ent_by_row: dict[str, set[str]] = {}
    df: dict[str, int] = {}
    for row in rows:
        ents = _row_entities(row)
        ent_by_row[str(row["id"])] = ents
        for e in ents:
            df[e] = df.get(e, 0) + 1

    def _rev(meta: dict[str, Any]) -> int:
        try:
            return int(meta.get("rev") or 1)
        except (TypeError, ValueError):
            return 1

    nodes: list[dict[str, Any]] = []
    by_id: set[str] = set()
    sorted_rows = sorted(
        rows,
        key=lambda r: (str((r.get("metadata") or {}).get("project") or ""),
                       str(r.get("created_at") or ""), str(r.get("id") or "")),
    )
    def _tags(meta: dict[str, Any]) -> list[str]:
        raw = meta.get("tags")
        if isinstance(raw, str):
            parts = raw.split(",")
        elif isinstance(raw, (list, tuple, set)):
            parts = [str(p) for p in raw]
        else:
            return []
        out: list[str] = []
        for p in parts:
            t = str(p).strip().lower()
            if t and t not in out:
                out.append(t)
        return out

    for row in sorted_rows:
        meta = row.get("metadata") or {}
        text = row.get("memory") or ""
        nodes.append({
            "id": row["id"], "kind": "memory", "label": text[:180],
            "text": text[:280], "project": meta.get("project"),
            "status": memory_status(row), "rev": _rev(meta),
            "valid_from": meta.get("valid_from") or row.get("created_at"),
            "valid_until": meta.get("valid_until"),
            "supersedes": meta.get("supersedes"),
            "superseded_by": meta.get("superseded_by"),
            "host": meta.get("host"),
            "agent": row.get("agent_id") or meta.get("agent"),
            "os": meta.get("os"),
            "tags": _tags(meta),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
            "degree": 0, "df": 1,
        })
        by_id.add(str(row["id"]))

    for name in sorted(df, key=lambda e: (-df[e], e)):
        nodes.append({
            "id": f"entity:{name}", "kind": "entity", "label": name,
            "project": None, "status": None, "rev": None,
            "valid_from": None, "valid_until": None,
            "supersedes": None, "superseded_by": None,
            "host": None, "agent": None, "os": None, "tags": [],
            "created_at": None, "updated_at": None,
            "degree": 0, "df": df[name],
        })

    edges: list[dict[str, Any]] = []
    for row in rows:
        sup = (row.get("metadata") or {}).get("supersedes")
        if sup and str(sup) in by_id:
            edges.append({"source": row["id"], "target": sup,
                          "type": "supersedes", "weight": 1.5})
    for row in rows:
        for e in sorted(ent_by_row.get(str(row["id"]), set())):
            edges.append({"source": row["id"], "target": f"entity:{e}",
                          "type": "entity",
                          "weight": round(1.0 / (df[e] ** 0.5), 3)})

    degree: dict[str, int] = {}
    for e in edges:
        degree[e["source"]] = degree.get(e["source"], 0) + 1
        degree[e["target"]] = degree.get(e["target"], 0) + 1
    for n in nodes:
        n["degree"] = degree.get(n["id"], 0)

    counts: dict[str, int] = {}
    for row in rows:
        proj = str((row.get("metadata") or {}).get("project") or "(no project)")
        counts[proj] = counts.get(proj, 0) + 1
    clusters = [{"label": k, "count": v}
                for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    return {"nodes": nodes, "edges": edges, "clusters": clusters}


def _is_negation_fact(text: str) -> bool:
    return bool(_NEGATION.search(text or ""))

def guard_literals(fact: str, source: str) -> tuple[str, list[dict[str, str]]]:
    """Repair obvious literal drift; never block the fact."""
    src = _hard_tokens(source)
    if not src:
        return fact, []
    src_norm = {_norm_token(s): s for s in src}
    issues = []
    repaired = fact
    for t in _hard_tokens(fact):
        if t in src:
            continue
        nt = _norm_token(t)
        if nt in src_norm:
            canon = src_norm[nt]
            if canon != t and canon.lower() not in repaired.lower():
                # try replacing the spaced/variant form
                # e.g. "llama serve" -> "llama-server" when source has llama-server
                variant = t.replace("-", " ").replace("_", " ")
                if variant in repaired and canon not in repaired:
                    repaired = repaired.replace(variant, canon)
                    issues.append({"type": "repaired", "from": variant, "to": canon})
                    continue
            issues.append({"type": "variant", "token": t, "source": src_norm[nt]})
            continue
        # no close match: flag but don't change
        issues.append({"type": "unverified", "token": t})
    return repaired, issues


_EPHEMERAL_FACT = re.compile(
    r"\b(?:ayer|hoy|mañana|pasado\s+mañana|buenas|buenos\s+días|buenas\s+tardes|"
    r"gracias|agradec\w*|saludos|qué\s+tal|que\s+tal|hablamos|nos\s+vemos|"
    r"estuve|estuvimos|quedamos|yesterday|today|tomorrow|thanks|thank|hello|hi|"
    r"good\s+morning|good\s+afternoon|good\s+evening|see\s+you|talk\s+soon|"
    r"día\s+anterior|dia\s+anterior)\b",
    re.I,
)


def chunk_text(text: str, max_chars: int = MAX_ADD_CHARS) -> list[str]:
    """Split long text into chunks that fit the extraction context.

    Consecutive chunks overlap by the previous chunk's last paragraph, so a
    correction at a chunk boundary still sees its subject/context. Facts
    repeated by the overlap dedupe naturally against prior chunks.
    """
    text = text.strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]
    paragraphs = [p.strip() for p in text.replace("\r\n", "\n").split("\n\n") if p.strip()]
    if not paragraphs:
        paragraphs = [text]
    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        if len(para) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            lines = [ln for ln in para.split("\n") if ln.strip()] or [para]
            buf = ""
            for ln in lines:
                if len(ln) > max_chars:
                    if buf:
                        chunks.append(buf)
                        buf = ""
                    for i in range(0, len(ln), max_chars):
                        part = ln[i:i + max_chars].strip()
                        if part:
                            chunks.append(part)
                    continue
                candidate = f"{buf}\n{ln}".strip() if buf else ln
                if len(candidate) <= max_chars:
                    buf = candidate
                else:
                    if buf:
                        chunks.append(buf)
                    buf = ln
            if buf:
                chunks.append(buf)
            continue
        candidate = f"{current}\n\n{para}".strip() if current else para
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = para
    if current:
        chunks.append(current)
    chunks = chunks or [text[:max_chars]]
    if len(chunks) > 1:
        overlapped = [chunks[0]]
        for chunk in chunks[1:]:
            prev_paras = [p.strip() for p in overlapped[-1].split("\n\n") if p.strip()]
            if prev_paras:
                last = prev_paras[-1]
                if (len(last) <= 1000 and not chunk.startswith(last)
                        and len(chunk) + len(last) + 2 <= max_chars):
                    chunk = f"{last}\n\n{chunk}"
            overlapped.append(chunk)
        chunks = overlapped
    return chunks


_SPANISH_MARKERS = (" el ", " la ", " los ", " las ", " de ", " que ", " con ", " para ", " y ", " en ", " es ")


def _looks_spanish(text: str) -> bool:
    low = f" {(text or '').lower()} "
    return sum(1 for m in _SPANISH_MARKERS if m in low) >= 2


def _extraction_prompt(text: str) -> tuple[str, str]:
    """(system prompt, user-label) for the detected/forced prompt language."""
    if EXTRACT_PROMPT_LANG == "es" or (EXTRACT_PROMPT_LANG == "auto" and _looks_spanish(text)):
        return EXTRACTION_PROMPT_ES, "Texto"
    return EXTRACTION_PROMPT, "Text"


def _adjudicate_prompt(fact: str) -> tuple[str, str, str]:
    """(system prompt, memory label, fact label) for the fact's language."""
    labels = PROMPTS_DATA["adjudicate"]["labels"]
    if EXTRACT_PROMPT_LANG == "es" or (EXTRACT_PROMPT_LANG == "auto" and _looks_spanish(fact)):
        return ADJUDICATE_PROMPT_ES, labels["es"]["memory"], labels["es"]["fact"]
    return ADJUDICATE_PROMPT, labels["en"]["memory"], labels["en"]["fact"]


def extract_facts(text: str, *, stats: dict[str, Any] | None = None) -> tuple[list[str], dict[str, Any]]:
    prompt, label = _extraction_prompt(text)
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": f'{label}:\n"{text.strip()}"'},
    ]
    data, usage = _chat_json(messages, schema=FACTS_SCHEMA, name="facts",
                             max_tokens=EXTRACT_MAX_TOKENS, stats=stats)
    facts = data.get("facts") or []
    clean: list[str] = []
    seen: set[str] = set()
    src_hard_norm = {_norm_token(t) for t in _hard_tokens(text)}
    for f in facts:
        if not isinstance(f, str):
            continue
        f = re.sub(r"\s+", " ", f).strip()
        if len(f) < 5:
            continue
        # Anti-hallucination guard: a fact carrying strong literals (numbers,
        # versions, paths, ports) that never appear in the source chunk is
        # invented (small models echo prompt examples on no-fact inputs).
        strong = {t for t in _hard_tokens(f)
                  if any(c.isdigit() for c in t) or "/" in t or "://" in t}
        if strong and not {_norm_token(t) for t in strong}.issubset(src_hard_norm):
            logger.info(
                "fact_invented_literal_filtered",
                extra={"event": "fact_invented_literal_filtered", "status": "warn", "fact": f[:200]},
            )
            continue
        if _EPHEMERAL_FACT.search(f) and not _hard_tokens(f):
            logger.info(
                "ephemeral_filtered",
                extra={"event": "ephemeral_filtered", "status": "ok", "fact": f[:200]},
            )
            continue
        h = exact_hash(f)
        if h in seen:
            continue
        seen.add(h)
        clean.append(f[:280])
    if len(clean) >= EXTRACT_MAX_FACTS:
        logger.info(
            "facts_cap_reached",
            extra={"event": "facts_cap_reached", "status": "warn",
                   "facts_extracted": len(clean)},
        )
    return clean[:EXTRACT_MAX_FACTS], usage


def _filters(user_id: str, agent_id: str | None) -> dict[str, Any]:
    f: dict[str, Any] = {"user_id": user_id}
    if agent_id:
        f["agent_id"] = agent_id
    return f


def _search_candidates(memory: Any, fact: str, *, user_id: str, agent_id: str | None,
                       limit: int = 5) -> list[dict[str, Any]]:
    filters = _filters(user_id, agent_id)
    res = None
    # mem0 2.2.1: search(query, *, top_k, filters, ...)
    for attempt in (
        lambda: memory.search(fact, top_k=limit, filters=filters),
        lambda: memory.search(query=fact, top_k=limit, filters=filters),
        lambda: memory.search(fact, user_id=user_id, agent_id=agent_id, limit=limit),
        lambda: memory.search(fact, user_id=user_id, limit=limit),
    ):
        try:
            res = attempt()
            break
        except TypeError:
            continue
        except Exception:
            # real runtime error (not signature mismatch) - propagate
            raise
    if res is None:
        res = memory.search(fact, top_k=limit, filters=filters)

    if isinstance(res, dict):
        items = res.get("results") or res.get("relations") or []
    elif isinstance(res, list):
        items = res
    else:
        items = []
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        out.append({
            "id": it.get("id"),
            "memory": it.get("memory") or it.get("text") or "",
            "score": float(it.get("score") or 0.0),
            "metadata": it.get("metadata") or {},
        })
    return [c for c in out if not is_superseded(c)]


MAX_MEMORIES_SCAN = int(os.getenv("MAX_MEMORIES_SCAN", "1000"))


def _heal_supersessions(memory: Any, rows: list[dict[str, Any]]) -> int:
    """Repair the crash window between add(new) and mark(old superseded)."""
    by_id = {r.get("id"): r for r in rows if r.get("id")}
    fixed = 0
    for row in rows:
        meta = row.get("metadata") or {}
        old_id = meta.get("supersedes")
        if not old_id:
            continue
        old = by_id.get(old_id)
        if not old:
            continue
        old_meta = old.get("metadata") or {}
        if memory_status(old) == "superseded" or old_meta.get("superseded_by"):
            continue
        valid_until = meta.get("valid_from") or row.get("created_at") or now_iso()
        try:
            memory.update(old_id, metadata={
                "status": "superseded",
                "superseded_by": row.get("id"),
                "valid_until": valid_until,
            })
        except Exception:  # noqa: BLE001
            logger.exception(
                "supersede_heal_failed",
                extra={"event": "supersede_heal_failed", "status": "error", "memory_id": old_id},
            )
            continue
        old["metadata"] = {
            **old_meta,
            "status": "superseded",
            "superseded_by": row.get("id"),
            "valid_until": valid_until,
        }
        fixed += 1
    if fixed:
        logger.info(
            "supersede_healed",
            extra={"event": "supersede_healed", "status": "ok", "result_count": fixed},
        )
    return fixed


def _all_memories(memory: Any, *, user_id: str, agent_id: str | None) -> list[dict[str, Any]]:
    filters = _filters(user_id, agent_id)
    res = None
    for attempt in (
        lambda: memory.get_all(filters=filters, top_k=MAX_MEMORIES_SCAN),
        lambda: memory.get_all(filters=filters, limit=MAX_MEMORIES_SCAN),
        lambda: memory.get_all(filters=filters),
        lambda: memory.get_all(user_id=user_id, agent_id=agent_id),
        lambda: memory.get_all(user_id=user_id),
    ):
        try:
            res = attempt()
            break
        except TypeError:
            continue
        except Exception:
            raise
    if res is None:
        res = memory.get_all(filters=filters, top_k=MAX_MEMORIES_SCAN)
    if isinstance(res, dict):
        items = res.get("results") or []
    elif isinstance(res, list):
        items = res
    else:
        items = []
    rows = [it for it in items if isinstance(it, dict)]
    if TEMPORAL_RECONCILE:
        _heal_supersessions(memory, rows)
    return [r for r in rows if not is_superseded(r)]


def _is_exact_duplicate(fact: str, existing: list[dict[str, Any]]) -> bool:
    fh = exact_hash(fact)
    for m in existing:
        if exact_hash(m.get("memory") or m.get("text") or "") == fh:
            return True
    return False


def _adjudicate(fact: str, candidate: dict[str, Any], *, stats: dict[str, Any] | None = None) -> dict[str, Any]:
    prompt, mem_label, fact_label = _adjudicate_prompt(fact)
    messages = [
        {"role": "system", "content": prompt},
        {
            "role": "user",
            "content": (
                f"{mem_label}: {candidate.get('memory','')}\n"
                f"{fact_label}: {fact}"
            ),
        },
    ]
    data, _ = _chat_json(messages, schema=ADJUDICATE_SCHEMA, name="decision",
                         max_tokens=ADJUDICATE_MAX_TOKENS, stats=stats)
    decision = (data.get("decision") or "NOOP").upper()
    if decision not in {"ADD", "UPDATE", "NOOP"}:
        decision = "NOOP"
    merged = (data.get("merged") or "").strip()
    return {"decision": decision, "merged": merged}


def _sanitize_merged(merged: str, fact: str, old_memory: str = "") -> str:
    m = (merged or "").strip()
    if not m:
        return fact
    bad_markers = ["hecho nuevo", "memoria:", "memoria existente", "texto final"]
    low = m.lower()
    if any(b in low for b in bad_markers):
        return fact
    old_ids = id_tokens(old_memory)
    new_ids = id_tokens(fact)
    m_ids = id_tokens(m)
    old_only = old_ids - new_ids
    new_only = new_ids - old_ids
    # if merged keeps old conflicting ids while also containing new ids, reject
    if old_only and new_only and (old_only & m_ids) and (new_only & m_ids):
        return fact
    # if merged drops the new ids, reject
    if new_only and not (new_only & m_ids):
        return fact
    # reject overly long merged (likely copy-paste)
    if len(m) > max(len(fact) * 2, len(fact) + 120):
        return fact
    # For updates: prefer the fact itself unless merged is a clean, shorter canonical rewrite
    if old_memory:
        if len(m) >= len(fact) * 0.9:
            # not meaningfully cleaner; use fact for safety
            return fact
        # merged is shorter - accept only if it has no old-only ids
        if old_only & m_ids:
            return fact
    return m


def _new_add_metadata(metadata: dict[str, Any], text: str, *, rev: int = 1,
                      supersedes: str | None = None) -> dict[str, Any]:
    meta = dict(metadata or {})
    valid_from = str(meta.get("valid_from") or now_iso())
    meta.update({
        "status": "active",
        "valid_from": valid_from,
        "rev": int(rev),
        "entities": entities_json(text),
    })
    meta.pop("superseded_by", None)
    meta.pop("valid_until", None)
    if supersedes:
        meta["supersedes"] = supersedes
    else:
        meta.pop("supersedes", None)
    return meta


def _add_fact(memory: Any, text: str, *, user_id: str, agent_id: str | None,
              metadata: dict[str, Any]) -> str | None:
    kwargs: dict[str, Any] = {"user_id": user_id, "metadata": metadata}
    if agent_id:
        kwargs["agent_id"] = agent_id
    res = memory.add(text, infer=False, **kwargs)
    items = res.get("results") if isinstance(res, dict) else res
    if isinstance(items, list) and items and isinstance(items[0], dict):
        return items[0].get("id")
    return None


def _apply_decision(memory: Any, *, fact: str, decision: str, merged: str,
                    candidate: dict[str, Any] | None, user_id: str, agent_id: str | None,
                    metadata: dict[str, Any]) -> dict[str, Any] | None:
    if decision == "NOOP":
        return None

    if decision == "UPDATE" and candidate and candidate.get("id"):
        new_text = _sanitize_merged(merged, fact, candidate.get("memory") or "")
        # Uniform canonicalization for every UPDATE path (deterministic
        # conflict updates included): give an anaphoric fact the candidate's
        # subject and keep its short trailing qualifiers when the fact ends
        # right after the changed literal.
        cand_text = candidate.get("memory") or ""
        subject = _subject_of(cand_text)
        if subject:
            new_text = _repair_replacement(new_text, subject, "")
        new_text = _preserve_qualifiers(new_text, cand_text)
        old_id = candidate["id"]
        old_meta = candidate.get("metadata") or {}

        if EXTRACT_SUPERSEDE == "inplace":
            # Keep the chain bookkeeping coherent even in rollback mode:
            # entities describe the new text, rev advances, and the original
            # valid_from is preserved so as_of does not jump.
            inplace_meta = dict(metadata or {})
            try:
                old_rev = int(old_meta.get("rev") or 1)
            except (TypeError, ValueError):
                old_rev = 1
            inplace_meta["rev"] = old_rev + 1
            inplace_meta["entities"] = entities_json(new_text)
            if "valid_from" not in inplace_meta and old_meta.get("valid_from"):
                inplace_meta["valid_from"] = old_meta["valid_from"]
            try:
                memory.update(old_id, data=new_text, metadata=inplace_meta)
            except TypeError:
                try:
                    memory.update(old_id, new_text, metadata=inplace_meta)
                except TypeError:
                    memory.update(memory_id=old_id, data=new_text, metadata=inplace_meta)
            return {"event": "UPDATE", "id": old_id, "memory": new_text,
                    "previous_memory": candidate.get("memory")}

        # Append-only revision: new active row linked to the old one.
        new_meta = _new_add_metadata(
            metadata,
            new_text,
            rev=int(old_meta.get("rev") or 1) + 1,
            supersedes=old_id,
        )
        new_id = _add_fact(memory, new_text, user_id=user_id, agent_id=agent_id, metadata=new_meta)
        if new_id:
            try:
                # Single temporal boundary: the old row ends exactly when the
                # new one starts, so as_of never sees both revisions at once.
                memory.update(old_id, metadata={
                    "status": "superseded",
                    "superseded_by": new_id,
                    "valid_until": new_meta.get("valid_from") or now_iso(),
                })
            except Exception:  # noqa: BLE001
                logger.exception(
                    "supersede_mark_failed",
                    extra={
                        "event": "supersede_mark_failed",
                        "status": "error",
                        "memory_id": old_id,
                        "new_memory_id": new_id,
                    },
                )
        return {
            "event": "UPDATE",
            "id": new_id,
            "previous_id": old_id,
            "memory": new_text,
            "previous_memory": candidate.get("memory"),
        }

    # ADD
    new_text = _sanitize_merged(merged, fact) if merged else fact
    new_meta = _new_add_metadata(metadata, new_text)
    new_id = _add_fact(memory, new_text, user_id=user_id, agent_id=agent_id, metadata=new_meta)
    return {"event": "ADD", "id": new_id, "memory": new_text}


def _tokens_related(a: str, b: str) -> bool:
    if a == b:
        return True
    # Spanish verb forms share long stems (escucha/escuchar, usa/usar, etc.).
    if len(a) >= 4 and len(b) >= 4:
        return a.startswith(b) or b.startswith(a)
    return False


def _matched_tokens(fact_toks: set[str], mem_toks: set[str]) -> set[str]:
    return {t for t in fact_toks if any(_tokens_related(t, m) for m in mem_toks)}


def _word_before(text: str) -> str:
    match = re.search(r"([^\s]+)\s*$", text or "")
    return match.group(1).strip(".,;:()[]\"'`").lower() if match else ""


def _word_after(text: str) -> str:
    match = re.match(r"\s*([^\s]+)", text or "")
    return match.group(1).strip(".,;:()[]\"'`").lower() if match else ""


def _hard_context(text: str) -> dict[str, set[str]]:
    """Literal token -> neighbouring words, to tell value changes from new attributes."""
    out: dict[str, set[str]] = {}
    for match in _HARD_TOKEN.finditer(text or ""):
        token = match.group(0).strip(".,;:()[]\"'`").lower()
        if len(token) < 3:
            continue
        ctx = out.setdefault(token, set())
        for word in (_word_before(text[: match.start()]), _word_after(text[match.end():])):
            if word and len(word) >= 2:
                ctx.add(word)
    return out


def _has_context_match(fact: str, mem: str, fact_ids: set[str], mem_ids: set[str]) -> bool:
    fctx = _hard_context(fact)
    mctx = _hard_context(mem)
    for f in fact_ids - mem_ids:
        for m in mem_ids - fact_ids:
            if fctx.get(f, set()) & mctx.get(m, set()):
                return True
    return False


def _candidate_signals(fact: str, candidate: dict[str, Any]) -> dict[str, Any]:
    mem = candidate.get("memory") or ""
    fact_hard = _hard_tokens(fact)
    mem_hard = _hard_tokens(mem)
    fact_toks = content_tokens(fact)
    mem_toks = content_tokens(mem)
    overlap = _matched_tokens(fact_toks, mem_toks)
    novel = fact_toks - overlap
    overlap_ratio = (len(overlap) / max(len(fact_toks), 1))
    novel_ratio = (len(novel) / max(len(fact_toks), 1))
    # conflict: a literal changed in the same slot (same neighbouring words).
    # Attribute changes on the same subject (usa vs escucha) have no shared
    # slot context and are treated as new facts instead.
    id_diff = (fact_hard - mem_hard) | (mem_hard - fact_hard)
    ctx_match = _has_context_match(fact, mem, fact_hard, mem_hard)
    # A shared neighbouring preposition ("con", "en", "es") is weak evidence on
    # its own: the facts must also share most of their content tokens, else
    # any two rows mentioning mem0 paths look like a slot change.
    conflict = bool(
        id_diff and ctx_match and len(overlap) >= 1 and overlap_ratio >= 0.5
    )
    # near-duplicate: high overlap, no meaningful new content, no id conflict
    subset_dup = bool(
        fact_hard
        and not (fact_hard - mem_hard)
        and overlap_ratio >= 0.55
        and not _is_negation_fact(fact)
    )
    # A new hard literal in a different slot is exactly the new information
    # (e.g. backup "desde /srv/..." vs "hacia /mnt/..."): ratio-based
    # near-dup must not swallow it and hand it to the adjudicator as an
    # update. Same-literal rephrasings have no new hard tokens and are
    # still caught here (and by subset_dup above).
    new_hard = fact_hard - mem_hard
    near_dup = (not conflict) and (
        subset_dup
        or (not new_hard and (overlap_ratio >= 0.72 or novel_ratio <= 0.25))
    )
    return {
        "score": float(candidate.get("score") or 0.0),
        "novel": novel,
        "overlap": overlap,
        "overlap_ratio": overlap_ratio,
        "novel_ratio": novel_ratio,
        "conflict": conflict,
        "near_dup": near_dup,
        "subset_dup": subset_dup,
        "fact_ids": fact_hard,
        "mem_ids": mem_hard,
        "id_diff": id_diff,
    }


def decide_one(memory: Any, fact: str, *, user_id: str, agent_id: str | None,
               existing: list[dict[str, Any]], metadata: dict[str, Any],
               adjudications_left: list[int], stats: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if _is_exact_duplicate(fact, existing):
        return None

    def _budget_noop() -> None:
        # Adjudication budget exhausted in a band that would have consulted
        # the LLM: count it so silent fact loss is measurable in logs.
        if stats is not None:
            stats["budget_noops"] = int(stats.get("budget_noops", 0)) + 1
        return None

    candidates = _search_candidates(memory, fact, user_id=user_id, agent_id=agent_id, limit=5)
    scored = [(c, _candidate_signals(fact, c)) for c in candidates]

    # Lexical scan over the active rows already loaded for this chunk: the
    # embedding top-5 can miss the row that already contains this fact (or
    # conflicts with it), which previously turned into a duplicate ADD.
    # Only subset/conflict rows are merged in — everything else still goes
    # through the score bands below with its real embedding score.
    seen_ids = {c.get("id") for c, _s in scored if c.get("id")}
    for row in (existing or [])[:MAX_MEMORIES_SCAN]:
        if not isinstance(row, dict) or is_superseded(row):
            continue
        rid = row.get("id")
        if not rid or rid in seen_ids:
            continue
        text = row.get("memory") or row.get("text") or ""
        if not text:
            continue
        cand = {"id": rid, "memory": text, "score": 0.0,
                "metadata": row.get("metadata") or {}}
        sig = _candidate_signals(fact, cand)
        if (sig["subset_dup"] or sig["conflict"]
                or (sig["near_dup"] and len(sig["overlap"]) >= 2)):
            sig["lexical"] = True
            scored.append((cand, sig))
            seen_ids.add(rid)

    if not scored:
        return _apply_decision(memory, fact=fact, decision="ADD", merged=fact,
                               candidate=None, user_id=user_id, agent_id=agent_id, metadata=metadata)

    # If ANY candidate already contains every hard literal of the fact (with
    # solid token overlap), the fact is a rephrasing of stored content. This
    # must win over a spurious conflict with an unrelated row: the seed-row
    # duplicate (c2) was being decided against a low-overlap "conflict" row
    # and sent to the adjudicator, which wrongly returned ADD.
    for _cand, _sig in scored:
        if _sig["subset_dup"] and not _sig["conflict"]:
            return None

    # A conflicting literal is the row to revise, even if another row about the
    # same subject ranks higher on embedding similarity. Rank conflicts by
    # token overlap first so a marginal match cannot shadow a real one.
    conflicts = [item for item in scored if item[1]["conflict"]]
    if conflicts:
        top, sig = max(conflicts, key=lambda item: (item[1]["overlap_ratio"], item[1]["score"]))
    else:
        top, sig = max(scored, key=lambda item: item[1]["score"])
    score = sig["score"]

    if sig["subset_dup"]:
        return None

    # 1) Very high similarity
    if score >= SIM_NOOP:
        if sig["conflict"]:
            return _apply_decision(memory, fact=fact, decision="UPDATE", merged=fact,
                                   candidate=top, user_id=user_id, agent_id=agent_id, metadata=metadata)
        if sig["near_dup"]:
            return None
        if (sig["fact_ids"] - sig["mem_ids"]) and not sig["near_dup"]:
            # New hard literal in a different slot: a different attribute.
            return _apply_decision(memory, fact=fact, decision="ADD", merged=fact,
                                   candidate=None, user_id=user_id, agent_id=agent_id, metadata=metadata)
        if adjudications_left[0] > 0:
            adjudications_left[0] -= 1
            if stats is not None:
                stats["adjudications"] = int(stats.get("adjudications", 0)) + 1
            adj = _adjudicate(fact, top, stats=stats)
            return _apply_decision(memory, fact=fact, decision=adj["decision"], merged=adj["merged"],
                                   candidate=top, user_id=user_id, agent_id=agent_id, metadata=metadata)
        return _budget_noop()

    # 2) Related band: deterministic conflict updates, otherwise adjudicate
    if score >= SIM_RELATED:
        if sig["conflict"]:
            return _apply_decision(memory, fact=fact, decision="UPDATE", merged=fact,
                                   candidate=top, user_id=user_id, agent_id=agent_id, metadata=metadata)
        if sig["near_dup"] and sig["overlap_ratio"] >= 0.80:
            return None
        if (sig["fact_ids"] - sig["mem_ids"]) and not sig["near_dup"]:
            return _apply_decision(memory, fact=fact, decision="ADD", merged=fact,
                                   candidate=None, user_id=user_id, agent_id=agent_id, metadata=metadata)
        if adjudications_left[0] > 0:
            adjudications_left[0] -= 1
            if stats is not None:
                stats["adjudications"] = int(stats.get("adjudications", 0)) + 1
            adj = _adjudicate(fact, top, stats=stats)
            return _apply_decision(memory, fact=fact, decision=adj["decision"], merged=adj["merged"],
                                   candidate=top, user_id=user_id, agent_id=agent_id, metadata=metadata)
        if len(sig["novel"]) >= 2 and not sig["conflict"]:
            return _apply_decision(memory, fact=fact, decision="ADD", merged=fact,
                                   candidate=None, user_id=user_id, agent_id=agent_id, metadata=metadata)
        return _budget_noop()

    # 3) Low score but strong lexical overlap / conflict with ANY top candidate.
    #    This catches cases where embeddings miss but tokens+ids match.
    #    `conflict` already requires >=0.5 token overlap, so a short fact
    #    ("El puerto es 8787.") qualifies without needing 3 shared tokens.
    if conflicts:
        cand, _csig = max(conflicts, key=lambda item: (item[1]["overlap_ratio"], item[1]["score"]))
        return _apply_decision(memory, fact=fact, decision="UPDATE", merged=fact,
                               candidate=cand, user_id=user_id, agent_id=agent_id, metadata=metadata)
    for cand, csig in scored:
        strong_overlap = len(csig["overlap"]) >= 3
        if csig["near_dup"] and strong_overlap and (csig["score"] >= 0.45 or csig.get("lexical")):
            # High overlap + no conflict = duplicate rephrased differently.
            if csig["overlap_ratio"] >= 0.80 and not csig["conflict"]:
                return None
            if adjudications_left[0] > 0:
                adjudications_left[0] -= 1
                adj = _adjudicate(fact, cand, stats=stats)
                return _apply_decision(memory, fact=fact, decision=adj["decision"], merged=adj["merged"],
                                       candidate=cand, user_id=user_id, agent_id=agent_id, metadata=metadata)
            return _budget_noop()

    # 4) Genuinely new
    return _apply_decision(memory, fact=fact, decision="ADD", merged=fact,
                           candidate=None, user_id=user_id, agent_id=agent_id, metadata=metadata)


_LEADING_ANAPHORA = re.compile(
    r"^(?:ahora(?:\s+mismo)?|actualmente|en\s+este\s+momento|ya\s+no|también|ademas|además|"
    r"en\s+cambio|sin\s+embargo|por\s+eso|entonces|después|despues|"
    r"now(?:\s+right)?|currently|at\s+this\s+moment|no\s+longer|also|moreover|"
    r"however|therefore|then|afterwards|instead|as\s+a\s+result)\b[\s,;:.-]*",
    re.I,
)
_VERB_START = re.compile(
    r"^(?:escucha|usa|utiliza|corre|ejecuta|vive|está|esta|es|son|tiene|sirve|funciona|se\s+ejecuta|"
    r"se\s+publica|se\s+conecta|se\s+almacena|se\s+guarda|apunta|responde|almacena|guarda|lee|"
    r"escribe|expone|ocupa|consume|emplea|trabaja|deja|pasa|migra|soporta|requiere|"
    r"listens|uses|runs|stores|serves|works|contains|has|is|are|lives|points|responds|reads|"
    r"writes|exposes|requires|consumes|publishes|connects|executes|keeps)\b",
    re.I,
)
_SUBJECT_VERB = re.compile(
    r"\b(escucha|usa|utiliza|corre|ejecuta|vive|está|esta|es|son|tiene|sirve|funciona|se\s+ejecuta|"
    r"se\s+publica|se\s+conecta|se\s+almacena|se\s+guarda|apunta|responde|almacena|guarda|lee|"
    r"escribe|expone|ocupa|consume|emplea|trabaja|deja|pasa|migra|soporta|requiere|"
    r"listens|uses|runs|stores|serves|works|contains|has|is|are|lives|points|responds|reads|"
    r"writes|exposes|requires|consumes|publishes|connects|executes|keeps)\b",
    re.I,
)
_SUBJECT_PREFIX = re.compile(
    r"^(?:correcci[oó]n(?:\s+del|\s+de)?|correccion(?:\s+del|\s+de)?|aviso|nota|"
    r"actualizaci[oó]n|actualizacion|recordatorio|correction|update|notice|note|reminder)\s*[:,-]?\s*",
    re.I,
)
_NEGATION_CUT = re.compile(r"\b(?:ya\s+no|no|nunca|jamás|jamas|dej[oó]\s+de|no\s+longer|never|not)\b", re.I)
_SUFFIX_CONNECTOR = re.compile(r"^\s+(?:con|en|desde|para|usando|mediante|bajo|sobre|a|with|from|using|via|under|over|on|at|by)\b", re.I)


def _needs_subject(fact: str) -> bool:
    stripped = _LEADING_ANAPHORA.sub("", (fact or "").strip())
    return bool(_VERB_START.match(stripped)) or stripped != (fact or "").strip()


def _subject_of(text: str) -> str:
    """Best-effort deterministic subject: text before the first known verb."""
    body = _SUBJECT_PREFIX.sub("", (text or "").strip())
    cuts = [m.start() for m in (_SUBJECT_VERB.search(body), _NEGATION_CUT.search(body)) if m]
    cut = min(cuts) if cuts else len(body)
    subject = body[:cut].strip(" .:;,-")
    subject = _SUBJECT_PREFIX.sub("", subject).strip(" .:;,-")
    words = subject.split()
    if not words or len(words) > 9:
        return ""
    return subject


def _lower_first(text: str) -> str:
    if len(text) >= 2 and text[0].isupper() and text[1].islower():
        return text[0].lower() + text[1:]
    return text


def _repair_replacement(replacement: str, subject: str, target_text: str = "") -> str:
    """Give an anaphoric replacement its subject and keep untouched qualifiers."""
    text = (replacement or "").strip()
    if not text:
        return subject or text
    if subject:
        stripped = _LEADING_ANAPHORA.sub("", text)
        if _VERB_START.match(stripped) and subject.lower() not in stripped.lower():
            text = f"{subject} {_lower_first(stripped)}"
    # Preserve short trailing qualifiers from the superseded row, e.g.
    # "...8000 con lfm3-1.7b." -> "...8787 con lfm3-1.7b."
    if target_text:
        old_ids = id_tokens(target_text)
        for token in sorted(old_ids, key=len, reverse=True):
            pos = target_text.lower().find(token.lower())
            if pos < 0:
                continue
            suffix = target_text[pos + len(token):].strip()
            if not suffix or len(suffix) > 80:
                continue
            if not _SUFFIX_CONNECTOR.match(" " + suffix):
                continue
            if suffix.lower() in text.lower():
                continue
            if text.endswith("."):
                text = f"{text[:-1]} {suffix}"
            else:
                text = f"{text} {suffix}"
            break
    return text


def _preserve_qualifiers(fact: str, target_text: str) -> str:
    """Keep the superseded row's short trailing qualifier on conflict updates.

    Stricter than _repair_replacement: only fires when the fact ends right
    after its (new) literal, so a fact carrying its own trailing qualifier
    ("... con otro-modelo.") is never given a second, contradictory one.
    """
    text = (fact or "").strip()
    if not text or not target_text:
        return text
    low = text.lower()
    last_end = -1
    for tok in id_tokens(text):
        pos = low.rfind(tok.lower())
        if pos >= 0:
            last_end = max(last_end, pos + len(tok))
    if last_end < 0 or text[last_end:].strip(" ."):
        return text
    for token in sorted(id_tokens(target_text), key=len, reverse=True):
        pos = target_text.lower().find(token.lower())
        if pos < 0:
            continue
        suffix = target_text[pos + len(token):].strip()
        if not suffix or len(suffix) > 80:
            continue
        if not _SUFFIX_CONNECTOR.match(" " + suffix):
            continue
        if suffix.lower() in low:
            continue
        if text.endswith("."):
            text = f"{text[:-1]} {suffix}"
        else:
            text = f"{text} {suffix}"
        break
    return text


def _find_correction_target(existing: list[dict[str, Any]], negation_fact: str) -> dict[str, Any] | None:
    """Find the stored fact that a negation in the same batch refers to."""
    neg_ids = id_tokens(negation_fact)
    neg_toks = content_tokens(negation_fact)
    best: tuple[int, dict[str, Any]] | None = None
    for row in existing:
        if not isinstance(row, dict) or is_superseded(row):
            continue
        row_text = row.get("memory") or ""
        row_ids = id_tokens(row_text)
        overlap = len(neg_toks & content_tokens(row_text))
        id_hit = bool(neg_ids & row_ids)
        if not id_hit and overlap < 3:
            continue
        score = (3 if id_hit else 0) + overlap
        if best is None or score > best[0]:
            best = (score, row)
    return best[1] if best else None


def _find_replacement(facts: list[str], i: int, skip: set[int]) -> int | None:
    """Find the replacement fact that follows a negation fact in the same batch."""
    fact_ids_ = id_tokens(facts[i])
    fact_toks_ = content_tokens(facts[i])
    for j in range(i + 1, len(facts)):
        if j in skip:
            continue
        cand = facts[j]
        cand_ids = id_tokens(cand)
        cand_toks = content_tokens(cand)
        if (cand_ids - fact_ids_) and len(fact_toks_ & cand_toks) >= 1:
            return j
        if cand_ids and not _is_negation_fact(cand) and len(cand_toks & fact_toks_) >= 1:
            return j
    # fallback: next non-negation fact with any new numeric/id token
    for j in range(i + 1, len(facts)):
        if j in skip or _is_negation_fact(facts[j]):
            continue
        if id_tokens(facts[j]) - fact_ids_:
            return j
    return None


def _compound_replacement(fact: str) -> str | None:
    """Replacement clause inside a single compound negation fact.

    The extractor sometimes emits one fact ("... ya no escucha en 8000;
    ahora escucha en 127.0.0.1:8787.") instead of a negation fact plus a
    separate replacement fact. Return the clause carrying the new literal.
    """
    text = fact or ""
    match = re.search(r"\b(?:ahora|actualmente)\b", text, re.I)
    if match and _is_negation_fact(text[: match.start()]):
        tail = text[match.start():].strip()
        if id_tokens(tail) - id_tokens(text[: match.start()]):
            return tail
    parts = [p.strip() for p in text.split(";") if p.strip()]
    if len(parts) > 1 and _is_negation_fact(parts[0]):
        head_ids = id_tokens(parts[0])
        for part in parts[1:]:
            if id_tokens(part) - head_ids:
                return part
    return None


def ingest(text: str, *, memory: Any, user_id: str, agent_id: str | None = None,
           metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    """Extract facts from text and consolidate against existing memories."""
    metadata = dict(metadata or {})
    stats: dict[str, Any] = {"llm_calls": 0, "adjudications": 0, "prompt_tokens": 0, "completion_tokens": 0}
    t0 = time.perf_counter()
    facts, usage = extract_facts(text, stats=stats)
    results: list[dict[str, Any]] = []
    existing = _all_memories(memory, user_id=user_id, agent_id=agent_id)
    adjudications_left = [MAX_ADJUDICATIONS]
    skip = set()
    for i, fact in enumerate(facts):
        if i in skip:
            continue

        forced_candidate: dict[str, Any] | None = None
        # Correction consolidation: a negation fact plus its replacement is a
        # single durable fact. Process the replacement so conflict detection
        # sees the new literal, and never store the negation text itself.
        if _is_negation_fact(fact):
            negation_fact = fact
            replacement_idx = _find_replacement(facts, i, skip)
            if replacement_idx is not None:
                skip.add(replacement_idx)
                replacement = facts[replacement_idx]
                target = _find_correction_target(existing, negation_fact)
                target_text = (target or {}).get("memory") or ""
                subject = _subject_of(target_text) or _subject_of(negation_fact)
                fact = _repair_replacement(replacement, subject, target_text)
                if target and (id_tokens(fact) - id_tokens(target_text)):
                    forced_candidate = target
                logger.info(
                    "correction_pair",
                    extra={
                        "event": "correction_pair",
                        "status": "ok",
                        "user_id": user_id,
                        "agent_id": agent_id,
                        "negation": negation_fact[:200],
                        "replacement": replacement[:200],
                        "canonical": fact[:200],
                        "target_id": (target or {}).get("id"),
                        "forced": forced_candidate is not None,
                    },
                )
            elif (compound := _compound_replacement(negation_fact)) is not None:
                # Single compound fact carrying both the negation and its
                # replacement ("ya no ... 8000; ahora escucha en ...8787").
                # Canonicalize against the stored row instead of persisting
                # the compound text: a later clean re-statement would then
                # not match it and would be stored as a duplicate.
                target = _find_correction_target(existing, negation_fact)
                target_text = (target or {}).get("memory") or ""
                subject = _subject_of(target_text) or _subject_of(negation_fact)
                stripped_c = _LEADING_ANAPHORA.sub("", compound.strip())
                if target and subject and _VERB_START.match(stripped_c):
                    fact = _repair_replacement(compound, subject, target_text)
                    if id_tokens(fact) - id_tokens(target_text):
                        forced_candidate = target
                    logger.info(
                        "correction_pair",
                        extra={
                            "event": "correction_pair",
                            "status": "ok",
                            "user_id": user_id,
                            "agent_id": agent_id,
                            "negation": negation_fact[:200],
                            "replacement": compound[:200],
                            "canonical": fact[:200],
                            "target_id": target.get("id"),
                            "forced": forced_candidate is not None,
                        },
                    )

        if not forced_candidate:
            source_subject = _subject_of(text)
            stripped = _LEADING_ANAPHORA.sub("", fact.strip())
            if source_subject and _VERB_START.match(stripped) and source_subject.lower() not in fact.lower():
                pre_subject = fact
                fact = _repair_replacement(fact, source_subject)
                logger.info(
                    "subject_repaired",
                    extra={
                        "event": "subject_repaired",
                        "status": "ok",
                        "user_id": user_id,
                        "agent_id": agent_id,
                        "original": pre_subject[:200],
                        "repaired": fact[:200],
                    },
                )
        original_fact = fact
        fact, literal_issues = guard_literals(fact, text)
        if literal_issues:
            logger.info(
                "literal_guard",
                extra={
                    "event": "literal_guard",
                    "status": "warn",
                    "user_id": user_id,
                    "agent_id": agent_id,
                    "issues": literal_issues[:10],
                    "original": original_fact[:200],
                    "repaired": fact[:200],
                },
            )

        event = None
        if forced_candidate is not None:
            event = _apply_decision(
                memory, fact=fact, decision="UPDATE", merged=fact,
                candidate=forced_candidate, user_id=user_id, agent_id=agent_id,
                metadata=metadata,
            )
        else:
            event = decide_one(
                memory, fact, user_id=user_id, agent_id=agent_id,
                existing=existing, metadata=metadata, adjudications_left=adjudications_left,
                stats=stats,
            )
        if event:
            results.append(event)
            # Keep the local view in sync for within-chunk dedupe.
            if event.get("event") == "ADD":
                existing.append({"id": event.get("id"), "memory": event.get("memory"), "metadata": metadata})
            elif event.get("event") == "UPDATE":
                previous_id = event.get("previous_id")
                if previous_id:
                    existing[:] = [m for m in existing if m.get("id") != previous_id]
                existing.append({"id": event.get("id"), "memory": event.get("memory"), "metadata": metadata})
    logger.info(
        "extract_completed",
        extra={
            "event": "extract_completed",
            "status": "ok",
            "result_count": len(results),
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "user_id": user_id,
            "agent_id": agent_id,
            "facts_extracted": len(facts),
            "adjudications": stats.get("adjudications", 0),
            "budget_noops": stats.get("budget_noops", 0),
            "llm_calls": stats.get("llm_calls", 0),
            "prompt_tokens": stats.get("prompt_tokens", 0),
            "completion_tokens": stats.get("completion_tokens", 0),
            "extract_prompt_version": EXTRACT_PROMPT_VERSION,
        },
    )
    return {"results": results, "extracted_facts": facts, "usage": usage, "stats": stats, "extract_prompt_version": EXTRACT_PROMPT_VERSION}
