#!/usr/bin/env python3
"""Deterministic unit tests for extract.py (no LLM, no Chroma).

Run: python3 -m unittest bench.tests.test_extract -v
"""
import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

import extract  # noqa: E402


class FakeMemory:
    def __init__(self):
        self.rows = {}

    def add(self, text, infer=False, user_id=None, agent_id=None, metadata=None, **kw):
        mid = str(uuid.uuid4())
        meta = dict(metadata or {})
        meta.update({"created_at": extract.now_iso()})
        self.rows[mid] = {"id": mid, "memory": text, "metadata": meta,
                         "created_at": meta["created_at"]}
        return {"results": [{"id": mid, "memory": text, "event": "ADD"}]}

    def update(self, memory_id, data=None, text=None, metadata=None, **kw):
        row = self.rows[memory_id]
        if text or data:
            row["memory"] = text or data
        if metadata:
            row["metadata"].update(metadata)
        return {"message": "ok"}

    def get_all(self, filters=None, top_k=100, **kw):
        return {"results": [dict(r) for r in self.rows.values()]}

    def get(self, mid):
        return self.rows.get(mid)


def search_all(memory, fact, *, user_id, agent_id, limit=5):
    return [{"id": r["id"], "memory": r["memory"], "score": 0.95,
             "metadata": r["metadata"]}
            for r in memory.rows.values() if not extract.is_superseded(r)][:limit]


def no_adjudicate(*a, **k):
    raise AssertionError("adjudicator must not run in this case")


class DecideBase(unittest.TestCase):
    def setUp(self):
        self.m = FakeMemory()
        patcher = mock.patch.object(extract, "_search_candidates", search_all)
        patcher.start()
        self.addCleanup(patcher.stop)
        adj = mock.patch.object(extract, "_adjudicate", no_adjudicate)
        adj.start()
        self.addCleanup(adj.stop)

    def decide(self, text, mem=None):
        mem = mem or self.m
        return extract.decide_one(
            mem, text, user_id="u", agent_id=None,
            existing=extract._all_memories(mem, user_id="u", agent_id=None),
            metadata={}, adjudications_left=[3])


class TestSignals(unittest.TestCase):
    def sig(self, fact, mem, score=0.9):
        return extract._candidate_signals(fact, {"memory": mem, "score": score})

    def test_conflict_same_slot(self):
        cases = [
            ("El puerto es 8787.", "El puerto es 8000."),
            ("El ctx-size de lfm3-1.7b es 8192.", "El ctx-size de lfm3-1.7b es 12288."),
            ("El túnel de administración de Atlas vuelve a escuchar en 127.0.0.1:8000.",
             "El túnel de administración de Atlas escucha en 127.0.0.1:8787."),
        ]
        for fact, mem in cases:
            with self.subTest(fact=fact):
                self.assertTrue(self.sig(fact, mem)["conflict"], (fact, mem))

    def test_no_conflict_different_attribute(self):
        s = self.sig("El túnel de administración de Atlas usa el modelo lfm3-1.7b.",
                     "El túnel de administración de Atlas escucha en 127.0.0.1:8000.")
        self.assertFalse(s["conflict"])
        self.assertFalse(s["subset_dup"])

    def test_no_conflict_low_overlap_shared_preposition(self):
        flujo = ("Flujo de uso de memoria mem0 en OpenCode y Hermes: usar /mem para guardar "
                 "un hecho atomico y /rec para recuperar recuerdos. La skill mem0-memoria "
                 "esta replicada en ~/.hermes/skills/productivity/mem0-memory.")
        s = self.sig("Mi bridge de Mem0 en el laptop usa el script ~/.local/bin/mem0_mcp_bridge.py con uv.",
                     flujo)
        self.assertFalse(s["conflict"])
        self.assertLess(s["overlap_ratio"], 0.5)

    def test_backup_from_to_no_conflict_both_directions(self):
        desde = "El backup de canary6 corre con restic desde /srv/canary6/api a las 03:30 UTC."
        hacia = "El backup completo de canary6 corre a las 03:30 UTC con restic hacia /mnt/backup/canary6."
        self.assertFalse(self.sig(hacia, desde)["conflict"])
        self.assertFalse(self.sig(desde, hacia)["conflict"])
        self.assertFalse(self.sig(hacia, desde)["near_dup"])

    def test_subject_of_spanish(self):
        self.assertEqual(
            extract._subject_of("El túnel de administración de Atlas escucha en 127.0.0.1:8000."),
            "El túnel de administración de Atlas")
        self.assertEqual(extract._subject_of("El puerto es 8787."), "El puerto")


class TestDecideChain(DecideBase):
    def test_chain_and_timestamps(self):
        self.assertEqual(self.decide(
            "El túnel de administración de Atlas escucha en 127.0.0.1:8000.")["event"], "ADD")
        self.assertEqual(self.decide(
            "El túnel de administración de Atlas usa el modelo lfm3-1.7b.")["event"], "ADD")
        upd = self.decide("El túnel de administración de Atlas escucha en 127.0.0.1:8787.")
        self.assertEqual(upd["event"], "UPDATE")
        self.assertIsNone(self.decide(
            "El túnel de administración de Atlas escucha en 127.0.0.1:8787."))
        self.assertEqual(self.decide(
            "El túnel de administración de Atlas vuelve a escuchar en 127.0.0.1:8000.")["event"],
            "UPDATE")
        rows = {r["id"]: r for r in self.m.rows.values()}
        new = rows[upd["id"]]
        old = rows[upd["previous_id"]]
        self.assertEqual(old["metadata"]["status"], "superseded")
        self.assertEqual(old["metadata"]["superseded_by"], upd["id"])
        self.assertEqual(new["metadata"]["supersedes"], upd["previous_id"])
        self.assertEqual(int(new["metadata"]["rev"]), 2)
        # Phase 1: single temporal boundary, no overlap between revisions.
        self.assertEqual(old["metadata"]["valid_until"], new["metadata"]["valid_from"])

    def test_ctx_update_and_port(self):
        self.assertEqual(self.decide("El ctx-size de lfm3-1.7b es 8192.")["event"], "ADD")
        self.assertEqual(self.decide("El ctx-size de lfm3-1.7b es 12288.")["event"], "UPDATE")
        self.assertEqual(self.decide("El puerto es 8787.")["event"], "ADD")

    def test_backup_both_orders_add_then_noop(self):
        self.assertEqual(self.decide(
            "El backup de canary6 corre con restic desde /srv/canary6/api a las 03:30 UTC.")["event"],
            "ADD")
        self.assertEqual(self.decide(
            "El backup completo de canary6 corre a las 03:30 UTC con restic hacia /mnt/backup/canary6.")["event"],
            "ADD")
        self.assertIsNone(self.decide(
            "El backup de canary6 va hacia /mnt/backup/canary6 a las 03:30 UTC con restic."))


class TestSubsetAnyCandidate(DecideBase):
    def test_c2_seed_duplicate_despite_unrelated_first_candidate(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "seed_memories.json"),
                  encoding="utf-8") as fh:
            seeds = json.load(fh)
        for s in seeds:
            self.m.add(s["memory"], infer=False)
        flujo_id = next(r["id"] for r in self.m.rows.values() if "Flujo de uso" in r["memory"])
        seed_id = next(r["id"] for r in self.m.rows.values() if "mem0_mcp_bridge.py" in r["memory"])

        def ordered_search(memory, fact, *, user_id, agent_id, limit=5):
            rows = [r for r in memory.rows.values() if not extract.is_superseded(r)]
            rows.sort(key=lambda r: (0 if r["id"] == flujo_id else 1 if r["id"] == seed_id else 2))
            return [{"id": r["id"], "memory": r["memory"],
                     "score": 0.61 if r["id"] == flujo_id else 0.71,
                     "metadata": r["metadata"]} for r in rows][:limit]

        with mock.patch.object(extract, "_search_candidates", ordered_search):
            self.assertIsNone(self.decide(
                "Mi bridge de Mem0 en el laptop usa el script ~/.local/bin/mem0_mcp_bridge.py con uv."))
            self.assertIsNone(self.decide(
                "El token vive en ~/.config/mem0/token con permisos 0600."))


class TestIngestCorrections(DecideBase):
    def test_compound_negation_canonicalized(self):
        self.m.add("El túnel de administración de destino escucha en 127.0.0.1:8000 con lfm3-1.7b.",
                   infer=False)
        facts = ["El túnel de destino ya no escucha en 8000; ahora escucha en 127.0.0.1:8787."]
        with mock.patch.object(extract, "extract_facts", return_value=(facts, {})):
            res = extract.ingest(
                "Corrección del túnel de destino: ya no escucha en 8000; ahora escucha en 127.0.0.1:8787.",
                memory=self.m, user_id="u")
        self.assertEqual(res["results"][0]["event"], "UPDATE")
        self.assertEqual(
            res["results"][0]["memory"],
            "El túnel de administración de destino escucha en 127.0.0.1:8787 con lfm3-1.7b.")
        # A clean repeat must not duplicate.
        facts2 = ["El túnel de administración de destino escucha en 127.0.0.1:8787 con lfm3-1.7b."]
        with mock.patch.object(extract, "extract_facts", return_value=(facts2, {})):
            res2 = extract.ingest(
                "El túnel de administración de destino escucha en 127.0.0.1:8787 con lfm3-1.7b.",
                memory=self.m, user_id="u")
        self.assertEqual(res2["results"], [])

    def test_c7_like_compound_not_fragmented(self):
        self.m.add("User's POST /add endpoint on Xharlse-server returned 202 but did not index "
                   "because the extraction prompt exceeded ctx-size 8192 of lfm3-1.7b; fixed by "
                   "increasing to 12288 and adding chunking/reintention (fallback infer=False). "
                   "/add is asynchronous (~25-40 s).", infer=False)
        facts = ["El ctx-size de lfm3-1.7b ya no es 12288; lo volvimos a bajar a 8192."]
        with mock.patch.object(extract, "extract_facts", return_value=(facts, {})), \
             mock.patch.object(extract, "_adjudicate",
                               return_value={"decision": "ADD", "merged": facts[0]}):
            res = extract.ingest(
                "El ctx-size de lfm3-1.7b ya no es 12288; lo volvimos a bajar a 8192.",
                memory=self.m, user_id="u")
        self.assertTrue(res["results"][0]["memory"].startswith("El ctx-size"))


class TestHealAndInplace(DecideBase):
    def test_heal_valid_until_from_superseding_row(self):
        old_id = self.m.add("El puerto es 8000.", infer=False)["results"][0]["id"]
        new_id = self.m.add("El puerto es 8787.", infer=False)["results"][0]["id"]
        self.m.rows[new_id]["metadata"]["supersedes"] = old_id
        self.m.rows[new_id]["metadata"]["valid_from"] = "2026-12-09T10:00:00+00:00"
        self.m.rows[new_id]["created_at"] = "2026-12-09T10:00:00+00:00"
        rows = [dict(r) for r in self.m.rows.values()]
        fixed = extract._heal_supersessions(self.m, rows)
        self.assertEqual(fixed, 1)
        self.assertEqual(self.m.rows[old_id]["metadata"]["valid_until"],
                         "2026-12-09T10:00:00+00:00")

    def test_inplace_keeps_id_and_updates_rev_entities(self):
        first = self.decide("El puerto es 8000.")
        valid_from = self.m.rows[first["id"]]["metadata"]["valid_from"]
        with mock.patch.object(extract, "EXTRACT_SUPERSEDE", "inplace"):
            upd = self.decide("El puerto es 8787.")
        self.assertEqual(upd["id"], first["id"])
        row = self.m.rows[first["id"]]
        self.assertEqual(row["memory"], "El puerto es 8787.")
        self.assertEqual(int(row["metadata"].get("rev") or 1), 2)
        self.assertIn("8787", row["metadata"].get("entities", ""))
        self.assertEqual(row["metadata"].get("valid_from"), valid_from)


class TestNegationSubjects(DecideBase):
    def test_negation_variants(self):
        for text in [
            "El servicio quedó desactivado.",
            "El servicio fue eliminado.",
            "El servicio se eliminó ayer.",
            "El túnel se desactivó.",
            "The service was disabled.",
            "The service was deleted.",
            "El modelo quedó deprecated.",
            "The tunnel no longer listens on 8000.",
        ]:
            with self.subTest(text=text):
                self.assertTrue(extract._is_negation_fact(text), text)

    def test_subject_of_english(self):
        self.assertEqual(
            extract._subject_of("The admin tunnel listens on 127.0.0.1:8000."),
            "The admin tunnel")
        self.assertEqual(
            extract._subject_of("The backup service runs with restic daily."),
            "The backup service")

    def test_content_tokens_do_not_fuse_preposition_and_path(self):
        toks = extract.content_tokens(
            "El backup corre con restic hacia /mnt/backup/canary6.")
        self.assertIn("hacia", toks)
        self.assertIn("/mnt/backup/canary6", toks)
        self.assertNotIn("hacia/mnt/backup/canary6", toks)

    def test_hard_tokens_case_insensitive_subset(self):
        # Separated literals are hard tokens; casing must not matter.
        fact = "El servidor usa PostgreSQL-17."
        mem = "El servidor de staging usa postgresql-17 en el puerto 5433."
        s = extract._candidate_signals(fact, {"memory": mem, "score": 0.9})
        self.assertTrue(s["subset_dup"], s)

    def test_conflict_update_preserves_qualifier(self):
        self.assertEqual(self.decide(
            "El túnel de administración de Atlas escucha en 127.0.0.1:8787 con lfm3-1.7b.")["event"],
            "ADD")
        upd = self.decide(
            "El túnel de administración de Atlas vuelve a escuchar en 127.0.0.1:8000.")
        self.assertEqual(upd["event"], "UPDATE")
        self.assertIn("con lfm3-1.7b", upd["memory"], upd)

    def test_conflict_update_keeps_own_qualifier(self):
        self.decide("El túnel de administración de Atlas escucha en 127.0.0.1:8787 con lfm3-1.7b.")
        upd = self.decide(
            "El túnel de administración de Atlas escucha en 127.0.0.1:8000 con otro-modelo.")
        self.assertEqual(upd["event"], "UPDATE")
        self.assertIn("con otro-modelo", upd["memory"], upd)
        self.assertNotIn("lfm3-1.7b", upd["memory"], upd)

    def test_budget_exhausted_counts_dropped(self):
        self.m.add("El pipeline de datos usa MinIO en http://127.0.0.1:9000 con bucket atlas-raw.",
                   infer=False)
        stats = {}
        res = extract.decide_one(
            self.m, "El pipeline usa caché local persistente.", user_id="u", agent_id=None,
            existing=extract._all_memories(self.m, user_id="u", agent_id=None),
            metadata={}, adjudications_left=[0], stats=stats)
        self.assertIsNone(res)
        self.assertEqual(int(stats.get("budget_noops") or 0), 1, stats)


class TestLexicalScan(DecideBase):
    """Rows outside the embedding top-5 must still dedupe/conflict."""

    def test_subset_found_lexically_when_search_misses(self):
        self.m.add("User's laptop (Linux) Mem0 MCP bridge is configured with script "
                   "~/.local/bin/mem0_mcp_bridge.py (uv, mcp<2), token at ~/.config/mem0/token "
                   "(0600); OpenCode mcp.mem0 and Hermes mcp_servers.mem0 point to the same script "
                   "(Hermes filters env, so token is in file).", infer=False)
        with mock.patch.object(extract, "_search_candidates", return_value=[]):
            self.assertIsNone(self.decide(
                "Mi bridge de Mem0 en el laptop usa el script ~/.local/bin/mem0_mcp_bridge.py con uv."))

    def test_conflict_found_lexically_when_search_empty(self):
        self.m.add("El puerto es 8000.", infer=False)
        with mock.patch.object(extract, "_search_candidates", return_value=[]):
            upd = self.decide("El puerto es 8787.")
        self.assertEqual(upd["event"], "UPDATE")

    def test_unrelated_existing_rows_do_not_block_add(self):
        self.m.add("El backup corre con restic a las 03:30 UTC.", infer=False)
        with mock.patch.object(extract, "_search_candidates", return_value=[]):
            res = self.decide("El ctx-size de lfm3-1.7b es 8192.")
        self.assertEqual(res["event"], "ADD")


class TestP2(DecideBase):
    def test_plain_literals_are_hard_tokens(self):
        toks = extract._hard_tokens("El servidor usa PostgreSQL 17 con MinIO y versión 2.5.")
        for expected in ("postgresql", "17", "minio", "2.5"):
            self.assertIn(expected, toks, toks)

    def test_chunk_overlap_keeps_previous_paragraph(self):
        paras = [f"Párrafo de contexto número {i} sobre el túnel de administración del "
                 f"servidor principal con detalle operativo {i}." for i in range(6)]
        text = "\n\n".join(paras)
        chunks = extract.chunk_text(text, max_chars=500)
        self.assertGreater(len(chunks), 1)
        # The second chunk starts with the previous chunk's last paragraph
        # (at 500 chars, 4 paragraphs fit per chunk: overlaps paragraph idx 3).
        self.assertTrue(chunks[1].startswith(paras[3]), chunks[1][:80])

    def test_lexical_near_dup_blocks_add_when_search_misses(self):
        self.m.add("El panel usa autenticación básica y certificado externo.", infer=False)
        with mock.patch.object(extract, "_search_candidates", return_value=[]):
            self.assertIsNone(self.decide("El panel usa autenticación básica."))

    def test_lexical_near_dup_reaches_adjudicator(self):
        self.m.add("El pipeline de producción usa caché local en servidor.", infer=False)
        calls = []

        def adj(fact, cand, stats=None):
            calls.append((fact, cand.get("memory")))
            return {"decision": "NOOP", "merged": ""}

        with mock.patch.object(extract, "_search_candidates", return_value=[]), \
             mock.patch.object(extract, "_adjudicate", adj):
            self.assertIsNone(self.decide(
                "El pipeline de producción usa caché local persistente con servidor dedicado."))
        self.assertEqual(len(calls), 1, calls)

    def test_facts_cap_default_at_least_10(self):
        self.assertGreaterEqual(extract.EXTRACT_MAX_FACTS, 10)


class TestEnglishBilingual(DecideBase):
    """English mirrors of the Spanish pipeline cases (prompts are bilingual)."""

    def sig(self, fact, mem, score=0.9):
        return extract._candidate_signals(fact, {"memory": mem, "score": score})

    def test_prompts_are_language_agnostic(self):
        self.assertIn("same language", extract.EXTRACTION_PROMPT)
        self.assertIn("same language", extract.ADJUDICATE_PROMPT)
        self.assertIn("español", extract.EXTRACTION_PROMPT_ES)
        self.assertIn("MEMORIA", extract.ADJUDICATE_PROMPT_ES)
        self.assertTrue(extract.EXTRACT_PROMPT_VERSION.startswith("v6"))
        self.assertTrue(extract._looks_spanish("El túnel escucha en el puerto 8000."))
        self.assertFalse(extract._looks_spanish("The tunnel listens on port 8000."))
        self.assertEqual(extract._extraction_prompt(
            "El túnel escucha en el puerto 8000 con lfm3-1.7b.")[1], "Texto")
        self.assertEqual(extract._extraction_prompt(
            "The tunnel listens on port 8000 with lfm3-1.7b.")[1], "Text")

    def test_conflict_english_same_slot(self):
        cases = [
            ("The port is 8787.", "The port is 8000."),
            ("The ctx-size of lfm3-1.7b is 8192.", "The ctx-size of lfm3-1.7b is 12288."),
            ("The Atlas admin tunnel listens on 127.0.0.1:8000 again.",
             "The Atlas admin tunnel listens on 127.0.0.1:8787."),
        ]
        for fact, mem in cases:
            with self.subTest(fact=fact):
                self.assertTrue(self.sig(fact, mem)["conflict"], (fact, mem))

    def test_no_conflict_english_different_attribute(self):
        s = self.sig("The Atlas admin tunnel uses the lfm3-1.7b model.",
                     "The Atlas admin tunnel listens on 127.0.0.1:8000.")
        self.assertFalse(s["conflict"])
        self.assertFalse(s["subset_dup"])

    def test_subject_of_english_negation(self):
        self.assertEqual(
            extract._subject_of("The Atlas admin tunnel no longer listens on 127.0.0.1:8000."),
            "The Atlas admin tunnel")
        self.assertTrue(extract._needs_subject("Now listens on 127.0.0.1:8787."))

    def test_english_negation_variants(self):
        for text in [
            "The service is no longer enabled.",
            "The service was removed.",
            "The cache has been retired.",
            "The tunnel no longer listens on 8000.",
            "The old worker was shut down.",
        ]:
            with self.subTest(text=text):
                self.assertTrue(extract._is_negation_fact(text), text)

    def test_english_chain_add_update_noop(self):
        self.assertEqual(self.decide(
            "The Atlas admin tunnel listens on 127.0.0.1:8000.")["event"], "ADD")
        upd = self.decide("The Atlas admin tunnel listens on 127.0.0.1:8787.")
        self.assertEqual(upd["event"], "UPDATE")
        self.assertIsNone(self.decide(
            "The Atlas admin tunnel listens on 127.0.0.1:8787."))

    def test_english_subset_dup(self):
        s = self.sig("The staging server uses PostgreSQL-17.",
                     "The staging server uses PostgreSQL-17 on port 5433.")
        self.assertTrue(s["subset_dup"], s)

    def test_english_lexical_near_dup_blocks_add(self):
        self.m.add("The panel uses basic authentication and an external certificate.",
                   infer=False)
        with mock.patch.object(extract, "_search_candidates", return_value=[]):
            self.assertIsNone(self.decide("The panel uses basic authentication."))

    def test_guard_literals_english(self):
        repaired, issues = extract.guard_literals(
            "The job runs llama-server daily.", "The job runs llama-server daily.")
        self.assertEqual(repaired, "The job runs llama-server daily.")
        self.assertEqual(issues, [])
        _, issues2 = extract.guard_literals(
            "The server uses PostgreSQL 18.", "The server uses PostgreSQL 17.")
        self.assertTrue(any(i.get("token") == "18" for i in issues2), issues2)

    def test_extract_facts_drops_invented_literals(self):
        data = {"facts": ["The staging database is PostgreSQL 17 on port 5433.",
                          "The nightly backup runs at 03:30 UTC with restic from /srv/backup."]}
        with mock.patch.object(extract, "_chat_json", return_value=(data, {})):
            facts, _ = extract.extract_facts(
                "On the staging server, the database is PostgreSQL 17 on port 5433.")
        self.assertEqual(facts, ["The staging database is PostgreSQL 17 on port 5433."])

    def test_english_chunk_overlap_keeps_previous_paragraph(self):
        paras = [f"Context paragraph number {i} about the main server admin tunnel "
                 f"with operational detail {i} in production." for i in range(6)]
        text = "\n\n".join(paras)
        chunks = extract.chunk_text(text, max_chars=500)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(chunks[1].startswith(paras[3]), chunks[1][:80])


class TestPromptsJson(unittest.TestCase):
    def _repo_prompts(self):
        path = Path(__file__).resolve().parents[2] / "prompts.json"
        return path, json.loads(path.read_text(encoding="utf-8"))

    def test_json_matches_builtin_constants(self):
        _, data = self._repo_prompts()
        fallback = extract._fallback_prompts_data()
        self.assertEqual(data["extraction"]["en"], fallback["extraction"]["en"])
        self.assertEqual(data["extraction"]["es"], fallback["extraction"]["es"])
        self.assertEqual(data["adjudicate"]["en"], fallback["adjudicate"]["en"])
        self.assertEqual(data["adjudicate"]["es"], fallback["adjudicate"]["es"])
        # Module globals must be the JSON values.
        self.assertEqual(extract.EXTRACTION_PROMPT, data["extraction"]["en"])
        self.assertEqual(extract.EXTRACTION_PROMPT_ES, data["extraction"]["es"])
        self.assertEqual(extract.ADJUDICATE_PROMPT, data["adjudicate"]["en"])
        self.assertEqual(extract.ADJUDICATE_PROMPT_ES, data["adjudicate"]["es"])
        self.assertEqual(
            extract._adjudicate_prompt("The tunnel listens on port 8000."),
            (data["adjudicate"]["en"], "MEMORY", "NEW FACT"))

    def test_invalid_json_fails_clearly(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "prompts.json"
            bad.write_text("{not json", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "invalid prompts JSON"):
                extract._load_prompts_data(bad)

    def test_missing_key_fails_clearly(self):
        _, data = self._repo_prompts()
        del data["extraction"]["es"]
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "prompts.json"
            bad.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "missing required key"):
                extract._load_prompts_data(bad)

    def test_missing_explicit_file_fails(self):
        with self.assertRaisesRegex(RuntimeError, "prompts file not found"):
            extract._load_prompts_data("/nonexistent/prompts.json")

    def test_alternate_file_via_env(self):
        import subprocess

        _, data = self._repo_prompts()
        data = json.loads(json.dumps(data))
        data["version"] = "env-version"
        data["extraction"]["en"] = "ENV CUSTOM PROMPT"
        with tempfile.TemporaryDirectory() as td:
            alt = Path(td) / "alt-prompts.json"
            alt.write_text(json.dumps(data), encoding="utf-8")
            root = str(Path(__file__).resolve().parents[2])
            env = dict(os.environ, EXTRACT_PROMPTS_FILE=str(alt))
            env.pop("EXTRACT_PROMPT_VERSION", None)
            out = subprocess.run(
                [sys.executable, "-c",
                 "import extract; print(extract.EXTRACTION_PROMPT); "
                 "print(extract.EXTRACT_PROMPT_VERSION)"],
                cwd=root, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.splitlines(), ["ENV CUSTOM PROMPT", "env-version"])

    def test_alternate_file_loads_via_path(self):
        _, data = self._repo_prompts()
        data = json.loads(json.dumps(data))
        data["version"] = "test-version"
        data["extraction"]["en"] = "CUSTOM EN PROMPT"
        with tempfile.TemporaryDirectory() as td:
            alt = Path(td) / "alt-prompts.json"
            alt.write_text(json.dumps(data), encoding="utf-8")
            loaded = extract._load_prompts_data(alt)
        self.assertEqual(loaded["version"], "test-version")
        self.assertEqual(loaded["extraction"]["en"], "CUSTOM EN PROMPT")
        # Loading an alternate file must not mutate module globals.
        self.assertNotEqual(extract.EXTRACTION_PROMPT, "CUSTOM EN PROMPT")


class TestBuildGraph(unittest.TestCase):
    def rows(self):
        return [
            {"id": "a1", "memory": "El túnel escucha en 127.0.0.1:8000 con lfm3-1.7b.",
             "created_at": "2026-12-09T01:00:00+00:00",
             "metadata": {"project": "proj-mem0", "status": "superseded", "rev": 1,
                          "superseded_by": "a2"}},
            {"id": "a2", "memory": "El túnel escucha en 127.0.0.1:8787 con lfm3-1.7b.",
             "created_at": "2026-12-09T02:00:00+00:00",
             "metadata": {"project": "proj-mem0", "status": "active", "rev": 2,
                          "supersedes": "a1"}},
            {"id": "b1", "memory": "El backup corre con restic hacia /mnt/backup/atlas.",
             "created_at": "2026-12-09T03:00:00+00:00",
             "metadata": {"project": "proj-infra", "entities": "[\"/mnt/backup/atlas\"]"}},
        ]

    def test_nodes_edges_clusters(self):
        g = extract.build_graph(self.rows())
        nodes = {n["id"]: n for n in g["nodes"]}
        self.assertEqual(nodes["a2"]["kind"], "memory")
        self.assertEqual(nodes["a2"]["status"], "active")
        self.assertEqual(nodes["a1"]["status"], "superseded")
        sup = [e for e in g["edges"] if e["type"] == "supersedes"]
        self.assertEqual(len(sup), 1)
        self.assertEqual((sup[0]["source"], sup[0]["target"]), ("a2", "a1"))
        ent = [e for e in g["edges"] if e["type"] == "entity"]
        self.assertTrue(ent)
        self.assertTrue(all(e["target"].startswith("entity:") for e in ent))
        self.assertIn("entity:/mnt/backup/atlas", nodes)
        clusters = {c["label"]: c["count"] for c in g["clusters"]}
        self.assertEqual(clusters["proj-mem0"], 2)
        self.assertEqual(clusters["proj-infra"], 1)

    def test_dangling_supersedes_omitted(self):
        rows = self.rows()
        rows[1]["metadata"]["supersedes"] = "ghost"
        g = extract.build_graph(rows)
        self.assertEqual([e for e in g["edges"] if e["type"] == "supersedes"], [])

    def test_entity_weight_decreases_with_frequency(self):
        g = extract.build_graph(self.rows())
        weights = {e["target"]: e["weight"] for e in g["edges"] if e["type"] == "entity"}
        # lfm3-1.7b appears in both tunnel rows (df=2) and must weigh less
        # than a path appearing once.
        self.assertLess(weights["entity:lfm3-1.7b"], weights["entity:/mnt/backup/atlas"])


if __name__ == "__main__":
    unittest.main()
