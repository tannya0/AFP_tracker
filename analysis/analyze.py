#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""类别画像 + 阶段性模式特征提取（基于 analysis/samples.db）。

分类维度：策略类型 / 持有期 / 发行时间（成立年份·季度） / 发行银行
特征：万份收益、日波动、最大回撤、发行节奏、累计万份各档天数、盘整后突增

用法：
    python3 analysis/analyze.py                 # 输出类别画像摘要
    python3 analysis/analyze.py --mode patterns # 输出阶段性模式检测
"""
import argparse
import json
import os
import re
import sys
import sqlite3
import statistics as st
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from fetch_networth import is_foreign_currency, is_too_early, MIN_FIRST_DATE, is_excluded_sample, is_low_freq_dates
DB = os.path.join(ROOT, "analysis", "samples.db")
# 单日万份收益「异常段」参考阈值：真实高收益也可能超过它（打新/季末冲量等），
# 因此不单凭一段超过 20 就判错，必须结合结构性断层判断（见 is_structural_break）。
MAX_DAY_WANFEN = 20.0
# 极端断层阈值：单日 >100 万份（≈单日 1%）在固收类样本中不可能真实出现
EXTREME_DAY_WANFEN = 100.0


def is_structural_break(g, threshold=MAX_DAY_WANFEN, extreme=EXTREME_DAY_WANFEN):
    """判断日万份收益序列是否存在「结构性断层」（份额错配/脏数据），而非孤立真实高收益。

    错配的典型形态是两条不同产品的历史被拼接：多段大幅跳变、极端跳变、
    或一次暴涨后紧接着反向大幅回落；真实高收益通常是孤立单段，前后回归正常。
    """
    if not g:
        return False
    if any(abs(v) > extreme for v in g):
        return True
    if sum(1 for v in g if abs(v) > threshold) >= 2:
        return True
    for i, v in enumerate(g):
        if abs(v) > threshold:
            for j in (i - 1, i + 1):
                if 0 <= j < len(g) and v * g[j] < 0 and abs(g[j]) > threshold / 2:
                    return True
    return False


def abnormal_indices(g, threshold=MAX_DAY_WANFEN):
    """返回需要剔除的异常段下标；仅当整段序列存在结构性断层时才剔除 >threshold 的段。"""
    if not is_structural_break(g, threshold=threshold):
        return set()
    return {i for i, v in enumerate(g) if abs(v) > threshold}


# 发行银行识别：按特异性从高到低匹配，统一到理财子/银行标准名
BANK_RULES = [
    ("中银理财", "中银理财"), ("中国银行", "中银理财"), ("中银", "中银理财"),
    ("工银理财", "工银理财"), ("工商银行", "工银理财"), ("工银", "工银理财"),
    ("建信理财", "建信理财"), ("建设银行", "建信理财"), ("建信", "建信理财"),
    ("农银理财", "农银理财"), ("农业银行", "农银理财"), ("农银", "农银理财"),
    ("交银理财", "交银理财"), ("交通银行", "交银理财"), ("交银", "交银理财"),
    ("招银理财", "招银理财"), ("招商银行", "招银理财"), ("招银", "招银理财"),
    ("兴银理财", "兴银理财"), ("兴业银行", "兴银理财"), ("兴银", "兴银理财"),
    ("信银理财", "信银理财"), ("中信银行", "信银理财"), ("信银", "信银理财"),
    ("光大理财", "光大理财"), ("光大银行", "光大理财"), ("光大", "光大理财"),
    ("平安理财", "平安理财"), ("平安银行", "平安理财"), ("平安", "平安理财"),
    ("民生理财", "民生理财"), ("民生银行", "民生理财"), ("民生", "民生理财"),
    ("浦银理财", "浦银理财"), ("浦发银行", "浦银理财"), ("浦银", "浦银理财"),
    ("华夏理财", "华夏理财"), ("华夏银行", "华夏理财"), ("华夏", "华夏理财"),
    ("广银理财", "广银理财"), ("广发银行", "广银理财"), ("广银", "广银理财"),
    ("南银理财", "南银理财"), ("南京银行", "南银理财"), ("南银", "南银理财"),
    ("宁银理财", "宁银理财"), ("宁波银行", "宁银理财"), ("宁银", "宁银理财"),
    ("苏银理财", "苏银理财"), ("江苏银行", "苏银理财"), ("苏银", "苏银理财"),
    ("青银理财", "青银理财"), ("青岛银行", "青银理财"), ("青银", "青银理财"),
    ("徽银理财", "徽银理财"), ("徽商银行", "徽银理财"), ("徽银", "徽银理财"),
    ("恒丰理财", "恒丰理财"), ("恒丰银行", "恒丰理财"), ("恒丰", "恒丰理财"),
    ("浙银理财", "浙商银行"), ("浙商银行", "浙商银行"),
    ("中邮理财", "中邮理财"), ("邮储银行", "中邮理财"), ("中邮", "中邮理财"),
    ("北银理财", "北银理财"), ("北京银行", "北银理财"),
    ("上银理财", "上银理财"), ("上海银行", "上银理财"),
    ("渤海理财", "渤海银行"), ("渤海银行", "渤海银行"),
    ("汇华理财", "汇华理财"), ("汇华", "汇华理财"),
    ("阳光金", "光大理财"), ("邮银财富", "中邮理财"),
    # 浦银理财中行代销系列（名称不带「浦银」字样）
    ("月月鑫", "浦银理财"), ("周周鑫", "浦银理财"), ("天添鑫", "浦银理财"),
    ("双周鑫", "浦银理财"), ("天添利", "浦银理财"), ("天添盈", "浦银理财"),
]


def detect_bank(name):
    for kw, bank in BANK_RULES:
        if kw in name:
            return bank
    return "未标注"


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
    return {"strategy": strategy, "hold": hold, "year": year, "quarter": f"{year}Q{q}",
            "bank": detect_bank(name)}


def clean_rows(rows):
    """剔除接口偶发的孤立脏点：首条与后续记录间隔 >60 天且累计净值跳变 >0.05，
    说明首条为错误起点（如民生理财 2023 年孤立点跳到 2024 年真实起点），从跳变后保留。"""
    if len(rows) < 5:
        return rows
    for i in range(1, min(6, len(rows))):
        try:
            d1 = __import__("datetime").date.fromisoformat(str(rows[i - 1][0])[:10])
            d2 = __import__("datetime").date.fromisoformat(str(rows[i][0])[:10])
            gap = (d2 - d1).days
        except Exception:
            continue
        if gap > 60 and abs(float(rows[i][2]) - float(rows[i - 1][2])) > 0.02:
            return rows[i:]
    return rows


def features(rows):
    """rows: [(date, nav, cum, ypm, y7d), ...] 按日期升序。"""
    navs = [r[1] for r in rows]
    dates = [r[0] for r in rows]
    if not navs:
        return None
    # 日万份收益用累计净值(cum)差×10000：已复权，消除分红除息造成的单位净值假跌
    # 官方 yield_per_myriad 字段覆盖极低(仅约1%)，不作主口径
    cums = [r[2] for r in rows]
    # 按相邻记录实际天数归一化：日频产品 gap=1 不变，月频/季频老产品不再把数月收益当成单日
    g = []
    for i in range(1, len(cums)):
        try:
            gap = (__import__("datetime").date.fromisoformat(str(dates[i])[:10])
                   - __import__("datetime").date.fromisoformat(str(dates[i - 1])[:10])).days
        except Exception:
            gap = 1
        gap = max(1, gap)
        g.append((cums[i] - cums[i - 1]) * 10000 / gap)
    # 仅当存在结构性断层时剔除异常段；孤立真实高收益完整保留
    drop = abnormal_indices(g)
    g = [v for i, v in enumerate(g) if i not in drop]
    # 刚成立、仅 1 期净值的产品也入选（收益/波动记 0，等待后续披露）
    avg = st.mean(g) if g else 0.0
    sd = st.pstdev(g) if g else 0.0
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
        "min_day": min(g) if g else 0.0, "max_day": max(g) if g else 0.0,
        "early_ratio": early / avg if avg else 0,
        "days_to_50": hit.get(50), "days_to_100": hit.get(100), "days_to_200": hit.get(200),
    }


def is_low_freq(rows, tail=7, min_gaps=4, threshold=5):
    """判断近期是否为低频披露（周频及以上），统一复用 fetch_networth.is_low_freq_dates。"""
    return is_low_freq_dates([r[0] for r in rows], tail=tail, min_gaps=min_gaps, threshold=threshold)


def load_products(conn):
    import datetime
    out = []
    row = conn.execute("SELECT max(date) FROM nav").fetchone()
    latest_date = None
    if row and row[0]:
        try:
            latest_date = datetime.date.fromisoformat(str(row[0])[:10])
        except ValueError:
            pass
    for code, name, src, reg, first, last, cnt in conn.execute(
        "SELECT code,name,src,reg,first_date,last_date,cnt FROM meta"):
        rows = conn.execute(
            "SELECT date,nav,cum,yield_per_myriad,yield_seven_day FROM nav WHERE code=? ORDER BY date",
            (code,)).fetchall()
        rows = clean_rows(rows)
        f = features(rows)
        if not f:
            continue
        # 排除周频/更低频披露的产品（近6期净值间隔中位数 >=5 天），只保留日更产品
        if is_low_freq(rows):
            continue
        # 排除净值陈旧的产品（更新日期落后全库最新披露日 >=8 天；
        # 低频披露已由 is_low_freq 排除，此处需容忍源B 早披露 1~2 天 + 周末/假期）
        if latest_date:
            try:
                if (latest_date - datetime.date.fromisoformat(str(f["last"])[:10])).days >= 8:
                    continue
            except ValueError:
                pass
        if is_foreign_currency(name, code):
            continue
        # 成立日过滤：只保留 2025-01-01 及以后成立的产品（以清洗后首日为准）
        if is_too_early(f["first"]):
            continue
        # 样本筛选：排除名称含「封闭」或期限>90天的产品
        if is_excluded_sample(name):
            continue
        # 来源口径：中银理财自家=a，其他银行=b（与「中行 APP 在售」口径一致）
        norm_src = "a" if "中银理财" in name else "b"
        f.update({"code": code, "name": name, "src": norm_src, **classify(name, first)})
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
    ap.add_argument("--dim", default="strategy", choices=["strategy", "hold", "year", "quarter", "bank"])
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
