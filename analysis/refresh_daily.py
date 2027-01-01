#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日两次增量刷新 samples.db 中已有样本的净值历史，并重建展示网页。

只更新库内已有产品（不发现新品），新品由 weekly_new.py 每周抓取一次。
中国理财网接口只提供「自成立以来全历史」，因此逐只拉取后仅把新增/变动的
净值行写入 nav 表（INSERT OR REPLACE），同时刷新 meta 的更新日期与期数。
每线程独立握手客户端并发拉取，避免单线程耗时过长。

用法：
    python3 analysis/refresh_daily.py                 # 全量刷新
    python3 analysis/refresh_daily.py --workers 6     # 调整并发数
"""
import argparse
import datetime as dt
import concurrent.futures
import json
import os
import re
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "analysis"))
from chinawealth_api import ChinaWealthClient
from fetch_networth import is_too_early, parse_daixiao_pages, merge_daixiao
import lowfreq
import lag
import suspect_map

DB = os.path.join(ROOT, "analysis", "samples.db")
CATALOG_HTML = os.path.join(ROOT, "catalog.html")
LAG_FILE = os.path.join(ROOT, "analysis", "lag_tags.json")

_local = threading.local()


def get_client():
    """每个线程持有独立会话，避免 503 重建握手时相互干扰。"""
    c = getattr(_local, "client", None)
    if c is None:
        c = ChinaWealthClient()
        _local.client = c
    return c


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
    suspect_map.init_table(conn)
    lag.init_state_table(conn)
    lag.seed_from_tags(conn, LAG_FILE)
    conn.commit()


def rebuild_db_from_html():
    """缓存丢失时的兜底：从已提交的 catalog.html 内嵌数据重建样本库。"""
    if not os.path.exists(CATALOG_HTML):
        return False
    h = open(CATALOG_HTML, encoding="utf-8").read()
    m = re.search(r'<script id="payload" type="application/json">(.*?)</script>', h, re.S)
    if not m:
        return False
    payload = json.loads(m.group(1))
    conn = sqlite3.connect(DB)
    init_db(conn)
    now = lag.cn_now().strftime("%Y-%m-%d %H:%M")
    for d in payload.get("data", []):
        code = d["code"]
        dates, vals = d.get("t") or [], d.get("v") or []
        full = ["20" + x if x and len(x) == 8 else x for x in dates]
        rows = [(code, dt, v, v, None, None) for dt, v in zip(full, vals) if dt]
        if not rows:
            continue
        conn.executemany("INSERT OR REPLACE INTO nav VALUES(?,?,?,?,?,?)", rows)
        conn.execute(
            "INSERT OR REPLACE INTO meta VALUES(?,?,?,?,?,?,?,?,?)",
            (code, d["name"], d["src"], "", "", full[0], full[-1], len(rows), now),
        )
    conn.commit()
    conn.close()
    print(f"  [兜底] 已从 catalog.html 重建样本库：{len(payload.get('data', []))} 只", flush=True)
    return True


def fetch_one(item, sleep):
    """线程内拉取单只产品完整历史，返回 (code, hist, resolved, err)。"""
    code, name, src, reg, sub, first, last, cnt = item
    client = get_client()
    resolved = False
    try:
        if reg:
            hist = client.get_net_value_history(reg, sub)
            if not hist:
                import collect_b
                hit = collect_b.resolve(client, code, name, None, None)
                if hit:
                    reg, sub, hist = hit
                    resolved = True
        else:
            import collect_b
            hit = collect_b.resolve(client, code, name, None, None)
            if not hit:
                return code, None, False, "映射失败"
            reg, sub, hist = hit
            resolved = True
        if not hist:
            return code, None, resolved, "无历史"
        if is_too_early(hist[0]["date"]):
            return code, None, resolved, "成立日过早"
        return code, (reg, sub, hist), resolved, None
    except Exception as e:
        return code, None, resolved, str(e)[:70]
    finally:
        if sleep > 0:
            time.sleep(sleep)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sleep", type=float, default=0.2, help="每只线程内间隔秒数")
    ap.add_argument("--workers", type=int, default=6, help="并发线程数")
    ap.add_argument("--limit", type=int, default=0, help="本次最多刷新多少只，0=不限")
    args = ap.parse_args()

    if not os.path.exists(DB):
        if not rebuild_db_from_html():
            print("样本库不存在且无法从 catalog.html 重建，请先运行 collect_samples.py", flush=True)
            return

    conn = sqlite3.connect(DB)
    init_db(conn)
    targets = conn.execute(
        "SELECT code,name,src,reg,sub,first_date,last_date,cnt FROM meta ORDER BY code"
    ).fetchall()
    skip_codes = lowfreq.skipped_codes(conn)
    print("扫描中行官网当日快照（覆盖更早披露的净值）...", flush=True)
    b_results, _ = parse_daixiao_pages({t[0] for t in targets})
    print(f"  快照命中 {len(b_results)} 只", flush=True)
    newly = suspect_map.quarantine(conn, b_results)
    if newly:
        print(f"  自动隔离中国理财网份额错配产品 {len(newly)} 只：{', '.join(newly)}", flush=True)

    suspect = suspect_map.codes(conn) & {t[0] for t in targets if t[0] not in skip_codes}
    todo = [t for t in targets if t[0] not in skip_codes and t[0] not in suspect]
    if args.limit > 0:
        todo = todo[:args.limit]
    print(f"=== 每日历史刷新：库内 {len(targets)} 只，本次拉取 {len(todo)} 只，"
          f"份额错配隔离 {len(suspect)} 只，并发 {args.workers} ===", flush=True)

    existing = {}
    for code, date in conn.execute("SELECT code,date FROM nav"):
        existing.setdefault(code, set()).add(date)

    # 份额错配隔离产品：只累积中行官网每日快照的真实净值，不拉源C 全历史
    for code in sorted(suspect):
        recs = (b_results.get(code) or ([], ""))[0]
        if not recs:
            continue
        rows = [(code, r["date"], r["nav"], r["cum"], None, None) for r in recs]
        conn.executemany("INSERT OR REPLACE INTO nav VALUES(?,?,?,?,?,?)", rows)
        dates = [r[1] for r in rows]
        conn.execute(
            "UPDATE meta SET first_date=?, last_date=?, cnt=(SELECT count(*) FROM nav WHERE code=?) WHERE code=?",
            (min(dates), max(dates), code, code),
        )
        conn.commit()

    now = lag.cn_now().strftime("%Y-%m-%d %H:%M")
    ok = fail = lowfreq_skip = unchanged = new_rows = resolved = 0
    t0 = time.time()

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_one, it, args.sleep): it for it in todo}
        for i, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            code, data, res, err = fut.result()
            resolved += int(res)
            item = futs[fut]
            if data is None:
                fail += 1
                if err:
                    print(f"  [{i}/{len(todo)}] × {code:14s} {err}", flush=True)
                continue
            reg, sub, hist = data
            b_recs = (b_results.get(code) or ([], ""))[0]
            if b_recs:
                hist = merge_daixiao(hist, b_recs)
            if lowfreq.is_low_freq_hist(hist):
                lowfreq.mark(conn, code, hist[-1]["date"])
                lowfreq_skip += 1
                continue
            rows = [(code, r["date"], r["nav"], r["cum"],
                     r.get("yieldPerMyriad"), r.get("yieldSevenDay")) for r in hist]
            known = existing.get(code, set())
            added = [r for r in rows if r[1] not in known]
            conn.executemany("INSERT OR REPLACE INTO nav VALUES(?,?,?,?,?,?)", rows)
            conn.execute(
                "INSERT OR REPLACE INTO meta VALUES(?,?,?,?,?,?,?,?,?)",
                (code, item[1], item[2], reg, sub, hist[0]["date"], hist[-1]["date"], len(hist), now),
            )
            conn.commit()
            existing[code] = {r[1] for r in rows}
            new_rows += len(added)
            if added:
                ok += 1
                print(f"  [{i}/{len(todo)}] ↑ {code:14s} +{len(added)}期 → {hist[-1]['date']}", flush=True)
            else:
                unchanged += 1

    newest = conn.execute("SELECT max(date) FROM nav").fetchone()[0]
    lag_pairs = conn.execute("SELECT code,last_date FROM meta").fetchall()
    # 仅在晚间批次（北京时间 >=18:00）更新 T+N 标签；连续 3 次相同即锁定，锁定后不重算
    if lag.is_evening():
        state, locked = lag.update_state(conn, lag_pairs, lag.cn_today().isoformat())
        lag.export_json(conn, LAG_FILE)
        from collections import Counter
        print("T+N 披露时效标签已更新：" + str(dict(Counter(v["tier"] for v in state.values())))
              + f"，已锁定 {locked} 只", flush=True)
    conn.close()
    print(f"完成：更新 {ok} 只 / 新增 {new_rows} 期 / 无变化 {unchanged} / 低频跳过 {lowfreq_skip} "
          f"/ 失败 {fail} / 重解析 {resolved} / 耗时 {(time.time()-t0)/60:.1f} 分钟，"
          f"全库最新披露日 {newest}", flush=True)

    # 重建 catalog.html 与 daily.html（避免子进程参数被 build_web 的 argparse 误读）
    import build_web
    argv = sys.argv
    sys.argv = [argv[0]]
    try:
        build_web.main()
    finally:
        sys.argv = argv


if __name__ == "__main__":
    main()
