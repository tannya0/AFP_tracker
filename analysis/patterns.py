#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段性模式检测 + 样本外回测（基于 analysis/samples.db）。

检测三类模式（均用相对自身口径，不卡绝对万份数）：
  1. 发行初期节奏：前10日 / 全期均值（开门红 vs 慢热）
  2. 盘整后突增：连续 K 日低于自身均值×0.5，随后 M 日 > 均值×2
  3. 累计万份破档后加速：累计万份达 50/100/200 前后各 30 日日均收益对比

回测：信号出现后未来 N 个交易日的累计收益，与该产品自身随机 N 日基线对比，
统计「信号后是否系统性更高」。
"""
import argparse
import os
import sqlite3
import statistics as st
from collections import defaultdict

import analyze

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "analysis", "samples.db")


def series(conn, code):
    rows = conn.execute(
        "SELECT date,nav,cum FROM nav WHERE code=? ORDER BY date", (code,)).fetchall()
    rows = analyze.clean_rows(rows)
    cums = [r[2] for r in rows]
    dates = [r[0] for r in rows]
    import datetime as _dt
    g = []
    for i in range(1, len(cums)):
        try:
            gap = (_dt.date.fromisoformat(str(dates[i])[:10])
                   - _dt.date.fromisoformat(str(dates[i - 1])[:10])).days
        except Exception:
            gap = 1
        g.append((cums[i] - cums[i - 1]) * 10000 / max(1, gap))
    return dates[1:], g


def detect(dates, g, base, quiet_k=15, quiet_mult=0.5, burst_m=3, burst_mult=2.0):
    """返回盘整后突增的信号位置列表（索引指向 burst 起始）。"""
    sigs = []
    i = quiet_k
    while i < len(g) - burst_m:
        win = g[i - quiet_k:i]
        if st.mean(win) < base * quiet_mult:
            nxt = st.mean(g[i:i + burst_m])
            if nxt > base * burst_mult and nxt > 0.5:
                sigs.append(i)
                i += quiet_k + burst_m  # 跳过一段避免重复
                continue
        i += 1
    return sigs


def future_ret(g, idx, horizon=20, skip=0):
    """从 idx+skip 起未来 horizon 个交易日的累计万份收益。"""
    seg = g[idx + skip:idx + skip + horizon]
    return sum(seg) if len(seg) >= horizon * 0.8 else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--horizon", type=int, default=20, help="回测持有交易日数")
    ap.add_argument("--top", type=int, default=15, help="打印命中最多的前 N 只")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    # 成立日 + 样本筛选：与画像/网页口径一致
    import sys as _sys
    _sys.path.insert(0, os.path.dirname(ROOT))
    from fetch_networth import is_excluded_sample
    codes = [r[0] for r in conn.execute("SELECT code,name FROM meta WHERE first_date >= '2025-01-01'")
             if not is_excluded_sample(r[1])]
    names = {r[0]: r[1] for r in conn.execute("SELECT code,name FROM meta")}
    if not codes:
        print("样本库为空")
        return

    all_early = []
    all_burst_edges = []   # (信号后收益, 自身基线)
    burst_products = defaultdict(int)
    threshold_stats = defaultdict(list)  # 破档后 vs 破档前 日均收益

    for code in codes:
        dates, g = series(conn, code)
        if len(g) < 40:
            continue
        base = st.mean(g)
        # 1) 发行初期节奏
        early = st.mean(g[:10])
        all_early.append((code, early / base if base else 0))

        # 2) 盘整后突增 + 回测（跳过突增本身 3 日，检验之后是否有延续超额）
        for idx in detect(dates, g, base):
            fr = future_ret(g, idx, args.horizon, skip=3)
            if fr is None:
                continue
            baseline = base * args.horizon
            all_burst_edges.append((fr, baseline))
            burst_products[code] += 1

        # 3) 累计万份破档前后各30日日均
        tot = 0.0
        for i, v in enumerate(g, 1):
            tot += v
            for th in (50, 100, 200):
                if th not in threshold_stats and tot >= th and i + 60 < len(g):
                    before = st.mean(g[max(0, i - 30):i])
                    after = st.mean(g[i:i + 30])
                    threshold_stats[th].append((before, after))

    print(f"=== 样本 {len(codes)} 只，有效 {len(all_early)} 只 ===")
    print("\n[1] 发行初期节奏（前10日/全期均值）")
    ratios = [r for _, r in all_early]
    hot = sum(1 for r in ratios if r >= 1.3)
    cold = sum(1 for r in ratios if r <= 0.7)
    print(f"  开门红(≥1.3x): {hot} 只 ({hot/len(ratios):.0%}) | "
          f"慢热(≤0.7x): {cold} 只 ({cold/len(ratios):.0%}) | "
          f"中位 {st.median(ratios):.2f}x")

    print(f"\n[2] 盘整后突增 + 突增结束后未来 {args.horizon} 交易日回测（已跳过突增3日）")
    if all_burst_edges:
        frs = [x[0] for x in all_burst_edges]
        bas = [x[1] for x in all_burst_edges]
        beat = sum(1 for f, b in all_burst_edges if f > b)
        print(f"  命中 {len(all_burst_edges)} 次 / {sum(1 for v in burst_products.values())} 只产品")
        print(f"  突增后{args.horizon}日累计万份 均值 {st.mean(frs):.1f} vs 自身基线 {st.mean(bas):.1f}")
        print(f"  跑赢自身基线比例 {beat/len(all_burst_edges):.1%}  ← 接近50%说明无延续预测力")
        print("  命中最多产品:")
        for code, n in sorted(burst_products.items(), key=lambda x: -x[1])[:args.top]:
            print(f"    {code:14s} {names.get(code,'')[:24]:24s} {n} 次")

    print("\n[3] 累计万份破档前后各30日日均收益")
    for th in (50, 100, 200):
        vals = threshold_stats[th]
        if not vals:
            continue
        before = st.mean(v[0] for v in vals)
        after = st.mean(v[1] for v in vals)
        up = sum(1 for b, a in vals if a > b)
        print(f"  破{th:3d}: 样本{len(vals):3d}只  破档前 {before:.2f} → 破档后 {after:.2f} "
              f"({after/before if before else 0:.2f}x)  加速占比 {up/len(vals):.0%}")


if __name__ == "__main__":
    main()
