"""WSGI 网页/API 层测试：直接调用应用，覆盖路由、JSON、表单重定向与脱敏。"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import db  # noqa: E402
import webapp  # noqa: E402


class WsgiClient:
    def __init__(self, app):
        self.app = app

    def call(self, method: str, path: str, body=None, form=None):
        parsed = urllib.parse.urlsplit(path)
        data = b""
        headers = {}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["CONTENT_TYPE"] = "application/json; charset=utf-8"
        elif form is not None:
            data = urllib.parse.urlencode(form, doseq=True).encode("utf-8")
            headers["CONTENT_TYPE"] = "application/x-www-form-urlencoded"
        environ = {
            "REQUEST_METHOD": method,
            "PATH_INFO": parsed.path,
            "QUERY_STRING": parsed.query,
            "SERVER_NAME": "testserver",
            "SERVER_PORT": "80",
            "wsgi.url_scheme": "http",
            "wsgi.input": io.BytesIO(data),
            "CONTENT_LENGTH": str(len(data)),
            **headers,
        }
        captured = {}

        def start_response(status, response_headers, exc_info=None):
            captured["status"] = status
            captured["headers"] = response_headers

        chunks = self.app(environ, start_response)
        raw = b"".join(chunks)
        header_map = {k.lower(): v for k, v in captured["headers"]}
        ctype = header_map.get("content-type", "")
        if "application/json" in ctype:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                payload = raw.decode("utf-8", "replace")
        else:
            payload = raw.decode("utf-8", "replace")
        return int(captured["status"].split(" ", 1)[0]), header_map, payload


class WebAppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "web.sqlite3"
        db.init_db(db.connect(self.db_path))
        self.app = webapp.WebApp(str(self.db_path))
        self.client = WsgiClient(self.app)

    def tearDown(self):
        self.tmp.cleanup()

    def seed_scenario_over_http(self):
        c = self.client
        st, _, ex = c.call("POST", "/api/exhibition", {"title": "网页测试展"})
        self.assertEqual(st, 201, ex)
        st, _, a = c.call("POST", "/api/books/A/units", {"units": [
            {"text": "夜船"}, {"text": "到岸"}, {"text": "回灯"}, {"text": "回灯"}]})
        self.assertEqual(st, 201, a)
        st, _, b = c.call("POST", "/api/books/B/units", {"units": [
            {"text": "Night boat"},
            {"text": "[私人藏家注]", "is_private": True},
            {"text": "Returns"}, {"text": "Returns"}]})
        self.assertEqual(st, 201, b)
        ea = c.call("GET", "/api/editor/A")[2]
        eb = c.call("GET", "/api/editor/B")[2]
        ac = [x["id"] for x in ea["clauses"]]
        bc = [x["id"] for x in eb["clauses"]]
        c.call("POST", "/api/alignments", {"members": [
            {"side": "A", "clause_id": ac[0]}, {"side": "B", "clause_id": bc[0]}],
            "status": "confirmed_public"})
        c.call("POST", "/api/alignments", {"members": [
            {"side": "A", "clause_id": ac[1]}, {"side": "B", "clause_id": bc[1]}],
            "status": "confirmed_internal"})
        c.call("POST", "/api/alignments", {"members": [
            {"side": "A", "clause_id": ac[2]}, {"side": "B", "clause_id": bc[2]}],
            "status": "confirmed_public"})
        c.call("POST", "/api/alignments", {"members": [
            {"side": "A", "clause_id": ac[3]}, {"side": "B", "clause_id": bc[3]}],
            "status": "confirmed_public"})
        st, _, label = c.call("POST", "/api/labels",
                              {"alignment_no": "ALN-0001", "title": "夜船"})
        self.assertEqual(st, 201, label)
        merged = c.call("POST", "/api/editor/A/merge",
                        {"clause_ids": [ac[2], ac[3]], "text": "回灯"})[2]
        c.call("POST", "/api/editor/B/omit", {"clause_id": bc[1], "omitted": True})
        return label["label_no"], merged["merged_clause_id"], ac, bc

    def test_health_and_empty_home(self):
        st, _, body = self.client.call("GET", "/api/health")
        self.assertEqual(st, 200)
        self.assertTrue(body["ok"])
        st, _, html = self.client.call("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn("旧书展览目录", html)
        self.assertIn("尚未签发", html)

    def test_full_http_flow_and_public_redaction(self):
        label_no, merged_id, ac, bc = self.seed_scenario_over_http()
        st, _, home = self.client.call("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(label_no, home)
        self.assertIn("夜船", home)
        self.assertNotIn("[私人藏家注]", home)
        self.assertNotIn("B-002", home)

        st, _, page = self.client.call("GET", f"/labels/{label_no}")
        self.assertEqual(st, 200)
        self.assertIn("Night boat", page)
        self.assertIn("A-001", page)
        self.assertIn("B-001", page)
        self.assertNotIn("[私人藏家注]", page)
        self.assertNotIn("B-002", page)

        st, _, priv = self.client.call("GET", "/api/public/sources/B/B-002")
        self.assertEqual(st, 404)
        self.assertEqual(priv["error"], "source_not_public")
        st, _, b1 = self.client.call("GET", "/api/public/sources/B/B-001")
        self.assertEqual(st, 200)
        self.assertEqual(b1["text"], "Night boat")

        st, _, ho = self.client.call("GET", "/api/handover")
        by_no = {c["alignment_no"]: c for c in ho["old_alignments"]}
        self.assertEqual(by_no["ALN-0001"]["classification"], "bilateral_supported")
        self.assertEqual(by_no["ALN-0002"]["classification"], "one_side_only")
        self.assertEqual(by_no["ALN-0003"]["classification"], "ambiguous_recheck")

        # 人工合校新对齐
        st, _, col = self.client.call("POST", "/api/handover/collation", {
            "a_clause_ids": [merged_id],
            "b_clause_ids": [bc[2], bc[3]],
            "old_alignment_nos": ["ALN-0003", "ALN-0004"]})
        self.assertEqual(st, 201, col)
        self.assertEqual(col["alignment_no"], "COL-0001")

        # 交件网页渲染出三类判定与待复核项
        st, _, handover_html = self.client.call("GET", "/staff/handover")
        self.assertEqual(st, 200)
        self.assertIn("旧对齐仍有双侧真实来源支撑", handover_html)
        self.assertIn("只能一侧保留公开来源", handover_html)
        self.assertIn("必须重新看纸本", handover_html)
        self.assertIn("COL-0001", handover_html)

    def test_staff_pages_all_render_after_seed(self):
        self.seed_scenario_over_http()
        for path, needle in [
            ("/staff", "业务流程"),
            ("/staff/entry", "馆员录入双方原书"),
            ("/staff/entry?side=B", "乙本（英文）"),
            ("/staff/editor/A", "甲本校稿"),
            ("/staff/editor/B", "乙本校稿"),
            ("/staff/align", "对齐工作台"),
            ("/staff/handover", "交件复核"),
            ("/staff/labels", "展签签发"),
        ]:
            st, _, html = self.client.call("GET", path)
            self.assertEqual(st, 200, f"{path} -> {st}: {html[:300] if isinstance(html,str) else html}")
            self.assertIn(needle, html, f"{path} 缺少 {needle!r}")

    def test_ui_full_scenario_via_forms(self):
        c = self.client
        # 馆员录入（表单）
        st, h, _ = c.call("POST", "/ui/entry", form={
            "side": "A",
            "lines": "夜船\n到岸\n回灯\n回灯",
            "private_lines": "",
            "reading_action": "read"})
        self.assertEqual(st, 303, h)
        self.assertIn("msg=", h["location"])
        st, h, _ = c.call("POST", "/ui/entry", form={
            "side": "B",
            "lines": "Night boat\n[私人藏家注]\nReturns\nReturns",
            "private_lines": "2",
            "reading_action": "read"})
        self.assertEqual(st, 303, h)

        ac = [x["id"] for x in c.call("GET", "/api/editor/A")[2]["clauses"]]
        bc = [x["id"] for x in c.call("GET", "/api/editor/B")[2]["clauses"]]

        def ui_align(a_ids, b_ids, status):
            return c.call("POST", "/ui/align", form={
                "A_clause": [str(i) for i in a_ids],
                "B_clause": [str(i) for i in b_ids],
                "status": status, "note": "表单初校"})

        self.assertEqual(ui_align([ac[0]], [bc[0]], "confirmed_public")[0], 303)
        self.assertEqual(ui_align([ac[1]], [bc[1]], "confirmed_internal")[0], 303)
        self.assertEqual(ui_align([ac[2]], [bc[2]], "confirmed_public")[0], 303)
        self.assertEqual(ui_align([ac[3]], [bc[3]], "confirmed_public")[0], 303)

        # 先签夜船展签
        st, h, _ = c.call("POST", "/ui/label",
                          form={"alignment_no": "ALN-0001", "title": "夜船", "body": "双侧互证"})
        self.assertEqual(st, 303)
        self.assertIn("ZP-0001", h["location"])

        # 甲并句、乙省略私人注记
        st, h, _ = c.call("POST", "/ui/merge", form={
            "side": "A", "merge_id": [str(ac[2]), str(ac[3])], "merged_text": "回灯"})
        self.assertEqual(st, 303)
        st, _, ea = c.call("GET", "/api/editor/A")
        merged_id = next(x["id"] for x in ea["clauses"] if x["edit_kind"] == "merged")
        st, h, _ = c.call("POST", "/ui/omit", form={
            "side": "B", "clause_id": str(bc[1]), "omitted": "1"})
        self.assertEqual(st, 303)

        # 交件后人工合校（表单），再纸本确认并签发新展签
        st, h, _ = c.call("POST", "/ui/collation", form={
            "a_clause_ids": [str(merged_id)],
            "b_clause_ids": [str(bc[2]), str(bc[3])],
            "old_alignment_nos": ["ALN-0003", "ALN-0004"],
            "note": "表单选择并组合校"})
        self.assertEqual(st, 303)
        self.assertIn("COL-0001", h["location"])
        st, h, _ = c.call("POST", "/ui/confirm", form={"alignment_no": "COL-0001"})
        self.assertEqual(st, 303)
        st, h, _ = c.call("POST", "/ui/label",
                          form={"alignment_no": "COL-0001", "title": "", "body": ""})
        self.assertEqual(st, 303)
        self.assertIn("ZP-0002", h["location"])

        st, _, home = c.call("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn("ZP-0001", home)
        self.assertIn("ZP-0002", home)
        self.assertNotIn("[私人藏家注]", home)
        self.assertNotIn("B-002", home)

    def test_editor_merge_checkboxes_inside_merge_form(self):
        self.seed_scenario_over_http()
        st, _, html = self.client.call("GET", "/staff/editor/A")
        self.assertEqual(st, 200)
        form_start = html.index('<form method="post" action="/ui/merge">')
        form_end = html.index("</form>", form_start)
        merge_form_html = html[form_start:form_end]
        self.assertEqual(merge_form_html.count('name="merge_id"'), 3)  # 夜船/到岸/合并回灯
        self.assertIn('value="', merge_form_html)

    def test_ui_entry_form_redirects_and_private_marking(self):
        st, headers, _ = self.client.call("POST", "/ui/entry", form={
            "side": "B",
            "lines": "Night boat\n[私人藏家注]\nReturns\nReturns",
            "private_lines": "2",
            "reading_action": "read",
        })
        self.assertEqual(st, 303)
        self.assertIn("/staff/editor/B", headers["location"])
        st, _, payload = self.client.call("GET", "/api/editor/B")
        private_clauses = [c for c in payload["clauses"] if c["is_private_any"]]
        self.assertEqual(len(private_clauses), 1)
        self.assertEqual(private_clauses[0]["sources"][0]["source_code"], "B-002")

    def test_ui_merge_form_redirect(self):
        self.client.call("POST", "/api/exhibition", {"title": "表单测试"})
        self.client.call("POST", "/api/books/A/units", {"units": [
            {"text": "回灯"}, {"text": "回灯"}]})
        cid = self.client.call("GET", "/api/editor/A")[2]["clauses"]
        ids = [c["id"] for c in cid if c["status"] == "included"]
        st, headers, _ = self.client.call("POST", "/ui/merge", form={
            "side": "A", "merge_id": [str(ids[0]), str(ids[1])],
            "merged_text": "回灯"})
        self.assertEqual(st, 303)
        self.assertIn("msg=", headers["location"])

    def test_unknown_api_404_json_and_unknown_page_404_html(self):
        st, _, body = self.client.call("GET", "/api/nope")
        self.assertEqual(st, 404)
        self.assertEqual(body["error"], "not_found")
        st, _, html = self.client.call("GET", "/no-such-page")
        self.assertEqual(st, 404)
        self.assertIn("404", html)

    def test_bad_json_body_returns_400(self):
        environ = {
            "REQUEST_METHOD": "POST", "PATH_INFO": "/api/exhibition",
            "QUERY_STRING": "", "SERVER_NAME": "t", "SERVER_PORT": "80",
            "wsgi.url_scheme": "http", "wsgi.input": io.BytesIO(b"{not json"),
            "CONTENT_LENGTH": "9", "CONTENT_TYPE": "application/json",
        }
        captured = {}
        self.app(environ, lambda s, h, e=None: captured.update(status=s, headers=h))
        self.assertTrue(captured["status"].startswith("400"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
