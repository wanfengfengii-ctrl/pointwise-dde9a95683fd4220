#!/usr/bin/env python3
"""旧书展览目录 Web 应用：服务端渲染网页 + JSON API，仅依赖标准库。

启动：
    python3 -B app/webapp.py --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import traceback
from http import HTTPStatus
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import db as dbmod
    import domain as D
else:  # pragma: no cover - 以包方式导入时
    from . import db as dbmod
    from . import domain as D


# ---------------------------------------------------------------------------
# HTTP 响应与 HTML 辅助
# ---------------------------------------------------------------------------


def _status_text(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "OK"


def json_response(obj, status: int = 200):
    data = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
    return status, [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Content-Length", str(len(data))),
        ("Cache-Control", "no-store"),
    ], data


def html_response(text: str, status: int = 200):
    data = text.encode("utf-8")
    return status, [
        ("Content-Type", "text/html; charset=utf-8"),
        ("Content-Length", str(len(data))),
    ], data


def redirect(location: str, status: int = 303):
    return status, [("Location", location), ("Content-Length", "0")], b""


def esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


_CSS = """
:root{--ink:#1f2933;--muted:#66788a;--line:#d9e0e7;--bg:#f5f1e8;--card:#fffdf7;
--accent:#8a2f2f;--accent2:#1f5c4d;--warn:#9a6700;--bad:#9b2c2c;--ok:#276749;}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB",
"Microsoft YaHei","Noto Sans CJK SC",sans-serif;color:var(--ink);background:var(--bg);line-height:1.65}
a{color:var(--accent2);text-decoration:none}
a:hover{text-decoration:underline}
header.site{background:linear-gradient(135deg,#2b2118,#5a3a2a);color:#f7ecd8;padding:18px 28px;
display:flex;flex-wrap:wrap;align-items:baseline;gap:14px}
header.site h1{font-size:22px;margin:0;letter-spacing:2px}
header.site .sub{color:#d8c3a5;font-size:13px}
nav.tabs{background:#efe6d4;border-bottom:1px solid var(--line);padding:8px 20px;
display:flex;flex-wrap:wrap;gap:6px}
nav.tabs a{padding:6px 12px;border-radius:16px;font-size:14px;color:#4a3b2a}
nav.tabs a:hover{background:#e2d4b8;text-decoration:none}
nav.tabs a.active{background:var(--accent);color:#fff}
main{max-width:1120px;margin:24px auto;padding:0 20px 60px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:18px 20px;
margin:16px 0;box-shadow:0 1px 2px rgba(60,40,20,.05)}
h2{font-size:19px;margin:0 0 12px;border-left:5px solid var(--accent);padding-left:10px}
h3{font-size:16px;margin:18px 0 8px}
.muted{color:var(--muted);font-size:13px}
.grid{display:grid;gap:14px}.grid-2{grid-template-columns:repeat(auto-fit,minmax(320px,1fr))}
.grid-3{grid-template-columns:repeat(auto-fit,minmax(220px,1fr))}
table{width:100%;border-collapse:collapse;font-size:14px;background:#fff}
th,td{border:1px solid var(--line);padding:8px 10px;vertical-align:top;text-align:left}
th{background:#f0e9db;font-weight:600}
.badge{display:inline-block;padding:2px 10px;border-radius:12px;font-size:12px;white-space:nowrap}
.b-ok{background:#e3f2e8;color:var(--ok);border:1px solid #b7dfc4}
.b-one{background:#fdf3e0;color:var(--warn);border:1px solid #ecd3a3}
.b-bad{background:#fbe4e4;color:var(--bad);border:1px solid #f0b8b8}
.b-gray{background:#eef1f4;color:#445;border:1px solid #d3dae2}
.b-internal{background:#efe7f6;color:#5b3a8c;border:1px solid #d6c2ec}
.b-new{background:#e0f0ee;color:var(--accent2);border:1px solid #b3dcd5}
form.inline{display:inline}
label.field{display:block;font-size:13px;color:#4a3b2a;margin:10px 0 4px;font-weight:600}
input[type=text],textarea,select{width:100%;padding:8px 10px;border:1px solid #c4ccd4;border-radius:6px;
font:inherit;background:#fff}
textarea{min-height:90px}
button,.btn{display:inline-block;border:0;border-radius:6px;padding:8px 16px;font-size:14px;
cursor:pointer;background:var(--accent);color:#fff}
button.secondary,.btn.secondary{background:#6b7c8d}
button.ghost{background:#fff;color:var(--accent2);border:1px solid var(--accent2)}
button.small{padding:3px 10px;font-size:12px}
.msg{background:#e3f2e8;border:1px solid #b7dfc4;color:var(--ok);padding:10px 14px;border-radius:8px;margin:12px 0}
.err{background:#fbe4e4;border:1px solid #f0b8b8;color:var(--bad);padding:10px 14px;border-radius:8px;margin:12px 0}
.label-card{border-top:4px solid var(--accent)}
.label-no{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;color:var(--accent)}
.quote{font-size:20px;letter-spacing:1px;color:#2b2118;margin:6px 0}
.prov{background:#f7f3e9;border:1px dashed #cbb98f;border-radius:8px;padding:10px 14px;font-size:13px}
.pill-row{display:flex;flex-wrap:wrap;gap:8px;margin:8px 0}
.stat{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;text-align:center}
.stat .n{font-size:28px;font-weight:700;color:var(--accent)}
.stat .t{font-size:13px;color:var(--muted)}
.flow{counter-reset:step;list-style:none;padding:0;margin:0}
.flow li{counter-increment:step;padding:10px 12px 10px 44px;position:relative;border:1px solid var(--line);
border-radius:8px;margin:8px 0;background:#fff}
.flow li::before{content:counter(step);position:absolute;left:12px;top:10px;width:24px;height:24px;
border-radius:50%;background:var(--accent2);color:#fff;text-align:center;line-height:24px;font-size:13px}
footer{max-width:1120px;margin:0 auto;padding:0 20px 40px;color:var(--muted);font-size:12px}
details{margin:6px 0}summary{cursor:pointer;font-size:13px;color:var(--accent2)}
.private{color:var(--bad);font-weight:600}
code{background:#eef1f4;padding:1px 5px;border-radius:4px;font-size:12px}
.src-option{display:flex;gap:8px;align-items:flex-start;padding:6px 4px;border-bottom:1px dotted var(--line);font-size:14px}
.align-col{max-height:380px;overflow:auto;border:1px solid var(--line);border-radius:8px;padding:8px;background:#fff}
"""

NAV_ITEMS = [
    ("/staff", "工作台"),
    ("/staff/entry", "馆员录入"),
    ("/staff/editor/A", "甲本校稿"),
    ("/staff/editor/B", "乙本校稿"),
    ("/staff/align", "对齐工作台"),
    ("/staff/handover", "交件复核"),
    ("/staff/labels", "展签签发"),
]


def layout(title: str, body: str, current: str = "", staff_nav: bool = True) -> str:
    if staff_nav:
        nav = '<nav class="tabs">' + "".join(
            f'<a href="{href}" class="{"active" if current == href else ""}">{label}</a>'
            for href, label in NAV_ITEMS
        ) + '<a href="/" style="margin-left:auto">公开展览页 ↗</a></nav>'
    else:
        nav = ('<nav class="tabs"><a href="/" class="active">公开展览目录</a>'
               '<a href="/staff">内部工作台</a></nav>')
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} · 旧书展览目录</title>
<style>{_CSS}</style>
</head>
<body>
<header class="site">
  <h1>旧书展览目录 · 双语对勘与展签</h1>
  <span class="sub">Python + SQLite ｜ 甲本中文 / 乙本英文 ｜ 公开输出与私人注记隔离</span>
</header>
{nav}
<main>
{body}
</main>
<footer>本系统为本地演示工程：展签来历在签发时冻结快照；私人藏家注记不进入任何公开页面或接口。</footer>
</body>
</html>"""


def flash(ctx) -> str:
    q = (ctx or {}).get("q", {})
    parts = []
    msg = q.get("msg", [""])[0] if isinstance(q, dict) else ""
    error = q.get("error", [""])[0] if isinstance(q, dict) else ""
    if msg:
        parts.append(f'<div class="msg">✔ {esc(msg)}</div>')
    if error:
        parts.append(f'<div class="err">✖ {esc(error)}</div>')
    return "".join(parts)


def badge_for_classification(cls: str) -> str:
    mapping = {
        D.CLASS_BILATERAL: ("b-ok", "双侧来源支撑"),
        D.CLASS_ONE_SIDE: ("b-one", "仅一侧公开"),
        D.CLASS_AMBIGUOUS: ("b-bad", "待看纸本"),
    }
    cls_name, text = mapping.get(cls, ("b-gray", cls))
    return f'<span class="badge {cls_name}">{esc(text)}</span>'


def status_badge(status: str) -> str:
    mapping = {
        "confirmed_public": ("b-ok", "已确认·公开"),
        "confirmed_internal": ("b-internal", "已确认·内部对照"),
        "proposed_collation": ("b-new", "新合校·待纸本"),
        "included": ("b-ok", "候展在用"),
        "omitted": ("b-one", "候展省略"),
        "merged_superseded": ("b-gray", "已被合并取代"),
        "copy": ("b-gray", "原稿拷贝"),
        "corrected": ("b-new", "已更正"),
        "merged": ("b-new", "合并句"),
        "split": ("b-new", "拆分句"),
    }
    cls_name, text = mapping.get(status, ("b-gray", status))
    return f'<span class="badge {cls_name}">{esc(text)}</span>'


# ---------------------------------------------------------------------------
# 应用
# ---------------------------------------------------------------------------


class WebApp:
    def __init__(self, db_path: str):
        self.db_path = str(db_path)
        # 启动/构造即保证 schema 存在且有一个默认展览，空库也能走通录入界面。
        conn = dbmod.connect(self.db_path)
        try:
            dbmod.init_db(conn)
            D.ensure_default_exhibition(conn)
        finally:
            conn.close()

    # -- WSGI 入口 ---------------------------------------------------------
    def __call__(self, environ, start_response):
        path = urlparse(environ.get("PATH_INFO", "/") or "/").path
        try:
            ctx = self._build_ctx(environ)
            conn = dbmod.connect(self.db_path)
            try:
                status, headers, body = self.route(conn, ctx, path)
            finally:
                conn.close()
        except D.DomainError as exc:
            if path.startswith("/api/"):
                status, headers, body = json_response(
                    {"ok": False, "error": exc.code, "message": exc.message}, exc.status)
            else:
                page = layout(
                    "无法完成请求",
                    f'<div class="card"><h2>操作未完成</h2><div class="err">{esc(exc.message)}</div>'
                    f'<p><a class="btn secondary" href="/staff">返回工作台</a></p></div>',
                    staff_nav=True,
                )
                status, headers, body = html_response(page, exc.status)
        except Exception:  # noqa: BLE001 - 顶层兜底，保证返回 HTTP 错误
            traceback.print_exc()
            status, headers, body = json_response(
                {"ok": False, "error": "internal", "message": "服务器内部错误，详见服务日志。"}, 500)
        start_response(f"{status} {_status_text(status)}", headers)
        return [body]

    @staticmethod
    def _build_ctx(environ) -> dict:
        parsed = urlparse(environ.get("PATH_INFO", "/") or "/")
        query = parse_qs(parsed.query, keep_blank_values=True)
        method = environ.get("REQUEST_METHOD", "GET").upper()
        length = int(environ.get("CONTENT_LENGTH") or 0)
        raw = environ["wsgi.input"].read(length) if length > 0 else b""
        content_type = environ.get("CONTENT_TYPE", "") or ""
        payload: dict = {}
        form: dict = {}
        if raw:
            try:
                if "application/json" in content_type:
                    payload = json.loads(raw.decode("utf-8") or "{}")
                    if not isinstance(payload, dict):
                        raise ValueError("JSON 主体必须是对象")
                elif "application/x-www-form-urlencoded" in content_type:
                    form = parse_qs(raw.decode("utf-8"), keep_blank_values=True)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                raise D.DomainError("bad_request_body", f"请求内容无法解析：{exc}") from exc
        first_q = {k: v[0] if v else "" for k, v in query.items()}
        first_f = {k: v[0] if v else "" for k, v in form.items()}
        return {
            "method": method,
            "query": query,
            "q": first_q,
            "json": payload,
            "form": form,
            "f": first_f,
        }

    # -- 路由 ---------------------------------------------------------------
    def route(self, conn, ctx: dict, path: str):
        m = ctx["method"]

        # 健康检查
        if path in ("/health", "/api/health") and m == "GET":
            return json_response({"ok": True, "service": "old-book-exhibition-catalog",
                                  "time": D.now_iso(), "db": self.db_path})

        # 公开网页
        if path == "/" and m == "GET":
            return html_response(self.page_home(conn))
        if re.fullmatch(r"/labels/[^/]+", path) and m == "GET":
            return html_response(self.page_label(conn, path.rsplit("/", 1)[-1]))
        mt = re.fullmatch(r"/public/sources/([AB])/([^/]+)", path)
        if mt and m == "GET":
            return html_response(self.page_public_source(conn, mt.group(1), mt.group(2)))

        # 内部工作台网页
        if path == "/staff" and m == "GET":
            return html_response(self.page_staff(conn))
        if path == "/staff/entry" and m == "GET":
            return html_response(self.page_entry(conn, ctx))
        mt = re.fullmatch(r"/staff/editor/([AB])", path)
        if mt and m == "GET":
            return html_response(self.page_editor(conn, mt.group(1), ctx))
        if path == "/staff/align" and m == "GET":
            return html_response(self.page_align(conn))
        if path == "/staff/handover" and m == "GET":
            return html_response(self.page_handover(conn, ctx))
        if path == "/staff/labels" and m == "GET":
            return html_response(self.page_labels(conn, ctx))

        # 表单动作（PRG）
        if path == "/ui/entry" and m == "POST":
            return self.ui_entry(conn, ctx)
        if path == "/ui/correct" and m == "POST":
            return self.ui_correct(conn, ctx)
        if path == "/ui/merge" and m == "POST":
            return self.ui_merge(conn, ctx)
        if path == "/ui/omit" and m == "POST":
            return self.ui_omit(conn, ctx)
        if path == "/ui/align" and m == "POST":
            return self.ui_align(conn, ctx)
        if path == "/ui/confirm" and m == "POST":
            return self.ui_confirm(conn, ctx)
        if path == "/ui/collation" and m == "POST":
            return self.ui_collation(conn, ctx)
        if path == "/ui/label" and m == "POST":
            return self.ui_label(conn, ctx)

        # JSON API
        if path == "/api/overview" and m == "GET":
            return json_response(D.staff_overview(conn))
        if path == "/api/exhibition":
            if m == "GET":
                return json_response({"exhibition": D.get_current_exhibition(conn)})
            if m == "POST":
                return json_response(D.create_exhibition(
                    conn, ctx["json"].get("title") or "旧书展览"), 201)
        mt = re.fullmatch(r"/api/books/([AB])/units", path)
        if mt and m == "POST":
            units = ctx["json"].get("units")
            if not isinstance(units, list):
                raise D.DomainError("bad_units", "请求体需要 {\"units\": [...]}。")
            return json_response(D.add_units(conn, mt.group(1), units), 201)

        mt = re.fullmatch(r"/api/editor/([AB])", path)
        if mt and m == "GET":
            return json_response(D.get_editor_payload(conn, mt.group(1)))
        mt = re.fullmatch(r"/api/editor/([AB])/correct", path)
        if mt and m == "POST":
            return json_response(D.correct_clause(
                conn, mt.group(1), int(ctx["json"]["clause_id"]),
                ctx["json"].get("text", "")))
        mt = re.fullmatch(r"/api/editor/([AB])/merge", path)
        if mt and m == "POST":
            return json_response(D.merge_clauses(
                conn, mt.group(1), ctx["json"].get("clause_ids", []),
                ctx["json"].get("text")))
        mt = re.fullmatch(r"/api/editor/([AB])/omit", path)
        if mt and m == "POST":
            return json_response(D.set_clause_omitted(
                conn, mt.group(1), int(ctx["json"]["clause_id"]),
                bool(ctx["json"].get("omitted", True))))

        if path == "/api/alignments" and m == "GET":
            return json_response({"alignments": D.list_alignments(conn)})
        if path == "/api/alignments" and m == "POST":
            aln = D.create_alignment(
                conn, ctx["json"].get("members", []),
                ctx["json"].get("status", D.PUBLIC_ALIGNMENT_STATUS),
                note=ctx["json"].get("note"))
            return json_response(aln, 201)
        mt = re.fullmatch(r"/api/alignments/([^/]+)/confirm", path)
        if mt and m == "POST":
            return json_response(D.confirm_alignment(
                conn, mt.group(1), ctx["json"].get("status")))

        if path == "/api/handover" and m == "GET":
            return json_response(D.audit_handover(conn))
        if path == "/api/handover/collation" and m == "POST":
            data = ctx["json"]
            return json_response(D.create_collation(
                conn, data.get("a_clause_ids", []), data.get("b_clause_ids", []),
                data.get("old_alignment_nos", []), note=data.get("note")), 201)

        if path == "/api/labels" and m == "GET":
            return json_response({"labels": D.list_public_labels(conn)})
        if path == "/api/labels" and m == "POST":
            data = ctx["json"]
            return json_response(D.issue_label(
                conn, data["alignment_no"], data.get("title"), data.get("body")), 201)
        mt = re.fullmatch(r"/api/labels/([^/]+)", path)
        if mt and m == "GET":
            return json_response(D.get_label(conn, mt.group(1)))
        mt = re.fullmatch(r"/api/public/sources/([AB])/([^/]+)", path)
        if mt and m == "GET":
            return json_response(D.get_public_source(conn, mt.group(1), mt.group(2)))

        if path.startswith("/api/"):
            return json_response({"ok": False, "error": "not_found",
                                 "message": f"API 路径不存在：{path}"}, 404)
        page = layout("页面不存在",
                      f'<div class="card"><h2>404</h2><p>页面 {esc(path)} 不存在。</p>'
                      f'<p><a class="btn" href="/">回到公开展览页</a></p></div>',
                      staff_nav=False)
        return html_response(page, 404)

    # -- 公开网页 -----------------------------------------------------------
    def page_home(self, conn) -> str:
        try:
            ex = D.get_current_exhibition(conn)
            ex_title = ex["title"]
        except D.DomainError:
            ex_title = "旧书展览"
        labels = D.list_public_labels(conn)
        cards = []
        for lb in labels:
            prov = lb["provenance"]
            side_blocks = []
            for side in D.SIDES:
                sp = prov["sides"][side]
                lis = []
                for e in sp["entries"]:
                    href = f"/public/sources/{side}/{quote(e['source_code'])}"
                    lis.append(
                        f'<li><a href="{href}">{esc(e["locator"])} · '
                        f'{esc(e["text"])}</a></li>')
                side_blocks.append(
                    f'<div><strong>{esc(sp["side_name"])}（{esc(sp["book_title"])}）</strong>'
                    f'<ul class="prov" style="margin:6px 0">{ "".join(lis) }</ul></div>')
            cards.append(f"""
            <article class="card label-card">
              <div class="label-no">展签原号 {esc(lb['label_no'])} ｜ 签发于 {esc(lb['issued_at'])}</div>
              <h2 style="border:0;padding:0;margin:6px 0">{esc(lb['title'])}</h2>
              <p>{esc(lb['body'])}</p>
              <details open><summary>当时冻结的双侧公开来历（重开后按原号读回）</summary>
                <div class="grid grid-2" style="margin-top:8px">{''.join(side_blocks)}</div>
                <p class="muted">来历快照时间：{esc(prov.get('captured_at'))} ｜
                依据旧对齐 {esc(prov.get('alignment_no'))} 签发</p>
              </details>
              <p><a class="btn" href="/labels/{quote(lb['label_no'])}">按原号读回展签 →</a></p>
            </article>""")
        if cards:
            body = f"""
            <section class="card">
              <h2>{esc(ex_title)}</h2>
              <p class="muted">本页只展示已签发展签及其签发当时的双侧公开出处。
              带私人藏家注记的分句、其逐字位置与可定位原编号不在公开输出中出现。</p>
              <div class="stat" style="display:inline-block;margin-right:10px">
                <div class="n">{len(labels)}</div><div class="t">已公开展签</div></div>
            </section>
            {''.join(cards)}"""
        else:
            body = f"""
            <section class="card">
              <h2>{esc(ex_title)}</h2>
              <p>展览目录尚未签发任何公开展签。</p>
              <p class="muted">流程：馆员按段落录入甲、乙双方原书 → 译校员圈定对齐并确认 →
              交件审计旧对齐的来源支撑 → 仅从已确认的公开对齐签发展签。</p>
              <p><a class="btn" href="/staff">进入内部工作台</a>
                 <a class="btn secondary" href="/staff/entry">馆员录入双方原书</a></p>
            </section>"""
        return layout(f"公开展览 · {ex_title}", body, staff_nav=False)

    def page_label(self, conn, label_no: str) -> str:
        lb = D.get_label(conn, label_no)
        prov = lb["provenance"]
        rows = []
        for side in D.SIDES:
            sp = prov["sides"][side]
            for e in sp["entries"]:
                href = f"/public/sources/{side}/{quote(e['source_code'])}"
                rows.append(
                    f"<tr><td>{esc(sp['side_name'])}</td><td>{esc(sp['book_title'])}</td>"
                    f"<td>{esc(e['locator'])}</td><td><code>{esc(e['source_code'])}</code></td>"
                    f"<td class='quote' style='font-size:16px'>{esc(e['text'])}</td>"
                    f"<td><a href='{href}'>追踪公开来源</a></td></tr>")
        body = f"""
        <div class="card">
          <div class="label-no">展签原号 {esc(lb['label_no'])}</div>
          <h2>{esc(lb['title'])}</h2>
          <p style="font-size:16px">{esc(lb['body'])}</p>
          <p class="muted">签发时间 {esc(lb['issued_at'])} ｜ 来历快照时间 {esc(prov.get('captured_at'))}
          ｜ 签发依据对齐 {esc(prov.get('alignment_no'))}</p>
        </div>
        <div class="card">
          <h2>当时的双侧公开出处（冻结快照）</h2>
          <table>
            <thead><tr><th>语言侧</th><th>原书</th><th>公开位置</th><th>公开原编号</th>
            <th>原文</th><th>追源</th></tr></thead>
            <tbody>{''.join(rows)}</tbody>
          </table>
          <p class="muted">该快照在签发时写入数据库，此后稿句合并、省略或更正都不会改写本展签的当时来历；
          关闭并重新打开数据库后仍可按 {esc(lb['label_no'])} 读回。</p>
          <p><a class="btn secondary" href="/">返回公开展览页</a></p>
        </div>"""
        return layout(f"展签 {label_no}", body, staff_nav=False)

    def page_public_source(self, conn, side: str, code: str) -> str:
        src = D.get_public_source(conn, side, code)
        body = f"""
        <div class="card">
          <h2>公开来源追踪</h2>
          <table>
            <tr><th>语言侧</th><td>{esc(src['side_name'])}（{esc(src['lang'])}）</td></tr>
            <tr><th>原书</th><td>{esc(src['book_title'])}</td></tr>
            <tr><th>公开位置</th><td>{esc(src['locator'])}</td></tr>
            <tr><th>原编号</th><td><code>{esc(src['source_code'])}</code></td></tr>
            <tr><th>录入阅读动作</th><td>{esc(src.get('reading_action') or 'read')}</td></tr>
            <tr><th>原文</th><td class="quote">{esc(src['text'])}</td></tr>
          </table>
          <p><a class="btn secondary" href="/">返回公开展览页</a></p>
        </div>"""
        return layout("公开来源", body, staff_nav=False)

    # -- 内部工作台网页 -----------------------------------------------------
    def page_staff(self, conn) -> str:
        ov = D.staff_overview(conn)
        c = ov["counts"]
        status_counts = ov["alignment_status_counts"] or {}
        stat_cards = [
            (c["A"]["units"], "甲本原书段落"),
            (c["B"]["units"], "乙本原书段落"),
            (c["A"]["active_clauses"] + c["B"]["active_clauses"], "两侧候展稿句"),
            (sum(status_counts.get(k, 0) for k in D.ALIGNMENT_STATUSES), "对齐组"),
            (ov["label_count"], "已签发展签"),
        ]
        stats = '<div class="grid grid-3">' + "".join(
            f'<div class="stat"><div class="n">{n}</div><div class="t">{t}</div></div>'
            for n, t in stat_cards) + "</div>"
        body = f"""
        {flash({})}
        <div class="card"><h2>{esc(ov['exhibition']['title'])}</h2>
        <p class="muted">内部工作台：馆员录入、两侧编辑独立更正、译校员圈定对齐、交件审计与展签签发。</p>
        {stats}</div>
        <div class="grid grid-2">
          <div class="card"><h2>业务流程</h2>
          <ol class="flow">
            <li><a href="/staff/entry">馆员以段落和阅读动作录入甲、乙双方原书</a>
                （私人藏家注记需勾选标记，系统单独隔离）。</li>
            <li><a href="/staff/editor/A">甲校更正/并句</a> 与
                <a href="/staff/editor/B">乙校更正/省略私人注记</a>：两侧编辑互不读取对方私人注记正文。</li>
            <li><a href="/staff/align">译校员从两语言稿中圈定实际对齐分句</a>，可多句并组或同句分译；
                含私人注记的对齐确认为内部对照。</li>
            <li><a href="/staff/handover">交件复核</a>：区分双侧支撑 / 仅一侧保留 / 必须重看纸本，
                并可人工登记符合双边顺序的新合校。</li>
            <li><a href="/staff/labels">从已确认公开对齐签发展签</a>，公开页按原号读回冻结的双侧来历。</li>
          </ol></div>
          <div class="card"><h2>对齐状态概览</h2>
          <table>
            <tr><th>状态</th><th>数量</th><th>含义</th></tr>
            <tr><td>{status_badge('confirmed_public')}</td><td>{status_counts.get('confirmed_public',0)}</td>
                <td>双侧公开、可签展签</td></tr>
            <tr><td>{status_badge('confirmed_internal')}</td><td>{status_counts.get('confirmed_internal',0)}</td>
                <td>含私人注记的内部对照，不公开</td></tr>
            <tr><td>{status_badge('proposed_collation')}</td><td>{status_counts.get('proposed_collation',0)}</td>
                <td>交件人工合校新对齐，待纸本确认</td></tr>
          </table>
          <p style="margin-top:12px"><a class="btn" href="/staff/handover">查看交件审计</a>
             <a class="btn secondary" href="/">查看公开页</a></p>
          </div>
        </div>"""
        return layout("内部工作台", body, current="/staff")

    def page_entry(self, conn, ctx) -> str:
        side = ctx["q"].get("side", "A")
        if side not in D.SIDES:
            side = "A"
        book = D.get_book(conn, side)
        units = conn.execute(
            "SELECT * FROM source_unit WHERE book_id=? ORDER BY seq", (book["id"],)
        ).fetchall()
        rows = "".join(
            f"<tr><td>{u['seq']}</td><td><code>{esc(u['source_code'])}</code></td>"
            f"<td>{esc(u['text'])}</td>"
            f"<td>{'🔒 私人藏家注记' if u['is_private'] else esc(u['reading_action'])}</td></tr>"
            for u in units)
        body = f"""
        {flash(ctx)}
        <div class="card">
          <h2>馆员录入双方原书</h2>
          <div class="pill-row">
            <a class="btn {'secondary' if side!='A' else ''}" href="/staff/entry?side=A">甲本（中文）</a>
            <a class="btn {'secondary' if side!='B' else ''}" href="/staff/entry?side=B">乙本（英文）</a>
          </div>
          <p class="muted">当前录入：<strong>{esc(book['title'])}</strong>（语言 {esc(book['lang'])}）。
          每行一个段落，按阅读顺序录入；录入后自动生成该侧校稿的初始分句（1:1 来源链）。</p>
          <form method="post" action="/ui/entry">
            <input type="hidden" name="side" value="{side}">
            <label class="field" for="lines">段落文本（每行一段）</label>
            <textarea id="lines" name="lines" placeholder="夜船&#10;到岸&#10;回灯&#10;回灯" required></textarea>
            <label class="field" for="private_lines">含私人藏家注记的行序号（按上面非空行从 1 数，逗号分隔；没有则留空）</label>
            <input type="text" id="private_lines" name="private_lines" placeholder="例如：2">
            <label class="field" for="reading_action">录入时阅读动作</label>
            <select id="reading_action" name="reading_action">
              <option value="read">顺读展读</option>
              <option value="turn">翻页续读</option>
              <option value="annotate">批注/藏家注</option>
            </select>
            <p style="margin-top:14px"><button type="submit">录入并生成校稿分句</button></p>
          </form>
        </div>
        <div class="card"><h2>{esc(book['title'])}已录入段落</h2>
          <table><thead><tr><th>阅读顺序</th><th>原编号</th><th>原文</th><th>阅读动作/标记</th></tr></thead>
          <tbody>{rows or '<tr><td colspan=4 class=muted>尚未录入。</td></tr>'}</tbody></table>
        </div>"""
        return layout("馆员录入", body, current="/staff/entry")

    def page_editor(self, conn, side: str, ctx) -> str:
        payload = D.get_editor_payload(conn, side)
        clauses = payload["clauses"]
        active = [c for c in clauses if c["status"] == "included"]
        cards = []
        for c in clauses:
            srcs = "".join(
                f'<li><code>{esc(s["source_code"])}</code>（第{s["seq"]}段）'
                f'{" 🔒私人注记" if s["is_private"] else ""}：{esc(s["text"])}</li>'
                for s in c["sources"])
            correct_form = f"""
            <form class="inline" method="post" action="/ui/correct">
              <input type="hidden" name="side" value="{side}">
              <input type="hidden" name="clause_id" value="{c['id']}">
              <input type="text" name="text" value="{esc(c['text'])}" style="max-width:420px">
              <button class="small" type="submit">保存更正</button>
            </form>"""
            omit_form = ""
            if c["status"] == "included":
                omit_label = "从候展稿省略" if not c["is_private_any"] else "省略该私人注记分句"
                omit_form = f"""
                <form class="inline" method="post" action="/ui/omit" style="margin-left:8px">
                  <input type="hidden" name="side" value="{side}">
                  <input type="hidden" name="clause_id" value="{c['id']}">
                  <input type="hidden" name="omitted" value="1">
                  <button class="small ghost" type="submit">{omit_label}</button>
                </form>"""
            elif c["status"] == "omitted":
                omit_form = f"""
                <form class="inline" method="post" action="/ui/omit" style="margin-left:8px">
                  <input type="hidden" name="side" value="{side}">
                  <input type="hidden" name="clause_id" value="{c['id']}">
                  <input type="hidden" name="omitted" value="0">
                  <button class="small secondary" type="submit">恢复到候展稿</button>
                </form>"""
            cards.append(f"""
            <div class="card" style="margin:10px 0;padding:14px">
              <div class="pill-row" style="margin:0 0 6px">
                <span class="badge b-gray">稿句 #{c['id']} · 序 {c['seq']}</span>
                {status_badge(c['status'])} {status_badge(c['edit_kind'])}
              </div>
              <div style="font-size:17px;margin:4px 0">{esc(c['text'])}</div>
              <details><summary>真实来源链（{len(c['sources'])} 个原书单元）</summary>
                <ul class="muted" style="margin:6px 0">{srcs}</ul></details>
              <div style="margin-top:8px">{correct_form}{omit_form}</div>
            </div>""")
        merge_options = "".join(
            f'<label class="src-option"><input type="checkbox" name="merge_id" value="{c["id"]}"> '
            f'<span><code>#{c["id"]}</code> 序{c["seq"]} {esc(c["text"])}'
            f'{" 🔒" if c["is_private_any"] else ""}</span></label>'
            for c in active)
        merge_panel = f"""
        <div class="card">
          <h2>{esc(payload['side_name'])}校稿：段落更正与并句</h2>
          <p class="muted">本页只加载 {esc(payload['side_name'])} 自己的稿句与来源；
          另一侧（含私人注记正文）不会出现在本侧编辑接口或页面中。
          在下方勾选两个以上候展稿句可合并为一句（例如两个同文「回灯」合成一句），旧句保留为历史。</p>
          <form method="post" action="/ui/merge">
            <input type="hidden" name="side" value="{side}">
            <div class="align-col" style="max-height:260px;margin:6px 0">{merge_options or '<span class="muted">当前没有可合并的在用稿句。</span>'}</div>
            <label class="field">合并后整句文本（所选文本完全相同时可留空）</label>
            <input type="text" name="merged_text" placeholder="例如：回灯">
            <p><button type="submit">把勾选稿句合成一句</button></p>
          </form>
        </div>"""
        revisions = "".join(
            f"<tr><td>{esc(r['created_at'])}</td><td>{esc(r['action'])}</td>"
            f"<td>#{r['clause_id']}</td><td>{esc(r['old_text'])} → {esc(r['new_text'])}</td>"
            f"<td>{esc(r['editor_side'])}</td></tr>"
            for r in payload["recent_revisions"])
        body = f"""
        {flash(ctx)}
        <div class="pill-row">
          <a class="btn {'secondary' if side!='A' else ''}" href="/staff/editor/A">甲本校稿</a>
          <a class="btn {'secondary' if side!='B' else ''}" href="/staff/editor/B">乙本校稿</a>
          <a class="btn secondary" href="/staff/align">去圈定对齐 →</a>
        </div>
        {merge_panel}
        <h2>当前稿句（{len(clauses)}）</h2>
        {''.join(cards)}
        <div class="card"><h2>更正/合并/省略留痕</h2>
          <table><thead><tr><th>时间</th><th>动作</th><th>稿句</th><th>文本变化</th><th>编辑侧</th></tr></thead>
          <tbody>{revisions or '<tr><td colspan=5 class=muted>暂无修订。</td></tr>'}</tbody></table>
        </div>"""
        return layout(f"{payload['side_name']}校稿", body,
                      current=f"/staff/editor/{side}")

    def page_align(self, conn) -> str:
        a_payload = D.get_editor_payload(conn, "A")
        b_payload = D.get_editor_payload(conn, "B")

        def column(payload) -> str:
            boxes = []
            for c in payload["clauses"]:
                if c["status"] == "included":
                    lock = " 🔒" if c["is_private_any"] else ""
                    boxes.append(
                        f'<label class="src-option"><input type="checkbox" '
                        f'name="{payload["side"]}_clause" value="{c["id"]}"> '
                        f'<span><code>#{c["id"]}</code> 序{c["seq"]} {esc(c["text"])}{lock}</span></label>')
            return '<div class="align-col">' + "".join(boxes) + "</div>"

        alignments = D.list_alignments(conn)
        rows = []
        for aln in alignments:
            def mems(side):
                out = []
                for m in aln["members_by_side"][side]:
                    cl = m["clause"]
                    if not cl:
                        continue
                    lock = " 🔒私人" if cl["is_private_any"] else ""
                    out.append(f'#{cl["id"]} {esc(cl["text"])}{lock} '
                               f'<span class="muted">[{esc(cl["status"])}]</span>')
                return "<br>".join(out)
            link = f'<a href="/labels/{quote(aln["label_no"])}">{esc(aln["label_no"])}</a>' if aln.get("label_no") else "—"
            lineage = "新合校" if aln["lineage"] == "collation_new" else "初校旧对齐"
            rows.append(
                f"<tr><td><code>{esc(aln['alignment_no'])}</code><br>"
                f'<span class="muted">{lineage}</span><br>{status_badge(aln["status"])}</td>'
                f"<td>{mems('A')}</td><td>{mems('B')}</td><td>{link}</td>"
                f"<td class='muted'>{esc(aln.get('note') or '')}<br>"
                f"{'关联旧对齐：' + esc(', '.join(aln['old_alignment_nos'])) if aln['old_alignment_nos'] else ''}</td></tr>")
        body = f"""
        {flash({})}
        <div class="card">
          <h2>对齐工作台：圈定实际对齐的分句</h2>
          <p class="muted">在两侧各自稿中勾选实际对齐的分句：一侧可勾多个（多句并成一组）；
          同一稿句也可在不同组中出现（同句分开译）。含私人藏家注记的对齐必须选择
          「已确认·内部对照」，该类对齐不能签发展签。</p>
          <form method="post" action="/ui/align">
            <div class="grid grid-2">
              <div><h3>甲本（中文）稿句</h3>{column(a_payload)}</div>
              <div><h3>乙本（英文）稿句</h3>{column(b_payload)}</div>
            </div>
            <label class="field" for="status">对齐确认状态</label>
            <select id="status" name="status">
              <option value="confirmed_public">已确认 · 公开对齐（双侧公开来源，可签展签）</option>
              <option value="confirmed_internal">已确认 · 内部对照（含私人注记，不公开）</option>
            </select>
            <label class="field" for="note">取舍依据/备注</label>
            <input type="text" id="note" name="note" placeholder="例如：初校逐句对读；到岸对应藏家注，仅内部对照">
            <p style="margin-top:14px"><button type="submit">建立对齐组并确认</button></p>
          </form>
        </div>
        <div class="card"><h2>全部对齐组（{len(alignments)}）</h2>
          <table><thead><tr><th>编号/状态</th><th>甲侧圈定</th><th>乙侧圈定</th><th>展签</th><th>备注</th></tr></thead>
          <tbody>{''.join(rows) or '<tr><td colspan=5 class=muted>还没有对齐。</td></tr>'}</tbody></table>
        </div>"""
        return layout("对齐工作台", body, current="/staff/align")

    def page_handover(self, conn, ctx) -> str:
        audit = D.audit_handover(conn)
        s = audit["summary"]
        cards = f"""
        <div class="grid grid-3">
          <div class="stat"><div class="n" style="color:var(--ok)">{s[D.CLASS_BILATERAL]}</div>
            <div class="t">旧对齐仍有双侧真实来源支撑</div></div>
          <div class="stat"><div class="n" style="color:var(--warn)">{s[D.CLASS_ONE_SIDE]}</div>
            <div class="t">只能一侧保留公开来源</div></div>
          <div class="stat"><div class="n" style="color:var(--bad)">{s[D.CLASS_AMBIGUOUS]}</div>
            <div class="t">歧义必须重新看纸本（旧对齐组数）</div></div>
        </div>
        <p class="muted">另有待复核当前分句 {s['review_items']} 项、人工新合校 {s['collations_new']} 条、
        已签发公开展签 {s['public_labels']} 张。审计生成于 {esc(audit['generated_at'])}。</p>"""
        table_rows = []
        for c in audit["old_alignments"]:
            sides_html = []
            for side in D.SIDES:
                eps = c["endpoints"][side]
                bits = []
                for ep in eps:
                    for src in ep["sources"]:
                        if src["is_private"]:
                            bits.append(f'<span class="private">🔒 {esc(D.SIDE_META[side]["name"])}侧私人注记'
                                        f'（正文/位置/原编号已隔离）</span>')
                        else:
                            bits.append(f'{esc(D.SIDE_META[side]["name"])}'
                                        f'<code>{esc(src["source_code"])}</code> {esc(src["text"])}'
                                        f' <span class="muted">[{esc(ep["clause_status"])}]</span>')
                if not bits:
                    bits.append('<span class="muted">无来源</span>')
                sides_html.append(f"<div><strong>{esc(D.SIDE_META[side]['name'])}</strong>：<br>"
                                  + "<br>".join(bits) + "</div>")
            reasons = "<br>".join(f"· {esc(r)}" for r in c["reasons"])
            label_link = (f'<a href="/labels/{quote(c["label_no"])}">{esc(c["label_no"])}</a>'
                          if c.get("label_no") else "—")
            table_rows.append(
                f"<tr><td><code>{esc(c['alignment_no'])}</code><br>{status_badge(c['status'])}"
                f"<br>{badge_for_classification(c['classification'])}<br>展签：{label_link}</td>"
                f"<td>{''.join(sides_html)}</td><td>{reasons}</td></tr>")
        review_cards = []
        for item in audit["review_items"]:
            method_forms = []
            for meth in item["candidate_methods"]:
                a_inputs = "".join(
                    f'<input type="hidden" name="a_clause_ids" value="{cid}">'
                    for cid in meth["a_clause_ids"])
                b_inputs = "".join(
                    f'<input type="hidden" name="b_clause_ids" value="{cid}">'
                    for cid in meth["b_clause_ids"])
                old_inputs = "".join(
                    f'<input type="hidden" name="old_alignment_nos" value="{no}">'
                    for no in item["old_alignment_nos"])
                rec = "（推荐）" if meth.get("recommended") else ""
                method_forms.append(
                    f'<form class="inline" method="post" action="/ui/collation" style="margin:4px 6px 4px 0">'
                    f'<input type="hidden" name="note" value="{esc(meth["label"])}">'
                    f'{a_inputs}{b_inputs}{old_inputs}'
                    f'<button class="small {"ghost" if not meth.get("recommended") else ""}" type="submit">'
                    f'采用：{esc(meth["label"])}{rec}</button></form>')
            chosen = (f'<p><span class="badge b-new">已登记新合校 {esc(item["chosen_collation_no"])}</span>'
                      f' <span class="badge b-bad">仍需纸本复核</span></p>'
                      if item.get("chosen_collation_no") else
                      '<p class="muted">尚未选择合校办法；系统不会自动建立新对齐。</p>')
            srcs = "、".join(f'<code>{esc(s["source_code"])}</code> {esc(s["text"])}'
                             for s in item["current_clause"]["sources"])
            review_cards.append(f"""
            <div class="card">
              <h3>{esc(item['review_item_no'])} ｜ {esc(item['changed_side_name'])}当前合成句
              「{esc(item['current_clause']['text'])}」</h3>
              <p class="muted">来源：{srcs} ｜ 取代旧稿句 #{', #'.join(map(str, item['superseded_clause_ids']))}
              ｜ 关联旧对齐：{', '.join(f'<code>{esc(n)}</code>' for n in item['old_alignment_nos'])}</p>
              <p>{esc(item['message'])}</p>
              {chosen}
              <div>{''.join(method_forms)}</div>
            </div>""")
        collation_rows = []
        for col in audit["collations"]:
            members = "<br>".join(
                f'{esc(D.SIDE_META[m["side"]]["name"])}#{m["clause_id"]} {esc(m["text"])}'
                for m in col["members"])
            confirm = f"""
            <form class="inline" method="post" action="/ui/confirm">
              <input type="hidden" name="alignment_no" value="{col['alignment_no']}">
              <button class="small" type="submit">纸本复核后确认为公开</button>
            </form>
            <a class="btn small secondary" href="/staff/labels?alignment={quote(col['alignment_no'])}">去签发</a>"""
            collation_rows.append(
                f"<tr><td><code>{esc(col['alignment_no'])}</code><br>{status_badge(col['status'])}"
                f"<br>关联旧：{esc(', '.join(col['old_alignment_nos']))}</td>"
                f"<td>{members}</td><td>{esc(col['note'] or '')}</td><td>{confirm}</td></tr>")
        body = f"""
        {flash(ctx)}
        <div class="card"><h2>交件复核：旧对齐的真实来源状态</h2>{cards}
          <table><thead><tr><th>旧对齐</th><th>两侧当前来源（公开内容）</th><th>判定依据</th></tr></thead>
          <tbody>{''.join(table_rows)}</tbody></table>
        </div>
        <div class="card"><h2>歧义项与符合双边顺序的合校办法</h2>
          <p class="muted">选择任一办法都会创建一条独立的新对齐（COL 编号）并关联旧对齐；
          旧对齐及其成员永不被改写，新对齐在纸本确认前不能签发展签。</p>
          {''.join(review_cards) or '<p class=muted>当前没有需要处理的改写项。</p>'}
        </div>
        <div class="card"><h2>已登记的人工新合校</h2>
          <table><thead><tr><th>新对齐</th><th>圈定</th><th>说明</th><th>操作</th></tr></thead>
          <tbody>{''.join(collation_rows) or '<tr><td colspan=4 class=muted>尚未登记新合校。</td></tr>'}</tbody></table>
        </div>"""
        return layout("交件复核", body, current="/staff/handover")

    def page_labels(self, conn, ctx) -> str:
        alignments = D.list_alignments(conn)
        issuable = [a for a in alignments if a["status"] == D.PUBLIC_ALIGNMENT_STATUS]
        preselect_no = ctx["q"].get("alignment", "")
        options = "".join(
            f'<option value="{esc(a["alignment_no"])}"'
            f'{" selected" if a["alignment_no"] == preselect_no else ""}>'
            f'{esc(a["alignment_no"])} ｜ '
            f'{esc(" / ".join(m["clause"]["text"] for m in a["members"] if m["clause"]))}</option>'
            for a in issuable)
        labels = D.list_public_labels(conn)
        rows = "".join(
            f"<tr><td><a href='/labels/{quote(lb['label_no'])}'><code>{esc(lb['label_no'])}</code></a></td>"
            f"<td>{esc(lb['title'])}</td><td>{esc(lb['issued_at'])}</td>"
            f"<td><a href='/labels/{quote(lb['label_no'])}'>公开读回</a></td></tr>"
            for lb in labels)
        body = f"""
        {flash(ctx)}
        <div class="card"><h2>从已确认公开对齐签发展签</h2>
          <p class="muted">只有状态为「已确认·公开」且双侧都能追到公开来源的对齐可签发；
          含私人注记的内部对照、待纸本的新合校均不能签发。签发时冻结双侧公开来历快照。</p>
          {'' if issuable else '<div class="err">当前没有可签发的已确认公开对齐。</div>'}
          <form method="post" action="/ui/label">
            <label class="field" for="alignment_no">选择对齐</label>
            <select id="alignment_no" name="alignment_no">
              {options}
            </select>
            <label class="field" for="title">展签标题（留空则取甲侧首条原文）</label>
            <input type="text" id="title" name="title" value="" placeholder="夜船">
            <label class="field" for="body">展签正文（留空则自动生成双语互证句）</label>
            <textarea id="body" name="body" placeholder="策展展签文案……"></textarea>
            <p><button type="submit" {"disabled" if not issuable else ""}>签发展签并保留公开来历</button></p>
          </form>
        </div>
        <div class="card"><h2>已签发展签（{len(labels)}）</h2>
          <table><thead><tr><th>展签原号</th><th>标题</th><th>签发时间</th><th>公开页</th></tr></thead>
          <tbody>{rows or '<tr><td colspan=4 class=muted>尚未签发展签。</td></tr>'}</tbody></table>
        </div>"""
        return layout("展签签发", body, current="/staff/labels")

    # -- 表单动作 -----------------------------------------------------------
    def _redirect_with_flash(self, location: str, msg: str = "", error: str = ""):
        sep = "&" if "?" in location else "?"
        if msg:
            return redirect(f"{location}{sep}msg={quote(msg)}")
        if error:
            return redirect(f"{location}{sep}error={quote(error)}")
        return redirect(location)

    def ui_entry(self, conn, ctx):
        f = ctx["f"]
        side = f.get("side", "A")
        lines = [ln.strip() for ln in f.get("lines", "").splitlines() if ln.strip()]
        if not lines:
            return self._redirect_with_flash(f"/staff/entry?side={side}",
                                             error="请至少录入一个非空段落。")
        private_indexes = set()
        for token in re.split(r"[,\s，、]+", f.get("private_lines", "").strip()):
            if token.isdigit():
                private_indexes.add(int(token))
        units = []
        for i, text in enumerate(lines, start=1):
            units.append({
                "text": text,
                "reading_action": f.get("reading_action", "read"),
                "is_private": i in private_indexes,
                "private_kind": "collector_note" if i in private_indexes else None,
            })
        try:
            result = D.add_units(conn, side, units)
        except D.DomainError as exc:
            return self._redirect_with_flash(f"/staff/entry?side={side}", error=exc.message)
        codes = "、".join(u["source_code"] for u in result["units"])
        return self._redirect_with_flash(
            f"/staff/editor/{side}", msg=f"已录入 {len(units)} 段：{codes}，并生成初始校稿分句。")

    def ui_correct(self, conn, ctx):
        f = ctx["f"]
        try:
            D.correct_clause(conn, f["side"], int(f["clause_id"]), f.get("text", ""))
        except (D.DomainError, KeyError, ValueError) as exc:
            msg = getattr(exc, "message", str(exc))
            return self._redirect_with_flash(f"/staff/editor/{f.get('side','A')}", error=msg)
        return self._redirect_with_flash(f"/staff/editor/{f['side']}", msg="段落更正已保存并留痕。")

    def ui_merge(self, conn, ctx):
        f = ctx["f"]
        ids = [int(v) for v in ctx["form"].get("merge_id", [])]
        try:
            result = D.merge_clauses(conn, f["side"], ids, f.get("merged_text") or None)
        except (D.DomainError, ValueError) as exc:
            msg = getattr(exc, "message", str(exc))
            return self._redirect_with_flash(f"/staff/editor/{f.get('side','A')}", error=msg)
        return self._redirect_with_flash(
            f"/staff/editor/{f['side']}",
            msg=f"已合并为稿句 #{result['merged_clause_id']}，旧句保留并指向新句。")

    def ui_omit(self, conn, ctx):
        f = ctx["f"]
        try:
            D.set_clause_omitted(conn, f["side"], int(f["clause_id"]), f.get("omitted") == "1")
        except (D.DomainError, ValueError) as exc:
            msg = getattr(exc, "message", str(exc))
            return self._redirect_with_flash(f"/staff/editor/{f.get('side','A')}", error=msg)
        return self._redirect_with_flash(
            f"/staff/editor/{f['side']}", msg="候展稿省略状态已更新；原书与旧对齐仍保留。")

    def ui_align(self, conn, ctx):
        f = ctx["f"]
        members = [{"side": "A", "clause_id": int(v)} for v in ctx["form"].get("A_clause", [])]
        members += [{"side": "B", "clause_id": int(v)} for v in ctx["form"].get("B_clause", [])]
        try:
            aln = D.create_alignment(conn, members, f.get("status", D.PUBLIC_ALIGNMENT_STATUS),
                                     note=f.get("note") or None)
        except (D.DomainError, ValueError) as exc:
            msg = getattr(exc, "message", str(exc))
            return self._redirect_with_flash("/staff/align", error=msg)
        return self._redirect_with_flash("/staff/align",
                                         msg=f"已建立并确认对齐 {aln['alignment_no']}。")

    def ui_confirm(self, conn, ctx):
        no = ctx["f"].get("alignment_no", "")
        try:
            aln = D.confirm_alignment(conn, no)
        except D.DomainError as exc:
            return self._redirect_with_flash("/staff/handover", error=exc.message)
        return self._redirect_with_flash("/staff/handover",
                                         msg=f"{aln['alignment_no']} 已确认为 {aln['status']}。")

    def ui_collation(self, conn, ctx):
        f = ctx["f"]
        try:
            aln = D.create_collation(
                conn,
                [int(v) for v in ctx["form"].get("a_clause_ids", [])],
                [int(v) for v in ctx["form"].get("b_clause_ids", [])],
                ctx["form"].get("old_alignment_nos", []),
                note=f.get("note") or None,
            )
        except (D.DomainError, ValueError) as exc:
            msg = getattr(exc, "message", str(exc))
            return self._redirect_with_flash("/staff/handover", error=msg)
        return self._redirect_with_flash(
            "/staff/handover",
            msg=f"已按所选顺序登记新合校 {aln['alignment_no']}（待纸本复核），旧对齐未改动。")

    def ui_label(self, conn, ctx):
        f = ctx["f"]
        alignment_no = f.get("alignment_no", "")
        if not alignment_no:
            return self._redirect_with_flash("/staff/labels", error="请选择要据以签发的公开对齐。")
        try:
            lb = D.issue_label(conn, alignment_no, f.get("title") or None,
                               f.get("body") or None)
        except D.DomainError as exc:
            return self._redirect_with_flash("/staff/labels", error=exc.message)
        return self._redirect_with_flash(
            "/staff/labels", msg=f"展签 {lb['label_no']} 已签发，双侧公开来历已冻结。")


def build_app(db_path: str) -> WebApp:
    conn = dbmod.connect(db_path)
    try:
        dbmod.init_db(conn)
    finally:
        conn.close()
    return WebApp(db_path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="旧书展览目录 Web（Python 标准库 + SQLite）")
    parser.add_argument("--db", default=str(dbmod.DEFAULT_DB_PATH), help="SQLite 数据库路径")
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("PORT", "8000")))
    args = parser.parse_args(argv)

    app = build_app(args.db)

    from socketserver import ThreadingMixIn
    from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

    class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
        daemon_threads = True

    httpd = make_server(args.host, args.port, app,
                        server_class=ThreadingWSGIServer,
                        handler_class=WSGIRequestHandler)
    print(f"[web] 旧书展览目录已启动: http://{args.host}:{args.port}/ "
          f"(db={args.db})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[web] 收到中断，停止服务。", flush=True)
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
