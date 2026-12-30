#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每周一次抓取新的合规理财产品（a 类 + 指定 9 家他行代销 b 类）。

口径与既有样本完全一致：
  - a/b 都必须在中行 APP 在售白名单内（先刷新白名单）；
  - 排除外币、成立日早于 2025-01-01、封闭、期限>90天、现金管理类、
    对公/机构专属、低频披露产品；
  - b 类只考虑交银、信银、招银、浦银、光大、兴银、汇华、中邮、建信 9 家；
  - 已有样本自动跳过（断点续传），已核验未命中与低频候选走 7 天缓存，
    新品照常抓、7 天后自动重试旧候选，最后重建网页。

用法：python3 analysis/weekly_new.py
"""
import os
import sqlite3
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import refresh_daily
import new_found

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BANKS = "交银理财,信银理财,招银理财,浦银理财,光大理财,兴银理财,汇华理财,中邮理财,建信理财"


def meta_codes(conn):
    return {r[0] for r in conn.execute("SELECT code FROM meta")}


def run(args):
    print("\n>>> " + " ".join(args), flush=True)
    r = subprocess.run([sys.executable] + args, cwd=ROOT)
    if r.returncode != 0:
        raise SystemExit(f"步骤失败（退出码 {r.returncode}）: {' '.join(args)}")


def ensure_db():
    """缓存丢失时从已提交的 catalog.html 兜底恢复样本库，避免空库重抓全量历史。"""
    db = refresh_daily.DB
    count = 0
    if os.path.exists(db):
        try:
            conn = sqlite3.connect(db)
            count = conn.execute("SELECT count(*) FROM meta").fetchone()[0]
            conn.close()
        except Exception:
            count = 0
    if count < 100:
        print(f"样本库缺失或过小（{count} 只），从已提交网页兜底恢复...", flush=True)
        if not refresh_daily.rebuild_db_from_html():
            print("警告：兜底恢复失败，将从空库开始采集", flush=True)


def record_new(before):
    """把本次新入库产品写入 new_found 表，供网页在表格上方以小字展示。"""
    from analyze import detect_bank
    conn = sqlite3.connect(refresh_daily.DB)
    new_found.init_table(conn)
    fresh = sorted(meta_codes(conn) - before)
    items = []
    for code in fresh:
        row = conn.execute("SELECT name,src FROM meta WHERE code=?", (code,)).fetchone()
        if row:
            items.append((code, row[0], row[1], detect_bank(row[0])))
    new_found.replace(conn, items)
    conn.close()
    print(f"本次每周抓新发现 {len(items)} 只新理财："
          + ("、".join(f"{n}（{c}）" for c, n, s, b in items[:10]) or "无"), flush=True)
    return items


def main():
    print("=== 每周新样本采集开始 ===", flush=True)
    ensure_db()
    conn = sqlite3.connect(refresh_daily.DB)
    before = meta_codes(conn)
    conn.close()
    # 1) 刷新中行 APP 在售白名单
    run(["-c", "import sys;sys.path.insert(0,'analysis');from onsale import refresh_onsale;"
                "print('在售白名单:', refresh_onsale(), '只')"])
    # 2) a 类：中银理财自家且中行可买
    run(["analysis/collect_samples.py", "--limit", "0", "--sleep", "0.8"])
    # 3) b 类：指定 9 家他行且中行可买
    run(["analysis/collect_b.py", "--limit", "0", "--banks", BANKS, "--sleep", "0.8"])
    # 4) 21 支自选补齐（不做无银行限制的相近扩展）
    run(["analysis/collect_ref.py", "--only-ref", "--sleep", "0.8"])
    # 5) 记录本周新发现并重建展示网页（新样本在采集时已拉全历史；已有样本历史刷新由每日两次任务负责）
    record_new(before)
    run(["analysis/build_web.py"])
    print("=== 每周新样本采集完成 ===", flush=True)


if __name__ == "__main__":
    main()
