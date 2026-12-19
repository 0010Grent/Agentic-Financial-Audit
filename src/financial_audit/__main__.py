"""Run from the repository root, where the synthetic CSVs live."""

import argparse
import csv
import json
import math
from pathlib import Path

from .audit import audit
from .sources import COMPANY, CUTOFF, PERIOD, SAMPLE, Query


def main():
    p = argparse.ArgumentParser(description="财报风险筛查与证据核验")
    p.add_argument("--case", choices=list("ABCD"), default="A")
    p.add_argument("--company", default=COMPANY)
    p.add_argument("--period", default=PERIOD)
    p.add_argument("--as-of", default=CUTOFF)
    p.add_argument("--data", type=Path, default=SAMPLE)
    p.add_argument("--output", type=Path, help="另存 JSON，已有文件不覆盖")
    p.add_argument("--model", type=Path, help="本地模型目录")
    p.add_argument("--timeout", type=float, default=60)
    p.add_argument(
        "--serve", action="store_true", help="本机交互演示，仅使用内置合成样例和规则"
    )
    args = p.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        p.error("超时秒数必须为正数")
    if not args.data.is_dir():
        p.error("请从仓库根目录运行或指定 --data")
    if args.serve:
        if args != p.parse_args(["--serve"]):
            p.error("--serve 请单独使用")
        from .web import serve

        serve()
        return
    try:
        result = audit(
            args.case,
            Query(args.company, args.period, args.as_of),
            args.data,
            model_path=args.model,
            timeout=args.timeout,
        )
        text = json.dumps(result, indent=2, ensure_ascii=False)
        if args.output:
            with args.output.open("x", encoding="utf-8") as out:
                print(text, file=out)
        print(text)
    except (ValueError, OSError, csv.Error) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
