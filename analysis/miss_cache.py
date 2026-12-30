#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""已核验未命中产品的 7 天缓存。

每周抓新时，对已实际请求过中国理财网但确认「未匹配/校验不过、无历史、
成立日过早」的候选记录 7 天免重查；新品（未缓存代码）照常抓取，
7 天后自动重试旧候选。若中行官网快照的净值/日期发生变化，缓存立即失效，
以便新披露的份额能被重新匹配。

仅缓存明确的核验未命中，不缓存网络/接口异常，避免临时故障把候选锁死 7 天。
所有时间按北京时间（UTC+8）记录。
"""
import datetime as dt
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lag

CACHE_DAYS = 7


def init_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS verify_miss(
        code TEXT PRIMARY KEY, reason TEXT, nav REAL, date TEXT, checked_at TEXT)""")
    conn.commit()


def _snap(nav, date):
    try:
        v = float(nav) if nav is not None and str(nav).strip() else None
    except Exception:
        v = None
    d = str(date)[:10] if date else ""
    return v, d


def skipped_codes(conn, days=CACHE_DAYS, snapshots=None):
    """返回 7 天内已核验未命中的代码集合。

    snapshots: {code: (nav, date)} 中行官网快照；若快照值较缓存时变化，
    说明校验基准已更新，该候选不跳过。
    """
    init_table(conn)
    cutoff = (lag.cn_now().replace(tzinfo=None)
              - dt.timedelta(days=days)).strftime("%Y-%m-%d %H:%M")
    out = set()
    for code, nav, date, checked_at in conn.execute(
        "SELECT code, nav, date, checked_at FROM verify_miss WHERE checked_at >= ?", (cutoff,)):
        if snapshots and code in snapshots and _snap(nav, date) != _snap(*snapshots[code]):
            continue
        out.add(code)
    return out


def mark(conn, code, reason="", nav=None, date=None):
    """记录一次明确的核验未命中。"""
    init_table(conn)
    v, d = _snap(nav, date)
    now = lag.cn_now().strftime("%Y-%m-%d %H:%M")
    conn.execute("INSERT OR REPLACE INTO verify_miss VALUES(?,?,?,?,?)",
                 (code, reason or "", v, d, now))
    conn.commit()


def clear(conn, codes=None):
    """入库成功后清除对应未命中记录。"""
    init_table(conn)
    if codes:
        conn.executemany("DELETE FROM verify_miss WHERE code=?", [(c,) for c in codes])
    else:
        conn.execute("DELETE FROM verify_miss")
    conn.commit()
