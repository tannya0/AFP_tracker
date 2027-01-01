#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线批量抓取中行代销 b 类（多发行银行）产品完整历史到 analysis/samples.db。

b 类在 catalog-data 中无登记编码，需按名称反查中国理财网 + 用中行官网快照
最新净值/日期校验，防止 A/B 份额错配；只接受净值吻合的份额，绝不拿同系列
其它份额冒充。按发行银行轮转抽样，保证「发行银行」维度有横向对比。

用法：
    python3 analysis/collect_b.py --limit 200              # 全银行轮转抓 200 只
    python3 analysis/collect_b.py --per-bank 10            # 每家银行各抓 10 只
    python3 analysis/collect_b.py --bank 招银理财 --limit 50
"""
import argparse
import json
import os
import re
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "analysis"))
from chinawealth_api import ChinaWealthClient
import analyze
from analyze import detect_bank
from fetch_networth import is_foreign_currency, is_too_early, MIN_FIRST_DATE, is_excluded_sample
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


def name_keys(name):
    """生成若干搜索关键词，容错平台名称写法差异。"""
    keys = []

    def add(k):
        k = (k or "").strip()
        if k and k not in keys and len(k) >= 4:
            keys.append(k)

    add(name)
    for suf in ("理财产品", "理财计划", "（固定收益类）", "(固定收益类)", "公募"):
        if name.endswith(suf) and len(name) - len(suf) >= 6:
            add(name[: -len(suf)])
    add(name.replace("（", "(").replace("）", ")"))
    add(name.replace("(", "（").replace(")", "）"))
    # 去掉括号内容（如「（7天最低持有）」「（90天持有期）」）与末尾份额字母
    no_paren = re.sub(r"[（(][^）)]*[）)]", "", name)
    add(no_paren)
    add(re.sub(r"[A-Z]$", "", name))
    add(re.sub(r"[A-Z]$", "", no_paren))
    # 核心系列名：再去掉编号（如 46号 / 058期 / 4号）
    add(re.sub(r"\d+\s*[号期]", "", re.sub(r"[A-Z]$", "", no_paren)))
    # 去掉开头括号营销后缀，如「（繁花绽放）多季鑫…」
    m = re.match(r"^（[^）]{2,10}）(.+)$", name)
    if m:
        add(m.group(1))
    for pre in ("信银理财", "招银理财", "交银理财", "兴银理财", "光大理财", "广银理财",
                "中银理财", "民生理财", "浦银理财", "华夏理财", "工银理财", "平安理财",
                "汇华理财", "苏银理财", "宁银理财"):
        if name.startswith(pre):
            add(name[len(pre):][:14])
    return keys


def ok_hist(hist, known_nav, known_date):
    """与中行官网快照校验：最新净值/日期必须吻合，防止份额错配。"""
    if not hist or len(hist) < 3:
        return False
    if known_nav is not None:
        try:
            if abs(float(hist[-1]["nav"]) - float(known_nav)) > max(0.01 * float(known_nav), 0.02):
                return False
        except Exception:
            return False
    if known_date:
        try:
            d1 = date.fromisoformat(str(hist[-1]["date"])[:10])
            d2 = date.fromisoformat(str(known_date)[:10])
            if abs((d1 - d2).days) > 10:
                return False
        except Exception:
            pass
    return True


def has_abnormal_jump(hist, max_wanfen=20.0):
    """结构性断层校验：只有多段跳变、极端断层或暴涨后反向回落才拒绝映射。

    真实孤立高收益（打新兑现、季末冲量等）单段也可能 >20 万份，不因此拒绝。
    """
    if not hist or len(hist) < 2:
        return False
    g = []
    for i in range(1, len(hist)):
        try:
            d1 = date.fromisoformat(str(hist[i - 1]["date"])[:10])
            d2 = date.fromisoformat(str(hist[i]["date"])[:10])
            gap = max(1, (d2 - d1).days)
            g.append((float(hist[i]["cum"]) - float(hist[i - 1]["cum"])) * 10000 / gap)
        except Exception:
            continue
    return analyze.is_structural_break(g, threshold=max_wanfen)


def _numbers(s):
    return set(re.findall(r"\d+", s or ""))


def resolve(client, code, name, known_nav, known_date):
    """按名称反查登记编码+份额，返回 (reg, sub, hist) 或 None。

    严格要求平台 subShareCode == code（或平台未列份额时名称与期号数字完全一致），
    避免把同系列其他期次/份额的历史错配到本产品上，再叠加中行快照形成虚假跳涨。
    """
    from difflib import SequenceMatcher
    for key in name_keys(name):
        try:
            d = client.query_json("/product/getProductList", {
                "orgName": "", "prodName": key, "prodRegCode": "",
                "pageNum": 1, "pageSize": 50,
            }, retries=2, retry_wait=5)
        except Exception:
            continue
        lst = (d.get("data") or {}).get("list") or []
        if not lst:
            continue
        lst.sort(key=lambda x: (
            (x.get("subShareCode") or "").strip() == code,
            SequenceMatcher(None, name, x.get("prodName") or "").ratio(),
        ), reverse=True)
        tried = set()
        for x in lst[:16]:
            reg = (x.get("prodRegCode") or "").strip()
            if not reg:
                continue
            listed_sub = (x.get("subShareCode") or "").strip()
            pn = x.get("prodName") or ""
            exact_share = listed_sub == code
            # 平台未列份额时，必须名称高度一致且期号/持有期数字完全一致
            strict_name = (not listed_sub and SequenceMatcher(None, name, pn).ratio() >= 0.9
                           and _numbers(name) == _numbers(pn))
            if not (exact_share or strict_name):
                continue
            for sub in ((code,) if exact_share else (code, "")):
                if (reg, sub) in tried:
                    continue
                tried.add((reg, sub))
                try:
                    hist = client.get_net_value_history(reg, sub)
                except Exception:
                    continue
                if ok_hist(hist, known_nav, known_date) and not has_abnormal_jump(hist):
                    return reg, sub, hist
    return None


def round_robin(targets):
    """按发行银行分组后轮转排列，保证每家银行都有代表。"""
    by_bank = defaultdict(list)
    for it in targets:
        by_bank[detect_bank(it[1])].append(it)
    banks = [b for b in by_bank if b != "未标注"] + (["未标注"] if "未标注" in by_bank else [])
    out = []
    while any(by_bank[b] for b in banks):
        for b in banks:
            if by_bank[b]:
                out.append(by_bank[b].pop(0))
    return out


def priority_order(targets):
    """把经验证高命中的候选排前：封闭式固收 > 其他非现金类。
    同一档内仍按发行银行轮转，保证银行多样性。"""
    closed = [it for it in targets if "封闭式" in it[1]]
    others = [it for it in targets if "封闭式" not in it[1]]
    return round_robin(closed) + round_robin(others)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=200, help="本次最多抓多少只新样本，0=不限")
    ap.add_argument("--per-bank", type=int, default=0, help="每家银行最多抓多少只，0=不限")
    ap.add_argument("--bank", default="", help="只抓指定发行银行")
    ap.add_argument("--banks", default="", help="只抓逗号分隔的多家银行")
    ap.add_argument("--include-cash", action="store_true", help="是否包含净值=1.0现金管理类（默认跳过）")
    ap.add_argument("--priority", action="store_true", help="优先抓封闭式等高命中候选")
    ap.add_argument("--keyword", default="", help="名称含该关键词的产品优先抓取（支持逗号分隔多词）；加 --only-keyword 则只抓这些")
    ap.add_argument("--only-keyword", action="store_true", help="配合 --keyword，只抓含关键词的产品")
    ap.add_argument("--prefer", default="", help="逗号分隔的高命中系列关键词，命中者排前（如 稳添利,幸福添利）")
    ap.add_argument("--new-first", action="store_true", help="产品代码数字大的优先（2025年后新品命中率更高）")
    ap.add_argument("--sleep", type=float, default=1.5)
    args = ap.parse_args()

    items = load_catalog()
    onsale = load_onsale_codes()  # 只保留中行 APP 在售清单内的产品
    # b 类：无登记编码，需名称反查；带中行快照 nav/date 用于校验
    targets = [it for it in items if it[2] == "b" and it[3] and it[4]
               and it[0] in onsale
               and not is_foreign_currency(it[1], it[0]) and not is_excluded_sample(it[1])]
    if args.bank:
        targets = [it for it in targets if detect_bank(it[1]) == args.bank]
    if args.banks:
        only = {b.strip() for b in args.banks.split(",") if b.strip()}
        targets = [it for it in targets if detect_bank(it[1]) in only]
    if not args.include_cash:
        targets = [it for it in targets if abs(float(it[3]) - 1.0) >= 1e-6]
    conn = sqlite3.connect(DB)
    init_db(conn)
    done = done_codes(conn)
    snaps = {it[0]: (it[3], it[4]) for it in targets}
    skip_known = lowfreq.skipped_codes(conn) | miss_cache.skipped_codes(conn, snapshots=snaps)
    todo = [it for it in targets if it[0] not in done and it[0] not in skip_known]
    kws = [k.strip() for k in args.keyword.split(",") if k.strip()]
    if kws:
        if args.only_keyword:
            todo = [it for it in todo if any(k in it[1] for k in kws)]
        else:
            todo.sort(key=lambda it: 0 if any(k in it[1] for k in kws) else 1)
    todo = priority_order(todo) if args.priority else round_robin(todo)
    if kws:
        todo.sort(key=lambda it: 0 if any(k in it[1] for k in kws) else 1)
    if args.new_first:
        def _newness(it):
            nums = re.findall(r"\d+", it[0])
            return -int(nums[-1]) if nums else 0
        todo.sort(key=_newness)
    if args.prefer:
        kws = [k.strip() for k in args.prefer.split(",") if k.strip()]
        todo.sort(key=lambda it: 0 if any(k in it[1] for k in kws) else 1)
    if args.per_bank > 0:
        cnt = defaultdict(int)
        filtered = []
        for it in todo:
            b = detect_bank(it[1])
            if cnt[b] < args.per_bank:
                filtered.append(it)
                cnt[b] += 1
        todo = filtered
    if args.limit > 0:
        todo = todo[:args.limit]
    print(f"b类候选 {len(targets)} 只，库内已有 {len(done)} 只，本批待抓 {len(todo)} 只", flush=True)
    if not todo:
        return

    client = ChinaWealthClient()
    ok = fail = skip = lowfreq_skip = 0
    t_start = time.time()
    now = lag.cn_now().strftime("%Y-%m-%d %H:%M")
    for i, it in enumerate(todo, 1):
        code, name, nav, dt = it[0], it[1], it[3], it[4]
        bank = detect_bank(name)
        t0 = time.time()
        hit = resolve(client, code, name, nav, dt)
        if not hit:
            miss_cache.mark(conn, code, "nomatch", nav, dt)
            fail += 1
            if fail <= 10 or i % 20 == 0:
                print(f"  [{i}/{len(todo)}] {code} {bank} 未匹配/校验不过", flush=True)
        else:
            reg, sub, hist = hit
            if is_too_early(hist[0]["date"]):
                miss_cache.mark(conn, code, "too_early", nav, dt)
                skip += 1
                print(f"  [{i}/{len(todo)}] {code} 成立日 {hist[0]['date']} 早于 {MIN_FIRST_DATE}，跳过", flush=True)
                time.sleep(args.sleep)
                continue
            if lowfreq.is_low_freq_hist(hist):
                lowfreq.mark(conn, code, hist[-1]["date"])
                lowfreq_skip += 1
                print(f"  [{i}/{len(todo)}] {code} {bank} 周频/低频披露，跳过入库", flush=True)
                time.sleep(args.sleep)
                continue
            rows = [(code, r["date"], r["nav"], r["cum"],
                     r.get("yieldPerMyriad"), r.get("yieldSevenDay")) for r in hist]
            conn.executemany("INSERT OR REPLACE INTO nav VALUES(?,?,?,?,?,?)", rows)
            conn.execute(
                "INSERT OR REPLACE INTO meta VALUES(?,?,?,?,?,?,?,?,?)",
                (code, name, "b", reg, sub, hist[0]["date"], hist[-1]["date"],
                 len(hist), now),
            )
            conn.commit()
            miss_cache.clear(conn, [code])
            ok += 1
            if ok % 5 == 0 or i <= 3:
                print(f"  [{i}/{len(todo)}] {code:14s} {bank:8s} {len(hist):4d}期 "
                      f"{hist[0]['date']}~{hist[-1]['date']} {time.time()-t0:.1f}s", flush=True)
        time.sleep(args.sleep)
    print(f"完成：成功 {ok} / 失败 {fail} / 成立日过早跳过 {skip} / 低频披露跳过 {lowfreq_skip} / "
          f"耗时 {(time.time()-t_start)/60:.1f} 分钟，库内共 {len(done_codes(conn))} 只", flush=True)


if __name__ == "__main__":
    main()
