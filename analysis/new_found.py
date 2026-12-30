#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每周抓新发现的新入库产品清单（存 samples.db，随缓存保留到下次抓新）。

每日刷新只重建网页、不触碰该表，因此「本周新增」小字会一直显示到
下一次每周抓新；若下周没有发现新品，则清空记录、不再显示。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lag


def init_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS new_found(
        code TEXT PRIMARY KEY, name TEXT, src TEXT, bank TEXT, found_at TEXT)""")
    conn.commit()


def replace(conn, items, found_at=None):
    """用本次抓新的新入库清单覆盖上次记录。items: [(code, name, src, bank), ...]"""
    init_table(conn)
    conn.execute("DELETE FROM new_found")
    now = found_at or lag.cn_now().strftime("%Y-%m-%d %H:%M")
    conn.executemany("INSERT OR REPLACE INTO new_found VALUES(?,?,?,?,?)",
                     [(c, n, s, b, now) for c, n, s, b in items])
    conn.commit()


def load(conn):
    init_table(conn)
    return conn.execute(
        "SELECT code,name,src,bank,found_at FROM new_found ORDER BY found_at,code").fetchall()
