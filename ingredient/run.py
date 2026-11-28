"""把交接输入（插件清单 + 请求 + 回调 + 返回）接到编译产物上运行。

用法：
    python3 -m ingredient.run --fixtures fixtures
输出一份 JSON 报告：静态/运行时/未成立三档事实、每次调用的边界凭据、
预览、正式签发分组以及被暂停的发布范围。
"""

import argparse
import json
from pathlib import Path

from .compiler import compile_source
from .errors import BoundaryError, SourceError
from .runtime import ExecutionEngine


def _load_fixture(root):
    root = Path(root)
    source = (root / "program.txt").read_text(encoding="utf-8")
    data = json.loads((root / "inputs.json").read_text(encoding="utf-8"))
    return source, data


def run_fixture(root):
    source, data = _load_fixture(root)
    compiled = compile_source(source)
    engine = ExecutionEngine(compiled, data)

    # 静态路线先登记，静态安全部分随时可预览。
    static_items = {item["call"]: item for item in data.get("static_known", [])}
    requests_by_id = {r["id"]: r for r in data["requests"]}
    for item in data.get("static_known", []):
        call = item["call"]
        if call.startswith("preview-"):
            continue
        request = requests_by_id[call]
        engine.attach_static(call, item, request["package"])

    # 开始所有外部调用，冻结边界。
    for request in data["requests"]:
        if request["route"] == "imported":
            engine.start(request)

    # 宿主回调：fixture 里 ask 的语义是“这个批号是否合格”。
    def ask(arg):
        lot = arg.get("lot")
        if lot is None:
            return False
        return any(
            r.get("lot") == lot and r.get("eligible", True)
            for r in data.get("static_known", [])
        ) or any(
            ret.get("lot") == lot and ret.get("eligible", True)
            for ret in data.get("returns", [])
        )

    callback_outcomes = []
    for record in data.get("callbacks", []):
        call_id = record["call"]
        invocation = engine.invocations[call_id]
        guarded = engine.provide_callback(call_id, "ask", ask)
        try:
            # 插件把回调保存到稍后调用；即使发生在换 package 之后，
            # 仍按本次执行冻结的约定核验参数。
            guarded(record["arg"])
            callback_outcomes.append({
                "call": call_id, "status": "accepted",
                "after_package_change": record.get(
                    "after_package_change", False),
                "frozen_package": invocation.contract.package,
            })
        except BoundaryError as exc:
            callback_outcomes.append({
                "call": call_id, "status": exc.kind,
                "message": exc.args[0],
                "after_package_change": record.get(
                    "after_package_change", False),
                "frozen_package": invocation.contract.package,
            })

    # 插件兑现返回；违约只标记该调用，发布阶段再隔离范围。
    return_outcomes = []
    for record in data.get("returns", []):
        call_id = record["call"]
        value = {k: v for k, v in record.items() if k != "call"}
        try:
            engine.fulfill(call_id, value)
            return_outcomes.append({"call": call_id, "status": "fulfilled"})
        except BoundaryError as exc:
            return_outcomes.append({
                "call": call_id, "status": exc.kind,
                "message": exc.args[0],
            })

    previews = engine.preview(
        "table",
        [item for key, item in static_items.items()
         if key.startswith("preview-")],
    )
    table = engine.publish("table", data["groups"])

    return {
        "compile_report": compiled.report(),
        "callbacks": callback_outcomes,
        "returns": return_outcomes,
        "previews": previews,
        "published_sections": table.sections,
        "held_ranges": table.held,
        "credentials": [
            engine.identify_legacy_artifact(call_id)
            for call_id in engine.invocations
            if engine.identify_legacy_artifact(call_id) is not None
        ],
    }


def compile_only(root):
    """发布员视角：只编译下一套声明与插件清单，给出三档约束报告。"""
    source, data = _load_fixture(root)
    compiled = compile_source(source)
    report = compiled.report()
    report["plugin_inventory"] = data.get("plugins", [])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "compile"], nargs="?",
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
        raise SystemExit(1)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
