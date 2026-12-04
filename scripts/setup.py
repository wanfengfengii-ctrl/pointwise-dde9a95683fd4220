#!/usr/bin/env python3
"""本机准备命令：创建 data 目录、初始化默认 SQLite 库并自检标准库依赖。

本工程只使用 Python 3.9+ 标准库，无需 pip 安装第三方包。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "app"))

import db  # noqa: E402


def main() -> int:
    print(f"[setup] Python {sys.version.split()[0]} on {sys.platform}")
    print(f"[setup] sqlite3 module / SQLite engine {sqlite3.sqlite_version}")
    db.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = db.connect(db.DEFAULT_DB_PATH)
    try:
        db.init_db(conn)
        tables = [
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
        ]
    finally:
        conn.close()
    print(f"[setup] 数据目录: {db.DATA_DIR}")
    print(f"[setup] 默认数据库已就绪: {db.DEFAULT_DB_PATH}")
    print(f"[setup] 数据表({len(tables)}): {', '.join(tables)}")
    print("[setup] 完成：无需第三方依赖，可运行 start / verify / demo。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
