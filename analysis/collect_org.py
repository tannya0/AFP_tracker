#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按发行机构(orgName)在各理财子间轮转抓取老产品完整历史到 analysis/samples.db。

原理：中国理财网 /product/getProductList 用 orgName=「XX理财有限责任公司」精确查，
列表按新产品在前排序，翻到靠后页可得成立较早、带 subShareCode 的老产品；
用 (prodRegCode, subShareCode) 调 getNetValueLine 拉完整历史，只留 ≥min_hist 期。
银行名由机构全称映射，保证「发行银行」维度横向可比。

用法：
    python3 analysis/collect_org.py --per-bank 15          # 每家银行各抓 15 只
    python3 analysis/collect_org.py --per-bank 15 --rounds 2
"""
import argparse
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from chinawealth_api import ChinaWealthClient

DB = os.path.join(ROOT, "analysis", "samples.db")

# 理财子全称 -> 标准银行名
ORGS = [
    ("招银理财有限责任公司", "招银理财"),
    ("信银理财有限责任公司", "信银理财"),
    ("交银理财有限责任公司", "交银理财"),
    ("兴银理财有限责任公司", "兴银理财"),
    ("工银理财有限责任公司", "工银理财"),
    ("建信理财有限责任公司", "建信理财"),
    ("农银理财有限责任公司", "农银理财"),
    ("中银理财有限责任公司", "中银理财"),
    ("广银理财有限责任公司", "广银理财"),
    ("平安理财有限责任公司", "平安理财"),
    ("光大理财有限责任公司", "光大理财"),
    ("民生理财有限责任公司", "民生理财"),
    ("浦银理财有限责任公司", "浦银理财"),
    ("华夏理财有限责任公司", "华夏理财"),
    ("南银理财有限责任公司", "南银理财"),
    ("宁银理财有限责任公司", "宁银理财"),
    ("苏银理财有限责任公司", "苏银理财"),
    ("青银理财有限责任公司", "青银理财"),
    ("中邮理财有限责任公司", "中邮理财"),
    ("徽银理财有限责任公司", "徽银理财"),
]


def init_db(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS nav(
        code TEXT, date TEXT, nav REAL, cum REAL,
        yield_per_myriad REAL, yield_seven_day REAL,
        PRIMARY KEY(code, date))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS meta(
        code TEXT PRIMARY KEY, name TEXT, src TEXT, reg TEXT, sub TEXT,
        first_date TEXT, last_date TEXT, cnt INTEGER, collected_at TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_nav_code ON nav(code)")
    conn.commit()


def done_regs(conn):
    return {r[0] for r in conn.execute("SELECT reg FROM meta WHERE reg IS NOT NULL AND reg!=''")}


def list_org(client, org):
    """取该机构全部带份额的产品列表（分页）。"""
    d = client.query_json("/product/getProductList", {
        "orgName": org, "prodName": "", "prodRegCode": "",
        "pageNum": 1, "pageSize": 20,
    }, retries=3, retry_wait=5)
    total = (d.get("data") or {}).get("total") or 0
    pages = (d.get("data") or {}).get("pages") or 0
    items = list((d.get("data") or {}).get("list") or [])
    return total, pages, items


def page_org(client, org, p):
    d = client.query_json("/product/getProductList", {
        "orgName": org, "prodName": "", "prodRegCode": "",
        "pageNum": p, "pageSize": 20,
    }, retries=3, retry_wait=5)
    return (d.get("data") or {}).get("list") or []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-bank", type=int, default=15, help="每家银行目标只数")
    ap.add_argument("--min-hist", type=int, default=60, help="最少历史期数")
    ap.add_argument("--max-pages", type=int, default=95, help="每家最多翻页数")
    ap.add_argument("--sleep", type=float, default=1.2)
    ap.add_argument("--banks", default="", help="逗号分隔的银行名，默认全部")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    init_db(conn)
    done = done_regs(conn)
    want = set(args.banks.split(",")) if args.banks else None
    client = ChinaWealthClient()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    grand_ok = 0
    t0 = time.time()

    for org, bank in ORGS:
        if want and bank not in want:
            continue
        got = 0
        tried = 0
        # 从后往前翻页，优先老产品
        try:
            total, pages, first = list_org(client, org)
        except Exception as e:
            print(f"[{bank}] 列表失败: {str(e)[:60]}", flush=True)
            continue
        start = min(pages, args.max_pages)
        print(f"[{bank}] total={total} pages={pages}，从第 {start} 页往前找老产品", flush=True)
        for p in range(start, 0, -1):
            if got >= args.per_bank:
                break
            try:
                lst = first if p == 1 else page_org(client, org, p)
            except Exception:
                continue
            for x in lst:
                if got >= args.per_bank:
                    break
                reg = (x.get("prodRegCode") or "").strip()
                sub = (x.get("subShareCode") or "").strip()
                name = (x.get("prodName") or "").strip()
                if not reg or not sub or reg in done:
                    continue
                tried += 1
                try:
                    hist = client.get_net_value_history(reg, sub)
                except Exception:
                    continue
                if not hist or len(hist) < args.min_hist:
                    continue
                code = sub  # 用份额代码作主键，避免与中行代销码冲突
                rows = [(code, r["date"], r["nav"], r["cum"],
                         r.get("yieldPerMyriad"), r.get("yieldSevenDay")) for r in hist]
                conn.executemany("INSERT OR REPLACE INTO nav VALUES(?,?,?,?,?,?)", rows)
                conn.execute(
                    "INSERT OR REPLACE INTO meta VALUES(?,?,?,?,?,?,?,?,?)",
                    (code, name, "org", reg, sub, hist[0]["date"], hist[-1]["date"],
                     len(hist), now),
                )
                conn.commit()
                done.add(reg)
                got += 1
                grand_ok += 1
                print(f"  [{bank}] {code:12s} {len(hist):4d}期 {hist[0]['date']}~{hist[-1]['date']} {name[:22]}", flush=True)
                time.sleep(args.sleep)
        print(f"[{bank}] 完成 {got}/{args.per_bank}（试 {tried} 只）", flush=True)

    print(f"全部完成：新增 {grand_ok} 只，库内共 "
          f"{conn.execute('select count(*) from meta').fetchone()[0]} 只，"
          f"耗时 {(time.time()-t0)/60:.1f} 分钟", flush=True)


if __name__ == "__main__":
    main()
