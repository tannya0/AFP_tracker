#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读取 products.json 的 21 支自选产品，补齐入库，并按相近系列扩展抓取中银理财(a)/中行代销(b)。

「相近」= 与 21 支同系列/同策略的产品（见 SERIES_KEYWORDS），
并沿用全链路过滤：排除外币、名称含「封闭」、期限>90天、现金管理类、成立日<2025-01-01，
且 b 类必须经中行快照净值/日期校验，防止 A/B 份额错配。

用法：
    python3 analysis/collect_ref.py              # 补齐21支 + 抓相近系列
    python3 analysis/collect_ref.py --only-ref   # 只补齐21支
    python3 analysis/collect_ref.py --sleep 0.5
"""
import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "analysis"))
from chinawealth_api import ChinaWealthClient
from collect_b import load_catalog, resolve, init_db, done_codes
from fetch_networth import is_foreign_currency, is_too_early, is_excluded_sample, MIN_FIRST_DATE
from onsale import load_onsale_codes
import lowfreq
import miss_cache
import lag

DB = os.path.join(ROOT, "analysis", "samples.db")
REF = os.path.join(ROOT, "products.json")

# 从 21 支自选产品归纳的相近系列关键词（中银自家 + 中行代销）
SERIES_KEYWORDS = (
    "ESG优享固收", "稳富纯债", "稳富中短久期", "打新策略",
    "行业轮动", "稳富优嘉", "招睿增利", "招睿颐养丰润",
    "稳享灵动慧利", "安盈象固收稳利", "青绿共绘",
    "阳光金增利", "时间朋友",
)


def insert(conn, code, name, src, reg, sub, hist, now):
    rows = [(code, r["date"], r["nav"], r["cum"],
             r.get("yieldPerMyriad"), r.get("yieldSevenDay")) for r in hist]
    conn.executemany("INSERT OR REPLACE INTO nav VALUES(?,?,?,?,?,?)", rows)
    conn.execute(
        "INSERT OR REPLACE INTO meta VALUES(?,?,?,?,?,?,?,?,?)",
        (code, name, src, reg, sub, hist[0]["date"], hist[-1]["date"], len(hist), now),
    )
    conn.commit()


def fetch_one(client, conn, it, is_ref, now):
    """抓单只并入库，返回 'ok' / 'skip' / 'fail'。"""
    code, name, src = it[0], it[1], it[2]
    nav, dt, reg = it[3], it[4], it[5]
    if src == "a" and reg:
        try:
            hist = client.get_net_value_history(reg, code)
        except Exception:
            return "fail"
        if not hist:
            miss_cache.mark(conn, code, "no_hist", nav, dt)
            return "fail"
        if is_too_early(hist[0]["date"]):
            miss_cache.mark(conn, code, "too_early", nav, dt)
            return "skip"
        if lowfreq.is_low_freq_hist(hist):
            lowfreq.mark(conn, code, hist[-1]["date"])
            return "lowfreq"
        insert(conn, code, name, "a", reg, code, hist, now)
        miss_cache.clear(conn, [code])
        return "ok"
    # b 类：名称反查 + 净值校验
    hit = resolve(client, code, name, nav, dt)
    if not hit:
        miss_cache.mark(conn, code, "nomatch", nav, dt)
        return "fail"
    r, sub, hist = hit
    if is_too_early(hist[0]["date"]):
        miss_cache.mark(conn, code, "too_early", nav, dt)
        return "skip"
    if lowfreq.is_low_freq_hist(hist):
        lowfreq.mark(conn, code, hist[-1]["date"])
        return "lowfreq"
    insert(conn, code, name, "b", r, sub, hist, now)
    miss_cache.clear(conn, [code])
    return "ok"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only-ref", action="store_true", help="只补齐 products.json 的21支，不做相近扩展")
    ap.add_argument("--limit", type=int, default=0, help="相近扩展最多抓多少只，0=不限")
    ap.add_argument("--sleep", type=float, default=0.5)
    ap.add_argument("--keywords", default="", help="逗号分隔的系列关键词，覆盖默认 SERIES_KEYWORDS")
    ap.add_argument("--boc-only", action="store_true", help="只抓名称含「中银理财」的自家产品")
    args = ap.parse_args()
    kws = tuple(k.strip() for k in args.keywords.split(",") if k.strip()) or SERIES_KEYWORDS

    items = load_catalog()
    onsale = load_onsale_codes()  # 只保留中行 APP 在售清单内的产品
    cat = {it[0]: it for it in items if it[0] in onsale}
    ref_codes = [p["code"] for p in json.load(open(REF, encoding="utf-8"))["products"]]

    conn = sqlite3.connect(DB)
    init_db(conn)
    done = done_codes(conn)
    snaps = {c: (it[3], it[4]) for c, it in cat.items()}

    def skip_set():
        return lowfreq.skipped_codes(conn) | miss_cache.skipped_codes(conn, snapshots=snaps)

    skip_known = skip_set()
    client = ChinaWealthClient()
    now = lag.cn_now().strftime("%Y-%m-%d %H:%M")

    # 1) 补齐 21 支
    ref_todo = [cat[c] for c in ref_codes if c in cat and c not in done and c not in skip_known]
    print(f"21支自选：已在库 {len([c for c in ref_codes if c in done])}，待补 {len(ref_todo)}", flush=True)
    ok = fail = skip = 0
    for i, it in enumerate(ref_todo, 1):
        r = fetch_one(client, conn, it, True, now)
        if r == "ok":
            ok += 1
            print(f"  [补{i}/{len(ref_todo)}] ✓ {it[0]} {it[1][:44]}", flush=True)
        else:
            fail += (r == "fail"); skip += (r in ("skip", "lowfreq"))
            print(f"  [补{i}/{len(ref_todo)}] {r} {it[0]} {it[1][:44]}", flush=True)
        time.sleep(args.sleep)

    if args.only_ref:
        print(f"完成：21支补齐 成功{ok}/失败{fail}/跳过{skip}，库内共 {len(done_codes(conn))} 只", flush=True)
        return

    # 2) 相近系列扩展（a 类优先，再 b 类）
    done = done_codes(conn)
    skip_known = skip_set()
    def eligible(it):
        code, name, src = it[0], it[1], it[2]
        if code in done or code in skip_known or code in ref_codes:
            return False
        if not any(k in name for k in kws):
            return False
        if args.boc_only and "中银理财" not in name:
            return False
        if is_foreign_currency(name, code) or is_excluded_sample(name):
            return False
        if src == "a":
            return bool(it[5])
        return bool(it[3] and it[4] and abs(float(it[3]) - 1.0) >= 1e-6)

    a_todo = [it for it in items if it[2] == "a" and eligible(it)]
    b_todo = [it for it in items if it[2] == "b" and eligible(it)]
    # 按代码数字降序，新品优先
    def _new(it):
        import re
        nums = re.findall(r"\d+", it[0])
        return -int(nums[-1]) if nums else 0
    a_todo.sort(key=_new)
    b_todo.sort(key=_new)
    todo = a_todo + b_todo
    if args.limit > 0:
        todo = todo[:args.limit]
    print(f"相近系列扩展：a类 {len(a_todo)} + b类 {len(b_todo)}，本批 {len(todo)} 只", flush=True)
    ok = fail = skip = 0
    t0 = time.time()
    for i, it in enumerate(todo, 1):
        r = fetch_one(client, conn, it, False, now)
        if r == "ok":
            ok += 1
            if ok % 5 == 0 or i <= 3:
                print(f"  [扩{i}/{len(todo)}] ✓ {it[0]:16s} [{it[2]}] {it[1][:40]}", flush=True)
        else:
            fail += (r == "fail"); skip += (r in ("skip", "lowfreq"))
        time.sleep(args.sleep)
    print(f"完成：扩展成功 {ok} / 失败 {fail} / 跳过(成立日过早或低频) {skip} / 耗时 {(time.time()-t0)/60:.1f} 分钟，"
          f"库内共 {len(done_codes(conn))} 只", flush=True)


if __name__ == "__main__":
    main()
