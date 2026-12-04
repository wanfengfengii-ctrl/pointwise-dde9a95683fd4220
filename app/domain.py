"""旧书展览目录的领域规则。

关键业务不变量
--------------
1. 馆员录入双方原书（段落 + 阅读动作），原编号稳定；私人藏家注记单元带
   ``is_private=1``，其正文、逐字位置与原编号永不进入公开输出。
2. 译校员在两种语言各自校稿上圈定对齐分句；一个对齐组每侧可含多个稿句
   （并句成组），同一稿句也可参与多个组（同句分开译）。
3. 含私人注记的对齐只能 ``confirmed_internal``（内部对照），不能签发展签。
4. 交件审计只依据旧对齐仍引用的真实来源链判定：
   - ``bilateral_supported``：双侧当前都有公开、结构未被改写的真实来源；
   - ``one_side_only``：只有一侧保留公开来源（另一侧是私人注记或已省略）；
   - ``ambiguous_recheck``：并句/拆句/同文重复使旧映射无法唯一延续，
     必须重新看纸本；系统绝不凭同文重复或位置相等把新对齐宣称为旧对齐。
5. 人工选择的合校办法只能创建 ``collation_new`` 新对齐（默认待纸本确认），
   并通过 ``collation_link`` 关联旧对齐，旧行原封不动。
6. 展签只从 ``confirmed_public`` 对齐签发，签发时冻结双侧公开来历快照；
   重开数据库后按展签原号读回同一快照。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


class DomainError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


SIDES = ("A", "B")
SIDE_META: Dict[str, Dict[str, str]] = {
    "A": {"name": "甲本", "lang": "zh", "book_title": "甲本 · 中文旧书"},
    "B": {"name": "乙本", "lang": "en", "book_title": "乙本 · 英文旧书"},
}

ALIGNMENT_STATUSES = (
    "confirmed_public",
    "confirmed_internal",
    "proposed_collation",
)
PUBLIC_ALIGNMENT_STATUS = "confirmed_public"
INTERNAL_ALIGNMENT_STATUS = "confirmed_internal"
PROPOSED_COLLATION_STATUS = "proposed_collation"


def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    return dict(row) if row is not None else None


def log_event(conn: sqlite3.Connection, action: str, detail: str = "",
              actor: str = "web") -> None:
    conn.execute(
        "INSERT INTO event_log(at, actor, action, detail) VALUES (?,?,?,?)",
        (now_iso(), actor, action, detail),
    )


# ---------------------------------------------------------------------------
# 展览与原书录入
# ---------------------------------------------------------------------------


def get_current_exhibition(conn: sqlite3.Connection) -> Dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM exhibition ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if row is None:
        raise DomainError(
            "no_exhibition",
            "还没有展览与双方原书记录，请先由馆员录入。",
            status=404,
        )
    return dict(row)


def ensure_default_exhibition(conn: sqlite3.Connection,
                              title: str = "旧书展览（本地默认）") -> Dict[str, Any]:
    """空库启动时 provision 一个默认展览与甲乙两本书/稿，保证网页可直接使用。"""
    row = conn.execute("SELECT * FROM exhibition ORDER BY id LIMIT 1").fetchone()
    if row is not None:
        return dict(row)
    return create_exhibition(conn, title)


def create_exhibition(conn: sqlite3.Connection, title: str) -> Dict[str, Any]:
    title = (title or "").strip()
    if not title:
        raise DomainError("empty_title", "展览标题不能为空。")
    cur = conn.execute(
        "INSERT INTO exhibition(title, created_at) VALUES (?, ?)",
        (title, now_iso()),
    )
    ex_id = int(cur.lastrowid)
    books: Dict[str, Dict[str, Any]] = {}
    for side in SIDES:
        meta = SIDE_META[side]
        bc = conn.execute(
            "INSERT INTO book(exhibition_id, side, title, lang) "
            "VALUES (?, ?, ?, ?)",
            (ex_id, side, meta["book_title"], meta["lang"]),
        )
        book_id = int(bc.lastrowid)
        conn.execute(
            "INSERT INTO draft(book_id, current_revision, updated_at) "
            "VALUES (?, 1, ?)",
            (book_id, now_iso()),
        )
        books[side] = {"book_id": book_id, **meta}
    log_event(conn, "create_exhibition", f"exhibition={ex_id} title={title}")
    conn.commit()
    return {"exhibition_id": ex_id, "title": title, "books": books}


def get_book(conn: sqlite3.Connection, side: str,
             exhibition_id: Optional[int] = None) -> Dict[str, Any]:
    if side not in SIDES:
        raise DomainError("bad_side", f"语言侧只能是 A（甲本）或 B（乙本），收到 {side!r}。")
    if exhibition_id is None:
        exhibition_id = get_current_exhibition(conn)["id"]
    row = conn.execute(
        "SELECT * FROM book WHERE exhibition_id=? AND side=?",
        (exhibition_id, side),
    ).fetchone()
    if row is None:
        raise DomainError("no_book", f"展览 {exhibition_id} 缺少 {SIDE_META[side]['name']}。", 404)
    return dict(row)


def _get_draft(conn: sqlite3.Connection, book_id: int) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM draft WHERE book_id=?", (book_id,)).fetchone()
    if row is None:  # 理论上 create_exhibition 已建
        cur = conn.execute(
            "INSERT INTO draft(book_id, current_revision, updated_at) VALUES (?,1,?)",
            (book_id, now_iso()),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM draft WHERE id=?", (cur.lastrowid,)).fetchone()
    return dict(row)


def add_units(conn: sqlite3.Connection, side: str,
              units: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """馆员以段落 + 阅读动作录入一侧原书，并生成 1:1 初始校稿分句。"""
    if not units:
        raise DomainError("empty_units", "至少需要录入一个段落。")
    book = get_book(conn, side)
    draft = _get_draft(conn, book["id"])
    max_seq_row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) AS m FROM source_unit WHERE book_id=?",
        (book["id"],),
    ).fetchone()
    next_seq = int(max_seq_row["m"])

    created: List[Dict[str, Any]] = []
    for index, raw in enumerate(units, start=1):
        text = (raw.get("text") or "").strip()
        if not text:
            raise DomainError("empty_text", f"{SIDE_META[side]['name']}第 {index} 条段落文本为空。")
        seq = raw.get("seq")
        if seq is None or str(seq).strip() == "":
            next_seq += 1
            seq = next_seq
        else:
            try:
                seq = int(seq)
            except (TypeError, ValueError):
                raise DomainError("bad_seq", f"第 {index} 条的阅读顺序必须是整数。")
            if seq <= 0:
                raise DomainError("bad_seq", f"第 {index} 条的阅读顺序必须为正整数。")
            next_seq = max(next_seq, seq)
        code = (raw.get("source_code") or f"{side}-{seq:03d}").strip()
        is_private = 1 if raw.get("is_private") else 0
        private_kind = raw.get("private_kind") or ("collector_note" if is_private else None)
        action = (raw.get("reading_action") or "read").strip()
        try:
            uc = conn.execute(
                "INSERT INTO source_unit(book_id, seq, text, source_code, "
                "is_private, private_kind, reading_action, entered_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (book["id"], seq, text, code, is_private, private_kind,
                 action, now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise DomainError(
                "duplicate_source",
                f"{SIDE_META[side]['name']}阅读顺序 {seq} 或原编号 {code} 已存在。",
            ) from exc
        unit_id = int(uc.lastrowid)

        cc = conn.execute(
            "INSERT INTO draft_clause(draft_id, seq, text, edit_kind, status, "
            "created_at, updated_at) VALUES (?,?,?, 'copy', 'included', ?, ?)",
            (draft["id"], seq, text, now_iso(), now_iso()),
        )
        clause_id = int(cc.lastrowid)
        conn.execute(
            "INSERT INTO clause_source(clause_id, unit_id, ord) VALUES (?,?,1)",
            (clause_id, unit_id),
        )
        created.append({
            "unit_id": unit_id,
            "source_code": code,
            "seq": seq,
            "text": text,
            "is_private": bool(is_private),
            "private_kind": private_kind,
            "reading_action": action,
            "clause_id": clause_id,
        })
    log_event(
        conn, "add_units",
        f"side={side} count={len(created)} codes={[u['source_code'] for u in created]}",
        actor="librarian",
    )
    conn.commit()
    return {"side": side, "book_id": book["id"], "units": created}


# ---------------------------------------------------------------------------
# 稿句读取与两侧独立更正
# ---------------------------------------------------------------------------


def _clause_sources(conn: sqlite3.Connection, clause_id: int) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT u.id AS unit_id, u.source_code, u.seq, u.text,
               u.is_private, u.private_kind, u.reading_action,
               cs.ord AS link_ord
        FROM clause_source cs
        JOIN source_unit u ON u.id = cs.unit_id
        WHERE cs.clause_id = ?
        ORDER BY cs.ord, u.seq, u.id
        """,
        (clause_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def clause_to_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    d["sources"] = _clause_sources(conn, row["id"])
    d["is_private_any"] = any(s["is_private"] for s in d["sources"])
    return d


def _get_side_clause(conn: sqlite3.Connection, side: str,
                     clause_id: int) -> Dict[str, Any]:
    book = get_book(conn, side)
    row = conn.execute(
        """
        SELECT c.* FROM draft_clause c
        JOIN draft d ON d.id = c.draft_id
        WHERE c.id = ? AND d.book_id = ?
        """,
        (clause_id, book["id"]),
    ).fetchone()
    if row is None:
        raise DomainError("clause_not_found", f"{SIDE_META[side]['name']}找不到稿句 #{clause_id}。", 404)
    return clause_to_dict(conn, row)


def get_editor_payload(conn: sqlite3.Connection, side: str) -> Dict[str, Any]:
    """只返回指定语言侧的校稿；绝不联查另一侧，保证更正时看不到对方私人注记。"""
    book = get_book(conn, side)
    draft = _get_draft(conn, book["id"])
    rows = conn.execute(
        "SELECT * FROM draft_clause WHERE draft_id=? ORDER BY seq, id",
        (draft["id"],),
    ).fetchall()
    clauses = [clause_to_dict(conn, r) for r in rows]
    rev_rows = conn.execute(
        """
        SELECT r.*, c.seq AS clause_seq FROM clause_revision r
        JOIN draft_clause c ON c.id = r.clause_id
        WHERE c.draft_id=? ORDER BY r.id DESC LIMIT 50
        """,
        (draft["id"],),
    ).fetchall()
    return {
        "side": side,
        "side_name": SIDE_META[side]["name"],
        "lang": SIDE_META[side]["lang"],
        "book": dict(book),
        "draft_revision": draft["current_revision"],
        "clauses": clauses,
        "recent_revisions": [dict(r) for r in rev_rows],
    }


def correct_clause(conn: sqlite3.Connection, side: str, clause_id: int,
                   new_text: str, actor: str = "editor") -> Dict[str, Any]:
    clause = _get_side_clause(conn, side, clause_id)
    new_text = (new_text or "").strip()
    if not new_text:
        raise DomainError("empty_text", "更正后的段落文本不能为空。")
    if new_text == clause["text"]:
        raise DomainError("unchanged", "新文本与当前文本相同，无需更正。")
    rev_no = int(conn.execute(
        "SELECT COALESCE(MAX(revision), 0) + 1 AS n FROM clause_revision WHERE clause_id=?",
        (clause_id,),
    ).fetchone()["n"])
    conn.execute(
        "INSERT INTO clause_revision(clause_id, revision, action, old_text, new_text, "
        "editor_side, note, created_at) VALUES (?,?, 'correct', ?, ?, ?, ?, ?)",
        (clause_id, rev_no, clause["text"], new_text, side, None, now_iso()),
    )
    conn.execute(
        "UPDATE draft_clause SET text=?, edit_kind=CASE WHEN edit_kind='copy' "
        "THEN 'corrected' ELSE edit_kind END, updated_at=? WHERE id=?",
        (new_text, now_iso(), clause_id),
    )
    conn.execute(
        "UPDATE draft SET current_revision=current_revision+1, updated_at=? WHERE id=?",
        (now_iso(), clause["draft_id"]),
    )
    log_event(conn, "correct_clause", f"side={side} clause={clause_id} rev={rev_no}", actor)
    conn.commit()
    return {"ok": True, "clause": _get_side_clause(conn, side, clause_id)}


def merge_clauses(conn: sqlite3.Connection, side: str,
                  clause_ids: Sequence[int], merged_text: Optional[str] = None,
                  actor: str = "editor") -> Dict[str, Any]:
    """把同侧若干相邻（阅读顺序上）稿句合成一句；旧句保留并指向新句。"""
    ids: List[int] = []
    for cid in clause_ids or []:
        cid = int(cid)
        if cid not in ids:
            ids.append(cid)
    if len(ids) < 2:
        raise DomainError("merge_needs_two", "并句至少选择两个稿句。")
    clauses = [_get_side_clause(conn, side, cid) for cid in ids]
    if any(c["status"] != "included" for c in clauses):
        raise DomainError("merge_not_active", "只能合并候展稿中仍在使用（included）的稿句。")
    ordered = sorted(clauses, key=lambda c: (c["seq"], c["id"]))
    texts = [c["text"] for c in ordered]
    if merged_text is None or not str(merged_text).strip():
        if len(set(texts)) == 1:
            merged_text = texts[0]  # 同文重复合并：如两个「回灯」
        else:
            raise DomainError(
                "merge_text_required",
                "所选稿句文本不同，请提供合并后的整句文本。",
            )
    merged_text = merged_text.strip()

    new_seq = min(c["seq"] for c in ordered)
    cc = conn.execute(
        "INSERT INTO draft_clause(draft_id, seq, text, edit_kind, status, "
        "created_at, updated_at) VALUES (?, ?, ?, 'merged', 'included', ?, ?)",
        (ordered[0]["draft_id"], new_seq, merged_text, now_iso(), now_iso()),
    )
    new_id = int(cc.lastrowid)

    # 合并后的来源链取各旧句来源的并集，按原书阅读顺序排列。
    seen_units = set()
    link_ord = 0
    for c in ordered:
        for src in sorted(c["sources"], key=lambda s: (s["seq"], s["unit_id"])):
            if src["unit_id"] in seen_units:
                continue
            seen_units.add(src["unit_id"])
            link_ord += 1
            conn.execute(
                "INSERT INTO clause_source(clause_id, unit_id, ord) VALUES (?,?,?)",
                (new_id, src["unit_id"], link_ord),
            )

    for c in ordered:
        rev_no = int(conn.execute(
            "SELECT COALESCE(MAX(revision), 0) + 1 AS n FROM clause_revision WHERE clause_id=?",
            (c["id"],),
        ).fetchone()["n"])
        conn.execute(
            "INSERT INTO clause_revision(clause_id, revision, action, old_text, new_text, "
            "editor_side, note, created_at) VALUES (?,?, 'merge_superseded', ?, ?, ?, ?, ?)",
            (c["id"], rev_no, c["text"], merged_text, side,
             f"并入新稿句 #{new_id}", now_iso()),
        )
        conn.execute(
            "UPDATE draft_clause SET status='merged_superseded', superseded_by=?, "
            "updated_at=? WHERE id=?",
            (new_id, now_iso(), c["id"]),
        )
    conn.execute(
        "UPDATE draft SET current_revision=current_revision+1, updated_at=? WHERE id=?",
        (now_iso(), ordered[0]["draft_id"]),
    )
    log_event(
        conn, "merge_clauses",
        f"side={side} old={ids} new={new_id} text={merged_text!r}", actor,
    )
    conn.commit()
    return {
        "ok": True,
        "merged_clause_id": new_id,
        "superseded_clause_ids": [c["id"] for c in ordered],
        "clause": _get_side_clause(conn, side, new_id),
    }


def set_clause_omitted(conn: sqlite3.Connection, side: str, clause_id: int,
                       omitted: bool, actor: str = "editor") -> Dict[str, Any]:
    """乙校从候展稿省略/恢复带私人注记的分句（原书与旧对齐仍保留）。"""
    clause = _get_side_clause(conn, side, clause_id)
    new_status = "omitted" if omitted else "included"
    if clause["status"] == "merged_superseded":
        raise DomainError("clause_superseded", "已被合并取代的旧稿句不能再省略。")
    action = "omit" if omitted else "restore"
    rev_no = int(conn.execute(
        "SELECT COALESCE(MAX(revision), 0) + 1 AS n FROM clause_revision WHERE clause_id=?",
        (clause_id,),
    ).fetchone()["n"])
    conn.execute(
        "INSERT INTO clause_revision(clause_id, revision, action, old_text, new_text, "
        "editor_side, note, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (clause_id, rev_no, action, clause["text"], clause["text"], side,
         "候展稿省略私人注记分句" if omitted else "恢复候展稿分句", now_iso()),
    )
    conn.execute(
        "UPDATE draft_clause SET status=?, updated_at=? WHERE id=?",
        (new_status, now_iso(), clause_id),
    )
    conn.execute(
        "UPDATE draft SET current_revision=current_revision+1, updated_at=? WHERE id=?",
        (now_iso(), clause["draft_id"]),
    )
    log_event(conn, action, f"side={side} clause={clause_id}", actor)
    conn.commit()
    return {"ok": True, "clause": _get_side_clause(conn, side, clause_id)}


# ---------------------------------------------------------------------------
# 对齐组
# ---------------------------------------------------------------------------


def _next_alignment_no(conn: sqlite3.Connection, lineage: str) -> str:
    prefix = "ALN" if lineage == "initial" else "COL"
    count = int(conn.execute(
        "SELECT COUNT(*) AS c FROM alignment_group WHERE lineage=?",
        (lineage,),
    ).fetchone()["c"])
    return f"{prefix}-{count + 1:04d}"


def _alignment_row(conn: sqlite3.Connection, alignment_no: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM alignment_group WHERE alignment_no=?", (alignment_no,)
    ).fetchone()
    if row is None:
        raise DomainError("alignment_not_found", f"找不到对齐 {alignment_no}。", 404)
    return row


def get_alignment(conn: sqlite3.Connection, alignment_no: str) -> Dict[str, Any]:
    row = _alignment_row(conn, alignment_no)
    aln = dict(row)
    member_rows = conn.execute(
        "SELECT * FROM alignment_member WHERE alignment_id=? ORDER BY side, ord, id",
        (row["id"],),
    ).fetchall()
    members: List[Dict[str, Any]] = []
    by_side: Dict[str, List[Dict[str, Any]]] = {"A": [], "B": []}
    for m in member_rows:
        md = dict(m)
        crow = conn.execute(
            "SELECT * FROM draft_clause WHERE id=?", (m["clause_id"],)
        ).fetchone()
        md["clause"] = clause_to_dict(conn, crow) if crow else None
        members.append(md)
        if md["side"] in by_side:
            by_side[md["side"]].append(md)
    aln["members"] = members
    aln["members_by_side"] = by_side
    link_rows = conn.execute(
        """
        SELECT g.alignment_no AS old_no FROM collation_link l
        JOIN alignment_group g ON g.id = l.old_alignment_id
        WHERE l.new_alignment_id=? ORDER BY g.id
        """,
        (row["id"],),
    ).fetchall()
    aln["old_alignment_nos"] = [r["old_no"] for r in link_rows]
    label_row = conn.execute(
        "SELECT label_no FROM label WHERE alignment_id=? ORDER BY id LIMIT 1",
        (row["id"],),
    ).fetchone()
    aln["label_no"] = label_row["label_no"] if label_row else None
    return aln


def list_alignments(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    rows = conn.execute("SELECT alignment_no FROM alignment_group ORDER BY id").fetchall()
    return [get_alignment(conn, r["alignment_no"]) for r in rows]


def _validate_member_clauses(conn: sqlite3.Connection,
                             members: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not members:
        raise DomainError("empty_alignment", "对齐至少需要一个圈定分句。")
    normalized: List[Dict[str, Any]] = []
    seen = set()
    for m in members:
        side = m.get("side")
        if side not in SIDES:
            raise DomainError("bad_side", f"对齐成员侧别非法：{side!r}。")
        try:
            clause_id = int(m["clause_id"])
        except (KeyError, TypeError, ValueError):
            raise DomainError("bad_clause", "每个对齐成员必须提供 clause_id。")
        key = (side, clause_id)
        if key in seen:
            continue
        seen.add(key)
        clause = _get_side_clause(conn, side, clause_id)
        normalized.append({"side": side, "clause_id": clause_id, "clause": clause})
    if not any(m["side"] == "A" for m in normalized) or not any(m["side"] == "B" for m in normalized):
        raise DomainError("alignment_needs_both_sides", "对齐必须同时包含甲本与乙本的分句。")
    return normalized


def _check_monotonic_order(normalized: Sequence[Dict[str, Any]]) -> None:
    """同一对齐组每侧成员按阅读顺序排列，seq 必须严格递增（合校顺序约束）。"""
    for side in SIDES:
        seqs = [m["clause"]["seq"] for m in normalized if m["side"] == side]
        if any(seqs[i] >= seqs[i + 1] for i in range(len(seqs) - 1)):
            raise DomainError(
                "order_not_consistent",
                f"{SIDE_META[side]['name']}组内分句的阅读顺序必须严格递增，"
                "不能逆序或重复。",
            )


def create_alignment(conn: sqlite3.Connection,
                     members: Sequence[Dict[str, Any]],
                     status: str,
                     note: Optional[str] = None,
                     lineage: str = "initial",
                     old_alignment_nos: Optional[Sequence[str]] = None,
                     created_by: str = "translator") -> Dict[str, Any]:
    if status not in ALIGNMENT_STATUSES:
        raise DomainError("bad_status", f"未知对齐状态：{status!r}。")
    if lineage not in ("initial", "collation_new"):
        raise DomainError("bad_lineage", f"未知对齐谱系：{lineage!r}。")

    normalized = _validate_member_clauses(conn, members)
    _check_monotonic_order(normalized)
    private_involved = any(m["clause"]["is_private_any"] for m in normalized)

    if private_involved and status == PUBLIC_ALIGNMENT_STATUS:
        raise DomainError(
            "private_cannot_be_public",
            "对齐端点含私人藏家注记，只能确认为内部对照，不得作为公开对齐或签发展签。",
        )
    if lineage == "collation_new" and status != PROPOSED_COLLATION_STATUS:
        # 人工合校登记后默认待纸本复核；确认需走 confirm 流程。
        status = PROPOSED_COLLATION_STATUS

    ex = get_current_exhibition(conn)
    no = _next_alignment_no(conn, lineage)
    cur = conn.execute(
        "INSERT INTO alignment_group(alignment_no, exhibition_id, lineage, status, "
        "title_hint, note, created_by, created_at, confirmed_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (
            no, ex["id"], lineage, status,
            (note or None), note, created_by, now_iso(),
            now_iso() if status in (PUBLIC_ALIGNMENT_STATUS, INTERNAL_ALIGNMENT_STATUS) else None,
        ),
    )
    aln_id = int(cur.lastrowid)
    for ord_index, m in enumerate(normalized, start=1):
        conn.execute(
            "INSERT INTO alignment_member(alignment_id, side, clause_id, ord) "
            "VALUES (?,?,?,?)",
            (aln_id, m["side"], m["clause_id"], ord_index),
        )
    if old_alignment_nos:
        for old_no in old_alignment_nos:
            old = _alignment_row(conn, old_no)
            conn.execute(
                "INSERT OR IGNORE INTO collation_link(new_alignment_id, old_alignment_id) "
                "VALUES (?,?)",
                (aln_id, old["id"]),
            )
    log_event(
        conn, "create_alignment",
        f"no={no} lineage={lineage} status={status} "
        f"members={[(m['side'], m['clause_id']) for m in normalized]} "
        f"old={list(old_alignment_nos or [])}",
        created_by,
    )
    conn.commit()
    return get_alignment(conn, no)


def confirm_alignment(conn: sqlite3.Connection, alignment_no: str,
                      status: Optional[str] = None) -> Dict[str, Any]:
    aln = get_alignment(conn, alignment_no)
    private_involved = any(
        m["clause"] and m["clause"]["is_private_any"]
        for m in aln["members"]
    )
    if status is None:
        status = INTERNAL_ALIGNMENT_STATUS if private_involved else PUBLIC_ALIGNMENT_STATUS
    if status not in (PUBLIC_ALIGNMENT_STATUS, INTERNAL_ALIGNMENT_STATUS):
        raise DomainError("bad_status", f"不能确认到状态 {status!r}。")
    if status == PUBLIC_ALIGNMENT_STATUS and private_involved:
        raise DomainError(
            "private_cannot_be_public",
            "含私人注记的对齐不能确认为公开对齐。",
        )
    conn.execute(
        "UPDATE alignment_group SET status=?, confirmed_at=? WHERE id=?",
        (status, now_iso(), aln["id"]),
    )
    log_event(conn, "confirm_alignment", f"no={alignment_no} status={status}")
    conn.commit()
    return get_alignment(conn, alignment_no)


def create_collation(conn: sqlite3.Connection,
                     a_clause_ids: Sequence[int],
                     b_clause_ids: Sequence[int],
                     old_alignment_nos: Sequence[str],
                     note: Optional[str] = None,
                     actor: str = "reviewer") -> Dict[str, Any]:
    """交件时人工选择一个符合双边顺序的合校办法。

    这只会登记一条 ``collation_new`` 新对齐；旧对齐与其成员引用保持不变，
    且新对齐状态为 ``proposed_collation``，必须再看纸本确认后才能签展签。
    """
    members = [{"side": "A", "clause_id": cid} for cid in a_clause_ids]
    members += [{"side": "B", "clause_id": cid} for cid in b_clause_ids]
    if not a_clause_ids or not b_clause_ids:
        raise DomainError("collation_needs_both_sides", "合校办法必须在两侧都选定稿句。")
    return create_alignment(
        conn, members, PROPOSED_COLLATION_STATUS,
        note=note or "交件人工合校：按双边阅读顺序选择的新对齐（待纸本复核）",
        lineage="collation_new",
        old_alignment_nos=old_alignment_nos,
        created_by=actor,
    )


# ---------------------------------------------------------------------------
# 公开来历快照与展签
# ---------------------------------------------------------------------------


def _public_source_entry(src: Dict[str, Any], side: str) -> Dict[str, Any]:
    return {
        "side": side,
        "side_name": SIDE_META[side]["name"],
        "locator": f"{SIDE_META[side]['name']}·第{src['seq']}段",
        "source_code": src["source_code"],
        "seq": src["seq"],
        "text": src["text"],
    }


def build_provenance_snapshot(conn: sqlite3.Connection,
                              aln: Dict[str, Any]) -> Dict[str, Any]:
    """冻结一条对齐在签发当时的双侧公开来历。

    任何私人来源都会被排除；若某一侧没有公开来源则拒绝签发。
    """
    sides_snapshot: Dict[str, Any] = {}
    for side in SIDES:
        book = get_book(conn, side, exhibition_id=aln["exhibition_id"])
        entries: List[Dict[str, Any]] = []
        for m in aln["members_by_side"][side]:
            clause = m["clause"]
            if clause is None:
                continue
            public_sources = [s for s in clause["sources"] if not s["is_private"]]
            for src in sorted(public_sources, key=lambda s: (s["seq"], s["unit_id"])):
                entry = _public_source_entry(src, side)
                entry["draft_text_at_issue"] = clause["text"]
                entries.append(entry)
        if not entries:
            raise DomainError(
                "no_public_provenance",
                f"{SIDE_META[side]['name']}侧没有可公开追踪的真实来源，不能签发展签。",
            )
        sides_snapshot[side] = {
            "side": side,
            "side_name": SIDE_META[side]["name"],
            "book_title": book["title"],
            "lang": book["lang"],
            "entries": entries,
        }
    return {
        "schema": "pointwise-label-provenance/1",
        "captured_at": now_iso(),
        "alignment_no": aln["alignment_no"],
        "sides": sides_snapshot,
    }


def issue_label(conn: sqlite3.Connection, alignment_no: str,
                title: Optional[str] = None, body: Optional[str] = None,
                actor: str = "curator") -> Dict[str, Any]:
    aln = get_alignment(conn, alignment_no)
    if aln["status"] != PUBLIC_ALIGNMENT_STATUS:
        raise DomainError(
            "label_requires_confirmed_public",
            f"对齐 {alignment_no} 状态为 {aln['status']}，只有已确认的公开对齐才能签发展签。",
            status=409,
        )
    snapshot = build_provenance_snapshot(conn, aln)
    # 双保险：快照序列化后不得出现私人标记字段。
    snapshot_text = json.dumps(snapshot, ensure_ascii=False)
    if '"is_private": 1' in snapshot_text or "[私人藏家注]" in snapshot_text:
        raise DomainError("private_leak", "公开来历快照中检出私人注记，已阻止签发。")

    count = int(conn.execute("SELECT COUNT(*) AS c FROM label").fetchone()["c"])
    label_no = f"ZP-{count + 1:04d}"

    if not title or not title.strip():
        title = snapshot["sides"]["A"]["entries"][0]["text"]
    if not body or not body.strip():
        a_text = "／".join(e["text"] for e in snapshot["sides"]["A"]["entries"])
        b_text = "／".join(e["text"] for e in snapshot["sides"]["B"]["entries"])
        body = f"甲本「{a_text}」与乙本「{b_text}」按对齐互证。"

    issued_at = now_iso()
    cur = conn.execute(
        "INSERT INTO label(label_no, alignment_id, title, body, issued_at, provenance_json) "
        "VALUES (?,?,?,?,?,?)",
        (label_no, aln["id"], title.strip(), body.strip(), issued_at,
         json.dumps(snapshot, ensure_ascii=False)),
    )
    log_event(conn, "issue_label", f"label={label_no} alignment={alignment_no}", actor)
    conn.commit()
    row = conn.execute("SELECT * FROM label WHERE id=?", (cur.lastrowid,)).fetchone()
    return label_to_public_dict(row)


def label_to_public_dict(row: sqlite3.Row) -> Dict[str, Any]:
    snap = json.loads(row["provenance_json"])
    return {
        "label_no": row["label_no"],
        "title": row["title"],
        "body": row["body"],
        "issued_at": row["issued_at"],
        "provenance": snap,
    }


def get_label(conn: sqlite3.Connection, label_no: str) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM label WHERE label_no=?", (label_no,)).fetchone()
    if row is None:
        raise DomainError("label_not_found", f"按原号找不到展签 {label_no}。", 404)
    return label_to_public_dict(row)


def list_public_labels(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    rows = conn.execute("SELECT * FROM label ORDER BY id").fetchall()
    return [label_to_public_dict(r) for r in rows]


def get_public_source(conn: sqlite3.Connection, side: str, code: str) -> Dict[str, Any]:
    """公开来源追踪：私人单元与不存在的编号一律 404，不泄露其存在或位置。"""
    book = get_book(conn, side)
    row = conn.execute(
        "SELECT * FROM source_unit WHERE book_id=? AND source_code=?",
        (book["id"], code),
    ).fetchone()
    if row is None or row["is_private"]:
        raise DomainError("source_not_public", "该公开来源不存在或不予公开。", 404)
    d = dict(row)
    d["side_name"] = SIDE_META[side]["name"]
    d["book_title"] = book["title"]
    d["locator"] = f"{SIDE_META[side]['name']}·第{row['seq']}段"
    return d


# ---------------------------------------------------------------------------
# 交件审计
# ---------------------------------------------------------------------------

CLASS_BILATERAL = "bilateral_supported"
CLASS_ONE_SIDE = "one_side_only"
CLASS_AMBIGUOUS = "ambiguous_recheck"

CLASS_LABELS = {
    CLASS_BILATERAL: "旧对齐仍有双侧真实来源支撑",
    CLASS_ONE_SIDE: "只能一侧保留公开来源",
    CLASS_AMBIGUOUS: "歧义，必须重新看纸本",
}


def _duplicate_text_map(conn: sqlite3.Connection) -> Dict[str, set]:
    """每侧出现不止一次的原文字面（同文重复的客观事实，不作对齐推断）。"""
    dup: Dict[str, set] = {}
    for side in SIDES:
        book = get_book(conn, side)
        rows = conn.execute(
            "SELECT text, COUNT(*) c FROM source_unit WHERE book_id=? "
            "GROUP BY text HAVING c > 1",
            (book["id"],),
        ).fetchall()
        dup[side] = {r["text"] for r in rows}
    return dup


def classify_alignment(conn: sqlite3.Connection, aln: Dict[str, Any],
                       duplicate_texts: Dict[str, set]) -> Dict[str, Any]:
    side_endpoints: Dict[str, List[Dict[str, Any]]] = {}
    all_clause_ids: List[int] = []
    private_involved = False
    restructured = False
    repeat_hits: List[str] = []

    for side in SIDES:
        eps = []
        for m in aln["members_by_side"][side]:
            clause = m["clause"]
            if clause is None:
                continue
            all_clause_ids.append(clause["id"])
            srcs = clause["sources"]
            if clause["status"] == "merged_superseded" or clause["superseded_by"]:
                restructured = True
            for s in srcs:
                if s["is_private"]:
                    private_involved = True
                if s["text"] in duplicate_texts.get(side, set()):
                    repeat_hits.append(f"{side}:{s['source_code']}「{s['text']}」")
            # 审计载荷不回传私人注记正文，只保留隔离标记。
            eps.append({
                "side": side,
                "side_name": SIDE_META[side]["name"],
                "clause_id": clause["id"],
                "clause_seq": clause["seq"],
                "clause_status": clause["status"],
                "superseded_by": clause["superseded_by"],
                "sources": [
                    {
                        "source_code": s["source_code"],
                        "seq": s["seq"],
                        "text": s["text"] if not s["is_private"] else None,
                        "is_private": bool(s["is_private"]),
                        "private_kind": s["private_kind"] if s["is_private"] else None,
                    }
                    for s in srcs
                ],
            })
        side_endpoints[side] = eps

    public_sides: List[str] = []
    for side in SIDES:
        eps = side_endpoints[side]
        has_public = False
        fully_public_active = True
        for ep in eps:
            public_srcs = [s for s in ep["sources"] if not s["is_private"]]
            if public_srcs:
                has_public = True
            if any(s["is_private"] for s in ep["sources"]) or ep["clause_status"] == "omitted":
                fully_public_active = False
        if has_public and fully_public_active:
            public_sides.append(side)

    reasons: List[str] = []
    if restructured:
        classification = CLASS_AMBIGUOUS
        reasons.append("旧对齐圈定的稿句已被并句/拆句操作取代，旧映射不再对应唯一的当前分句。")
        if repeat_hits:
            reasons.append(
                "存在同文重复（" + "、".join(sorted(set(repeat_hits))) +
                "）；同文重复或位置相等不能自行推定新对齐，必须核对纸本。"
            )
        reasons.append("允许人工选择符合双边阅读顺序的合校办法，但只能登记为新对齐并留待纸本复核。")
    elif private_involved or any(
        ep["clause_status"] == "omitted"
        for side in SIDES for ep in side_endpoints[side]
    ):
        classification = CLASS_ONE_SIDE
        if private_involved:
            reasons.append("旧对齐的一侧端点是私人藏家注记；公开版允许省略带私人注记的分句，其正文与原编号不进入公开输出。")
        if any(ep["clause_status"] == "omitted" for side in SIDES for ep in side_endpoints[side]):
            reasons.append("该侧稿句已从候展稿省略。")
        reasons.append("另一侧仍保留真实公开来源，可按该侧追到公开出处；本对齐不能再整体用于公开展签。")
    else:
        classification = CLASS_BILATERAL
        reasons.append("旧对齐各侧端点在当前稿中仍存在，且来源链全部为公开真实单元，双边阅读顺序未被改写。")

    return {
        "alignment_no": aln["alignment_no"],
        "lineage": aln["lineage"],
        "status": aln["status"],
        "classification": classification,
        "classification_label": CLASS_LABELS[classification],
        "reasons": reasons,
        "public_sides": public_sides,
        "private_involved": private_involved,
        "restructured": restructured,
        "repeat_hits": sorted(set(repeat_hits)),
        "label_no": aln.get("label_no"),
        "note": aln.get("note"),
        "endpoints": side_endpoints,
        "old_alignment_nos": aln.get("old_alignment_nos", []),
    }


def _build_review_items(conn: sqlite3.Connection,
                        classified: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """为被合并/拆分改写的当前稿句生成待复核项与顺序一致的候选合校办法。"""
    items: List[Dict[str, Any]] = []
    initial_ambiguous = [c for c in classified
                         if c["lineage"] == "initial"
                         and c["classification"] == CLASS_AMBIGUOUS]
    if not initial_ambiguous:
        return items

    # 收集所有被取代的旧稿句 -> 新稿句。
    superseded_rows = conn.execute(
        "SELECT id, superseded_by, draft_id, seq, text FROM draft_clause "
        "WHERE status='merged_superseded' AND superseded_by IS NOT NULL"
    ).fetchall()
    successor_ids = sorted({r["superseded_by"] for r in superseded_rows})

    # 旧对齐编号 -> 每侧成员稿句 id。
    aln_by_no = {a["alignment_no"]: a for a in list_alignments(conn)}

    def side_of_draft(draft_id: int) -> Optional[str]:
        row = conn.execute(
            "SELECT b.side AS side FROM draft d JOIN book b ON b.id=d.book_id "
            "WHERE d.id=?",
            (draft_id,),
        ).fetchone()
        return row["side"] if row else None

    for succ_id in successor_ids:
        succ = conn.execute("SELECT * FROM draft_clause WHERE id=?", (succ_id,)).fetchone()
        if succ is None or succ["status"] != "included":
            continue
        changed_side = side_of_draft(succ["draft_id"])
        if changed_side not in SIDES:
            continue
        other_side = "B" if changed_side == "A" else "A"
        old_clause_ids = [r["id"] for r in superseded_rows if r["superseded_by"] == succ_id]
        linked_old_nos: List[str] = []
        for c in classified:
            if c["lineage"] != "initial" or c["classification"] != CLASS_AMBIGUOUS:
                continue
            for side in SIDES:
                if any(ep["clause_id"] in old_clause_ids for ep in c["endpoints"][side]):
                    linked_old_nos.append(c["alignment_no"])
        linked_old_nos = sorted(set(linked_old_nos))
        if not linked_old_nos:
            continue

        succ_dict = clause_to_dict(conn, succ)

        # 候选池：旧对齐在另一侧引用、且当前仍 included 的稿句（保持原顺序）。
        candidate_ids: List[int] = []
        for no in linked_old_nos:
            aln = aln_by_no.get(no)
            if not aln:
                continue
            for m in aln["members_by_side"][other_side]:
                cl = m["clause"]
                if cl and cl["status"] == "included" and cl["id"] not in candidate_ids:
                    candidate_ids.append(cl["id"])
        candidate_clauses = [_get_side_clause(conn, other_side, cid) for cid in candidate_ids]
        candidate_clauses.sort(key=lambda c: (c["seq"], c["id"]))

        methods = []
        if candidate_clauses:
            methods.append({
                "method": "merge_group",
                "label": f"并组合校：{SIDE_META[changed_side]['name']}合并句 ↔ "
                         f"{SIDE_META[other_side]['name']}全部 {len(candidate_clauses)} 个候展句",
                "a_clause_ids": [succ_id] if changed_side == "A" else [c["id"] for c in candidate_clauses],
                "b_clause_ids": [succ_id] if changed_side == "B" else [c["id"] for c in candidate_clauses],
                "recommended": True,
            })
            first = candidate_clauses[0]
            methods.append({
                "method": "pair_first",
                "label": f"逐句先对：合并句 ↔ {SIDE_META[other_side]['name']}首句"
                         f"（{first['text']}），其余另待纸本",
                "a_clause_ids": [succ_id] if changed_side == "A" else [first["id"]],
                "b_clause_ids": [first["id"]] if changed_side == "A" else [succ_id],
                "recommended": False,
            })

        chosen = None
        for aln in list_alignments(conn):
            if aln["lineage"] == "collation_new" and set(aln["old_alignment_nos"]) & set(linked_old_nos):
                member_clause_ids = {m["clause_id"] for m in aln["members"]}
                if succ_id in member_clause_ids:
                    chosen = aln["alignment_no"]
                    break

        items.append({
            "review_item_no": f"RI-{succ_id:04d}",
            "changed_side": changed_side,
            "changed_side_name": SIDE_META[changed_side]["name"],
            "current_clause": {
                "clause_id": succ_id,
                "seq": succ["seq"],
                "text": succ["text"],
                "edit_kind": succ["edit_kind"],
                "sources": [
                    {
                        "source_code": s["source_code"],
                        "seq": s["seq"],
                        "text": s["text"],
                        "is_private": bool(s["is_private"]),
                    }
                    for s in succ_dict["sources"]
                ],
            },
            "superseded_clause_ids": old_clause_ids,
            "old_alignment_nos": linked_old_nos,
            "other_side": other_side,
            "candidate_methods": methods,
            "chosen_collation_no": chosen,
            "paper_recheck_required": True,
            "message": "合成后的同文分句不能凭同文重复或位置相等自动认作旧对齐；"
                       "可选择一个符合双边顺序的合校办法登记为新对齐，仍需重新看纸本确认。",
        })
    return items


def audit_handover(conn: sqlite3.Connection) -> Dict[str, Any]:
    get_current_exhibition(conn)
    duplicates = _duplicate_text_map(conn)
    alignments = list_alignments(conn)
    classified = [classify_alignment(conn, a, duplicates) for a in alignments]
    old_classified = [c for c in classified if c["lineage"] == "initial"]
    review_items = _build_review_items(conn, classified)
    collations = [
        {
            "alignment_no": a["alignment_no"],
            "status": a["status"],
            "note": a["note"],
            "old_alignment_nos": a["old_alignment_nos"],
            "members": [
                {
                    "side": m["side"],
                    "clause_id": m["clause_id"],
                    "text": m["clause"]["text"] if m["clause"] else None,
                    "status": m["clause"]["status"] if m["clause"] else None,
                }
                for m in a["members"]
            ],
        }
        for a in alignments if a["lineage"] == "collation_new"
    ]
    summary = {
        CLASS_BILATERAL: sum(1 for c in old_classified if c["classification"] == CLASS_BILATERAL),
        CLASS_ONE_SIDE: sum(1 for c in old_classified if c["classification"] == CLASS_ONE_SIDE),
        CLASS_AMBIGUOUS: sum(1 for c in old_classified if c["classification"] == CLASS_AMBIGUOUS),
        "review_items": len(review_items),
        "collations_new": len(collations),
        "public_labels": len(list_public_labels(conn)),
    }
    return {
        "generated_at": now_iso(),
        "summary": summary,
        "old_alignments": old_classified,
        "review_items": review_items,
        "collations": collations,
    }


# ---------------------------------------------------------------------------
# 工作台总览
# ---------------------------------------------------------------------------


def staff_overview(conn: sqlite3.Connection) -> Dict[str, Any]:
    ex = get_current_exhibition(conn)
    books = {s: get_book(conn, s) for s in SIDES}
    counts = {}
    for side, book in books.items():
        counts[side] = {
            "units": int(conn.execute(
                "SELECT COUNT(*) c FROM source_unit WHERE book_id=?", (book["id"],)
            ).fetchone()["c"]),
            "private_units": int(conn.execute(
                "SELECT COUNT(*) c FROM source_unit WHERE book_id=? AND is_private=1",
                (book["id"],),
            ).fetchone()["c"]),
            "clauses": int(conn.execute(
                """SELECT COUNT(*) c FROM draft_clause c JOIN draft d ON d.id=c.draft_id
                   WHERE d.book_id=?""", (book["id"],),
            ).fetchone()["c"]),
            "active_clauses": int(conn.execute(
                """SELECT COUNT(*) c FROM draft_clause c JOIN draft d ON d.id=c.draft_id
                   WHERE d.book_id=? AND c.status='included'""", (book["id"],),
            ).fetchone()["c"]),
        }
    aln_counts = dict(conn.execute(
        "SELECT status, COUNT(*) c FROM alignment_group GROUP BY status"
    ).fetchall())
    label_count = int(conn.execute("SELECT COUNT(*) c FROM label").fetchone()["c"])
    return {
        "exhibition": dict(ex),
        "books": {s: dict(b) for s, b in books.items()},
        "counts": counts,
        "alignment_status_counts": aln_counts,
        "label_count": label_count,
    }
