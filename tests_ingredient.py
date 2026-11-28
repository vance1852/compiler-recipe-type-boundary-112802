"""配料声明编译器与运行时的行为测试。

覆盖：源语言错误与边界错误三分、按型别筛选的静态/运行时/未成立判定、
回调域逆变核验、版本钉住的延迟与嵌套回调、整箱单位违约、分组批号一致性、
静态预览与失败范围隔离、凭据回查。
"""

import unittest

from ingredient import (
    CallbackArgError,
    ExecutionEngine,
    PluginContractError,
    SourceError,
    compile_source,
)

PROGRAM = """
type Amount[U] = Quantity where unit == U
type Portion = {lot: Text, eligible: Bool, weight: Amount[g], note: Text?, ..extra}
extern legacy@1 : Dynamic
fragment preview[T <: Portion](p: T) : Text
fragment imported(ask: (Lot -> Bool), source: Dynamic) : Portion
  := legacy.resolve(ask, source)
publish table using preview, imported
"""


def engine(program=PROGRAM, plugins=None):
    compiled = compile_source(program)
    plugins = plugins or [
        {"name": "legacy", "version": 1, "input": "opaque", "output": "Portion"},
        {"name": "legacy", "version": 2, "input": "lot-id", "output": "Portion"},
    ]
    return ExecutionEngine(compiled, {"plugins": plugins})


GOOD_PORTION = {
    "lot": "T2", "eligible": True,
    "weight": {"value": 500, "unit": "g"},
}


class ParserSourceTests(unittest.TestCase):
    def test_unknown_type_is_source_error(self):
        with self.assertRaises(SourceError):
            compile_source("type X = NotAType\n")

    def test_bad_arity_is_source_error(self):
        with self.assertRaises(SourceError):
            compile_source(
                "type Amount[U] = Quantity where unit == U\n"
                "type Bad = {w: Amount}\n"
            )

    def test_duplicate_declaration_is_source_error(self):
        with self.assertRaises(SourceError):
            compile_source("type X = Text\ntype X = Bool\n")

    def test_publish_unknown_fragment(self):
        with self.assertRaises(SourceError):
            compile_source(
                "fragment f() : Text\npublish table using ghost\n"
            )

    def test_constraint_path_must_exist(self):
        with self.assertRaises(SourceError):
            compile_source(
                "type Amount[U] = Quantity where missing == U\n"
            )


class CompilerFactsTests(unittest.TestCase):
    def setUp(self):
        self.report = compile_source(PROGRAM).report()

    def test_findings_split_into_three_buckets(self):
        summary = self.report["summary"]
        self.assertGreater(summary["static"], 0)
        # Dynamic extern 产生运行时事实；可选 note 产生未成立事实。
        self.assertGreater(summary["runtime"], 0)
        self.assertGreater(summary["missing"], 0)

    def test_optional_field_is_missing_not_denied(self):
        missing = [f for f in self.report["findings"]
                   if f["status"] == "missing"]
        self.assertTrue(any(f["path"] == ["note"] for f in missing))

    def test_dynamic_is_never_static(self):
        extern_facts = [f for f in self.report["findings"]
                        if f["scope"] == "extern"]
        self.assertTrue(extern_facts)
        self.assertTrue(all(f["status"] == "runtime" for f in extern_facts))

    def test_static_route_not_rejected_by_shared_dynamic_route(self):
        # preview 是纯静态片段，其 Text 结果仍判为 static。
        preview = self.report["fragments"]["preview"]
        self.assertEqual(preview["result"], {"kind": "con", "name": "Text"})
        self.assertNotIn("source", preview["dynamic_arguments"])

    def test_unit_constraint_registered(self):
        portion = self.report["types"]["Portion"]
        weight = next(f for f in portion["fields"] if f["name"] == "weight")
        self.assertEqual(weight["type"]["where"]["expected"]["name"], "g")


class CallbackDomainTests(unittest.TestCase):
    def test_callback_must_accept_whole_domain(self):
        # 声明域是开放 Lot 记录；只接受具体 Text 批号的回调更窄。
        compiled = compile_source(PROGRAM)
        narrower = compiled._resolve  # 构造一个具体 Text 型别
        from ingredient.model import TCon
        lot_fun = compiled.fragment_value_type("imported", "ask")
        # 候选参数为 Text，比 Lot 记录域窄。
        self.assertTrue(compiled.is_narrower(TCon("Text"), lot_fun.params[0]))
        # 同域不窄。
        self.assertFalse(
            compiled.is_narrower(lot_fun.params[0], lot_fun.params[0])
        )

    def test_runtime_callback_arg_out_of_domain(self):
        e = engine()
        e.start({"id": "B", "package": 1, "lot": "T2", "route": "imported"})
        guarded = e.provide_callback("B", "ask", lambda arg: True)
        # 合法批号参数通过。
        self.assertTrue(guarded({"lot": "T2"}))
        # 只给 crate、缺 lot 身份 -> 使用方错误，而非插件违约。
        with self.assertRaises(CallbackArgError):
            guarded({"crate": "N9"})

    def test_wrong_arg_class_distinct_from_plugin_failure(self):
        e = engine()
        e.start({"id": "B", "package": 1, "lot": "T2", "route": "imported"})
        guarded = e.provide_callback("B", "ask", lambda arg: True)
        try:
            guarded({"crate": "N9"})
        except PluginContractError:
            self.fail("回调入参错误不应归类为插件违约")
        except CallbackArgError:
            pass


class VersionPinningTests(unittest.TestCase):
    def test_late_callback_uses_frozen_contract(self):
        e = engine()
        invocation = e.start(
            {"id": "B", "package": 1, "lot": "T2", "route": "imported"}
        )
        # 换发布包之后才到达的回调，仍按 package 1 的约定。
        e.provide_callback("B", "ask", lambda arg: True)
        guarded = invocation.callbacks["ask"]
        # 即便“现在”已是 package 2，冻结约定仍是 package 1。
        self.assertEqual(invocation.contract.package, 1)
        self.assertEqual(invocation.contract.unit_scope, ("g",))
        self.assertTrue(guarded({"lot": "T2"}))

    def test_nested_callback_keeps_boundary(self):
        # 声明一个返回回调的高阶回调：Lot -> (Lot -> Bool)。
        program = (
            "type Amount[U] = Quantity where unit == U\n"
            "type Portion = {lot: Text, weight: Amount[g], ..extra}\n"
            "extern legacy@1 : Dynamic\n"
            "fragment imported(ask: (Lot -> (Lot -> Bool)), "
            "source: Dynamic) : Portion\n"
            "  := legacy.resolve(ask, source)\n"
        )
        e = engine(program)
        e.start({"id": "C", "package": 2, "lot": "T2",
                 "route": "imported"})

        def inner(arg):
            return True

        def outer(arg):
            return inner

        guarded_outer = e.provide_callback("C", "ask", outer)
        guarded_inner = guarded_outer({"lot": "T2"})
        # 嵌套回调仍是带边界的包装，越界参数照样被拦。
        self.assertIsNotNone(guarded_inner)
        self.assertTrue(guarded_inner({"lot": "T2"}))
        with self.assertRaises(CallbackArgError):
            guarded_inner({"crate": "X"})

    def test_plugin_can_defer_then_call_callback(self):
        e = engine()
        e.start({"id": "B", "package": 1, "lot": "T2",
                 "route": "imported"})
        saved = {}
        guarded = e.provide_callback(
            "B", "ask", lambda arg: arg.get("lot") == "T2"
        )
        # 插件先把回调存起来，本拍不返回任何字段。
        saved["later"] = guarded
        # 稍后调用，约定不变。
        self.assertTrue(saved["later"]({"lot": "T2"}))


class FulfillmentTests(unittest.TestCase):
    def test_case_unit_breaches_gram_contract(self):
        e = engine()
        e.start({"id": "B", "package": 1, "lot": "T2", "route": "imported"})
        case = {**GOOD_PORTION, "weight": {"value": 2, "unit": "case"}}
        with self.assertRaises(PluginContractError) as ctx:
            e.fulfill("B", case)
        self.assertIn("g", str(ctx.exception))
        self.assertEqual(e.invocations["B"].status, "failed")

    def test_good_return_fulfills_and_issues_credential(self):
        e = engine()
        e.start({"id": "C", "package": 2, "lot": "T2", "route": "imported"})
        e.fulfill("C", GOOD_PORTION)
        credential = e.lookup_credential("C")
        self.assertEqual(credential["plugin_version"], 2)
        self.assertEqual(credential["units"], ["g"])
        self.assertEqual(credential["data_scope"], "lot-id")

    def test_missing_required_field_is_contract_error(self):
        e = engine()
        e.start({"id": "C", "package": 2, "lot": "T2", "route": "imported"})
        with self.assertRaises(PluginContractError):
            e.fulfill("C", {"lot": "T2", "eligible": True})

    def test_closed_record_rejects_extra(self):
        e = engine()
        compiled = compile_source("type Box = {a: Text}\n")
        with self.assertRaises(PluginContractError):
            compiled.check_value(
                compiled.closed_view("Box"), {"a": "x", "b": 1}
            )

    def test_open_record_allows_extra(self):
        e = engine()
        e.start({"id": "C", "package": 2, "lot": "T2", "route": "imported"})
        value = {**GOOD_PORTION, "supplier": "north"}
        # Portion 是 ..extra 开放记录，不应抛错。
        e.fulfill("C", value)


class PublishIsolationTests(unittest.TestCase):
    def _two_calls(self):
        e = engine()
        e.start({"id": "B", "package": 1, "lot": "T2", "route": "imported"})
        e.start({"id": "C", "package": 2, "lot": "T2", "route": "imported"})
        case = {**GOOD_PORTION, "lot": "T2",
                "weight": {"value": 2, "unit": "case"}}
        try:
            e.fulfill("B", case)
        except PluginContractError:
            pass
        e.fulfill("C", GOOD_PORTION)
        return e

    def test_failure_holds_only_dependent_range(self):
        e = self._two_calls()
        table = e.publish("table", [
            {"id": "linked", "members": ["B"], "requires_shared_lot": True},
            {"id": "separate", "members": ["C"],
             "requires_shared_lot": False},
        ])
        self.assertIn("linked", table.held)
        self.assertIn("separate", table.sections)

    def test_shared_lot_group_rejects_mixed_lots(self):
        e = engine()
        e.attach_static("A", {"lot": "T1", "eligible": True,
                              "weight": {"value": 1, "unit": "g"}}, 1)
        e.start({"id": "C", "package": 2, "lot": "T2", "route": "imported"})
        e.fulfill("C", GOOD_PORTION)
        table = e.publish("table", [
            {"id": "linked", "members": ["A", "C"],
             "requires_shared_lot": True},
        ])
        self.assertIn("linked", table.held)
        self.assertEqual(table.held["linked"][0]["reason"], "lot_mismatch")

    def test_same_lot_group_publishes(self):
        e = engine()
        e.attach_static("A", {"lot": "T2", "eligible": True,
                              "weight": {"value": 1, "unit": "g"}}, 1)
        e.start({"id": "C", "package": 2, "lot": "T2", "route": "imported"})
        e.fulfill("C", GOOD_PORTION)
        table = e.publish("table", [
            {"id": "linked", "members": ["A", "C"],
             "requires_shared_lot": True},
        ])
        self.assertIn("linked", table.sections)
        self.assertEqual(len(table.sections["linked"]), 2)


class PreviewTests(unittest.TestCase):
    def test_static_preview_available_before_dynamic_returns(self):
        e = engine()
        e.start({"id": "B", "package": 1, "lot": "T2", "route": "imported"})
        # 插件尚未返回，静态部分已可预览。
        previews = e.preview("table", [
            {"call": "preview-B", **GOOD_PORTION},
        ])
        self.assertIn("preview-B", previews)

    def test_preview_rejects_value_violating_type(self):
        e = engine()
        e.start({"id": "B", "package": 1, "lot": "T2", "route": "imported"})
        previews = e.preview("table", [
            {"call": "preview-B", "lot": "T2", "eligible": "yes",
             "weight": {"value": 1, "unit": "g"}},
        ])
        self.assertEqual(previews, {})


class CredentialLookupTests(unittest.TestCase):
    def test_identify_legacy_artifact_and_boundary(self):
        e = engine()
        e.start({"id": "C", "package": 2, "lot": "T2", "route": "imported"})
        e.fulfill("C", GOOD_PORTION)
        artifact = e.identify_legacy_artifact("C")
        self.assertEqual(artifact["artifact"], "legacy@2#pkg2")
        self.assertEqual(artifact["boundary_convention"]["units"], ["g"])
        self.assertEqual(
            artifact["boundary_convention"]["data_scope"], "lot-id"
        )

    def test_unknown_call_returns_none(self):
        e = engine()
        self.assertIsNone(e.identify_legacy_artifact("ghost"))


if __name__ == "__main__":
    unittest.main()
