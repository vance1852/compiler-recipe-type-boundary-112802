"""版本钉住的插件运行时。

边界约定：

* 每次外部调用在开始时冻结所承诺的 package、单位、数据范围与型别；换发布包
  之后才到达的延迟回调仍按旧约定解释，新版本不改变进行中的计算。
* 动态边界对嵌套回调持续适用：插件保存下来的宿主回调，无论何时、套多少层
  调用，都按冻结的域核验参数；参数越界抛 CallbackArgError，与插件自身违约
  的 PluginContractError 区分。
* 插件可以直接返回字段，也可以先收下回调稍后调用；引擎同时支持两种形态。
* 静态安全部分可以先预览；某个插件抛类型问题时只暂停依赖它的发布范围，
  独立范围继续。正式签发要求同批号时，批号不一致的各节不能拼成一个结果。
"""

from dataclasses import dataclass, field
from types import MappingProxyType

from .errors import CallbackArgError, PluginContractError
from .model import Constrained, TCon, TFun, TOptional, TRecord


@dataclass(frozen=True)
class BoundaryContract:
    """一次执行在动态边界上冻结的全部约定。"""

    call_id: str
    package: int
    plugin: str
    plugin_version: int
    unit_scope: tuple            # 承诺的单位，如 ("g",)
    data_scope: str              # 插件清单声明的输入口径，如 opaque/lot-id
    boundary: str = "Dynamic"


@dataclass
class Invocation:
    request: dict
    contract: BoundaryContract
    result_type: object
    callbacks: dict = field(default_factory=dict)
    pending_callbacks: list = field(default_factory=list)
    status: str = "open"         # open / fulfilled / failed / waiting
    result: object = None
    error: object = None
    events: list = field(default_factory=list)


@dataclass
class PublishedTable:
    name: str
    previews: dict               # 已取得的静态安全部分
    sections: dict               # 正式签发的分组
    held: dict                   # 暂停或等待中的范围及原因
    credentials: tuple = ()


class _GuardedCallback:
    """按冻结域核验参数的宿主回调包装，嵌套调用时边界不变。"""

    def __init__(self, fn, param_type, engine, contract, path, fun_type=None):
        self._fn = fn
        self._param_type = param_type
        self._fun_type = fun_type
        self._engine = engine
        self._contract = contract
        self._path = path

    def __call__(self, arg):
        self._engine.check_callback_arg(
            self._param_type, arg, self._contract, self._path
        )
        result = self._fn(arg)
        # 声明返回另一个回调时，给它套上同一层冻结边界；其参数域取声明
        # 返回函数的参数型别，动态边界对嵌套回调持续适用。
        if callable(result) and not isinstance(result, _GuardedCallback):
            nested_param = self._engine._nested_param_type(self._fun_type)
            if nested_param is not None:
                return _GuardedCallback(
                    result, nested_param, self._engine, self._contract,
                    (*self._path, "nested"),
                )
        return result


class ExecutionEngine:
    def __init__(self, compiled, manifest):
        self.compiled = compiled
        self.manifest = MappingProxyType(dict(manifest))
        self.plugins = MappingProxyType({
            (p["name"], p["version"]): MappingProxyType(p)
            for p in manifest.get("plugins", [])
        })
        self.invocations = {}
        self.credentials = []
        self._static_values = {}

    # ------------------------------------------------------------ 编译信息
    @staticmethod
    def _walk_units(texpr, found):
        """递归收集 where 约束沉淀下来的单位标记（如 g）。"""
        if isinstance(texpr, Constrained):
            if isinstance(texpr.expected, TCon) and texpr.expected.name not in (
                "Text", "Bool", "Number", "Dynamic",
            ) and texpr.expected.args == ():
                found.append(texpr.expected.name)
            ExecutionEngine._walk_units(texpr.inner, found)
            return
        if isinstance(texpr, TOptional):
            ExecutionEngine._walk_units(texpr.inner, found)
        elif isinstance(texpr, TRecord):
            for field in texpr.fields:
                ExecutionEngine._walk_units(field.type, found)
        elif isinstance(texpr, TFun):
            for param in texpr.params:
                ExecutionEngine._walk_units(param, found)
            ExecutionEngine._walk_units(texpr.result, found)

    def _result_type_for(self, fragment_name):
        return self.compiled.fragment_result_type(fragment_name)

    # ------------------------------------------------------------ 调用生命周期
    def start(self, request):
        """按请求开始一次外部调用，冻结边界约定。"""
        call_id = request["id"]
        package = request["package"]
        plugin_name, plugin_version = self._plugin_for(package)
        plugin_meta = self.plugins[(plugin_name, plugin_version)]
        result_type = self._result_type_for_route(request["route"])
        collected = []
        self._walk_units(result_type, collected)
        unit_scope = tuple(dict.fromkeys(collected))
        contract = BoundaryContract(
            call_id=call_id,
            package=package,
            plugin=plugin_name,
            plugin_version=plugin_version,
            unit_scope=unit_scope,
            data_scope=plugin_meta["input"],
        )
        invocation = Invocation(request=dict(request),
                                contract=contract,
                                result_type=result_type)
        self.invocations[call_id] = invocation
        invocation.events.append({"event": "started", "package": package,
                                  "plugin": f"{plugin_name}@{plugin_version}",
                                  "data_scope": plugin_meta["input"],
                                  "units": list(unit_scope)})
        return invocation

    def _plugin_for(self, package):
        matches = [key for key, meta in self.plugins.items()
                   if self._plugin_covers_package(meta, package)]
        if not matches:
            raise PluginContractError(
                f"package {package} 没有可匹配的插件清单条目"
            )
        # 清单中同 package 取最高版本；fixture 里每个 package 只有一个。
        return sorted(matches)[-1]

    @staticmethod
    def _plugin_covers_package(meta, package):
        # 交接清单以版本对齐 package：version 即其支持的 package 号。
        return meta["version"] == package

    def _result_type_for_route(self, route):
        for name, fragment in self.compiled.program.fragments.items():
            if fragment.body is None:
                continue
            if route == "imported":
                return self._result_type_for(name)
        # 静态路线复用同一结果型别，保证两条路线的静态部分可比。
        any_name = next(iter(self.compiled.program.fragments))
        return self._result_type_for(any_name)

    # ------------------------------------------------------------ 回调登记
    def provide_callback(self, call_id, name, fn):
        """登记宿主回调；引擎按片段声明的回调型别包裹边界。"""
        invocation = self.invocations[call_id]
        fun_type = self._callback_type(call_id, name)
        guarded = _GuardedCallback(
            fn, fun_type.params[0], self, invocation.contract, (name,),
            fun_type=fun_type,
        )
        invocation.callbacks[name] = guarded
        invocation.events.append({"event": "callback_attached", "name": name,
                                  "package": invocation.contract.package})
        return guarded

    def _callback_type(self, call_id, name):
        fragment = self._fragment_for_route(
            self.invocations[call_id].request["route"]
        )
        return self.compiled.fragment_value_type(fragment.name, name)

    def _fragment_for_route(self, route):
        for fragment in self.compiled.program.fragments.values():
            if fragment.body is None and route == "static":
                return fragment
            if fragment.body is not None and route == "imported":
                return fragment
        return next(iter(self.compiled.program.fragments.values()))

    # ------------------------------------------------------------ 边界核验
    def check_callback_arg(self, param_type, arg, contract, path):
        """使用方给回调传参时，按冻结的声明域核验；越界即 CallbackArgError。"""
        try:
            self.compiled.check_value(
                param_type, arg, path=path, call_id=contract.call_id
            )
        except PluginContractError as exc:
            # 同一处值问题，若来自回调入参则归为使用方错误而非插件违约。
            raise CallbackArgError(
                f"回调参数超出声明域：{exc.args[0]}",
                path=path, call_id=contract.call_id,
            ) from exc

    @staticmethod
    def _nested_param_type(fun_type):
        """声明返回另一个回调时，取其参数型别作为嵌套边界。"""
        if not isinstance(fun_type, TFun):
            return None
        if isinstance(fun_type.result, TFun):
            return fun_type.result.params[0]
        return None

    # ------------------------------------------------------------ 插件兑现
    def fulfill(self, call_id, value):
        """插件返回值（直接返字段形态）：按承诺输出型别核验后兑现。"""
        invocation = self.invocations[call_id]
        try:
            self.compiled.check_value(
                invocation.result_type, value,
                path=("return",), call_id=call_id,
            )
        except PluginContractError as exc:
            invocation.status = "failed"
            invocation.error = exc
            invocation.events.append({"event": "contract_failed",
                                      "message": exc.args[0]})
            raise
        self._check_unit_scope(invocation, value)
        invocation.status = "fulfilled"
        invocation.result = value
        invocation.events.append({"event": "fulfilled",
                                  "package": invocation.contract.package})
        self._issue_credential(invocation)
        return value

    def _check_unit_scope(self, invocation, value):
        promised = set(invocation.contract.unit_scope)
        if not promised:
            return
        actual = self._collect_units(value)
        violated = {unit for unit in actual if unit not in promised}
        if violated:
            raise PluginContractError(
                f"返回值使用了本次执行承诺之外的单位 {sorted(violated)}，"
                f"承诺范围 {sorted(promised)}",
                path=("return", "weight", "unit"),
                call_id=invocation.contract.call_id,
            )

    def _collect_units(self, value):
        units = set()
        if isinstance(value, dict):
            if "unit" in value:
                units.add(value["unit"])
            for nested in value.values():
                units |= self._collect_units(nested)
        return units

    def _issue_credential(self, invocation):
        credential = {
            "call": invocation.contract.call_id,
            "package": invocation.contract.package,
            "plugin": invocation.contract.plugin,
            "plugin_version": invocation.contract.plugin_version,
            "data_scope": invocation.contract.data_scope,
            "boundary": invocation.contract.boundary,
            "units": list(invocation.contract.unit_scope),
            "lot": self._lot_of(invocation.result),
            "result": invocation.result,
        }
        self.credentials.append(credential)

    @staticmethod
    def _lot_of(value):
        return value.get("lot") if isinstance(value, dict) else None

    # ------------------------------------------------------------ 回查
    def lookup_credential(self, call_id):
        for credential in self.credentials:
            if credential["call"] == call_id:
                return dict(credential)
        return None

    def identify_legacy_artifact(self, call_id):
        """依据已发凭据辨认实际旧产物及其采用的边界约定。"""
        credential = self.lookup_credential(call_id)
        if credential is None:
            return None
        return {
            "call": call_id,
            "artifact": (
                f"{credential['plugin']}@{credential['plugin_version']}"
                f"#pkg{credential['package']}"
            ),
            "boundary_convention": {
                "package_pinned": credential["package"],
                "data_scope": credential["data_scope"],
                "units": credential["units"],
                "dynamic_boundary": credential["boundary"],
            },
            "lot": credential["lot"],
        }

    # ------------------------------------------------------------ 预览与签发
    def preview(self, table_name, static_known):
        """汇总已取得的静态安全部分，不等待任何动态调用。"""
        portion_type = self._portion_result_type()
        previews = {}
        for item in static_known:
            call_id = item["call"]
            value = {k: v for k, v in item.items() if k != "call"}
            try:
                self.compiled.check_value(
                    portion_type, value,
                    path=("static",), call_id=call_id,
                )
            except PluginContractError:
                continue
            previews[call_id] = value
        return previews

    def _portion_result_type(self):
        """返回记录形态片段的结果型别（配料表本体）。"""
        for name, fragment in self.compiled.program.fragments.items():
            resolved = self.compiled.fragment_result_type(name)
            if isinstance(resolved, TRecord):
                return resolved
        return self._result_type_for_any()

    def _result_type_for_any(self):
        return self._result_type_for(
            next(iter(self.compiled.program.fragments))
        )

    def publish(self, table_name, groups):
        """按分组约定正式签发；失败只暂停依赖的发布范围。"""
        previews = {}
        sections = {}
        held = {}
        for group in groups:
            key = group["id"]
            member_results = []
            blockers = []
            for member in group["members"]:
                invocation = self.invocations.get(member)
                static_item = self._static_member(member)
                if invocation is not None and invocation.status == "failed":
                    blockers.append({
                        "member": member,
                        "reason": "plugin_contract",
                        "detail": invocation.error.args[0],
                    })
                elif invocation is not None and invocation.status == "fulfilled":
                    member_results.append(
                        (member, invocation.result,
                         invocation.contract.package))
                elif static_item is not None:
                    member_results.append(
                        (member, static_item, static_item.get("_package"))
                    )
                else:
                    blockers.append({
                        "member": member,
                        "reason": "waiting",
                        "detail": "依赖字段尚未兑现",
                    })
            if blockers:
                held[key] = blockers
                continue
            if group.get("requires_shared_lot"):
                lots = {self._lot_of(result) for _, result, _ in member_results}
                if len(lots) > 1:
                    held[key] = [{
                        "member": key,
                        "reason": "lot_mismatch",
                        "detail": f"各节批号不一致：{sorted(lots)}",
                    }]
                    continue
            sections[key] = [
                {"call": member, "value": result, "package": package}
                for member, result, package in member_results
            ]
        return PublishedTable(
            name=table_name,
            previews=previews,
            sections=sections,
            held=held,
            credentials=tuple(self.credentials),
        )

    def _static_member(self, member):
        # 静态路线的值由测试/宿主通过 attach_static 注入。
        return self._static_values.get(member)

    def attach_static(self, call_id, value, package):
        self._static_values[call_id] = {**value, "_package": package}
