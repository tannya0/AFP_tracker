"""中行 APP 在售白名单。

口径：a 类(中银理财自家)与 b 类(他行代销)都必须是中行官网「代销理财产品」
板块当期在售清单里的产品，才属于「中行 APP 能买到」的样本。
白名单来自 fetch_networth.parse_daixiao_pages() 抓取的中行官网在售快照。
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "boc_onsale.json")


def load_onsale_codes():
    """返回中行 APP 在售产品代码集合。"""
    if not os.path.exists(CACHE):
        return set()
    with open(CACHE, encoding="utf-8") as f:
        d = json.load(f)
    return set(d.get("codes") or [])


def is_onsale(code):
    return code in load_onsale_codes()


def refresh_onsale():
    """重新抓中行官网在售清单并更新白名单。"""
    import sys
    sys.path.insert(0, os.path.dirname(HERE))
    import datetime
    from fetch_networth import parse_daixiao_pages
    _, cat = parse_daixiao_pages(set())
    cn_today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date()
    out = {"updated": cn_today.isoformat(), "codes": sorted(cat.keys())}
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    return len(out["codes"])
