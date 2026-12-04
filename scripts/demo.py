#!/usr/bin/env python3
"""旧书展览目录 —— 重校场景端到端演示。

本脚本通过真实 HTTP 访问由 ``.pointwise-runtime.json`` 中 ``start`` 命令
启动的 Web 服务，完整走一遍题目规定的业务：

  1. 馆员录入甲本四条（夜船/到岸/回灯/回灯）与乙本四条
     （Night boat/[私人藏家注]/Returns/Returns，第二条标记私人注记）；
  2. 初校建立四条对齐：夜船↔Night boat（公开）、到岸↔私人注记（内部对照）、
     两个回灯各自↔Returns（公开）；
  3. 签出并保留 ZP-0001 夜船展签（冻结双侧公开来历）；
  4. 甲校把两个同文「回灯」合成一句；乙校从候展稿省略私人注记；
  5. 交件审计：夜船双侧支撑、到岸仅甲侧公开、两个旧回灯对齐歧义待纸本；
     系统不自动产生新对齐；
  6. 人工选择符合双边顺序的并组合校办法，登记为 COL-0001 新对齐（待纸本），
     旧对齐原封不动，且新对齐不能签发未确认展签；
  7. 校验公开页/公开接口不含私人注记正文、逐字位置或 B-002 原编号；
  8. 重启服务（重开数据库），按原号 ZP-0001 读回展签与当时双侧公开出处。

任何断言失败都以非零退出码结束。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
DEMO_DB = DATA_DIR / "demo-run.sqlite3"
DEMO_LOG_1 = DATA_DIR / "demo-server-1.log"
DEMO_LOG_2 = DATA_DIR / "demo-server-2.log"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------
# 极简 HTTP 客户端
# ---------------------------------------------------------------------------


class HttpClient:
    def __init__(self, base_url: str):
        self.base = base_url.rstrip("/")

    def request(self, method: str, path: str,
                body: Optional[dict] = None) -> Tuple[int, Any]:
        url = f"{self.base}{path}"
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
                status = resp.status
                ctype = resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
            ctype = exc.headers.get("Content-Type", "") if exc.headers else ""
        text = raw.decode("utf-8", errors="replace")
        if "application/json" in ctype:
            try:
                return status, json.loads(text) if text else None
            except json.JSONDecodeError:
                return status, text
        return status, text

    def get(self, path: str) -> Tuple[int, Any]:
        return self.request("GET", path)

    def post(self, path: str, body: dict) -> Tuple[int, Any]:
        return self.request("POST", path, body)


def free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def read_manifest_start_argv(port: int, db_path: Path) -> List[str]:
    manifest_path = REPO_ROOT / ".pointwise-runtime.json"
    argv: List[str]
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        start = manifest["start"]
        if not isinstance(start, list) or not start:
            raise RuntimeError(".pointwise-runtime.json 的 start 必须是非空 argv 数组")
        argv = [sys.executable] + [str(a) for a in start[1:]]
        print(f"[demo] 使用清单 start 入口: {' '.join(str(a) for a in start)}")
    else:
        argv = [sys.executable, "-B", str(REPO_ROOT / "app" / "webapp.py")]
    # 追加本次演示专用数据库与临时端口；argparse 中重复 --port 以最后一个为准。
    argv += ["--db", str(db_path), "--port", str(port)]
    return argv


def stop_server(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def wait_health(client: HttpClient, log_path: Path, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            status, obj = client.get("/api/health")
            if status == 200 and isinstance(obj, dict) and obj.get("ok"):
                return
        except Exception as exc:  # 服务尚未起来
            last_error = exc
        time.sleep(0.4)
    tail = ""
    try:
        tail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
    except Exception:
        pass
    raise RuntimeError(f"Web 服务在 {timeout}s 内未就绪: {last_error}\n--- 服务日志 ---\n{tail}")


# ---------------------------------------------------------------------------
# 演示主体
# ---------------------------------------------------------------------------


class Demo:
    def __init__(self):
        self.failures: List[str] = []
        self.checks = 0

    def check(self, name: str, condition: bool, detail: str = "") -> None:
        self.checks += 1
        if condition:
            print(f"  [通过] {name}")
        else:
            self.failures.append(f"{name} {detail}".strip())
            print(f"  [失败] {name} {detail}")

    def section(self, title: str) -> None:
        print(f"\n{'=' * 72}\n{title}\n{'=' * 72}")

    def run(self) -> int:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(DEMO_DB) + suffix)
            if p.exists():
                p.unlink()

        port1 = free_port()
        base1 = f"http://127.0.0.1:{port1}"
        print(f"[demo] 仓库根目录: {REPO_ROOT}")
        print(f"[demo] 演示数据库: {DEMO_DB}")
        print(f"[demo] 启动真实 Web 服务: {base1}")

        proc1: Optional[subprocess.Popen] = None
        proc2: Optional[subprocess.Popen] = None
        log1_fh = None
        log2_fh = None
        try:
            log1_fh = DEMO_LOG_1.open("wb")
            argv1 = read_manifest_start_argv(port1, DEMO_DB)
            proc1 = subprocess.Popen(
                argv1, cwd=str(REPO_ROOT), stdout=log1_fh, stderr=subprocess.STDOUT,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
            )
            client = HttpClient(base1)
            wait_health(client, DEMO_LOG_1)
            print("[demo] 健康检查通过，开始业务流程。")

            self.phase_entry(client)
            self.phase_initial_alignment(client)
            label_no, issued_at, snap = self.phase_issue_label(client)
            self.phase_edits(client)
            ho, item, merged_id = self.phase_handover(client)
            col_no = self.phase_collation(client, ho, item)
            self.phase_public_redaction(client, label_no)

            # ---- 重开：重启进程，同一数据库文件 ----
            self.section("阶段 8 ｜ 重开数据库：按原号读回夜船展签与双侧公开出处")
            stop_server(proc1)
            proc1 = None
            if log1_fh is not None:
                log1_fh.close()
                log1_fh = None
            time.sleep(0.8)

            port2 = free_port()
            base2 = f"http://127.0.0.1:{port2}"
            log2_fh = DEMO_LOG_2.open("wb")
            argv2 = read_manifest_start_argv(port2, DEMO_DB)
            proc2 = subprocess.Popen(
                argv2, cwd=str(REPO_ROOT), stdout=log2_fh, stderr=subprocess.STDOUT,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
            )
            client2 = HttpClient(base2)
            wait_health(client2, DEMO_LOG_2)
            print(f"[demo] 服务已在新进程重启: {base2}（同一 SQLite 文件）")

            status, lb = client2.get(f"/api/labels/{label_no}")
            self.check("重开后按原号读回夜船展签 API 200", status == 200, f"status={status}")
            self.check("展签原号一致", isinstance(lb, dict) and lb.get("label_no") == label_no)
            self.check("签发时间快照未变", isinstance(lb, dict) and lb.get("issued_at") == issued_at,
                        f"{lb.get('issued_at') if isinstance(lb, dict) else lb} != {issued_at}")
            snap2 = lb.get("provenance", {}) if isinstance(lb, dict) else {}
            ea = snap2.get("sides", {}).get("A", {}).get("entries", [{}])[0]
            eb = snap2.get("sides", {}).get("B", {}).get("entries", [{}])[0]
            self.check("重开后甲侧公开出处仍为 A-001「夜船」",
                       ea.get("source_code") == "A-001" and ea.get("text") == "夜船",
                       json.dumps(ea, ensure_ascii=False))
            self.check("重开后乙侧公开出处仍为 B-001「Night boat」",
                       eb.get("source_code") == "B-001" and eb.get("text") == "Night boat",
                       json.dumps(eb, ensure_ascii=False))

            status, html = client2.get(f"/labels/{label_no}")
            self.check("重开后展签网页 200", status == 200)
            for needle in ("夜船", "Night boat", "A-001", "B-001", label_no):
                self.check(f"重开后展签网页包含 {needle!r}", isinstance(html, str) and needle in html)
            for forbidden in ("[私人藏家注]", "B-002"):
                self.check(f"重开后展签网页不含 {forbidden!r}",
                            isinstance(html, str) and forbidden not in html)

            status, labels = client2.get("/api/labels")
            self.check("重开后公开展签仍只有 1 张",
                        status == 200 and isinstance(labels, dict)
                        and len(labels.get("labels", [])) == 1,
                        f"status={status} body={str(labels)[:200]}")

            status, ho2 = client2.get("/api/handover")
            by_no2 = {c["alignment_no"]: c for c in ho2.get("old_alignments", [])} if isinstance(ho2, dict) else {}
            self.check("重开后审计分类保持：ALN-0001 双侧支撑",
                       by_no2.get("ALN-0001", {}).get("classification") == "bilateral_supported")
            self.check("重开后审计分类保持：ALN-0002 仅甲侧",
                       by_no2.get("ALN-0002", {}).get("classification") == "one_side_only"
                       and by_no2["ALN-0002"].get("public_sides") == ["A"])
            self.check("重开后审计分类保持：ALN-0003/4 待纸本",
                       by_no2.get("ALN-0003", {}).get("classification") == "ambiguous_recheck"
                       and by_no2.get("ALN-0004", {}).get("classification") == "ambiguous_recheck")
            self.check("重开后人工新合校 COL-0001 仍在",
                       any(c.get("alignment_no") == col_no
                           for c in ho2.get("collations", [])) if isinstance(ho2, dict) else False)

            self.print_final_report(label_no, col_no, ho)
        except Exception:
            traceback.print_exc()
            self.failures.append("演示流程抛出未预期异常（见上方堆栈）")
            try:
                tail = DEMO_LOG_1.read_text(encoding="utf-8", errors="replace")[-1500:]
                print("\n--- 服务日志(1) 末尾 ---\n", tail)
            except Exception:
                pass
        finally:
            if proc1 is not None:
                stop_server(proc1)
            if log1_fh is not None:
                try:
                    log1_fh.close()
                except Exception:
                    pass
            if proc2 is not None:
                stop_server(proc2)
            if log2_fh is not None:
                try:
                    log2_fh.close()
                except Exception:
                    pass
        print(f"\n[demo] 业务断言 {self.checks} 项，失败 {len(self.failures)} 项。")
        if self.failures:
            print("[DEMO FAIL] 演示验证未通过：")
            for item in self.failures:
                print("  -", item)
            return 1
        print("[DEMO OK] 重校场景在真实网页业务上全部通过；verify 失败会以非零退出码报告。")
        return 0

    # -- 各阶段 -------------------------------------------------------------
    def phase_entry(self, client: HttpClient) -> Tuple[List[dict], List[dict]]:
        self.section("阶段 1 ｜ 馆员以段落和阅读动作录入双方原书")
        status, ex = client.post("/api/exhibition", {"title": "旧书展览·夜船重校演示"})
        self.check("创建展览 201", status == 201 and ex.get("exhibition_id"), f"status={status}")

        a_units_payload = [
            {"text": "夜船", "reading_action": "read"},
            {"text": "到岸", "reading_action": "read"},
            {"text": "回灯", "reading_action": "read"},
            {"text": "回灯", "reading_action": "read"},
        ]
        b_units_payload = [
            {"text": "Night boat", "reading_action": "read"},
            {"text": "[私人藏家注]", "is_private": True,
             "private_kind": "collector_note", "reading_action": "annotate"},
            {"text": "Returns", "reading_action": "read"},
            {"text": "Returns", "reading_action": "read"},
        ]
        status, a_res = client.post("/api/books/A/units", {"units": a_units_payload})
        self.check("甲本录入 4 段 201", status == 201 and len(a_res.get("units", [])) == 4,
                   f"status={status} body={str(a_res)[:300]}")
        status, b_res = client.post("/api/books/B/units", {"units": b_units_payload})
        self.check("乙本录入 4 段 201", status == 201 and len(b_res.get("units", [])) == 4,
                   f"status={status} body={str(b_res)[:300]}")

        a = a_res["units"]
        b = b_res["units"]
        self.check("甲本原编号 A-001..A-004 依序",
                   [u["source_code"] for u in a] == ["A-001", "A-002", "A-003", "A-004"],
                   str([u["source_code"] for u in a]))
        self.check("乙本原编号 B-001..B-004 依序",
                   [u["source_code"] for u in b] == ["B-001", "B-002", "B-003", "B-004"],
                   str([u["source_code"] for u in b]))
        self.check("B-002 被标记为私人注记", b[1]["is_private"] is True
                   and b[1]["text"] == "[私人藏家注]")
        print("  甲本顺序:", " → ".join(u["text"] for u in a))
        print("  乙本顺序:", " → ".join(
            u["text"] + ("〔私人〕" if u["is_private"] else "") for u in b))
        return a, b

    def phase_initial_alignment(self, client: HttpClient):
        self.section("阶段 2 ｜ 初校：圈定实际对齐分句并确认")
        # 从阶段 1 拿不到 a/b，这里通过编辑器接口按顺序取回 clause_id。
        _, ea = client.get("/api/editor/A")
        _, eb = client.get("/api/editor/B")
        a_clauses = [c for c in ea["clauses"] if c["status"] == "included"]
        b_clauses = [c for c in eb["clauses"] if c["status"] == "included"]
        a_by_text_order = a_clauses  # seq 1..4
        b_by_text_order = b_clauses
        a1, a2, a3, a4 = (c["id"] for c in a_by_text_order[:4])
        b1, b2, b3, b4 = (c["id"] for c in b_by_text_order[:4])
        self._a_ids = {"a3": a3, "a4": a4, "b3": b3, "b4": b4, "b2": b2, "a2": a2}

        def create(members, status_, note, expected_no):
            st, aln = client.post("/api/alignments", {
                "members": members, "status": status_, "note": note})
            ok = st == 201 and aln.get("alignment_no") == expected_no
            self.check(f"建立 {expected_no}（{note[:24]}…）", ok,
                       f"status={st} body={str(aln)[:300]}")
            print(f"  {expected_no}: {note}")
            return aln

        create([{"side": "A", "clause_id": a1}, {"side": "B", "clause_id": b1}],
               "confirmed_public", "初校：「夜船」与「Night boat」对齐，双侧公开", "ALN-0001")
        create([{"side": "A", "clause_id": a2}, {"side": "B", "clause_id": b2}],
               "confirmed_internal", "初校：「到岸」与乙本私人藏家注对齐，确认为内部对照",
               "ALN-0002")
        create([{"side": "A", "clause_id": a3}, {"side": "B", "clause_id": b3}],
               "confirmed_public", "初校：第一个「回灯」与第一个「Returns」对齐", "ALN-0003")
        create([{"side": "A", "clause_id": a4}, {"side": "B", "clause_id": b4}],
               "confirmed_public", "初校：第二个「回灯」与第二个「Returns」对齐", "ALN-0004")

        # 规则守卫：含私人注记的对齐不能登记为公开。
        st, blocked = client.post("/api/alignments", {
            "members": [{"side": "A", "clause_id": a2}, {"side": "B", "clause_id": b2}],
            "status": "confirmed_public", "note": "试图把私人对照登记为公开"})
        self.check("含私人注记对齐被拒绝为公开（400 private_cannot_be_public）",
                   st == 400 and isinstance(blocked, dict)
                   and blocked.get("error") == "private_cannot_be_public",
                   f"status={st} body={str(blocked)[:200]}")
        return (a1, a2, a3, a4), (b1, b2, b3, b4)

    def phase_issue_label(self, client: HttpClient):
        self.section("阶段 3 ｜ 先签出并保留一张「夜船」展签")
        body = ("展签：甲本「夜船」与乙本「Night boat」为初校确认的双侧公开对齐，"
                "任一边均可追踪到公开原书来源。")
        st, label = client.post("/api/labels", {
            "alignment_no": "ALN-0001", "title": "夜船 · Night Boat", "body": body})
        self.check("签发夜船展签 201", st == 201 and isinstance(label, dict),
                   f"status={st} body={str(label)[:300]}")
        label_no = label.get("label_no") if isinstance(label, dict) else None
        self.check("展签原号为 ZP-0001", label_no == "ZP-0001", f"label_no={label_no}")
        snap = label.get("provenance", {}) if isinstance(label, dict) else {}
        ea = snap.get("sides", {}).get("A", {}).get("entries", [{}])[0]
        eb = snap.get("sides", {}).get("B", {}).get("entries", [{}])[0]
        self.check("展签快照含甲侧 A-001「夜船」",
                   ea.get("source_code") == "A-001" and ea.get("text") == "夜船")
        self.check("展签快照含乙侧 B-001「Night boat」",
                   eb.get("source_code") == "B-001" and eb.get("text") == "Night boat")
        self.check("快照不含私人注记",
                   "私人藏家注" not in json.dumps(snap, ensure_ascii=False)
                   and "B-002" not in json.dumps(snap, ensure_ascii=False))

        st, blocked = client.post("/api/labels", {"alignment_no": "ALN-0002"})
        self.check("内部对照 ALN-0002 不能签发展签（409）",
                   st == 409 and isinstance(blocked, dict)
                   and blocked.get("error") == "label_requires_confirmed_public",
                   f"status={st} body={str(blocked)[:200]}")
        print(f"  已保留展签 {label_no}，签发时间 {label.get('issued_at') if isinstance(label, dict) else '?'}")
        return label_no, label.get("issued_at") if isinstance(label, dict) else None, snap

    def phase_edits(self, client: HttpClient):
        self.section("阶段 4 ｜ 两侧编辑各自更正/结构调整（互不可见对方私人正文）")
        # 甲侧编辑器载荷隔离检查。
        st, ea = client.get("/api/editor/A")
        ea_text = json.dumps(ea, ensure_ascii=False)
        self.check("甲校编辑接口不含乙本私人注记正文", "[私人藏家注]" not in ea_text)
        self.check("甲校编辑接口不含私人单元原编号 B-002", "B-002" not in ea_text)
        self.check("甲校编辑接口仍含甲本四条原文",
                    ea_text.count("回灯") >= 2 and "夜船" in ea_text and "到岸" in ea_text)

        a3c, a4c = self._a_ids["a3"], self._a_ids["a4"]
        st, merged = client.post("/api/editor/A/merge", {
            "clause_ids": [a3c, a4c], "text": "回灯"})
        self.check("甲校合并两个同文「回灯」200",
                   st == 200 and isinstance(merged, dict) and merged.get("merged_clause_id"),
                   f"status={st} body={str(merged)[:300]}")
        merged_id = merged.get("merged_clause_id") if isinstance(merged, dict) else None
        self.check("合并返回记录被取代旧句",
                   isinstance(merged, dict)
                   and set(merged.get("superseded_clause_ids", [])) == {a3c, a4c})
        merge_text = json.dumps(merged, ensure_ascii=False)
        self.check("甲侧合并响应不泄露乙侧私人注记",
                   "[私人藏家注]" not in merge_text and "B-002" not in merge_text)
        self._a_ids["merged"] = merged_id

        st, ea2 = client.get("/api/editor/A")
        active_a = [c["text"] for c in ea2["clauses"] if c["status"] == "included"]
        self.check("合并后甲侧在用稿句顺序为 夜船/到岸/回灯",
                   active_a == ["夜船", "到岸", "回灯"], str(active_a))
        print(f"  甲校：稿句 {a3c}+{a4c} 合并为新稿句 #{merged_id}（文本「回灯」）")

        b2c = self._a_ids["b2"]
        st, omitted = client.post("/api/editor/B/omit",
                                  {"clause_id": b2c, "omitted": True})
        self.check("乙校从候展稿省略私人注记分句 200",
                   st == 200 and isinstance(omitted, dict)
                   and omitted.get("clause", {}).get("status") == "omitted",
                   f"status={st} body={str(omitted)[:300]}")
        print(f"  乙校：稿句 #{b2c}（私人藏家注）已从候展稿省略，原书记录保留。")

        # 系统不得自动把合并句对到任一 Returns。
        st, alns = client.get("/api/alignments")
        touched = {(m["side"], m["clause_id"])
                   for aln in alns.get("alignments", []) for m in aln["members"]}
        self.check("合并后的「回灯」没有被系统自动加入任何对齐",
                   ("A", merged_id) not in touched, f"touched={touched}")
        self.check("此时对齐组仍为 4 条旧对齐",
                   len(alns.get("alignments", [])) == 4)

    def phase_handover(self, client: HttpClient):
        self.section("阶段 5 ｜ 交件审计：来源支撑三分")
        st, ho = client.get("/api/handover")
        self.check("交件审计 200", st == 200 and isinstance(ho, dict),
                   f"status={st} body={str(ho)[:300]}")
        by_no = {c["alignment_no"]: c for c in ho["old_alignments"]}
        self.check("ALN-0001 夜船：仍有双侧真实来源支撑",
                   by_no["ALN-0001"]["classification"] == "bilateral_supported"
                   and by_no["ALN-0001"].get("label_no") == "ZP-0001",
                   json.dumps(by_no.get("ALN-0001"), ensure_ascii=False)[:400])
        self.check("ALN-0002 到岸：只能保留甲侧公开来源",
                   by_no["ALN-0002"]["classification"] == "one_side_only"
                   and by_no["ALN-0002"].get("public_sides") == ["A"],
                   json.dumps(by_no.get("ALN-0002"), ensure_ascii=False)[:400])
        self.check("ALN-0003 第一个回灯：歧义必须重看纸本",
                   by_no["ALN-0003"]["classification"] == "ambiguous_recheck")
        self.check("ALN-0004 第二个回灯：歧义必须重看纸本",
                   by_no["ALN-0004"]["classification"] == "ambiguous_recheck")
        self.check("审计摘要计数 1/1/2",
                   ho["summary"]["bilateral_supported"] == 1
                   and ho["summary"]["one_side_only"] == 1
                   and ho["summary"]["ambiguous_recheck"] == 2,
                   str(ho["summary"]))

        merged_id = self._a_ids["merged"]
        items = ho["review_items"]
        item = next((it for it in items if it["current_clause"]["clause_id"] == merged_id), None)
        self.check("生成合成「回灯」待复核项 RI", item is not None,
                   f"items={[it['review_item_no'] for it in items]}")
        if item:
            self.check("待复核项关联旧对齐 ALN-0003/ALN-0004",
                       item["old_alignment_nos"] == ["ALN-0003", "ALN-0004"],
                       str(item["old_alignment_nos"]))
            mg = next((m for m in item["candidate_methods"] if m["method"] == "merge_group"), None)
            self.check("提供顺序一致的并组候选：合并句 ↔ B 侧两个 Returns",
                       mg is not None
                       and mg["a_clause_ids"] == [merged_id]
                       and mg["b_clause_ids"] == [self._a_ids["b3"], self._a_ids["b4"]],
                       json.dumps(item["candidate_methods"], ensure_ascii=False)[:500])
            self.check("待复核项始终要求纸本复核", item["paper_recheck_required"] is True)

        print("\n  交件分类表：")
        for c in ho["old_alignments"]:
            print(f"    {c['alignment_no']} [{c['classification_label']}] "
                  f"公开侧={c['public_sides']} 展签={c.get('label_no')}")
            for reason in c["reasons"]:
                print(f"        - {reason}")
        return ho, item, merged_id

    def phase_collation(self, client: HttpClient, ho: dict, item: dict):
        self.section("阶段 6 ｜ 人工选择符合双边顺序的合校办法（登记为新对齐）")
        mg = next(m for m in item["candidate_methods"] if m["method"] == "merge_group")
        note = ("交件合校：依双边阅读顺序把甲本合成句「回灯」与乙本两个「Returns」"
                "并为一组；同文重复不自动顶替旧对齐，待重新看纸本确认。")
        st, col = client.post("/api/handover/collation", {
            "a_clause_ids": mg["a_clause_ids"],
            "b_clause_ids": mg["b_clause_ids"],
            "old_alignment_nos": item["old_alignment_nos"],
            "note": note,
        })
        self.check("合校办法登记为新对齐 COL-0001 201",
                   st == 201 and col.get("alignment_no") == "COL-0001"
                   and col.get("lineage") == "collation_new"
                   and col.get("status") == "proposed_collation",
                   f"status={st} body={str(col)[:400]}")
        col_no = col.get("alignment_no")
        self.check("新对齐显式关联 ALN-0003/ALN-0004",
                   col.get("old_alignment_nos") == ["ALN-0003", "ALN-0004"])

        st, alns = client.get("/api/alignments")
        old = {a["alignment_no"]: a for a in alns["alignments"]}
        self.check("旧对齐 ALN-0003 成员与状态未被改写",
                   old["ALN-0003"]["members_by_side"]["A"][0]["clause_id"] == self._a_ids["a3"]
                   and old["ALN-0003"]["members_by_side"]["B"][0]["clause_id"] == self._a_ids["b3"]
                   and old["ALN-0003"]["status"] == "confirmed_public")
        self.check("旧对齐 ALN-0004 成员与状态未被改写",
                   old["ALN-0004"]["members_by_side"]["A"][0]["clause_id"] == self._a_ids["a4"]
                   and old["ALN-0004"]["members_by_side"]["B"][0]["clause_id"] == self._a_ids["b4"]
                   and old["ALN-0004"]["status"] == "confirmed_public")
        self.check("对齐总数变为 5（4 旧 + 1 新）", len(alns["alignments"]) == 5)

        st, blocked = client.post("/api/labels", {"alignment_no": col_no})
        self.check("待纸本的新合校不能签发未确认展签（409）",
                   st == 409 and isinstance(blocked, dict)
                   and blocked.get("error") == "label_requires_confirmed_public",
                   f"status={st} body={str(blocked)[:200]}")

        st, ho2 = client.get("/api/handover")
        item2 = next(it for it in ho2["review_items"]
                     if it["current_clause"]["clause_id"] == self._a_ids["merged"])
        self.check("待复核项记录已选新合校编号但仍标记纸本必核",
                   item2.get("chosen_collation_no") == col_no
                   and item2.get("paper_recheck_required") is True)
        summary2 = ho2["summary"]
        self.check("旧对齐审计计数不变（回灯两条仍列待复核）",
                   summary2["ambiguous_recheck"] == 2 and summary2["collations_new"] == 1,
                   str(summary2))
        print(f"  已选择并组办法 → 新对齐 {col_no}（{col.get('status')}）；"
              f"合成「回灯」在交件清单中仍为待复核。")
        return col_no

    def phase_public_redaction(self, client: HttpClient, label_no: str):
        self.section("阶段 7 ｜ 公开输出脱敏校验")
        st_home, home_html = client.get("/")
        st_label_html, label_html = client.get(f"/labels/{label_no}")
        st_label_api, label_api = client.get(f"/api/labels/{label_no}")
        public_texts = {
            "公开首页 HTML": home_html if isinstance(home_html, str) else "",
            "展签网页 HTML": label_html if isinstance(label_html, str) else "",
            "展签 JSON": json.dumps(label_api, ensure_ascii=False),
        }
        for name, text in public_texts.items():
            self.check(f"{name} 不含私人注记逐字正文「[私人藏家注]」",
                       "[私人藏家注]" not in text)
            self.check(f"{name} 不含可定位私人注记的原编号 B-002",
                       "B-002" not in text)
        self.check("展签网页可按原号打开且含双侧原文",
                   st_label_html == 200 and "夜船" in label_html
                   and "Night boat" in label_html and label_no in label_html)
        st, priv = client.get("/api/public/sources/B/B-002")
        self.check("公开来源接口对私人单元 B-002 返回 404（不承认其公开存在）",
                   st == 404 and isinstance(priv, dict)
                   and priv.get("error") == "source_not_public",
                   f"status={st} body={str(priv)[:200]}")
        st, priv_html = client.get("/public/sources/B/B-002")
        self.check("公开来源网页对 B-002 返回 404", st == 404, f"status={st}")
        st, b1 = client.get("/api/public/sources/B/B-001")
        self.check("公开来源接口可追踪乙侧 B-001「Night boat」",
                   st == 200 and isinstance(b1, dict) and b1.get("text") == "Night boat",
                   str(b1)[:200])
        st, a1 = client.get("/api/public/sources/A/A-001")
        self.check("公开来源接口可追踪甲侧 A-001「夜船」",
                   st == 200 and isinstance(a1, dict) and a1.get("text") == "夜船",
                   str(a1)[:200])
        st, labels = client.get("/api/labels")
        self.check("公开展签列表仅含 ZP-0001",
                   st == 200 and [l["label_no"] for l in labels["labels"]] == ["ZP-0001"])

    def print_final_report(self, label_no: str, col_no: str, ho: dict) -> None:
        self.section("演示结果摘要（真实网页业务产出）")
        print("  场景：夜船 / 到岸 / 回灯 / 回灯  ×  Night boat / [私人藏家注] / Returns / Returns")
        print(f"  展签：{label_no}（夜船 · Night Boat）——已签发并保留，重开后按原号读回双侧出处")
        for c in ho["old_alignments"]:
            print(f"    - {c['alignment_no']}: {c['classification_label']}"
                  f"（public_sides={c['public_sides']}）")
        print(f"  合校：{col_no} 为人工选择的顺序一致新对齐，状态 proposed_collation，"
              f"关联 ALN-0003/ALN-0004，待纸本复核")
        print("  脱敏：所有公开页面/接口均无私人注记正文、逐字位置与 B-002 原编号；"
              "B-002 公开追源返回 404。")


def main() -> int:
    demo = Demo()
    try:
        return demo.run()
    except KeyboardInterrupt:
        print("\n[demo] 被中断。")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
