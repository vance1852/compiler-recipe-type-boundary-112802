"""把声明程序解析为带型别事实的编译产物。

静态结论分三档：

* static    —— 该字段/约束在声明内已被证明，不依赖任何动态值；
* runtime   —— 边界是 Dynamic，只能等插件返回后按插件承诺的输出核验；
* missing   —— 既无静态证据，也没有动态来源覆盖，约束尚未成立。

Dynamic 永远不会被当成已证明；但静态路线不会因为共享定义里另有一条
Dynamic 路线而被拒（按型别筛选后各自独立判定）。
"""

from .errors import SourceError
from .model import (
    CallExpr,
    Constrained,
    RecordField,
    TCon,
    TFun,
    TOptional,
    TRecord,
)
from .parser import parse


def _builtin_records():
    return {
        "Quantity": TRecord(
            (
                RecordField("value", TCon("Number")),
                RecordField("unit", TCon("Text")),
            ),
            open=False,
        ),
        # Lot 携带必填批号身份，其余键开放（..extra）。
        "Lot": TRecord(
            (RecordField("lot", TCon("Text")),),
            open=True,
        ),
    }


PRIMITIVES = {"Text", "Bool", "Number"}


class CompiledProgram:
    def __init__(self, program):
        self.program = program
        self.builtin_records = _builtin_records()
        self.findings = []
        self.fragment_facts = {}
        self.extern_facts = {}
        self._validate()
        self._analyze()

    # ---------------------------------------------------------- 查找与解析
    def lookup_type_decl(self, name):
        return self.program.types.get(name)

    def closed_view(self, name):
        """类型的可分析闭式视图；泛型别名用形参同名标记占位实例化。"""
        decl = self.program.types[name]
        if not decl.params:
            return self._resolve(TCon(name))
        marker_args = tuple(TCon(p.name) for p in decl.params)
        return self._resolve(TCon(name, marker_args), allow_marker=True)

    def _resolve(self, texpr, mapping=None, seen=None, allow_marker=False):
        """把类型表达式解析成可比较的“闭式”结构。

        mapping 把类型形参名映射到实参类型；别名被展开，where 约束沉淀为
        Constrained 包装；形参以 TCon(name) 残留，由调用方决定如何比较。
        allow_marker 仅在泛型实参位置为真：此时裸标识符（如 g）作为单位
        标记保留，其他位置的未知型别仍是源语言错误。
        """
        mapping = mapping or {}
        seen = seen or frozenset()
        if isinstance(texpr, TOptional):
            return TOptional(self._resolve(
                texpr.inner, mapping, seen, allow_marker))
        if isinstance(texpr, TRecord):
            return TRecord(
                tuple(
                    RecordField(f.name,
                                self._resolve(f.type, mapping, seen,
                                              allow_marker),
                                f.optional, f.line)
                    for f in texpr.fields
                ),
                texpr.open,
            )
        if isinstance(texpr, TFun):
            return TFun(
                tuple(self._resolve(p, mapping, seen, allow_marker)
                      for p in texpr.params),
                self._resolve(texpr.result, mapping, seen, allow_marker),
                texpr.optional_params,
                texpr.optional_result,
            )
        if not isinstance(texpr, TCon):
            return texpr
        if texpr.name in mapping:
            return self._apply_args(mapping[texpr.name], texpr.args,
                                    mapping, seen)
        if texpr.name in PRIMITIVES or texpr.name == "Dynamic":
            return TCon(texpr.name)
        if texpr.name in self.builtin_records:
            return self.builtin_records[texpr.name]
        decl = self.lookup_type_decl(texpr.name)
        if decl is None:
            if allow_marker and texpr.args == ():
                return TCon(texpr.name)
            raise SourceError(f"未知的型别名 {texpr.name!r}", texpr.line)
        if decl.name in seen:
            raise SourceError(f"类型别名 {decl.name} 存在递归展开", decl.line)
        if len(texpr.args) != len(decl.params):
            raise SourceError(
                f"{decl.name} 需要 {len(decl.params)} 个型别实参，"
                f"实际给了 {len(texpr.args)}",
                texpr.line,
            )
        inner_mapping = dict(mapping)
        for param, arg in zip(decl.params, texpr.args):
            inner_mapping[param.name] = self._resolve(
                arg, mapping, seen, allow_marker=True)
        body = self._resolve(decl.body, inner_mapping, seen | {decl.name})
        return self._apply_constraints(decl, body, inner_mapping, seen)

    def _apply_args(self, resolved, args, mapping, seen):
        """形参本身被实例化（如 T 被绑成 Portion 后再出现 Amount[T]）。"""
        if not args:
            return resolved
        # 已解析的具体型别不接受额外实参。
        if not isinstance(resolved, TCon) or resolved.name in PRIMITIVES:
            raise SourceError("非泛型型别不能携带实参")
        return self._resolve(
            TCon(resolved.name, args), mapping, seen
        ) if self.lookup_type_decl(resolved.name) else resolved

    def _apply_constraints(self, decl, body, mapping, seen):

        result = body
        for constraint in decl.where:
            expected = self._resolve(constraint.expected, mapping, seen)
            result = Constrained(
                result,
                constraint.path,
                constraint.field,
                expected,
                decl.name,
            )
        return result

    # ---------------------------------------------------------- 声明校验
    def _validate(self):
        for name, decl in self.program.types.items():
            self._check_type_params(decl)
            # 泛型别名以裸名出现没有意义，改用单位标记实例化核验；
            # 非泛型别名直接闭式解析即可暴露未知型别等错误。
            if not decl.params:
                self._resolve(TCon(name))
            self._check_constraint_paths(decl)
        for key, extern in self.program.externs.items():
            self._resolve(extern.type)
        for name, fragment in self.program.fragments.items():
            self._check_fragment(fragment)
        for publish in self.program.publishes:
            for used in publish.using:
                if used not in self.program.fragments:
                    raise SourceError(
                        f"发布 {publish.table} 引用了未定义的片段 {used}",
                        publish.line,
                    )

    def _check_type_params(self, decl):
        names = {p.name for p in decl.params}
        for param in decl.params:
            if param.bound is not None:
                bound = self._resolve(param.bound)
                if isinstance(bound, TCon) and bound.name == "Dynamic":
                    raise SourceError(
                        f"型别形参 {param.name} 不能以 Dynamic 为上界",
                        param.line,
                    )
        # 约束右端必须引用本声明的形参或闭式型别。
        for constraint in decl.where:
            self._assert_refs_known(constraint.expected, names, constraint.line)

    def _assert_refs_known(self, texpr, param_names, line):
        if isinstance(texpr, TCon):
            known = (
                texpr.name in param_names
                or texpr.name in PRIMITIVES
                or texpr.name == "Dynamic"
                or texpr.name in self.builtin_records
                or self.lookup_type_decl(texpr.name) is not None
            )
            if not known:
                raise SourceError(f"约束引用了未知型别 {texpr.name!r}", line)
            for arg in texpr.args:
                self._assert_refs_known(arg, param_names, line)
            return
        if isinstance(texpr, (TOptional,)):
            self._assert_refs_known(texpr.inner, param_names, line)
        if isinstance(texpr, TRecord):
            for field in texpr.fields:
                self._assert_refs_known(field.type, param_names, line)
        if isinstance(texpr, TFun):
            for param in texpr.params:
                self._assert_refs_known(param, param_names, line)
            self._assert_refs_known(texpr.result, param_names, line)

    def _check_constraint_paths(self, decl):
        """where 的字段路径必须落在主体记录型别内。"""
        if not decl.where:
            return
        if decl.params:
            # 用与形参同名的标记实例化，使 where 右端仍可被解析。
            marker_args = tuple(TCon(p.name) for p in decl.params)
            body = self._resolve(TCon(decl.name, marker_args),
                                 allow_marker=True)
        else:
            body = self._resolve(TCon(decl.name))
        for constraint in decl.where:
            node = self._strip_constrained(body)
            for step in constraint.path:
                node = self._step_record(node, step, constraint.line)
            self._step_record(node, constraint.field, constraint.line)

    def _step_record(self, node, field_name, line):
        node = self._strip_constrained(node)
        if isinstance(node, TOptional):
            node = node.inner
        if not isinstance(node, TRecord):
            raise SourceError(f"路径 {field_name} 落在非记录型别上", line)
        for field in node.fields:
            if field.name == field_name:
                return field.type
        raise SourceError(f"记录上不存在字段 {field_name!r}", line)

    @staticmethod
    def _strip_constrained(node):
        while isinstance(node, Constrained):
            node = node.inner
        return node

    def _check_fragment(self, fragment):
        mapping = self._fragment_mapping(fragment)
        for type_param in fragment.params:
            if type_param.bound is not None:
                self._resolve(type_param.bound)
        for value_param in fragment.args:
            self._resolve(value_param.type, mapping)
        self._resolve(fragment.result, mapping)
        if fragment.body is not None:
            self._check_call_body(fragment)

    def _fragment_mapping(self, fragment):
        """片段内出现的型别形参映射到其上界（无上界则保留为标记）。"""
        mapping = {}
        for type_param in fragment.params:
            if type_param.bound is not None:
                mapping[type_param.name] = self._resolve(type_param.bound)
            else:
                mapping[type_param.name] = TCon(type_param.name)
        return mapping

    def _check_call_body(self, fragment):
        body = fragment.body
        if not isinstance(body, CallExpr):
            raise SourceError("片段体只能是一次外部调用", fragment.line)
        available = {p.name for p in fragment.args}
        for arg in body.args:
            if arg not in available:
                raise SourceError(
                    f"片段 {fragment.name} 的调用引用了未声明参数 {arg}",
                    body.line,
                )
        root = body.target.split(".")[0]
        extern_names = {key[0] for key in self.program.externs}
        if root not in extern_names and root not in available:
            raise SourceError(
                f"调用目标 {root} 既不是已声明插件也不是片段参数",
                body.line,
            )

    # ---------------------------------------------------------- 静态分析
    def _analyze(self):
        for name in self.program.types:
            self._findings_for_alias(name)
        for key, extern in self.program.externs.items():
            self.extern_facts[key] = self._facts_for_type(
                extern.type, origin="extern", owner=f"{key[0]}@{key[1]}"
            )
            self.findings.append({
                "scope": "extern",
                "owner": f"{key[0]}@{key[1]}",
                "path": [],
                "status": "runtime",
                "reason": "Dynamic 边界没有静态型别保证",
            })
        for name, fragment in self.program.fragments.items():
            self.fragment_facts[name] = self._analyze_fragment(fragment)

    def _findings_for_alias(self, alias_name):
        resolved = self.closed_view(alias_name)
        facts = self._facts_for_type(resolved, origin="type", owner=alias_name)
        for fact in facts:
            self.findings.append({
                "scope": "type",
                "owner": alias_name,
                **fact,
            })

    def _facts_for_type(self, texpr, origin, owner, prefix=(), dynamic_seen=False):
        """返回 [{path, status, reason, constraint?}] 列表。

        status 三档：
        static  —— 型别结构内已证明；
        runtime —— 位于 Dynamic 边界之后，等插件返回后按承诺核验；
        missing —— 可选子记录可能缺席，在值实际出现前约束尚未成立。
        """
        facts = []
        if isinstance(texpr, Constrained):
            inner_facts = self._facts_for_type(
                texpr.inner, origin, owner, prefix, dynamic_seen
            )
            facts.extend(inner_facts)
            path = [*prefix, *texpr.path, texpr.field]
            if dynamic_seen or self._contains_dynamic(texpr.expected):
                status, reason = "runtime", "约束值只能在动态返回后核定"
            else:
                status, reason = "static", "单位/型别约束在声明内成立"
            facts.append({
                "path": path,
                "status": status,
                "reason": reason,
                "constraint": f"{texpr.alias}::{'.'.join(path)}",
            })
            return facts
        if isinstance(texpr, TCon) and texpr.name == "Dynamic":
            facts.append({
                "path": list(prefix),
                "status": "runtime",
                "reason": "Dynamic 边界，运行时按插件承诺核验",
            })
            return facts
        if isinstance(texpr, TOptional):
            facts.append({
                "path": list(prefix),
                "status": "missing",
                "reason": "可选子记录可能缺席，约束在值出现前尚未成立",
            })
            return facts
        if isinstance(texpr, TRecord):
            for field in texpr.fields:
                facts.extend(
                    self._facts_for_type(
                        field.type, origin, owner,
                        (*prefix, field.name), dynamic_seen,
                    )
                )
            if not texpr.fields:
                facts.append({
                    "path": list(prefix),
                    "status": "static" if not dynamic_seen else "runtime",
                    "reason": "开放记录，字段按需扩展",
                })
            return facts
        if isinstance(texpr, TFun):
            facts.append({
                "path": list(prefix),
                "status": "static",
                "reason": "回调型别由声明显式给出",
            })
            return facts
        # 基本型
        facts.append({
            "path": list(prefix),
            "status": "static" if not dynamic_seen else "runtime",
            "reason": f"基本型 {texpr.name} 静态可判定",
        })
        return facts

    @staticmethod
    def _contains_dynamic(texpr):
        if isinstance(texpr, TCon):
            return texpr.name == "Dynamic" or any(
                CompiledProgram._contains_dynamic(a) for a in texpr.args
            )
        if isinstance(texpr, TOptional):
            return CompiledProgram._contains_dynamic(texpr.inner)
        if isinstance(texpr, TRecord):
            return any(CompiledProgram._contains_dynamic(f.type) for f in texpr.fields)
        if isinstance(texpr, TFun):
            return any(CompiledProgram._contains_dynamic(p) for p in texpr.params) \
                or CompiledProgram._contains_dynamic(texpr.result)
        return False

    def _analyze_fragment(self, fragment):
        mapping = self._fragment_mapping(fragment)
        fact = {
            "params": [],
            "result": None,
            "callback_domains": [],
            "dynamic_arguments": [],
            "static_preview_fields": [],
        }
        for param in fragment.args:
            resolved = self._resolve(param.type, mapping)
            fact["params"].append({
                "name": param.name,
                "type": self._signature(resolved),
                "optional": param.optional,
            })
            if isinstance(resolved, TFun):
                self._check_callback_domain(fragment, param, resolved, fact)
            if self._contains_dynamic(resolved):
                fact["dynamic_arguments"].append(param.name)
        result = self._resolve(fragment.result, mapping)
        fact["result"] = self._signature(result)
        fact["result_facts"] = self._facts_for_type(
            result, origin="fragment", owner=fragment.name
        )
        # 静态可预览字段：结果型别中不依赖 Dynamic 的部分。
        fact["static_preview_fields"] = [
            f["path"] for f in fact["result_facts"] if f["status"] == "static"
        ]
        return fact

    def fragment_result_type(self, fragment_name):
        fragment = self.program.fragments[fragment_name]
        return self._resolve(fragment.result, self._fragment_mapping(fragment))

    def fragment_value_type(self, fragment_name, param_name):
        fragment = self.program.fragments[fragment_name]
        mapping = self._fragment_mapping(fragment)
        for param in fragment.args:
            if param.name == param_name:
                return self._resolve(param.type, mapping)
        raise KeyError(param_name)

    def _check_callback_domain(self, fragment, param, fun_type, fact):
        """登记回调域；跨片段复用时由 is_narrower 做逆变核验。"""
        fact["callback_domains"].append({
            "name": param.name,
            "params": [self._signature(p) for p in fun_type.params],
            "result": self._signature(fun_type.result),
        })

    def is_narrower(self, candidate, declared):
        """candidate 是否比 declared 更窄（无法覆盖声明域的全部输入）。

        回调参数按逆变比较：要接受声明允许的所有输入，候选参数型别必须
        至少与声明域同宽。
        """
        return self._is_narrower(candidate, declared)

    def _is_narrower(self, candidate, declared):
        """candidate 是否比 declared 更窄（即无法覆盖声明域的全部输入）。"""
        candidate = self._strip_constrained(candidate)
        declared = self._strip_constrained(declared)
        if isinstance(declared, TCon) and declared.name == "Dynamic":
            # Dynamic 允许一切，具体型别相对它就是窄化。
            return not (isinstance(candidate, TCon) and candidate.name == "Dynamic")
        if isinstance(candidate, TCon) and candidate.name == "Dynamic":
            return False
        if isinstance(declared, TCon) and isinstance(candidate, TCon):
            if declared.name != candidate.name:
                return True
            return any(
                self._is_narrower(c, d)
                for c, d in zip(candidate.args, declared.args)
            )
        if isinstance(declared, TRecord) and isinstance(candidate, TRecord):
            declared_fields = {f.name: f for f in declared.fields}
            for field in candidate.fields:
                if field.name not in declared_fields:
                    if not declared.open:
                        return True
                    continue
                if self._is_narrower(field.type, declared_fields[field.name].type):
                    return True
            # 声明要求、候选缺失的必填字段同样是窄化。
            for name, required in declared_fields.items():
                if not required.optional and name not in {f.name for f in candidate.fields}:
                    return True
            return False
        if isinstance(declared, TOptional) and isinstance(candidate, TOptional):
            return self._is_narrower(candidate.inner, declared.inner)
        if isinstance(declared, TOptional):
            # 候选不接受缺失，而声明允许缺失 -> 窄化。
            return True
        if isinstance(declared, TFun) and isinstance(candidate, TFun):
            if len(declared.params) != len(candidate.params):
                return True
            # 函数型别逆变：候选参数需更宽。
            if any(self._is_narrower(d, c)
                   for c, d in zip(candidate.params, declared.params)):
                return True
            return self._is_narrower(candidate.result, declared.result)
        return type(candidate) is not type(declared)

    # ---------------------------------------------------------- 运行时值核验
    def check_value(self, texpr, value, path=(), call_id=None):
        """按已解析型别核验运行时值，违约抛 PluginContractError。

        返回值本身；Dynamic 不做结构限制，只标记边界。where 约束在此与
        实际值比较（例如单位形参 U=g 要求 unit 字段等于 "g"）。
        """
        from .errors import PluginContractError

        def fail(message):
            raise PluginContractError(message, path=path, call_id=call_id)

        if isinstance(texpr, Constrained):
            self.check_value(texpr.inner, value, path, call_id)
            target = value
            for step in texpr.path:
                if not isinstance(target, dict) or step not in target:
                    fail(f"约束路径 {'.'.join((*texpr.path, texpr.field))} 缺值")
                target = target[step]
            if not isinstance(target, dict) or texpr.field not in target:
                fail(f"约束字段 {texpr.field} 缺值")
            actual = target[texpr.field]
            expected = self._literal_expected(texpr.expected)
            if expected is not None and actual != expected:
                fail(f"{texpr.alias} 约束要求 {texpr.field}=={expected!r}，"
                     f"实际 {actual!r}")
            elif expected is None:
                # 右端是结构化型别（非常量单位），按型别再核验一次。
                self.check_value(
                    texpr.expected, actual,
                    (*path, *texpr.path, texpr.field), call_id,
                )
            return value
        if isinstance(texpr, TCon) and texpr.name == "Dynamic":
            return value
        if isinstance(texpr, TOptional):
            if value is None:
                return value
            return self.check_value(texpr.inner, value, path, call_id)
        if isinstance(texpr, TCon):
            if texpr.name == "Text" and not isinstance(value, str):
                fail(f"期望 Text，实际 {type(value).__name__}")
            if texpr.name == "Bool" and not isinstance(value, bool):
                fail(f"期望 Bool，实际 {type(value).__name__}")
            if texpr.name == "Number" and (
                isinstance(value, bool) or not isinstance(value, (int, float))
            ):
                fail(f"期望 Number，实际 {type(value).__name__}")
            return value
        if isinstance(texpr, TRecord):
            if not isinstance(value, dict):
                fail(f"期望记录，实际 {type(value).__name__}")
            by_name = {f.name: f for f in texpr.fields}
            for field in texpr.fields:
                if field.name not in value:
                    if not field.optional:
                        fail(f"必填字段 {field.name!r} 缺失")
                    continue
                self.check_value(
                    field.type, value[field.name],
                    (*path, field.name), call_id,
                )
            if not texpr.open:
                extra = set(value) - set(by_name)
                if extra:
                    fail(f"封闭记录出现未声明字段 {sorted(extra)}")
            return value
        if isinstance(texpr, TFun):
            if not callable(value):
                fail("期望回调函数")
            return value
        return value

    @staticmethod
    def _literal_expected(texpr):
        """单位形参在实例化后以 TCon 残留；此处只识别可比较的字面量标记。

        语言层没有单位字面量型别，单位约定通过解析实例化时的形参名保留。
        """
        if isinstance(texpr, TCon) and texpr.name not in PRIMITIVES \
                and texpr.name != "Dynamic" and texpr.args == ():
            decl = None
            return texpr.name
        return None

    # ---------------------------------------------------------- 签名与报告
    def _signature(self, texpr):
        if isinstance(texpr, Constrained):
            base = self._signature(texpr.inner)
            base["where"] = {
                "path": list(texpr.path),
                "field": texpr.field,
                "expected": self._signature(texpr.expected),
                "alias": texpr.alias,
            }
            return base
        if isinstance(texpr, TCon):
            return {"kind": "con", "name": texpr.name}
        if isinstance(texpr, TOptional):
            return {"kind": "optional", "inner": self._signature(texpr.inner)}
        if isinstance(texpr, TRecord):
            return {
                "kind": "record",
                "open": texpr.open,
                "fields": [
                    {
                        "name": f.name,
                        "optional": f.optional,
                        "type": self._signature(f.type),
                    }
                    for f in texpr.fields
                ],
            }
        if isinstance(texpr, TFun):
            return {
                "kind": "fun",
                "params": [self._signature(p) for p in texpr.params],
                "result": self._signature(texpr.result),
            }
        return {"kind": "unknown"}

    def report(self):
        static = [f for f in self.findings if f["status"] == "static"]
        runtime = [f for f in self.findings if f["status"] == "runtime"]
        missing = [f for f in self.findings if f["status"] == "missing"]
        return {
            "types": {
                name: self._signature(self.closed_view(name))
                for name in self.program.types
            },
            "externs": {
                f"{key[0]}@{key[1]}": self._signature(self._resolve(decl.type))
                for key, decl in self.program.externs.items()
            },
            "fragments": self.fragment_facts,
            "findings": self.findings,
            "summary": {
                "static": len(static),
                "runtime": len(runtime),
                "missing": len(missing),
            },
        }


def compile_source(text):
    return CompiledProgram(parse(text))
