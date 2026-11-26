"""evidencefork JSON 命令行入口。

用法：
    python -m evidencefork.cli --input problem.json --output result.json
不带 --output 时结果写到标准输出。
"""

import argparse
import json
import sys

from .model import InputError
from .solver import solve


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="evidencefork",
        description="离线取证证据集形式化复核（SAT + 整数差约束求解）")
    parser.add_argument("--input", "-i", required=True,
                        help="取证问题 JSON 文件路径")
    parser.add_argument("--output", "-o",
                        help="结果 JSON 输出路径（缺省输出到 stdout）")
    args = parser.parse_args(argv)

    with open(args.input, "r", encoding="utf-8") as fh:
        problem = json.load(fh)

    try:
        result = solve(problem)
    except InputError as exc:
        print(json.dumps({"status": "input_error", "error": str(exc)},
                         ensure_ascii=False, indent=2))
        return 2

    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
