"""领域规则回归：录入、对齐、审计三分、隐私隔离、新合校、快照重开。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import db  # noqa: E402
import domain as D  # noqa: E402


def build_scenario(conn, with_edits=True):
    """按题目演示场景在领域层构建一份数据，返回关键 id/编号。"""
    D.create_exhibition(conn, "旧书展览·夜船重校演示")
    a = D.add_units(conn, "A", [
        {"text": "夜船", "reading_action": "read"},
        {"text": "到岸", "reading_action": "read"},
        {"text": "回灯", "reading_action": "read"},
        {"text": "回灯", "reading_action": "read"},
    ])["units"]
    b = D.add_units(conn, "B", [
        {"text": "Night boat", "reading_action": "read"},
        {"text": "[私人藏家注]", "is_private": True, "private_kind": "collector_note",
         "reading_action": "annotate"},
        {"text": "Returns", "reading_action": "read"},
        {"text": "Returns", "reading_action": "read"},
    ])["units"]

    ac = [c["id"] for c in D.get_editor_payload(conn, "A")["clauses"]]
    bc = [c["id"] for c in D.get_editor_payload(conn, "B")["clauses"]]

    D.create_alignment(conn, [{"side": "A", "clause_id": ac[0]},
                              {"side": "B", "clause_id": bc[0]}],
                       D.PUBLIC_ALIGNMENT_STATUS, note="夜船对 Night boat")
    D.create_alignment(conn, [{"side": "A", "clause_id": ac[1]},
                              {"side": "B", "clause_id": bc[1]}],
                       D.INTERNAL_ALIGNMENT_STATUS, note="到岸对私人注记·内部对照")
    D.create_alignment(conn, [{"side": "A", "clause_id": ac[2]},
                              {"side": "B", "clause_id": bc[2]}],
                       D.PUBLIC_ALIGNMENT_STATUS, note="回灯1 对 Returns1")
    D.create_alignment(conn, [{"side": "A", "clause_id": ac[3]},
                              {"side": "B", "clause_id": bc[3]}],
                       D.PUBLIC_ALIGNMENT_STATUS, note="回灯2 对 Returns2")

    label = D.issue_label(conn, "ALN-0001", title="夜船 · Night Boat")
    merged_id = None
    if with_edits:
        merged = D.merge_clauses(conn, "A", [ac[2], ac[3]], "回灯")
        merged_id = merged["merged_clause_id"]
        D.set_clause_omitted(conn, "B", bc[1], True)
    return {"a": a, "b": b, "ac": ac, "bc": bc,
            "label_no": label["label_no"], "issued_at": label["issued_at"],
            "snapshot": label["provenance"], "merged_id": merged_id}


class DomainScenarioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "t.sqlite3"
        self.conn = db.connect(self.db_path)
        db.init_db(self.conn)
        self.ctx = build_scenario(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_entry_codes_and_private_flag(self):
        self.assertEqual([u["source_code"] for u in self.ctx["a"]],
                         ["A-001", "A-002", "A-003", "A-004"])
        self.assertEqual([u["source_code"] for u in self.ctx["b"]],
                         ["B-001", "B-002", "B-003", "B-004"])
        self.assertTrue(self.ctx["b"][1]["is_private"])

    def test_handover_three_way_classification(self):
        ho = D.audit_handover(self.conn)
        by_no = {c["alignment_no"]: c for c in ho["old_alignments"]}
        self.assertEqual(by_no["ALN-0001"]["classification"], D.CLASS_BILATERAL)
        self.assertEqual(by_no["ALN-0001"]["label_no"], "ZP-0001")
        self.assertEqual(by_no["ALN-0002"]["classification"], D.CLASS_ONE_SIDE)
        self.assertEqual(by_no["ALN-0002"]["public_sides"], ["A"])
        self.assertEqual(by_no["ALN-0003"]["classification"], D.CLASS_AMBIGUOUS)
        self.assertEqual(by_no["ALN-0004"]["classification"], D.CLASS_AMBIGUOUS)
        self.assertEqual(ho["summary"], {
            D.CLASS_BILATERAL: 1, D.CLASS_ONE_SIDE: 1, D.CLASS_AMBIGUOUS: 2,
            "review_items": 1, "collations_new": 0, "public_labels": 1,
        })
        item = ho["review_items"][0]
        self.assertEqual(item["current_clause"]["text"], "回灯")
        self.assertEqual(item["old_alignment_nos"], ["ALN-0003", "ALN-0004"])
        mg = next(m for m in item["candidate_methods"] if m["method"] == "merge_group")
        self.assertEqual(mg["a_clause_ids"], [self.ctx["merged_id"]])
        self.assertEqual(mg["b_clause_ids"], [self.ctx["bc"][2], self.ctx["bc"][3]])
        self.assertTrue(item["paper_recheck_required"])

    def test_side_editor_payload_is_isolated(self):
        payload_a = D.get_editor_payload(self.conn, "A")
        text = json.dumps(payload_a, ensure_ascii=False)
        self.assertNotIn("[私人藏家注]", text)
        self.assertNotIn("B-002", text)
        self.assertIn("夜船", text)

    def test_private_alignment_cannot_be_public_or_labeled(self):
        with self.assertRaises(D.DomainError) as cm:
            D.create_alignment(
                self.conn,
                [{"side": "A", "clause_id": self.ctx["ac"][1]},
                 {"side": "B", "clause_id": self.ctx["bc"][1]}],
                D.PUBLIC_ALIGNMENT_STATUS)
        self.assertEqual(cm.exception.code, "private_cannot_be_public")
        with self.assertRaises(D.DomainError) as cm2:
            D.issue_label(self.conn, "ALN-0002")
        self.assertEqual(cm2.exception.status, 409)
        with self.assertRaises(D.DomainError) as cm3:
            D.get_public_source(self.conn, "B", "B-002")
        self.assertEqual(cm3.exception.status, 404)
        pub_b1 = D.get_public_source(self.conn, "B", "B-001")
        self.assertEqual(pub_b1["text"], "Night boat")

    def test_public_snapshot_contains_no_private_data(self):
        snap_text = json.dumps(self.ctx["snapshot"], ensure_ascii=False)
        self.assertNotIn("[私人藏家注]", snap_text)
        self.assertNotIn("B-002", snap_text)
        self.assertEqual(
            self.ctx["snapshot"]["sides"]["A"]["entries"][0]["source_code"], "A-001")
        self.assertEqual(
            self.ctx["snapshot"]["sides"]["B"]["entries"][0]["source_code"], "B-001")

    def test_collation_creates_new_alignment_and_keeps_old(self):
        col = D.create_collation(
            self.conn, [self.ctx["merged_id"]],
            [self.ctx["bc"][2], self.ctx["bc"][3]],
            ["ALN-0003", "ALN-0004"], note="人工并组合校")
        self.assertEqual(col["alignment_no"], "COL-0001")
        self.assertEqual(col["lineage"], "collation_new")
        self.assertEqual(col["status"], D.PROPOSED_COLLATION_STATUS)
        self.assertEqual(col["old_alignment_nos"], ["ALN-0003", "ALN-0004"])

        old3 = D.get_alignment(self.conn, "ALN-0003")
        self.assertEqual(old3["members_by_side"]["A"][0]["clause_id"], self.ctx["ac"][2])
        self.assertEqual(old3["members_by_side"]["B"][0]["clause_id"], self.ctx["bc"][2])
        self.assertEqual(old3["status"], "confirmed_public")

        # 待纸本的新合校不能签发未确认展签。
        with self.assertRaises(D.DomainError):
            D.issue_label(self.conn, "COL-0001")

        # 纸本复核确认后，新对齐可签发，快照追踪合并句的双侧公开来源。
        confirmed = D.confirm_alignment(self.conn, "COL-0001")
        self.assertEqual(confirmed["status"], "confirmed_public")
        label2 = D.issue_label(self.conn, "COL-0001", title="回灯待证合校")
        self.assertEqual(label2["label_no"], "ZP-0002")
        b_texts = [e["text"] for e in label2["provenance"]["sides"]["B"]["entries"]]
        self.assertEqual(b_texts, ["Returns", "Returns"])

        ho = D.audit_handover(self.conn)
        item = next(it for it in ho["review_items"]
                    if it["current_clause"]["clause_id"] == self.ctx["merged_id"])
        self.assertEqual(item["chosen_collation_no"], "COL-0001")
        self.assertTrue(item["paper_recheck_required"])

    def test_order_violation_rejected(self):
        with self.assertRaises(D.DomainError) as cm:
            D.create_collation(
                self.conn, [self.ctx["merged_id"]],
                [self.ctx["bc"][3], self.ctx["bc"][2]],  # 逆序
                ["ALN-0003", "ALN-0004"])
        self.assertEqual(cm.exception.code, "order_not_consistent")

    def test_one_clause_can_participate_in_multiple_groups(self):
        # 同句分开译：同一个乙侧稿句可进入两个不同对齐组。
        D.create_alignment(
            self.conn,
            [{"side": "A", "clause_id": self.ctx["ac"][0]},
             {"side": "B", "clause_id": self.ctx["bc"][2]}],
            D.PUBLIC_ALIGNMENT_STATUS, note="分译试探一")
        D.create_alignment(
            self.conn,
            [{"side": "A", "clause_id": self.ctx["ac"][1]},
             {"side": "B", "clause_id": self.ctx["bc"][2]}],
            D.PUBLIC_ALIGNMENT_STATUS, note="分译试探二")
        alns = D.list_alignments(self.conn)
        shared = [a for a in alns if any(
            m["clause_id"] == self.ctx["bc"][2] for m in a["members"])]
        self.assertGreaterEqual(len(shared), 3)  # 原有 ALN-0003 也引用 bc[2]

    def test_label_snapshot_survives_reopen_and_later_edits(self):
        label_no = self.ctx["label_no"]
        expected_issued = self.ctx["issued_at"]
        self.conn.close()

        conn2 = db.connect(self.db_path)
        db.init_db(conn2)  # 重开（IF NOT EXISTS）
        try:
            label = D.get_label(conn2, label_no)
            self.assertEqual(label["issued_at"], expected_issued)
            snap = label["provenance"]
            self.assertEqual(snap["sides"]["A"]["entries"][0]["text"], "夜船")
            self.assertEqual(snap["sides"]["B"]["entries"][0]["text"], "Night boat")
            ho = D.audit_handover(conn2)
            by_no = {c["alignment_no"]: c for c in ho["old_alignments"]}
            self.assertEqual(by_no["ALN-0001"]["classification"], D.CLASS_BILATERAL)
            self.assertEqual(by_no["ALN-0002"]["classification"], D.CLASS_ONE_SIDE)
            self.assertEqual(by_no["ALN-0003"]["classification"], D.CLASS_AMBIGUOUS)
        finally:
            conn2.close()


class CorrectAndSplitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "x.sqlite3")
        db.init_db(self.conn)
        D.create_exhibition(self.conn, "测试展")
        D.add_units(self.conn, "A", [{"text": "一句原文"}])
        self.cid = D.get_editor_payload(self.conn, "A")["clauses"][0]["id"]

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_correct_records_revision_and_bumps_draft(self):
        out = D.correct_clause(self.conn, "A", self.cid, "更正后的句子")
        self.assertEqual(out["clause"]["text"], "更正后的句子")
        rev = self.conn.execute(
            "SELECT action, old_text, new_text, editor_side FROM clause_revision "
            "WHERE clause_id=?", (self.cid,)).fetchone()
        self.assertEqual(tuple(rev), ("correct", "一句原文", "更正后的句子", "A"))

    def test_empty_and_unchanged_rejected(self):
        with self.assertRaises(D.DomainError):
            D.correct_clause(self.conn, "A", self.cid, "   ")
        with self.assertRaises(D.DomainError):
            D.correct_clause(self.conn, "A", self.cid, "一句原文")

    def test_merge_requires_two_clauses(self):
        with self.assertRaises(D.DomainError):
            D.merge_clauses(self.conn, "A", [self.cid], "x")


if __name__ == "__main__":
    unittest.main(verbosity=2)
