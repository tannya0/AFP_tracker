#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 analysis/samples.db 生成自包含网页 catalog.html，展示全部采集样本。

内嵌产品元数据 + 分类标签 + 归一化特征 + 累计净值走势序列，
无需后端、可直接双击打开或部署到 GitHub Pages。

用法：
    python3 analysis/build_web.py
"""
import argparse
import datetime as dt
import html
import json
import os
import re
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "analysis"))
import analyze
import lag
import new_found

DB = os.path.join(ROOT, "analysis", "samples.db")
OUT = os.path.join(ROOT, "catalog.html")
LAG_FILE = os.path.join(ROOT, "analysis", "lag_tags.json")


def daily_metrics(dates, cums, navs):
    """由累计净值(复权)序列算当日指标，沿用全站口径：
    日万份 = (cum_i - cum_{i-1}) * 10000 ÷ 实际间隔天数；
    7/14日均 = 最近 7/14 段日万份算术平均；
    成立以来年化 = (最新cum/首期cum)^(365/自然日数) - 1（需≥7自然日）。
    """
    g = []
    last_abnormal = False
    for i in range(1, len(cums)):
        try:
            d1 = dt.date(2000 + int(dates[i - 1][:2]), int(dates[i - 1][3:5]), int(dates[i - 1][6:8]))
            d2 = dt.date(2000 + int(dates[i][:2]), int(dates[i][3:5]), int(dates[i][6:8]))
            gap = max(1, (d2 - d1).days)
        except Exception:
            gap = 1
        gi = (cums[i] - cums[i - 1]) * 10000 / gap
        # 与全站口径一致：剔除份额错配/披露脏点造成的异常跳变
        if abs(gi) > analyze.MAX_DAY_WANFEN:
            if i == len(cums) - 1:
                last_abnormal = True
            continue
        g.append(gi)
    out = {
        "dnav": round(navs[-1], 4) if navs else None,
        "dlast": "20" + dates[-1] if dates else None,
        "wanfen": None if last_abnormal or not g else round(g[-1], 4),
        "avg7": round(sum(g[-7:]) / len(g[-7:]), 4) if g else None,
        "avg14": round(sum(g[-14:]) / len(g[-14:]), 4) if g else None,
        "annual": None,
    }
    if len(cums) >= 2 and cums[0] > 0:
        try:
            d1 = dt.date(2000 + int(dates[0][:2]), int(dates[0][3:5]), int(dates[0][6:8]))
            d2 = dt.date(2000 + int(dates[-1][:2]), int(dates[-1][3:5]), int(dates[-1][6:8]))
            days = (d2 - d1).days
            if days >= 7:
                out["annual"] = round(((cums[-1] / cums[0]) ** (365 / days) - 1) * 100, 2)
        except Exception:
            pass
    return out


def build(srcs=("a", "b")):
    conn = sqlite3.connect(DB)
    # 成立日过滤：只保留 2025-01-01 及以后成立的产品
    cond = "first_date >= '2025-01-01'"
    if srcs:
        q = ",".join("?" for _ in srcs)
        codes = {r[0] for r in conn.execute(
            f"SELECT code FROM meta WHERE src IN ({q}) AND {cond}", srcs)}
    else:
        codes = {r[0] for r in conn.execute(f"SELECT code FROM meta WHERE {cond}")}
    # 样本筛选：排除名称含「封闭」或期限>90天的产品
    from fetch_networth import is_excluded_sample
    codes = {c for c, nm in conn.execute("SELECT code,name FROM meta") if c in codes and not is_excluded_sample(nm)}
    prods = [p for p in analyze.load_products(conn) if p["code"] in codes]
    # 每只的累计净值序列（复权）+ 单位净值序列
    series = {}
    navs = {}
    for code in sorted(codes):
        rows = conn.execute("SELECT date,nav,cum FROM nav WHERE code=? ORDER BY date", (code,)).fetchall()
        rows = analyze.clean_rows(rows)
        if not rows:
            continue
        dates = [r[0][2:] for r in rows]  # YY-MM-DD
        vals = [round(r[2], 4) for r in rows]  # 累计净值
        series[code] = [dates, vals]
        navs[code] = [r[1] for r in rows]  # 单位净值

    tags = lag.load_state(conn)
    data = []
    for p in prods:
        s = series.get(p["code"])
        if not s:
            continue
        d = {
            "code": p["code"], "name": p["name"], "src": p["src"],
            "bank": p["bank"], "strategy": p["strategy"], "hold": p["hold"],
            "year": p["year"], "quarter": p["quarter"],
            "first": p["first"], "last": p["last"], "count": p["count"],
            "avg": round(p["avg_wanfen"], 3), "sd": round(p["sd"], 3),
            "mdd": round(p["max_dd"] * 100, 2), "er": round(p["early_ratio"], 2),
            "d50": p["days_to_50"], "d100": p["days_to_100"], "d200": p["days_to_200"],
            "t": s[0], "v": s[1],
            "lag": (tags.get(p["code"]) or {}).get("tier") or lag.tier_of(p["last"]),
        }
        d.update(daily_metrics(s[0], s[1], navs.get(p["code"])))
        data.append(d)
    data.sort(key=lambda x: (x["bank"], -x["count"]))

    banks = sorted({d["bank"] for d in data})
    strategies = sorted({d["strategy"] for d in data})
    holds = sorted({d["hold"] for d in data})
    nav_rows = conn.execute(
        f"SELECT count(*) FROM nav WHERE code IN ({','.join('?' for _ in codes)})",
        tuple(codes)).fetchone()[0]
    meta = {
        "n": len(data), "nav_rows": nav_rows, "banks": len(banks),
        "min_date": min(d["first"] for d in data), "max_date": max(d["last"] for d in data),
        "banks_list": banks, "strategies_list": strategies, "holds_list": holds,
    }
    payload = json.dumps({"meta": meta, "data": data}, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("</", "<\\/")
    print(f"内嵌数据：{len(data)} 只 / {nav_rows} 条净值 / {len(banks)} 家银行 / JSON {len(payload)/1024/1024:.2f} MB")
    return payload, meta


CSS = """
:root{--bg:#f3f5f9;--card:#fff;--text:#1b2230;--sub:#8b95a5;--line:#eceff5;
  --brand:#c8102e;--brand2:#e23b54;--brand-soft:#fdecef;--shadow:0 1px 2px rgba(20,30,60,.04),0 8px 28px rgba(20,30,60,.06)}
*{box-sizing:border-box;margin:0;padding:0}
body{background:linear-gradient(180deg,#f7f9fc 0%,#f2f4f9 100%);color:var(--text);
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased;padding:0 0 48px;min-height:100vh}
.topbar{height:4px;background:linear-gradient(90deg,var(--brand),var(--brand2),#f08a5d)}
.wrap{max-width:1360px;margin:0 auto;padding:0 24px}
header{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:14px;padding:26px 0 18px}
.brand{display:flex;align-items:center;gap:13px}
.logo{width:42px;height:42px;border-radius:12px;background:linear-gradient(135deg,var(--brand),var(--brand2));
  display:flex;align-items:center;justify-content:center;color:#fff;font-size:19px;font-weight:800;
  box-shadow:0 6px 16px rgba(200,16,46,.28)}
h1{font-size:22px;font-weight:750}h1 em{font-style:normal;color:var(--brand)}
.sub{font-size:12.5px;color:var(--sub);margin-top:4px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:18px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:13px 16px;box-shadow:var(--shadow)}
.card .v{font-size:23px;font-weight:750;color:var(--brand)}
.card .l{font-size:12px;color:var(--sub);margin-top:2px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:14px;box-shadow:var(--shadow);padding:16px 18px;margin-bottom:16px}
.filters{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
.filters select,.filters input{height:36px;border:1px solid var(--line);border-radius:8px;padding:0 10px;font-size:13px;
  background:#fafbfd;color:var(--text);outline:none}
.filters input{min-width:220px}
.filters select:focus,.filters input:focus{border-color:var(--brand);background:#fff}
.filters .cnt{margin-left:auto;font-size:12.5px;color:var(--sub)}
.filters .cnt b{color:var(--brand)}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:9px 10px;text-align:right;border-bottom:1px solid var(--line);white-space:nowrap}
th{background:#fafbfd;color:#5a6475;font-weight:600;cursor:pointer;user-select:none;position:sticky;top:0;z-index:1}
th:hover{background:var(--brand-soft);color:var(--brand)}
th:first-child,td:first-child,th:nth-child(2),td:nth-child(2){text-align:left}
td.name{max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
tbody tr{cursor:pointer}
tbody tr:hover{background:var(--brand-soft)}
.tag{display:inline-block;padding:2px 7px;border-radius:6px;font-size:11px;background:#eef1f6;color:#4b5563}
.tag.b{background:var(--brand-soft);color:var(--brand)}
.src{font-size:11px;padding:1px 6px;border-radius:5px;background:#eef1f6;color:#6b7280}
.src.org{background:#eaf1fd;color:#3b6fd4}.src.b{background:#eaf7f0;color:#129961}
.tablewrap{max-height:660px;overflow:auto;border-radius:10px;border:1px solid var(--line)}
.modal{display:none;position:fixed;inset:0;background:rgba(15,20,40,.45);z-index:50;align-items:center;justify-content:center;padding:20px}
.modal.show{display:flex}
.modal .box{background:#fff;border-radius:16px;width:min(880px,100%);max-height:92vh;overflow:auto;box-shadow:0 20px 60px rgba(0,0,0,.25)}
.modal .hd{padding:18px 22px;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;align-items:flex-start;gap:12px}
.modal .hd h2{font-size:17px;line-height:1.4}
.modal .hd .close{cursor:pointer;font-size:28px;font-weight:600;color:#5b6472;line-height:1;padding:2px 6px;transition:color .15s}
.modal .hd .close:hover{color:#c8102e}
.modal .bd{padding:18px 22px}
.kv{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px;margin-bottom:16px}
.kv .item{background:#fafbfd;border:1px solid var(--line);border-radius:9px;padding:9px 11px}
.kv .item .k{font-size:11px;color:var(--sub)}.kv .item .v{font-size:15px;font-weight:650;margin-top:2px}
.ranges{display:flex;gap:6px;margin:0 0 10px;flex-wrap:wrap}
.ranges button{border:1px solid var(--line);background:#fafbfd;color:#5a6475;border-radius:7px;
  padding:5px 12px;font-size:12px;cursor:pointer;font-family:inherit;transition:.15s}
.ranges button:hover{border-color:var(--brand);color:var(--brand)}
.ranges button.on{background:var(--brand);border-color:var(--brand);color:#fff;font-weight:600}
#chart{width:100%;height:320px}
.note{font-size:11.5px;color:var(--sub);margin-top:10px;line-height:1.6}
@media(max-width:720px){.filters input{min-width:140px}td.name{max-width:180px}}
"""


# 两页共享视图状态：记住当前可见产品顺序 + 共同筛选条件，切换页面时保持一致
SHARED_JS = r"""
const SKEY='afp_shared_view_v1';
function loadShared(){try{return JSON.parse(localStorage.getItem(SKEY)||'null');}catch(e){return null;}}
function saveShared(r){
  const f={};
  ['#fbank','#fstrat','#fhold','#fsrc','#fq'].forEach(s=>{const el=$(s);if(el)f[s]=el.value;});
  const prev=loadShared()||{};
  const filters=Object.assign({},prev.filters||{},f);
  try{localStorage.setItem(SKEY,JSON.stringify({filters,order:r.map(d=>d.code)}));}catch(e){}
}
function applyShared(){
  const sv=loadShared();if(!sv)return null;
  if(sv.filters)Object.keys(sv.filters).forEach(s=>{const el=$(s);if(el)el.value=sv.filters[s];});
  return sv.order?new Map(sv.order.map((c,i)=>[c,i])):null;
}
"""


def new_banner(items, shown_codes):
    """表格上方小字提示最近一次每周抓新发现的新理财。"""
    vis = [x for x in items if x[0] in shown_codes]
    if not vis:
        return ""
    names = "、".join(f"{x[1]}（{x[0]}）" for x in vis[:8])
    more = f" 等 {len(vis)} 只" if len(vis) > 8 else ""
    day = str(vis[0][4])[:10]
    return (f'<div class="newbar">本周新增 {len(vis)} 只（{day} 抓新）：'
            f'{html.escape(names)}{html.escape(more)}</div>')


def html_page(payload, meta, gen_at, new_html=""):
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AFP_tracker · 采集样本总览（{meta['n']} 只）</title>
<script src="https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.min.js"></script>
<style>{CSS}{DAILY_CSS}</style></head><body><div class="topbar"></div><div class="wrap">
<header><div class="brand"><div class="logo">AFP</div><div>
<h1>采集样本<em>总览</em></h1>
<div class="sub">中国理财网全历史净值 · 累计净值复权 · 按实际天数归一化 · 点击任意行查看净值走势</div>
</div></div><div class="hd-right">
<div class="update-pill">数据更新于 <b>{gen_at}</b></div>
<div class="navtabs">
<a href="daily.html?v=27">当日指标</a>
<a href="catalog.html?v=27" class="on">采集样本总览</a>
</div></div></header>
<div class="cards">
  <div class="card"><div class="v">{meta['n']}</div><div class="l">采集产品总数</div></div>
  <div class="card"><div class="v">{meta['banks']}</div><div class="l">覆盖发行银行</div></div>
  <div class="card"><div class="v">{meta['nav_rows']:,}</div><div class="l">净值记录行数</div></div>
  <div class="card"><div class="v">{meta['min_date'][:7]} ~ {meta['max_date'][:7]}</div><div class="l">净值时间跨度</div></div>
</div>
<div class="panel"><div class="filters">
  <select id="fbank"><option value="">全部发行银行</option></select>
  <select id="fstrat"><option value="">全部策略</option></select>
  <select id="fhold"><option value="">全部持有期</option></select>
  <select id="fsrc"><option value="">全部来源</option><option value="a">中银自家(a)</option><option value="b">中行代销(b)</option></select>
  <input id="fq" placeholder="搜索代码或名称…">
  <span class="cnt">显示 <b id="shown">0</b> / {meta['n']} 只</span>
</div></div>
{new_html}
<div class="panel" style="padding:0">
<div class="tablewrap"><table id="tbl">
<thead><tr>
<th data-k="name">产品名称 / 代码</th>
<th data-k="bank">发行银行</th>
<th data-k="hold">持有期</th>
<th data-k="strategy">策略</th>
<th data-k="count">期数</th>
<th data-k="avg">均万份</th>
<th data-k="sd">日波动</th>
<th data-k="mdd">最大回撤</th>
<th data-k="er">前10/全期</th>
<th data-k="d100">破100天</th>
<th data-k="lag">T+N</th>
<th data-k="dlast">更新日期</th>
<th data-k="first">成立日</th>
</tr></thead><tbody id="tb"></tbody></table></div>
</div>
<div class="note">口径说明：日万份 = 累计净值差 × 10000 ÷ 实际间隔天数（日频/月频统一）；「前10/全期」&gt;1 表示发行初期偏高；「破100天」= 累计万份达 100 所需交易日数，未达则显示「-」；「T+N」= 净值披露滞后工作日数（T+1 为上一工作日净值已披露，按晚间采集日统计）。数据来自离线样本库，仅供研究，不构成投资建议。</div>
</div>
<div class="modal" id="modal"><div class="box">
<div class="hd"><h2 id="mtitle"></h2><span class="close" id="mclose">×</span></div>
<div class="bd"><div class="kv" id="mkv"></div>
<div class="ranges" id="ranges">
  <button data-r="1m">近1月</button><button data-r="3m">近3月</button><button data-r="6m">近6月</button><button data-r="all" class="on">成立以来</button>
</div><div id="chart"></div>
<div class="note">曲线为累计净值（复权，起点约 1.0000）。已做清洗，消除分红除息与月频披露造成的假跳变。</div>
</div></div></div>
<script id="payload" type="application/json">{payload}</script>
<script>
const DATA=JSON.parse(document.getElementById('payload').textContent);
const META=DATA.meta, ROWS=DATA.data;
const $=(s)=>document.querySelector(s);
function fill(sel,arr,label){{const el=$(sel);arr.forEach(v=>{{const o=document.createElement('option');o.value=v;o.textContent=v;el.appendChild(o);}});}}
fill('#fbank',META.banks_list,'');
fill('#fstrat',META.strategies_list,'');
fill('#fhold',META.holds_list,'');
let sortKey='count',sortDir=-1;
{SHARED_JS}
let orderRank=applyShared();
function esc(s){{return String(s).replace(/[&<>"]/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]));}}
function get(){{
  const bank=$('#fbank').value,strat=$('#fstrat').value,hold=$('#fhold').value,
        src=$('#fsrc').value,q=$('#fq').value.trim().toLowerCase();
  let r=ROWS.filter(d=>(!bank||d.bank===bank)&&(!strat||d.strategy===strat)&&(!hold||d.hold===hold)&&(!src||d.src===src)&&
    (!q||d.name.toLowerCase().includes(q)||d.code.toLowerCase().includes(q)));
  if(orderRank){{
    r.sort((a,b)=>((orderRank.has(a.code)?orderRank.get(a.code):1e9)-(orderRank.has(b.code)?orderRank.get(b.code):1e9)));
  }}else{{
    r.sort((a,b)=>{{let x=a[sortKey],y=b[sortKey];if(x==null)x=-1e9;if(y==null)y=-1e9;
      if(typeof x==='string')return sortDir*x.localeCompare(y);return sortDir*(x-y);}});
  }}
  return r;
}}
function render(){{
  const r=get();$('#shown').textContent=r.length;
  const tb=$('#tb');tb.innerHTML=r.map(d=>`<tr data-code="${{esc(d.code)}}">
    <td class="name" title="${{esc(d.name)}}"><b>${{esc(d.name)}}</b> <span class="src ${{d.src}}">${{d.src}}</span><br><span style="color:#8b95a5;font-size:11px">${{esc(d.code)}}</span></td>
    <td><span class="tag b">${{esc(d.bank)}}</span></td>
    <td>${{esc(d.hold)}}</td><td>${{esc(d.strategy)}}</td>
    <td>${{d.count}}</td><td>${{d.avg.toFixed(2)}}</td><td>${{d.sd.toFixed(2)}}</td>
    <td>${{d.mdd.toFixed(2)}}%</td><td>${{d.er.toFixed(2)}}x</td>
    <td>${{d.d100??'-'}}</td><td>${{esc(d.lag||'—')}}</td><td>${{d.dlast||'—'}}</td><td>${{d.first}}</td></tr>`).join('');
  tb.querySelectorAll('tr').forEach(tr=>tr.onclick=()=>openModal(tr.dataset.code));
  saveShared(r);
}}
document.querySelectorAll('th[data-k]').forEach(th=>th.onclick=()=>{{
  const k=th.dataset.k;orderRank=null;if(sortKey===k)sortDir=-sortDir;else{{sortKey=k;sortDir=(k==='name'||k==='bank'||k==='hold'||k==='strategy'||k==='first'||k==='lag'||k==='dlast')?1:-1;}}
  render();
}});
['#fbank','#fstrat','#fhold','#fsrc'].forEach(s=>$(s).onchange=()=>{{orderRank=null;render();}});
$('#fq').oninput=()=>{{orderRank=null;render();}};
let chart=null,curData=null;
function sliceRange(d,r){{
  if(r==='all'||!d.t.length)return [d.t,d.v];
  const m={{'1m':1,'3m':3,'6m':6}}[r]||0;
  const p=d.t[d.t.length-1].split('-');
  const end=new Date(2000+(+p[0]),(+p[1])-1,+p[2]);
  const cut=new Date(end.getFullYear(),end.getMonth()-m,end.getDate());
  const cs=(''+cut.getFullYear()).slice(2)+'-'+String(cut.getMonth()+1).padStart(2,'0')+'-'+String(cut.getDate()).padStart(2,'0');
  let i=d.t.findIndex(x=>x>=cs);
  if(i<0)i=d.t.length-1;
  return [d.t.slice(i),d.v.slice(i)];
}}
function drawChart(){{
  if(!curData)return;
  const r=document.querySelector('#ranges button.on').dataset.r;
  const [t,v]=sliceRange(curData,r);
  chart.setOption({{tooltip:{{trigger:'axis'}},grid:{{left:56,right:20,top:20,bottom:36}},
    xAxis:{{type:'category',data:t,axisLabel:{{fontSize:10}}}},
    yAxis:{{type:'value',name:'净值',scale:true}},
    series:[{{type:'line',data:v,showSymbol:false,smooth:false,
      lineStyle:{{width:2.5,color:'#c8102e'}},
      areaStyle:{{color:new echarts.graphic.LinearGradient(0,0,0,1,[{{offset:0,color:'rgba(200,16,46,.22)'}},{{offset:1,color:'rgba(200,16,46,.01)'}}])}}}}]}},true);
}}
function openModal(code){{
  const d=ROWS.find(x=>x.code===code);if(!d)return;
  curData=d;
  $('#mtitle').textContent=d.name+'（'+d.code+'）';
  const items=[['发行银行',d.bank],['来源',d.src],['持有期',d.hold],['策略',d.strategy],
    ['披露时效',d.lag||'—'],['更新日期',d.dlast||'—'],['成立日',d.first],['最新日',d.last],['期数',d.count],['均万份',d.avg.toFixed(2)],
    ['日波动',d.sd.toFixed(2)],['最大回撤',d.mdd.toFixed(2)+'%'],['前10/全期',d.er.toFixed(2)+'x'],
    ['破50/100/200天',(d.d50??'-')+'/'+(d.d100??'-')+'/'+(d.d200??'-')]];
  $('#mkv').innerHTML=items.map(([k,v])=>`<div class="item"><div class="k">${{k}}</div><div class="v">${{esc(v)}}</div></div>`).join('');
  $('#modal').classList.add('show');
  if(!chart)chart=echarts.init(document.getElementById('chart'));
  drawChart();
  setTimeout(()=>chart.resize(),50);
}}
document.querySelectorAll('#ranges button').forEach(b=>b.onclick=()=>{{
  document.querySelectorAll('#ranges button').forEach(x=>x.classList.remove('on'));
  b.classList.add('on');
  drawChart();
}});
$('#mclose').onclick=()=>$('#modal').classList.remove('show');
$('#modal').onclick=(e)=>{{if(e.target.id==='modal')$('#modal').classList.remove('show');}};
document.addEventListener('keydown',e=>{{if(e.key==='Escape')$('#modal').classList.remove('show');}});
render();
window.addEventListener('resize',()=>{{if(chart)chart.resize();}});
</script></body></html>"""


DAILY_CSS = """
.hd-right{display:flex;flex-direction:column;align-items:flex-end;gap:8px}
.update-pill{font-size:12px;color:var(--sub);background:#fff;border:1px solid var(--line);
  border-radius:20px;padding:5px 12px;box-shadow:var(--shadow)}
.update-pill b{color:var(--brand);font-weight:600}
.newbar{font-size:12px;color:#6b7688;background:#fff9fa;border:1px solid #f3dfe3;
  border-radius:8px;padding:8px 14px;margin:0 0 12px;line-height:1.6}
.navtabs{display:flex;gap:8px}
.navtabs a{text-decoration:none;font-size:13px;font-weight:600;padding:7px 14px;border-radius:8px;
  border:1px solid var(--line);background:#fff;color:#5a6475;transition:.15s}
.navtabs a:hover{border-color:var(--brand);color:var(--brand)}
.navtabs a.on{background:var(--brand);border-color:var(--brand);color:#fff}
td.up,span.up{color:#c8102e;font-weight:650}
td.down,span.down{color:#129961;font-weight:650}
td.flat{color:#8b95a5}
.navval{font-weight:700;color:var(--text)}
"""


def html_daily(payload, meta, gen_at, new_html=""):
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AFP_tracker · 当日净值指标（{meta['n']} 只）</title>
<script src="https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.min.js"></script>
<style>{CSS}{DAILY_CSS}</style></head><body><div class="topbar"></div><div class="wrap">
<header><div class="brand"><div class="logo">AFP</div><div>
<h1>当日净值<em>指标</em></h1>
<div class="sub">当日净值 · 当日万份收益 · 7日/14日均万份收益 · 成立以来年化 · 更新日期　|　点击任意行查看累计净值走势</div>
</div></div><div class="hd-right">
<div class="update-pill">数据更新于 <b>{gen_at}</b></div>
<div class="navtabs">
<a href="daily.html?v=27" class="on">当日指标</a>
<a href="catalog.html?v=27">采集样本总览</a>
</div></div></header>
<div class="cards">
  <div class="card"><div class="v">{meta['n']}</div><div class="l">跟踪产品总数</div></div>
  <div class="card"><div class="v" id="upCnt">-</div><div class="l">当日正收益 / 负收益</div></div>
  <div class="card"><div class="v" id="avgWf">-</div><div class="l">当日均万份收益</div></div>
  <div class="card"><div class="v" id="maxDate">-</div><div class="l">更新日期</div></div>
</div>
<div class="panel"><div class="filters">
  <select id="fbank"><option value="">全部发行银行</option></select>
  <select id="fhold"><option value="">全部持有期</option></select>
  <select id="fsrc"><option value="">全部来源</option><option value="a">中银自家(a)</option><option value="b">中行代销(b)</option></select>
  <input id="fq" placeholder="搜索代码或名称…">
  <span class="cnt">显示 <b id="shown">0</b> / {meta['n']} 只</span>
</div></div>
{new_html}
<div class="panel" style="padding:0">
<div class="tablewrap"><table id="tbl">
<thead><tr>
<th data-k="name">产品名称 / 代码</th>
<th data-k="bank">发行银行</th>
<th data-k="dnav">当日净值</th>
<th data-k="wanfen">当日万份收益</th>
<th data-k="avg7">7日均万份</th>
<th data-k="avg14">14日均万份</th>
<th data-k="annual">成立以来年化</th>
<th data-k="lag">T+N</th>
<th data-k="dlast">更新日期</th>
<th data-k="first">成立日</th>
<th data-k="count">期数</th>
</tr></thead><tbody id="tb"></tbody></table></div>
</div>
<div class="note">口径说明：当日净值=最新单位净值；当日万份收益 = (今累计净值−上累计净值)×10000÷实际间隔天数（复权，消除分红除息与月频披露假跳变）；7日/14日均万份 = 最近 7/14 个披露区间的日万份算术平均；成立以来年化 = (最新累计净值/首期累计净值)^(365/自然日数)−1，需满 7 自然日，单位 %；「T+N」= 净值披露滞后工作日数（T+1 为上一工作日净值已披露，按晚间采集日统计）。<b>涨红跌绿</b>。数据仅供研究，不构成投资建议。</div>
</div>
<div class="modal" id="modal"><div class="box">
<div class="hd"><h2 id="mtitle"></h2><span class="close" id="mclose">×</span></div>
<div class="bd"><div class="kv" id="mkv"></div>
<div class="ranges" id="ranges">
  <button data-r="1m">近1月</button><button data-r="3m">近3月</button><button data-r="6m">近6月</button><button data-r="all" class="on">成立以来</button>
</div><div id="chart"></div>
<div class="note">曲线为累计净值（复权，起点约 1.0000）。</div>
</div></div></div>
<script id="payload" type="application/json">{payload}</script>
<script>
const DATA=JSON.parse(document.getElementById('payload').textContent);
const META=DATA.meta, ROWS=DATA.data;
const $=(s)=>document.querySelector(s);
function fill(sel,arr){{const el=$(sel);arr.forEach(v=>{{const o=document.createElement('option');o.value=v;o.textContent=v;el.appendChild(o);}});}}
fill('#fbank',META.banks_list);fill('#fhold',META.holds_list);
let sortKey='wanfen',sortDir=-1;
{SHARED_JS}
let orderRank=applyShared();
function esc(s){{return String(s).replace(/[&<>"]/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]));}}
function cls(v){{return v==null?'flat':(v>0?'up':(v<0?'down':'flat'));}}
function fmt(v,n){{return v==null?'—':Number(v).toFixed(n);}}
function fmtS(v,n){{return v==null?'—':(v>0?'+':'')+Number(v).toFixed(n);}}
function get(){{
  const bank=$('#fbank').value,hold=$('#fhold').value,src=$('#fsrc').value,q=$('#fq').value.trim().toLowerCase();
  let r=ROWS.filter(d=>(!bank||d.bank===bank)&&(!hold||d.hold===hold)&&(!src||d.src===src)&&
    (!q||d.name.toLowerCase().includes(q)||d.code.toLowerCase().includes(q)));
  if(orderRank){{
    r.sort((a,b)=>((orderRank.has(a.code)?orderRank.get(a.code):1e9)-(orderRank.has(b.code)?orderRank.get(b.code):1e9)));
  }}else{{
    r.sort((a,b)=>{{let x=a[sortKey],y=b[sortKey];if(x==null)x=-1e9;if(y==null)y=-1e9;
      if(typeof x==='string')return sortDir*x.localeCompare(y);return sortDir*(x-y);}});
  }}
  return r;
}}
function render(){{
  const r=get();$('#shown').textContent=r.length;
  let up=0,down=0,sum=0,cnt=0,maxd='';
  r.forEach(d=>{{if(d.wanfen>0)up++;else if(d.wanfen<0)down++;if(d.wanfen!=null){{sum+=d.wanfen;cnt++;}}if(d.dlast>maxd)maxd=d.dlast;}});
  $('#upCnt').innerHTML=`<span class="up">${{up}}</span> / <span class="down">${{down}}</span>`;
  $('#avgWf').textContent=cnt?fmtS(sum/cnt,2):'—';
  $('#maxDate').textContent=maxd||'—';
  $('#tb').innerHTML=r.map(d=>`<tr data-code="${{esc(d.code)}}">
    <td class="name" title="${{esc(d.name)}}"><b>${{esc(d.name)}}</b> <span class="src ${{d.src}}">${{d.src}}</span><br><span style="color:#8b95a5;font-size:11px">${{esc(d.code)}}</span></td>
    <td><span class="tag b">${{esc(d.bank)}}</span></td>
    <td class="navval">${{fmt(d.dnav,4)}}</td>
    <td class="${{cls(d.wanfen)}}">${{fmtS(d.wanfen,4)}}</td>
    <td class="${{cls(d.avg7)}}">${{fmtS(d.avg7,4)}}</td>
    <td class="${{cls(d.avg14)}}">${{fmtS(d.avg14,4)}}</td>
    <td class="${{cls(d.annual)}}">${{fmtS(d.annual,2)}}%</td>
    <td>${{esc(d.lag||'—')}}</td><td>${{d.dlast||'—'}}</td><td>${{d.first}}</td><td>${{d.count}}</td></tr>`).join('');
  tb.querySelectorAll('tr').forEach(tr=>tr.onclick=()=>openModal(tr.dataset.code));
  saveShared(r);
}}
const tb=$('#tb');
document.querySelectorAll('th[data-k]').forEach(th=>th.onclick=()=>{{
  const k=th.dataset.k;orderRank=null;if(sortKey===k)sortDir=-sortDir;else{{sortKey=k;sortDir=(k==='name'||k==='bank'||k==='first'||k==='lag'||k==='dlast')?1:-1;}}
  render();
}});
['#fbank','#fhold','#fsrc'].forEach(s=>$(s).onchange=()=>{{orderRank=null;render();}});
$('#fq').oninput=()=>{{orderRank=null;render();}};
let chart=null,curData=null;
function sliceRange(d,r){{
  if(r==='all'||!d.t.length)return [d.t,d.v];
  const m={{'1m':1,'3m':3,'6m':6}}[r]||0;
  const p=d.t[d.t.length-1].split('-');
  const end=new Date(2000+(+p[0]),(+p[1])-1,+p[2]);
  const cut=new Date(end.getFullYear(),end.getMonth()-m,end.getDate());
  const cs=(''+cut.getFullYear()).slice(2)+'-'+String(cut.getMonth()+1).padStart(2,'0')+'-'+String(cut.getDate()).padStart(2,'0');
  let i=d.t.findIndex(x=>x>=cs);if(i<0)i=d.t.length-1;
  return [d.t.slice(i),d.v.slice(i)];
}}
function drawChart(){{
  if(!curData)return;
  const r=document.querySelector('#ranges button.on').dataset.r;
  const [t,v]=sliceRange(curData,r);
  chart.setOption({{tooltip:{{trigger:'axis'}},grid:{{left:56,right:20,top:20,bottom:36}},
    xAxis:{{type:'category',data:t,axisLabel:{{fontSize:10}}}},
    yAxis:{{type:'value',name:'净值',scale:true}},
    series:[{{type:'line',data:v,showSymbol:false,smooth:false,
      lineStyle:{{width:2.5,color:'#c8102e'}},
      areaStyle:{{color:new echarts.graphic.LinearGradient(0,0,0,1,[{{offset:0,color:'rgba(200,16,46,.22)'}},{{offset:1,color:'rgba(200,16,46,.01)'}}])}}}}]}},true);
}}
function openModal(code){{
  const d=ROWS.find(x=>x.code===code);if(!d)return;
  curData=d;
  $('#mtitle').textContent=d.name+'（'+d.code+'）';
  const items=[['发行银行',d.bank],['来源',d.src],['持有期',d.hold],['当日净值',fmt(d.dnav,4)],
    ['当日万份收益',fmtS(d.wanfen,4)],['7日均万份',fmtS(d.avg7,4)],['14日均万份',fmtS(d.avg14,4)],
    ['成立以来年化',fmtS(d.annual,2)+'%'],['披露时效',d.lag||'—'],['更新日期',d.dlast||'—'],['成立日',d.first],['期数',d.count]];
  $('#mkv').innerHTML=items.map(([k,v])=>`<div class="item"><div class="k">${{k}}</div><div class="v">${{esc(v)}}</div></div>`).join('');
  $('#modal').classList.add('show');
  if(!chart)chart=echarts.init(document.getElementById('chart'));
  drawChart();setTimeout(()=>chart.resize(),50);
}}
document.querySelectorAll('#ranges button').forEach(b=>b.onclick=()=>{{
  document.querySelectorAll('#ranges button').forEach(x=>x.classList.remove('on'));
  b.classList.add('on');drawChart();
}});
$('#mclose').onclick=()=>$('#modal').classList.remove('show');
$('#modal').onclick=(e)=>{{if(e.target.id==='modal')$('#modal').classList.remove('show');}};
document.addEventListener('keydown',e=>{{if(e.key==='Escape')$('#modal').classList.remove('show');}});
render();
window.addEventListener('resize',()=>{{if(chart)chart.resize();}});
</script></body></html>"""


def sync_version_and_entry(n):
    """版本号递增（避开浏览器/Pages 缓存），同步入口页样本数与链接版本。"""
    index = os.path.join(ROOT, "index.html")
    v = 28
    if os.path.exists(index):
        m = re.search(r"\?v=(\d+)", open(index, encoding="utf-8").read())
        if m:
            v = int(m.group(1)) + 1
    for path in (OUT, os.path.join(ROOT, "daily.html"), index):
        if not os.path.exists(path):
            continue
        h = open(path, encoding="utf-8").read()
        h = re.sub(r"\?v=\d+", f"?v={v}", h)
        if path == index:
            h = re.sub(r"(当日净值指标（)\d+(只）)", lambda m: m.group(1) + str(n) + m.group(2), h)
            h = re.sub(r"(采集样本总览（)\d+(只）)", lambda m: m.group(1) + str(n) + m.group(2), h)
        open(path, "w", encoding="utf-8").write(h)
    print(f"版本号与入口页已同步：v{v}，{n} 只")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--srcs", default="a,b", help="纳入的来源，逗号分隔；留空=全部")
    args = ap.parse_args()
    srcs = tuple(s.strip() for s in args.srcs.split(",") if s.strip())
    payload, meta = build(srcs)
    conn = sqlite3.connect(DB)
    found = new_found.load(conn)
    conn.close()
    shown = {d["code"] for d in json.loads(payload)["data"]}
    banner = new_banner(found, shown)
    if banner:
        print(f"本周新增提示：{len([x for x in found if x[0] in shown])} 只")
    gen_at = lag.cn_now().strftime("%Y-%m-%d %H:%M:%S")
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(html_page(payload, meta, gen_at, banner))
    print(f"网页已生成: {OUT} ({os.path.getsize(OUT)/1024/1024:.2f} MB)")
    daily_out = os.path.join(ROOT, "daily.html")
    with open(daily_out, "w", encoding="utf-8") as f:
        f.write(html_daily(payload, meta, gen_at, banner))
    print(f"当日指标页已生成: {daily_out} ({os.path.getsize(daily_out)/1024/1024:.2f} MB)")
    sync_version_and_entry(meta["n"])


if __name__ == "__main__":
    main()
