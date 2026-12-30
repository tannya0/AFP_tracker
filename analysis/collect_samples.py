#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线批量抓取产品完整历史到 analysis/samples.db（断点续传，不碰线上 data/）。

样本来源：index.html 内嵌产品库（catalog-data），其中中银理财(a)自带登记编码，
可直接按 (reg, code) 拉全历史；代销(b)需名称解析映射，见 --with-b。

用法：
    python3 analysis/collect_samples.py --limit 300          # 抓前 300 只(a类)
    python3 analysis/collect_samples.py --limit 0            # 抓全部(a类)
    python3 analysis/collect_samples.py --resume             # 断点续传剩余
"""
import argparse
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from chinawealth_api import ChinaWealthClient
sys.path.insert(0, ROOT)
from fetch_networth import is_foreign_currency, is_too_early, MIN_FIRST_DATE, is_excluded_sample
sys.path.insert(0, os.path.join(ROOT, "analysis"))
from onsale import load_onsale_codes
import lag
import lowfreq
import miss_cache

DB = os.path.join(ROOT, "analysis", "samples.db")


def load_catalog():
    h = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    m = re.search(r'id="catalog-data">(.*?)</script>', h, re.S)
    return json.loads(m.group(1))["items"]


def init_db(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS nav(
        code TEXT, date TEXT, nav REAL, cum REAL,
        yield_per_myriad REAL, yield_seven_day REAL,
        PRIMARY KEY(code, date))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS meta(
        code TEXT PRIMARY KEY, name TEXT, src TEXT, reg TEXT, sub TEXT,
        first_date TEXT, last_date TEXT, cnt INTEGER, collected_at TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_nav_code ON nav(code)")
    lowfreq.init_table(conn)
    miss_cache.init_table(conn)
    conn.commit()


def done_codes(conn):
    return {r[0] for r in conn.execute("SELECT code FROM meta")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=300, help="本次最多抓多少只新样本，0=不限")
    ap.add_argument("--src", choices=["a", "all"], default="a", help="a=仅中银理财自带码，all=含代销")
    ap.add_argument("--sleep", type=float, default=1.5, help="每只间隔秒数（限流控制）")
    ap.add_argument("--retry", action="store_true", help="失败也记录，便于统计")
    ap.add_argument("--keyword", default="", help="名称含该关键词的产品优先抓取；加 --only-keyword 则只抓这些")
    ap.add_argument("--only-keyword", action="store_true", help="配合 --keyword，只抓含关键词的产品")
    args = ap.parse_args()

    items = load_catalog()
    onsale = load_onsale_codes()  # 只保留中行 APP 在售清单内的产品
    # a 类自带登记编码，直接可拉；b 类 reg 为空，跳过（除非 --with-b 另做映射）
    def ok(it):
        return (it[5] and it[0] in onsale
                and not is_foreign_currency(it[1], it[0])
                and not is_excluded_sample(it[1])
                and (not it[3] or abs(float(it[3]) - 1.0) >= 1e-6))  # 排除现金管理类(nav=1.0)
    targets = [it for it in items if it[2] == "a" and ok(it)]
    if args.src == "all":
        targets += [it for it in items if it[2] == "b" and ok(it)]

    conn = sqlite3.connect(DB)
    init_db(conn)
    done = done_codes(conn)
    snaps = {it[0]: (it[3], it[4]) for it in targets}
    skip_known = lowfreq.skipped_codes(conn) | miss_cache.skipped_codes(conn, snapshots=snaps)
    todo = [it for it in targets if it[0] not in done and it[0] not in skip_known]
    if args.keyword:
        kw = args.keyword.strip()
        if args.only_keyword:
            todo = [it for it in todo if kw in it[1]]
        else:
            todo.sort(key=lambda it: 0 if kw in it[1] else 1)
    if args.limit > 0:
        todo = todo[:args.limit]
    print(f"候选 {len(targets)} 只，已抓 {len(done)} 只，本批待抓 {len(todo)} 只", flush=True)
    if not todo:
        return

    client = ChinaWealthClient()
    ok = fail = skip = lowfreq_skip = 0
    t_start = time.time()
    now = lag.cn_now().strftime("%Y-%m-%d %H:%M")
    for i, it in enumerate(todo, 1):
        code, name, src, nav, date, reg = it[0], it[1], it[2], it[3], it[4], it[5]
        sub = code  # 中银理财份额代码即产品代码
        t0 = time.time()
        try:
            hist = client.get_net_value_history(reg, sub)
            if not hist:
                miss_cache.mark(conn, code, "no_hist", nav, date)
                fail += 1
                print(f"  [{i}/{len(todo)}] {code} 无历史", flush=True)
                continue
            if is_too_early(hist[0]["date"]):
                miss_cache.mark(conn, code, "too_early", nav, date)
                skip += 1
                print(f"  [{i}/{len(todo)}] {code} 成立日 {hist[0]['date']} 早于 {MIN_FIRST_DATE}，跳过", flush=True)
                continue
            if lowfreq.is_low_freq_hist(hist):
                lowfreq.mark(conn, code, hist[-1]["date"])
                lowfreq_skip += 1
                print(f"  [{i}/{len(todo)}] {code} 周频/低频披露，跳过入库", flush=True)
                continue
            rows = [(code, r["date"], r["nav"], r["cum"],
                     r.get("yieldPerMyriad"), r.get("yieldSevenDay")) for r in hist]
            conn.executemany("INSERT OR REPLACE INTO nav VALUES(?,?,?,?,?,?)", rows)
            conn.execute(
                "INSERT OR REPLACE INTO meta VALUES(?,?,?,?,?,?,?,?,?)",
                (code, name, src, reg, sub, hist[0]["date"], hist[-1]["date"],
                 len(hist), now),
            )
            conn.commit()
            miss_cache.clear(conn, [code])
            ok += 1
            if ok % 10 == 0 or i <= 3:
                print(f"  [{i}/{len(todo)}] {code:14s} {len(hist):4d}期 "
                      f"{hist[0]['date']}~{hist[-1]['date']} {time.time()-t0:.1f}s", flush=True)
        except Exception as e:
            fail += 1
            print(f"  [{i}/{len(todo)}] {code} 失败: {str(e)[:80]}", flush=True)
        time.sleep(args.sleep)
    print(f"完成：成功 {ok} / 失败 {fail} / 成立日过早跳过 {skip} / 低频披露跳过 {lowfreq_skip} / "
          f"耗时 {(time.time()-t_start)/60:.1f} 分钟，库内共 {len(done_codes(conn))} 只", flush=True)


if __name__ == "__main__":
    main()
