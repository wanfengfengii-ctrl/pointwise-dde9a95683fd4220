"""SQLite 连接与表结构。

分层约定：
- ``source_unit``：馆员按段落与阅读动作录入的双方原书（原编号稳定）。
- ``draft_clause`` / ``clause_source``：两种语言各自校稿中的分句，
  支持多句并成一组（合并）与一句拆成多句；与原书单元是多对多来源链。
- ``alignment_group`` / ``alignment_member``：译校员圈定的实际对齐组。
- ``label``：从已确认对齐签发的展签，``provenance_json`` 冻结签发当时的
  双侧公开来历，重开数据库后仍按展签原号读回。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
DEFAULT_DB_PATH = DATA_DIR / "catalog.sqlite3"

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS exhibition (
    id          INTEGER PRIMARY KEY,
    title       TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS book (
    id             INTEGER PRIMARY KEY,
    exhibition_id  INTEGER NOT NULL REFERENCES exhibition(id) ON DELETE CASCADE,
    side           TEXT NOT NULL CHECK (side IN ('A', 'B')),
    title          TEXT NOT NULL,
    lang           TEXT NOT NULL,
    UNIQUE (exhibition_id, side)
);

-- 馆员录入的原书段落/分句（双方原书）。
CREATE TABLE IF NOT EXISTS source_unit (
    id              INTEGER PRIMARY KEY,
    book_id         INTEGER NOT NULL REFERENCES book(id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL,                -- 阅读顺序（从 1 起）
    text            TEXT NOT NULL,                   -- 原文逐字
    source_code     TEXT NOT NULL,                   -- 原编号，如 A-001 / B-002
    is_private      INTEGER NOT NULL DEFAULT 0,      -- 含私人藏家注记
    private_kind    TEXT,                            -- 如 collector_note
    reading_action  TEXT NOT NULL DEFAULT 'read',    -- 录入时的阅读动作
    entered_at      TEXT NOT NULL,
    UNIQUE (book_id, source_code),
    UNIQUE (book_id, seq)
);

-- 每侧语言一份校稿。
CREATE TABLE IF NOT EXISTS draft (
    id               INTEGER PRIMARY KEY,
    book_id          INTEGER NOT NULL REFERENCES book(id) ON DELETE CASCADE,
    current_revision INTEGER NOT NULL DEFAULT 1,
    updated_at       TEXT NOT NULL,
    UNIQUE (book_id)
);

-- 校稿中被圈定的分句。seq 保留在原阅读顺序中的位置（合并句取最小 seq，
-- 被合并的旧句置 merged_superseded 但保留行，供旧对齐审计）。
CREATE TABLE IF NOT EXISTS draft_clause (
    id             INTEGER PRIMARY KEY,
    draft_id       INTEGER NOT NULL REFERENCES draft(id) ON DELETE CASCADE,
    seq            INTEGER NOT NULL,
    text           TEXT NOT NULL,
    edit_kind      TEXT NOT NULL DEFAULT 'copy',     -- copy/corrected/merged/split
    status         TEXT NOT NULL DEFAULT 'included',-- included/omitted/merged_superseded
    superseded_by  INTEGER REFERENCES draft_clause(id),
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

-- 稿句 -> 原书单元的真实来源链（并句/拆句均为多对多）。
CREATE TABLE IF NOT EXISTS clause_source (
    clause_id  INTEGER NOT NULL REFERENCES draft_clause(id) ON DELETE CASCADE,
    unit_id    INTEGER NOT NULL REFERENCES source_unit(id) ON DELETE CASCADE,
    ord        INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (clause_id, unit_id)
);

-- 段落更正/合并/省略留痕，便于交件时说明取舍依据。
CREATE TABLE IF NOT EXISTS clause_revision (
    id           INTEGER PRIMARY KEY,
    clause_id    INTEGER NOT NULL REFERENCES draft_clause(id) ON DELETE CASCADE,
    revision     INTEGER NOT NULL,
    action       TEXT NOT NULL,                      -- correct/merge_superseded/omit/restore
    old_text     TEXT NOT NULL,
    new_text     TEXT NOT NULL,
    editor_side  TEXT NOT NULL,
    note         TEXT,
    created_at   TEXT NOT NULL
);

-- 对齐组（旧对齐与交件后人工选择的新合校都在此表，用 lineage 区分）。
CREATE TABLE IF NOT EXISTS alignment_group (
    id             INTEGER PRIMARY KEY,
    alignment_no   TEXT NOT NULL UNIQUE,            -- ALN-0001 / COL-0001
    exhibition_id  INTEGER NOT NULL REFERENCES exhibition(id) ON DELETE CASCADE,
    lineage        TEXT NOT NULL DEFAULT 'initial',  -- initial / collation_new
    status         TEXT NOT NULL,
                   -- confirmed_public / confirmed_internal / proposed_collation
    title_hint     TEXT,
    note           TEXT,
    created_by     TEXT NOT NULL DEFAULT 'translator',
    created_at     TEXT NOT NULL,
    confirmed_at   TEXT
);

CREATE TABLE IF NOT EXISTS alignment_member (
    id             INTEGER PRIMARY KEY,
    alignment_id   INTEGER NOT NULL REFERENCES alignment_group(id) ON DELETE CASCADE,
    side           TEXT NOT NULL CHECK (side IN ('A', 'B')),
    clause_id      INTEGER NOT NULL REFERENCES draft_clause(id),
    ord            INTEGER NOT NULL DEFAULT 1
);

-- 新合校与被复核旧对齐之间的显式关系（新对齐绝不改写旧对齐）。
CREATE TABLE IF NOT EXISTS collation_link (
    new_alignment_id  INTEGER NOT NULL REFERENCES alignment_group(id) ON DELETE CASCADE,
    old_alignment_id  INTEGER NOT NULL REFERENCES alignment_group(id) ON DELETE CASCADE,
    PRIMARY KEY (new_alignment_id, old_alignment_id)
);

-- 展签及签发当时的双侧公开来历快照。
CREATE TABLE IF NOT EXISTS label (
    id                   INTEGER PRIMARY KEY,
    label_no             TEXT NOT NULL UNIQUE,       -- ZP-0001
    alignment_id         INTEGER NOT NULL REFERENCES alignment_group(id),
    title                TEXT NOT NULL,
    body                 TEXT NOT NULL,
    issued_at            TEXT NOT NULL,
    provenance_json      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_log (
    id          INTEGER PRIMARY KEY,
    at          TEXT NOT NULL,
    actor       TEXT,
    action      TEXT NOT NULL,
    detail      TEXT
);

CREATE INDEX IF NOT EXISTS idx_source_book ON source_unit(book_id, seq);
CREATE INDEX IF NOT EXISTS idx_clause_draft ON draft_clause(draft_id, seq);
CREATE INDEX IF NOT EXISTS idx_member_aln ON alignment_member(alignment_id);
CREATE INDEX IF NOT EXISTS idx_label_aln ON label(alignment_id);
"""


def connect(db_path) -> sqlite3.Connection:
    """打开一个带行工厂与外键的 SQLite 连接（每请求一个连接）。"""
    path = str(db_path)
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()
