#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""低频披露（周频及以上）产品的采集过滤与跳过缓存。

抓到历史后在入库前判定：最近 6 期净值间隔中位数 >=5 天则不入库，
并记入 low_freq_skip 表，避免下次重复请求中国理财网；缓存 7 天后失效，
若产品恢复日更会自动重新进入候选。
"""
import datetime
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from fetch_networth import is_low_freq_dates

CACHE_DAYS = 7


def init_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS low_freq_skip(
        code TEXT PRIMARY KEY, last_date TEXT, checked_at TEXT)""")
    conn.commit()


def skipped_codes(conn, days=CACHE_DAYS):
    """返回缓存期内已确认低频、本次不必再抓的产品代码。"""
    init_table(conn)
    cutoff = (datetime.datetime.now(datetime.timezone.utc)
              - datetime.timedelta(days=days)).strftime("%Y-%m-%d %H:%M")
    return {r[0] for r in conn.execute(
        "SELECT code FROM low_freq_skip WHERE checked_at >= ?", (cutoff,))}


def is_low_freq_hist(hist):
    return is_low_freq_dates([r["date"] for r in hist])


def mark(conn, code, last_date=""):
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")
    conn.execute("INSERT OR REPLACE INTO low_freq_skip VALUES(?,?,?)",
                 (code, last_date or "", now))
    conn.commit()
