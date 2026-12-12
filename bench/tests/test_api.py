#!/usr/bin/env python3
"""API integration tests against a bench instance (never production).

Run with a fresh bench API:
  EXTRACT_MODE=own bench/launch_model.sh lfm3-1.7b
  MEM0_TEST_API=1 python3 -m unittest bench.tests.test_api -v
  MEM0_TEST_API=1 MEM0_TEST_LLM=1 python3 -m unittest bench.tests.test_api -v  # + LLM case
  # Corrections (bench must be launched with the matching MEM0_UI_EDIT):
  MEM0_UI_EDIT=1 bench/launch_model.sh lfm3-1.7b
  MEM0_TEST_API=1 MEM0_UI_EDIT=1 python3 -m unittest bench.tests.test_api.TestApiCorrections -v
  MEM0_UI_EDIT=0 bench/launch_model.sh lfm3-1.7b
  MEM0_TEST_API=1 MEM0_UI_EDIT=0 python3 -m unittest bench.tests.test_api.TestApiCorrectionsDisabled -v
"""
import json
import os
import re
import time
import unittest
import urllib.error
import urllib.request

API = os.environ.get("MEM0_TEST_URL", "http://127.0.0.1:18000")
KEY = os.environ.get("MEM0_TEST_API_KEY", "")
# Correction tests need to know which mode the bench was launched in.
# Accept MEM0_TEST_UI_EDIT (test-runner flag) or MEM0_UI_EDIT (bench flag),
# mirroring how bench/launch_model.sh reads the latter.
UI_EDIT_TEST = os.environ.get("MEM0_TEST_UI_EDIT") or os.environ.get("MEM0_UI_EDIT") or "0"


def req(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if KEY:
        headers["Authorization"] = f"Bearer {KEY}"
    r = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(r, timeout=300) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def add(text, infer=False, user="apitest"):
    status, r = req("POST", "/add", {"text": text, "infer": infer, "user_id": user})
    assert status in (200, 202), r
    tid = r["task_id"]
    while True:
        _, t = req("GET", f"/tasks/{tid}")
        task = t["task"]
        if task.get("status") in ("completed", "failed", "error"):
            break
        time.sleep(0.5)
    assert task.get("status") == "completed", task
    return task


@unittest.skipUnless(os.environ.get("MEM0_TEST_API") == "1",
                     "set MEM0_TEST_API=1 against a bench API")
class TestApiFast(unittest.TestCase):
    def setUp(self):
        self.user = f"apitest{int(time.time() * 1000)}_{self.id().split('.')[-1]}"
        self.a = add(f"El puerto de {self.user} es 8000.", user=self.user)["events"][0]["id"]
        self.b = add(f"El puerto de {self.user} es 9000.", user=self.user)["events"][0]["id"]
        self.c = add(f"El puerto de {self.user} es 7000.", user=self.user)["events"][0]["id"]

    def test_root_and_graph(self):
        status, r = req("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(r.get("service"), "mem0-nano-api")
        self.assertIn("graph_viewer", r.get("endpoints", {}))
        self.assertEqual(r.get("ui"), "/ui")
        with urllib.request.urlopen(API + "/ui/graph", timeout=30) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/html", resp.headers.get_content_type())
            self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
            html = resp.read().decode("utf-8")
        # shared shell: brand, tabs and server-injected token
        self.assertIn("mem0-nano", html)
        self.assertIn('data-nav="/ui"', html)
        self.assertIn('data-nav="/ui/memories"', html)
        self.assertIn('data-nav="/ui/graph"', html)
        self.assertIn('data-nav="/ui/map"', html)
        self.assertIn('data-nav="/ui/docs"', html)
        self.assertIn("__MEM0_TOKEN__", html)
        self.assertNotIn("__PAGE_CONTENT__", html)
        self.assertNotIn("__TOKEN_JSON__", html)
        # The inline script must stay valid JS after placeholder replacement:
        # a variable named window.__ASSET_VER__ became window.<hash> and made
        # the whole script fail to parse, so the token and default user were
        # never set and every UI request went out unauthenticated (401).
        inline = re.search(r"<script>(.*?)</script>", html, re.S)
        self.assertIsNotNone(inline)
        inline_js = inline.group(1)
        self.assertNotIn("__ASSET_VER__", inline_js)
        self.assertNotRegex(inline_js, r"window\.\d")
        self.assertIn("window.__MEM0_DEFAULT_USER__=", inline_js)
        self.assertRegex(inline_js, r'window\.__MEM0_BUILD__="[^"]+"')
        with urllib.request.urlopen(API + "/ui/static/graph.js", timeout=30) as resp:
            self.assertEqual(resp.status, 200)
            js = resp.read().decode("utf-8")
        self.assertIn("/lineage", js)
        self.assertIn("scrollIntoView", js)
        with urllib.request.urlopen(API + "/ui/static/common.js", timeout=30) as resp:
            common_js = resp.read().decode("utf-8")
        self.assertIn("localStorage", common_js)
        # Single-user private deployment: the server-embedded token wins;
        # a saved manual token must not shadow it (that caused UI 401s).
        self.assertIn("embeddedToken", common_js)
        self.assertIn("embeddedToken() || manualToken()", common_js)

    def test_ui_pages_and_redirects(self):
        for path in ("/ui", "/ui/memories", "/ui/docs"):
            with urllib.request.urlopen(API + path, timeout=30) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("text/html", resp.headers.get_content_type())
                self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
        import urllib.error as _ue

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        opener = urllib.request.build_opener(_NoRedirect)
        for old, new in (("/graph?id=abc", "/ui/graph?id=abc"),
                         ("/map?focus=abc", "/ui/map?focus=abc")):
            try:
                opener.open(API + old, timeout=30)
                self.fail(f"{old} did not redirect")
            except _ue.HTTPError as e:
                self.assertEqual(e.code, 307)
                self.assertEqual(e.headers.get("Location"), new)

    def test_stats_and_auth(self):
        if KEY:
            req_noauth = urllib.request.Request(API + "/stats")
            try:
                urllib.request.urlopen(req_noauth, timeout=30)
                self.fail("/stats without a token did not return 401")
            except urllib.error.HTTPError as e:
                self.assertEqual(e.code, 401)
        status, s = req("GET", f"/stats?user_id={self.user}")
        self.assertEqual(status, 200)
        result = s["result"]
        _, lst = req("GET", f"/memories?user_id={self.user}&limit=500&include_superseded=true")
        listed = len(lst["result"]["results"])
        self.assertEqual(result["totals"]["memories"], listed)
        self.assertEqual(result["scanned"], listed)
        self.assertIn("truncated", result)
        self.assertIn("quality", result)
        self.assertIn("tasks", result)
        self.assertEqual(result["user_id"], self.user)

    def test_map_and_graph_data(self):
        with urllib.request.urlopen(API + "/ui/map", timeout=30) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/html", resp.headers.get_content_type())
            self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
            html = resp.read().decode("utf-8")
        self.assertIn("__MEM0_TOKEN__", html)
        self.assertIn('id="zin"', html)
        self.assertIn('id="zout"', html)
        self.assertIn('id="zreset"', html)
        self.assertIn('id="t-dist"', html)
        self.assertIn("stronger = shorter", html)
        self.assertIn("map-frame", html)  # map inside a frame
        self.assertNotIn("yaw+=0.0012", html)  # no automatic rotation
        with urllib.request.urlopen(API + "/ui/static/map.js", timeout=30) as resp:
            self.assertEqual(resp.status, 200)
            js = resp.read().decode("utf-8")
        self.assertIn("/graph/data", js)
        self.assertIn("restFor", js)
        self.assertIn("ENT_REST_MIN", js)
        self.assertIn("ResizeObserver", js)
        self.assertNotIn("yaw+=0.0012", js)  # no automatic rotation
        status, r = req("GET", f"/graph/data?user_id={self.user}")
        self.assertEqual(status, 200)
        nodes = {n["id"]: n for n in r["result"]["nodes"]}
        self.assertIn(self.a, nodes)
        # enriched provenance on memory nodes
        self.assertIn("host", nodes[self.a])
        self.assertIn("agent", nodes[self.a])
        self.assertIn("created_at", nodes[self.a])
        edges = r["result"]["edges"]
        self.assertTrue(any(e["type"] == "entity" for e in edges))
        self.assertTrue(r["result"]["clusters"])

    def test_as_of_invalid_422(self):
        self.assertEqual(req("GET", f"/memories?user_id={self.user}&as_of=garbage")[0], 422)
        self.assertEqual(req("POST", "/search",
                             {"query": "puerto", "user_id": self.user, "as_of": "garbage"})[0], 422)

    def test_patch_invariants(self):
        s, _ = req("PATCH", f"/memories/{self.b}", {"metadata": {"supersedes": self.a}})
        self.assertEqual(s, 400)
        s, _ = req("PATCH", f"/memories/{self.b}", {"metadata": {"status": "superseded"}})
        self.assertEqual(s, 400)
        s, _ = req("PATCH", f"/memories/{self.b}",
                   {"metadata": {"valid_from": "2027-01-01T00:00:00Z",
                                 "valid_until": "2026-01-01T00:00:00Z"}})
        self.assertEqual(s, 400)
        s, _ = req("PATCH", f"/memories/{self.b}", {"supersedes": self.a})
        self.assertEqual(s, 200)
        s, _ = req("PATCH", f"/memories/{self.c}", {"supersedes": self.a})
        self.assertEqual(s, 409)  # fork
        s, _ = req("PATCH", f"/memories/{self.a}", {"metadata": {"status": "active"}})
        self.assertEqual(s, 409)  # cannot reactivate retired row
        s, _ = req("PATCH", f"/memories/{self.a}", {"text": f"El puerto de {self.user} es 8001."})
        self.assertEqual(s, 409)  # cannot rewrite retired row

    def test_text_only_bumps_rev_and_lineage_fields(self):
        s, _ = req("PATCH", f"/memories/{self.c}", {"text": f"El puerto de {self.user} es 7001."})
        self.assertEqual(s, 200)
        _, r = req("GET", f"/memories/{self.c}")
        self.assertEqual(int(r["result"]["metadata"].get("rev") or 1), 2)
        s, _ = req("PATCH", f"/memories/{self.b}", {"supersedes": self.a})
        self.assertEqual(s, 200)
        _, lin = req("GET", f"/memories/{self.b}/lineage")
        self.assertIn("truncated", lin["result"])
        self.assertEqual(lin["result"]["warnings"], [])
        self.assertEqual([n["status"] for n in lin["result"]["chain"]],
                         ["superseded", "active"])

    def test_offset_pagination(self):
        _, r1 = req("GET", f"/memories?user_id={self.user}&limit=2&offset=0&include_superseded=true")
        _, r2 = req("GET", f"/memories?user_id={self.user}&limit=2&offset=2&include_superseded=true")
        self.assertEqual(len(r1["result"]["results"]), 2)
        self.assertEqual(len(r2["result"]["results"]), 1)


@unittest.skipUnless(os.environ.get("MEM0_TEST_API") == "1"
                     and UI_EDIT_TEST == "0",
                     "disabled-edit run: MEM0_TEST_API=1 MEM0_UI_EDIT=0 vs bench with MEM0_UI_EDIT=0")
class TestApiCorrectionsDisabled(unittest.TestCase):
    def test_correction_403_when_ui_edit_disabled(self):
        user = f"apitest{int(time.time() * 1000)}_noedit"
        mid = add(f"El puerto de {user} es 8000.", user=user)["events"][0]["id"]
        status, cfg = req("GET", "/config")
        self.assertEqual(status, 200)
        self.assertFalse(cfg["result"].get("ui_edit"), cfg)
        status, r = req("POST", f"/memories/{mid}/corrections",
                        {"text": f"El puerto de {user} es 9000."})
        self.assertEqual(status, 403)
        self.assertEqual(r.get("detail"), "ui_edit_disabled")
        # The edit bar ships hidden; memories.js only unhides it when
        # /config reports ui_edit=true, and correction buttons need the
        # per-session toggle on top of that.
        with urllib.request.urlopen(API + "/ui/memories", timeout=30) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn('id="edit-bar" class="card edit-bar" hidden', html)


@unittest.skipUnless(os.environ.get("MEM0_TEST_API") == "1"
                     and UI_EDIT_TEST == "1",
                     "set MEM0_TEST_API=1 MEM0_UI_EDIT=1 vs bench with MEM0_UI_EDIT=1")
class TestApiCorrections(unittest.TestCase):
    def setUp(self):
        self.user = f"apitest{int(time.time() * 1000)}_corr"
        self.a = add(f"El puerto de {self.user} es 8000.", user=self.user)["events"][0]["id"]

    def test_correction_chain(self):
        status, cfg = req("GET", "/config")
        self.assertEqual(status, 200)
        self.assertTrue(cfg["result"].get("ui_edit"), cfg)
        status, r = req("POST", f"/memories/{self.a}/corrections",
                        {"text": f"El puerto de {self.user} es 9000.",
                         "note": "port changed after migration"})
        self.assertEqual(status, 201, r)
        new_id = r["id"]
        self.assertEqual(r["supersedes"], self.a)
        _, old = req("GET", f"/memories/{self.a}")
        old_meta = old["result"]["metadata"]
        self.assertEqual(old_meta["status"], "superseded")
        self.assertEqual(old_meta["superseded_by"], new_id)
        self.assertTrue(old_meta.get("valid_until"))
        _, new = req("GET", f"/memories/{new_id}")
        new_meta = new["result"]["metadata"]
        self.assertEqual(new["result"]["memory"], f"El puerto de {self.user} es 9000.")
        self.assertEqual(new_meta["status"], "active")
        self.assertEqual(new_meta["supersedes"], self.a)
        self.assertEqual(int(new_meta["rev"]), 2)
        self.assertEqual(new_meta["valid_from"], old_meta["valid_until"])
        self.assertEqual(new_meta.get("correction_note"), "port changed after migration")
        _, lin = req("GET", f"/memories/{self.a}/lineage")
        self.assertEqual([n["status"] for n in lin["result"]["chain"]],
                         ["superseded", "active"])
        self.assertEqual(lin["result"]["current_id"], new_id)
        # A retired row cannot be corrected again (that would fork the chain).
        status, _ = req("POST", f"/memories/{self.a}/corrections",
                        {"text": f"El puerto de {self.user} es 7000."})
        self.assertEqual(status, 409)

    def test_secret_text_rejected(self):
        status, r = req("POST", f"/memories/{self.a}/corrections",
                        {"text": "El puerto usa api_key=abcd1234xyzsecret"})
        self.assertEqual(status, 400)
        self.assertIn("secret", r.get("detail", ""))

    def test_ui_edit_assets(self):
        with urllib.request.urlopen(API + "/ui/memories", timeout=30) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")
        self.assertIn('id="edit-bar"', html)
        self.assertIn('id="correction-dialog"', html)
        self.assertIn('id="edit-toggle"', html)
        self.assertIn("Enable editing", html)
        self.assertIn('id="app-foot"', html)
        with urllib.request.urlopen(API + "/ui/static/memories.js", timeout=30) as resp:
            js = resp.read().decode("utf-8")
        self.assertIn("/corrections", js)
        self.assertIn("ui_edit", js)
        self.assertIn("Enable editing", js)
        self.assertIn("editingEnabled", js)
        self.assertNotIn("innerHTML", js)


@unittest.skipUnless(os.environ.get("MEM0_TEST_API") == "1"
                     and os.environ.get("MEM0_TEST_LLM") == "1",
                     "set MEM0_TEST_API=1 MEM0_TEST_LLM=1 against a bench API with LLM")
class TestApiPipeline(unittest.TestCase):
    """Full flow: add (infer) -> correction (infer) -> list -> search ->
    lineage -> graph edges."""

    def test_add_extract_search_lineage_graph(self):
        user = f"pipe{int(time.time() * 1000)}"
        add(f"El túnel de administración de {user} escucha en 127.0.0.1:8000 con lfm3-1.7b.",
            infer=True, user=user)
        add(f"Corrección del túnel de administración de {user}: ya no escucha en 8000; "
            f"ahora escucha en 127.0.0.1:8787.",
            infer=True, user=user)

        status, lst = req("GET", f"/memories?user_id={user}&limit=50&include_superseded=true")
        self.assertEqual(status, 200)
        rows = lst["result"]["results"]
        tunnel = [r for r in rows if "túnel" in r["memory"]]
        active = [r for r in tunnel
                  if ((r.get("metadata") or {}).get("status") or "active") == "active"]
        self.assertEqual(len(active), 1, tunnel)
        self.assertIn("8787", active[0]["memory"])
        self.assertNotIn("8000", active[0]["memory"])
        retired = [r for r in tunnel if r["id"] != active[0]["id"]]
        self.assertEqual(len(retired), 1, tunnel)
        self.assertIn("8000", retired[0]["memory"])

        status, found = req("POST", "/search", {
            "query": f"¿En qué puerto escucha el túnel de administración de {user}?",
            "user_id": user, "limit": 5})
        self.assertEqual(status, 200)
        hits = found["result"]["results"]
        self.assertTrue(
            any("8787" in h["memory"] and isinstance(h.get("score"), (int, float))
                for h in hits), hits)

        _, lin = req("GET", f"/memories/{active[0]['id']}/lineage")
        chain = lin["result"]["chain"]
        self.assertEqual([n["status"] for n in chain], ["superseded", "active"])
        self.assertEqual(lin["result"]["current_id"], active[0]["id"])
        self.assertEqual(int(chain[-1]["rev"]), int(chain[0]["rev"]) + 1)

        status, g = req("GET", f"/graph/data?user_id={user}&include_superseded=true")
        self.assertEqual(status, 200)
        edges = g["result"]["edges"]
        self.assertTrue(any(
            e["type"] == "supersedes" and e["source"] == active[0]["id"]
            and e["target"] == retired[0]["id"] for e in edges), edges)
        ent_edges = [e for e in edges if e["type"] == "entity"]
        self.assertTrue(ent_edges, edges)
        self.assertTrue(all(isinstance(e.get("weight"), (int, float)) and e["weight"] > 0
                            for e in ent_edges), ent_edges)


@unittest.skipUnless(os.environ.get("MEM0_TEST_API") == "1"
                     and os.environ.get("MEM0_TEST_LLM") == "1",
                     "set MEM0_TEST_API=1 MEM0_TEST_LLM=1 against a bench API with LLM")
class TestApiLlm(unittest.TestCase):
    def test_correction_across_chunk_boundary(self):
        user = f"overlap{int(time.time() * 1000)}"
        filler = ("Durante la reunión se revisó el estado general del equipo sin "
                  "llegar a decisiones concretas. " * 12)
        paras = [filler] * 4 + [
            f"El túnel de administración de {user} escucha en 127.0.0.1:8000 con lfm3-1.7b."
        ] + [f"Corrección del túnel de {user}: ya no escucha en 8000; "
             f"ahora escucha en 127.0.0.1:8787."]
        text = "\n\n".join(paras)
        add(text, infer=True, user=user)
        rows = req("GET", f"/memories?user_id={user}&limit=50")[1]["result"]["results"]
        tunnel = [m for m in rows if "túnel" in m["memory"]]
        self.assertEqual(len(tunnel), 1, tunnel)
        self.assertIn("8787", tunnel[0]["memory"])
        self.assertIn("túnel de administración", tunnel[0]["memory"])


if __name__ == "__main__":
    unittest.main()
