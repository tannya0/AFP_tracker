#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""类别画像 + 阶段性模式特征提取（基于 analysis/samples.db）。

分类维度：策略类型 / 持有期 / 发行时间（成立年份·季度）
特征：万份收益、日波动、最大回撤、发行节奏、累计万份各档天数、盘整后突增

用法：
    python3 analysis/analyze.py                 # 输出类别画像摘要
    python3 analysis/analyze.py --mode patterns # 输出阶段性模式检测
"""
import argparse
import json
import os
import re
import sqlite3
import statistics as st
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "analysis", "samples.db")


def classify(name, first_date):
    """从名称与首日日期提取分类标签。"""
    tags = []
    if "美元" in name or "外币" in name:
        tags.append("美元/外币")
    if "ESG" in name or "绿色" in name:
        tags.append("ESG/绿色")
    if "打新" in name:
        tags.append("打新")
    if "固收增强" in name:
        tags.append("固收增强")
    if "中短久期" in name or "短久期" in name:
        tags.append("中短久期")
    if "纯债" in name:
        tags.append("纯债")
    if "现金" in name or "日开" in name or "活期" in name:
        tags.append("现金/日开")
    if "指数" in name or "结构性" in name:
        tags.append("指数/结构")
    strategy = "/".join(tags) if tags else "常规固收"

    m = re.search(r"(\d+)\s*天", name)
    if m:
        hold = m.group(1) + "天"
    else:
        m = re.search(r"(\d+)\s*个?月", name)
        hold = m.group(1) + "个月" if m else ("1个月" if "月" in name else
               (re.search(r"(\d+)\s*年", name).group(1) + "年" if re.search(r"(\d+)\s*年", name) else "日开/不定"))

    year = (first_date or "")[:4] or "?"
    q = ((int((first_date or "0000-01")[5:7]) - 1) // 3 + 1) if first_date and first_date[5:7].isdigit() else "?"
    return {"strategy": strategy, "hold": hold, "year": year, "quarter": f"{year}Q{q}"}


def features(rows):
    """rows: [(date, nav, cum, ypm, y7d), ...] 按日期升序。"""
    navs = [r[1] for r in rows]
    dates = [r[0] for r in rows]
    if len(navs) < 5:
        return None
    # 日万份收益用累计净值(cum)差×10000：已复权，消除分红除息造成的单位净值假跌
    # 官方 yield_per_myriad 字段覆盖极低(仅约1%)，不作主口径
    cums = [r[2] for r in rows]
    g = [(cums[i] - cums[i - 1]) * 10000 for i in range(1, len(cums))]
    if not g:
        return None
    avg = st.mean(g)
    sd = st.pstdev(g)
    early = st.mean(g[:10]) if len(g) >= 10 else avg
    # 累计万份达到 50/100/200 所需交易日数
    tot = 0.0
    hit = {}
    for i, v in enumerate(g, 1):
        tot += v
        for th in (50, 100, 200):
            if th not in hit and tot >= th:
                hit[th] = i
    # 最大回撤（按复权累计净值 cum 峰值）
    peak = cums[0]
    mdd = 0.0
    for v in cums:
        peak = max(peak, v)
        mdd = min(mdd, (v - peak) / peak)
    return {
        "count": len(navs), "first": dates[0], "last": dates[-1],
        "avg_wanfen": avg, "sd": sd, "max_dd": mdd,
        "min_day": min(g), "max_day": max(g),
        "early_ratio": early / avg if avg else 0,
        "days_to_50": hit.get(50), "days_to_100": hit.get(100), "days_to_200": hit.get(200),
    }


def load_products(conn):
    out = []
    for code, name, src, reg, first, last, cnt in conn.execute(
        "SELECT code,name,src,reg,first_date,last_date,cnt FROM meta"):
        rows = conn.execute(
            "SELECT date,nav,cum,yield_per_myriad,yield_seven_day FROM nav WHERE code=? ORDER BY date",
            (code,)).fetchall()
        f = features(rows)
        if not f:
            continue
        f.update({"code": code, "name": name, "src": src, **classify(name, first)})
        out.append(f)
    return out


def cmd_profile(prods, dim):
    groups = defaultdict(list)
    for p in prods:
        key = p[dim] if isinstance(p[dim], str) else "?"
        groups[key].append(p)
    print(f"=== 按【{dim}】分类画像（共 {len(prods)} 只 / {len(groups)} 类）===")
    hdr = f"{'类别':22s} {'只数':>4s} {'均万份':>7s} {'日波动':>7s} {'最大回撤':>9s} {'前10/全期':>10s} {'破100中位天':>11s}"
    print(hdr)
    for key, items in sorted(groups.items(), key=lambda x: -len(x[1])):
        avg = st.mean(p["avg_wanfen"] for p in items)
        sd = st.mean(p["sd"] for p in items)
        mdd = st.mean(p["max_dd"] for p in items)
        er = st.median(p["early_ratio"] for p in items)
        d100 = [p["days_to_100"] for p in items if p["days_to_100"]]
        d100m = int(st.median(d100)) if d100 else "-"
        print(f"{key:22s} {len(items):4d} {avg:7.2f} {sd:7.2f} {mdd*100:8.2f}% {er:9.2f}x {str(d100m):>11s}")


def cmd_strategy_hold(prods):
    """策略 × 持有期 交叉画像（只数≥2 的类别）。"""
    groups = defaultdict(list)
    for p in prods:
        groups[(p["strategy"], p["hold"])].append(p)
    print(f"=== 按【策略 × 持有期】交叉画像（只数≥2，共 {len(prods)} 只）===")
    print(f"{'策略/持有期':34s} {'只数':>4s} {'均万份':>7s} {'日波动':>7s} {'最大回撤':>9s} {'前10/全期':>10s}")
    for key, items in sorted(groups.items(), key=lambda x: -len(x[1])):
        if len(items) < 2:
            continue
        avg = st.mean(p["avg_wanfen"] for p in items)
        sd = st.mean(p["sd"] for p in items)
        mdd = st.mean(p["max_dd"] for p in items)
        er = st.median(p["early_ratio"] for p in items)
        print(f"{'/'.join(key):34s} {len(items):4d} {avg:7.2f} {sd:7.2f} {mdd*100:8.2f}% {er:9.2f}x")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dim", default="strategy", choices=["strategy", "hold", "year", "quarter"])
    ap.add_argument("--mode", default="profile", choices=["profile", "cross"])
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    prods = load_products(conn)
    if not prods:
        print("样本库为空，先运行 collect_samples.py")
        return
    if args.mode == "cross":
        cmd_strategy_hold(prods)
    else:
        cmd_profile(prods, args.dim)


if __name__ == "__main__":
    main()
