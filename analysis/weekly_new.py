#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每周一次抓取新的合规理财产品（a 类 + 指定 9 家他行代销 b 类）。

口径与既有样本完全一致：
  - a/b 都必须在中行 APP 在售白名单内（先刷新白名单）；
  - 排除外币、成立日早于 2025-01-01、封闭、期限>90天、现金管理类、
    对公/机构专属、低频披露产品；
  - b 类只考虑交银、信银、招银、浦银、光大、兴银、汇华、中邮、建信 9 家；
  - 已有样本自动跳过（断点续传），最后统一刷新历史并重建网页。

用法：python3 analysis/weekly_new.py
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BANKS = "交银理财,信银理财,招银理财,浦银理财,光大理财,兴银理财,汇华理财,中邮理财,建信理财"


def run(args):
    print("\n>>> " + " ".join(args), flush=True)
    r = subprocess.run([sys.executable] + args, cwd=ROOT)
    if r.returncode != 0:
        raise SystemExit(f"步骤失败（退出码 {r.returncode}）: {' '.join(args)}")


def main():
    print("=== 每周新样本采集开始 ===", flush=True)
    # 1) 刷新中行 APP 在售白名单
    run(["-c", "import sys;sys.path.insert(0,'analysis');from onsale import refresh_onsale;"
                "print('在售白名单:', refresh_onsale(), '只')"])
    # 2) a 类：中银理财自家且中行可买
    run(["analysis/collect_samples.py", "--limit", "0", "--sleep", "0.8"])
    # 3) b 类：指定 9 家他行且中行可买
    run(["analysis/collect_b.py", "--limit", "0", "--banks", BANKS, "--sleep", "0.8"])
    # 4) 21 支自选补齐（不做无银行限制的相近扩展）
    run(["analysis/collect_ref.py", "--only-ref", "--sleep", "0.8"])
    # 5) 刷新全部样本的历史净值并重建网页
    run(["analysis/refresh_daily.py", "--workers", "8", "--sleep", "0.2"])
    print("=== 每周新样本采集完成 ===", flush=True)


if __name__ == "__main__":
    main()
