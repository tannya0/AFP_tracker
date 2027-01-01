#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中国理财网份额错配存疑清单。

b 类产品按名称反查时，少数产品被错配到同系列其他期次/份额的登记编码，
导致源C 全历史与中行官网快照拼成两条线，产生虚假的大幅净值跳变。
这类产品先隔离源C 历史，只保留中行官网每日快照累积的真实净值，
待新严格映射规则能正确反查后再解除隔离。
"""
import datetime as dt
import analyze
import lag


def quarantine(conn, b_results):
    """自动发现并隔离中国理财网份额错配产品（幂等）。

    条件：b 类且平台份额 sub != code（明确错配，无条件隔离），
    或 sub 为空且历史存在结构性断层（多段跳变/极端断层/暴涨后反向回落）。
    隔离后清除错配历史，只保留中行官网当日快照的真实净值，后续每日累积。
    返回本次新隔离的代码列表。
    """
    init_table(conn)
    known = codes(conn)
    new = []
    for code, name, reg, sub in conn.execute("SELECT code,name,reg,sub FROM meta WHERE src='b'"):
        if code in known or (sub and sub == code):
            continue
        rows = conn.execute("SELECT date,cum FROM nav WHERE code=? ORDER BY date", (code,)).fetchall()
        g = []
        mx = 0.0
        for i in range(1, len(rows)):
            try:
                gap = (dt.date.fromisoformat(str(rows[i][0])[:10])
                       - dt.date.fromisoformat(str(rows[i - 1][0])[:10])).days
                gi = (float(rows[i][1]) - float(rows[i - 1][1])) * 10000 / max(1, gap)
                g.append(gi)
                mx = max(mx, abs(gi))
            except Exception:
                continue
        if sub and sub != code:
            pass  # 平台份额与本产品代码不一致，历史必为其他份额，无条件隔离
        elif not analyze.is_structural_break(g):
            continue
        mark(conn, code, reg, sub, mx)
        # 隔离前先备份旧历史，避免误判或日后找到正确映射后无法回退
        conn.execute("""INSERT OR IGNORE INTO b_map_suspect_nav
            SELECT code,date,nav,cum,yield_per_myriad,yield_seven_day
            FROM nav WHERE code=?""", (code,))
        conn.execute("DELETE FROM nav WHERE code=?", (code,))
        recs = (b_results.get(code) or ([], ""))[0]
        if recs:
            conn.executemany(
                "INSERT OR REPLACE INTO nav VALUES(?,?,?,?,?,?)",
                [(code, r["date"], r["nav"], r["cum"], None, None) for r in recs],
            )
            dates = [r["date"] for r in recs]
            conn.execute(
                "UPDATE meta SET reg='',sub='',first_date=?,last_date=?,cnt=? WHERE code=?",
                (min(dates), max(dates), len(recs), code),
            )
        else:
            conn.execute("UPDATE meta SET reg='',sub='',cnt=0 WHERE code=?", (code,))
        conn.commit()
        new.append(code)
    return new


def init_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS b_map_suspect(
        code TEXT PRIMARY KEY, old_reg TEXT, old_sub TEXT,
        max_g REAL, marked_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS b_map_suspect_nav(
        code TEXT, date TEXT, nav REAL, cum REAL,
        yield_per_myriad REAL, yield_seven_day REAL,
        PRIMARY KEY(code, date))""")
    conn.commit()


def codes(conn):
    init_table(conn)
    return {r[0] for r in conn.execute("SELECT code FROM b_map_suspect")}


def mark(conn, code, old_reg, old_sub, max_g):
    init_table(conn)
    conn.execute(
        "INSERT OR REPLACE INTO b_map_suspect VALUES(?,?,?,?,?)",
        (code, old_reg or "", old_sub or "", max_g or 0,
         lag.cn_now().strftime("%Y-%m-%d %H:%M")),
    )
    conn.commit()


def unmark(conn, code_list):
    init_table(conn)
    for c in code_list:
        conn.execute("DELETE FROM b_map_suspect WHERE code=?", (c,))
    conn.commit()
