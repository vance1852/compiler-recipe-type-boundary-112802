#!/usr/bin/env python3
"""发布员命令行入口（适配 python3 -I 隔离运行）。

    python3 -I publish.py compile --fixtures fixtures   # 只编译并出三档报告
    python3 -I publish.py run     --fixtures fixtures   # 编译并驱动整套输入
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ingredient.errors import BoundaryError, SourceError
from ingredient.run import compile_only, run_fixture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["compile", "run"], nargs="?",
                        default="run")
    parser.add_argument("--fixtures", default="fixtures")
    args = parser.parse_args()
    try:
        if args.action == "compile":
            report = compile_only(args.fixtures)
        else:
            report = run_fixture(args.fixtures)
    except SourceError as exc:
        print(json.dumps({"class": "source_error", "message": str(exc)},
                         ensure_ascii=False, indent=2))
        return 1
    except BoundaryError as exc:
        print(json.dumps(exc.as_report(), ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
