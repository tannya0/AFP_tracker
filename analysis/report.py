#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成类别画像 + 阶段模式 HTML 报告（基于 analysis/samples.db）。

用法：
    python3 analysis/report.py                 # 输出到 analysis/reports/profile.html
    python3 analysis/report.py --out xxx.html
"""
import argparse
import html
import os
import sqlite3
import statistics as st
from collections import defaultdict

import analyze
import patterns

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "analysis", "samples.db")
DEF_OUT = os.path.join(ROOT, "analysis", "reports", "profile.html")


def agg(items):
    avg = lambda f: st.mean(p[f] for p in items)
    er = st.median(p["early_ratio"] for p in items)
    d100 = [p["days_to_100"] for p in items if p["days_to_100"]]
    d50 = [p["days_to_50"] for p in items if p["days_to_50"]]
    return {
        "n": len(items),
        "avg": avg("avg_wanfen"), "sd": avg("sd"), "mdd": avg("max_dd"),
        "er": er,
        "d50": int(st.median(d50)) if d50 else None,
        "d100": int(st.median(d100)) if d100 else None,
    }


def group_by(prods, key):
    g = defaultdict(list)
    for p in prods:
        g[p[key] if isinstance(p[key], str) else "?"].append(p)
    return sorted(g.items(), key=lambda x: -len(x[1]))


def table_rows(groups, min_n=1):
    out = []
    for k, items in groups:
        if len(items) < min_n:
            continue
        a = agg(items)
        out.append((k, a))
    return out


def render_table(rows, label):
    h = [f"<tr><th>{label}</th><th>只数</th><th>均万份</th><th>日波动</th>"
         "<th>最大回撤</th><th>前10/全期</th><th>破50中位天</th><th>破100中位天</th></tr>"]
    for k, a in rows:
        h.append(
            f"<tr><td class='k'>{html.escape(str(k))}</td><td>{a['n']}</td>"
            f"<td>{a['avg']:.2f}</td><td>{a['sd']:.2f}</td>"
            f"<td>{a['mdd']*100:.2f}%</td><td>{a['er']:.2f}x</td>"
            f"<td>{a['d50'] if a['d50'] is not None else '-'}</td>"
            f"<td>{a['d100'] if a['d100'] is not None else '-'}</td></tr>"
        )
    return "<table>" + "".join(h) + "</table>"


def pattern_stats(conn):
    from fetch_networth import is_excluded_sample
    codes = [r[0] for r in conn.execute("SELECT code,name FROM meta")
             if not is_excluded_sample(r[1])]
    early, burst_edges, thr = [], [], defaultdict(list)
    for code in codes:
        dates, g = patterns.series(conn, code)
        if len(g) < 40:
            continue
        base = st.mean(g)
        early.append(st.mean(g[:10]) / base if base else 0)
        for idx in patterns.detect(dates, g, base):
            fr = patterns.future_ret(g, idx, 20, skip=3)
            if fr is not None:
                burst_edges.append((fr, base * 20))
        tot = 0.0
        for i, v in enumerate(g, 1):
            tot += v
            for th in (50, 100, 200):
                if th not in thr and tot >= th and i + 60 < len(g):
                    thr[th].append((st.mean(g[max(0, i - 30):i]), st.mean(g[i:i + 30])))
    hot = sum(1 for r in early if r >= 1.3)
    cold = sum(1 for r in early if r <= 0.7)
    beat = sum(1 for f, b in burst_edges if f > b)
    return {
        "n": len(early), "hot": hot, "cold": cold,
        "early_med": st.median(early) if early else 0,
        "burst_n": len(burst_edges),
        "burst_beat": beat / len(burst_edges) if burst_edges else 0,
        "burst_fr": st.mean(f[0] for f in burst_edges) if burst_edges else 0,
        "burst_base": st.mean(f[1] for f in burst_edges) if burst_edges else 0,
        "thr": {th: (len(v), st.mean(x[0] for x in v), st.mean(x[1] for x in v),
                     sum(1 for b, a in v if a > b) / len(v))
                for th, v in thr.items() if v},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEF_OUT)
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    prods = analyze.load_products(conn)
    n_all = conn.execute("SELECT count(*) FROM meta").fetchone()[0]
    n_nav = conn.execute("SELECT count(*) FROM nav").fetchone()[0]
    n_a = conn.execute("SELECT count(*) FROM meta WHERE src='a'").fetchone()[0]
    n_b = conn.execute("SELECT count(*) FROM meta WHERE src='b'").fetchone()[0]
    banks = len({p["bank"] for p in prods if p["bank"] != "未标注"})
    ps = pattern_stats(conn)

    bank_rows = table_rows(group_by(prods, "bank"))
    strat_rows = table_rows(group_by(prods, "strategy"), min_n=2)
    hold_rows = table_rows(group_by(prods, "hold"), min_n=2)
    year_rows = table_rows(group_by(prods, "year"), min_n=2)
    cg = defaultdict(list)
    for p in prods:
        cg[(p["strategy"], p["hold"])].append(p)
    cross_rows = [("/".join(k), agg(v)) for k, v in sorted(cg.items(), key=lambda x: -len(x[1])) if len(v) >= 2]

    # 图表数据
    bank_chart = [(k, round(a["avg"], 2)) for k, a in bank_rows if a["n"] >= 2][:15]
    hold_chart = [(k, round(a["avg"], 2)) for k, a in hold_rows if a["n"] >= 3][:12]

    thr_html = ""
    for th in (50, 100, 200):
        if th in ps["thr"]:
            n, b, a, up = ps["thr"][th]
            thr_html += (f"<tr><td>累计万份破 {th}</td><td>{n}</td><td>{b:.2f}</td>"
                         f"<td>{a:.2f}</td><td>{a/b if b else 0:.2f}x</td><td>{up:.0%}</td></tr>")

    css = """
    body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;
      margin:0;background:#f5f6f8;color:#1f2430;line-height:1.6}
    .wrap{max-width:1080px;margin:0 auto;padding:28px 20px 60px}
    h1{font-size:26px;margin:0 0 4px;color:#c8102e}
    .sub{color:#6b7280;font-size:13px;margin-bottom:22px}
    .cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;margin-bottom:26px}
    .card{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:14px 16px}
    .card .v{font-size:24px;font-weight:700;color:#c8102e}
    .card .l{font-size:12px;color:#6b7280;margin-top:2px}
    section{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:18px 20px;margin-bottom:18px}
    h2{font-size:17px;margin:0 0 12px;padding-left:10px;border-left:3px solid #c8102e}
    .note{font-size:12px;color:#6b7280;margin:8px 0 0}
    table{width:100%;border-collapse:collapse;font-size:13px}
    th,td{padding:8px 10px;text-align:right;border-bottom:1px solid #eef0f3}
    th{background:#fafafa;color:#4b5563;font-weight:600;position:sticky;top:0}
    th:first-child,td:first-child{text-align:left}
    td.k{font-weight:600;color:#1f2430}
    tr:hover td{background:#fdf2f4}
    .chart{width:100%;height:300px;margin-top:6px}
    .grid2{display:grid;grid-template-columns:1fr 1fr;gap:18px}
    @media(max-width:760px){.grid2{grid-template-columns:1fr}}
    .badge{display:inline-block;background:#fdf2f4;color:#c8102e;border:1px solid #f5c6cf;
      border-radius:20px;padding:2px 10px;font-size:12px;margin-right:6px}
    """
    page = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AFP_tracker 类别画像报告</title>
<script src="https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js"></script>
<style>{css}</style></head><body><div class="wrap">
<h1>AFP_tracker · 理财历史数据类别画像</h1>
<div class="sub">数据来源：中国理财网历史净值（累计净值复权口径）· 日万份 = 累计净值差 × 10000 ÷ 实际间隔天数（日频/月频统一口径）· 离线样本分析</div>
<div class="cards">
  <div class="card"><div class="v">{n_all}</div><div class="l">样本产品（a {n_a} / b {n_b}）</div></div>
  <div class="card"><div class="v">{n_nav:,}</div><div class="l">净值记录行数</div></div>
  <div class="card"><div class="v">{banks}</div><div class="l">识别出发行银行</div></div>
  <div class="card"><div class="v">{len(prods)}</div><div class="l">有效分析产品</div></div>
</div>

<section><h2>一、按发行银行</h2>
{render_table(bank_rows, '发行银行')}
<p class="note">「均万份」= 日均万份收益；「前10/全期」&gt;1 表示发行初期偏高（开门红）；「破50/100中位天」= 累计万份达到该档所需交易日中位数。</p>
</section>

<div class="grid2">
<section><h2>二、按策略类型</h2>{render_table(strat_rows, '策略')}</section>
<section><h2>三、按持有期</h2>{render_table(hold_rows, '持有期')}</section>
</div>

<section><h2>四、按成立年份</h2>{render_table(year_rows, '成立年份')}</section>

<section><h2>五、策略 × 持有期交叉（只数≥2）</h2>
{render_table(cross_rows, '策略/持有期')}</section>

<div class="grid2">
<section><h2>发行银行 · 均万份对比</h2><div id="c1" class="chart"></div></section>
<section><h2>持有期 · 均万份对比</h2><div id="c2" class="chart"></div></section>
</div>

<section><h2>六、阶段性模式与预测力检验</h2>
<p><span class="badge">开门红 ≥1.3x：{ps['hot']} 只 ({ps['hot']/ps['n']:.0%})</span>
<span class="badge">慢热 ≤0.7x：{ps['cold']} 只 ({ps['cold']/ps['n']:.0%})</span>
<span class="badge">前10日/全期中位：{ps['early_med']:.2f}x</span></p>
<p><b>盘整后突增 → 未来20交易日回测（已跳过突增3日）</b>：命中 {ps['burst_n']} 次，
突增后均值 {ps['burst_fr']:.1f} vs 自身基线 {ps['burst_base']:.1f}，
跑赢自身基线比例 <b>{ps['burst_beat']:.1%}</b>（接近 50% 说明突增后无延续超额，不可据此预测）。</p>
<table><tr><th>累计万份档位</th><th>样本只数</th><th>破档前日均</th><th>破档后日均</th><th>倍数</th><th>加速占比</th></tr>
{thr_html}</table>
<p class="note">上述为描述性统计与样本内回测，固收理财日频收益受底层资产与分红节奏影响，不构成对未来走势的可靠预测。</p>
</section>
</div>
<script>
const BC={__import__('json').dumps(bank_chart, ensure_ascii=False)};
const HC={__import__('json').dumps(hold_chart, ensure_ascii=False)};
function bar(el,data){{
  const c=echarts.init(document.getElementById(el));
  c.setOption({{tooltip:{{trigger:'axis'}},grid:{{left:90,right:20,top:16,bottom:24}},
    xAxis:{{type:'value',name:'均万份'}},
    yAxis:{{type:'category',data:data.map(d=>d[0]),axisLabel:{{fontSize:11}}}},
    series:[{{type:'bar',data:data.map(d=>d[1]),itemStyle:{{color:'#c8102e',borderRadius:[0,4,4,0]}},barMaxWidth:18}}]}});
}}
bar('c1',BC); bar('c2',HC);
window.addEventListener('resize',()=>{{echarts.getInstanceByDom(document.getElementById('c1')).resize();echarts.getInstanceByDom(document.getElementById('c2')).resize();}});
</script></body></html>"""
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(page)
    print(f"报告已生成: {args.out} | 样本 {n_all} 只 (a {n_a}/b {n_b}) | 银行 {banks} 家")


if __name__ == "__main__":
    main()
