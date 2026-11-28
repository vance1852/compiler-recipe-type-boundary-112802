"""源语言的类型表达式与顶层声明的 AST 模型。"""

from dataclasses import dataclass, field


# ---------------------------------------------------------------- 类型表达式

@dataclass(frozen=True)
class TCon:
    """具名类型：内建基本型、记录别名或类型形参。"""

    name: str
    args: tuple = ()
    line: int = 0


@dataclass(frozen=True)
class TFun:
    """回调型别 (Arg -> Ret)，参数与返回均可携带可选标记。"""

    params: tuple
    result: object
    optional_params: tuple = ()
    optional_result: bool = False


@dataclass(frozen=True)
class TRecord:
    """结构化记录型别，open 为真时允许 ..extra 额外字段。"""

    fields: tuple  # tuple[RecordField]
    open: bool = False


@dataclass(frozen=True)
class RecordField:
    name: str
    type: object
    optional: bool = False
    line: int = 0


@dataclass(frozen=True)
class TOptional:
    """可选子记录 T?。"""

    inner: object


@dataclass(frozen=True)
class Constrained:
    """别名展开后沉淀的 where 约束包装。

    path/field 指向 inner 记录中的字段，expected 是该字段必须满足的型别
    （如单位形参 U 实例化后的 Text 字面量型别由运行值比较承担）。
    """

    inner: object
    path: tuple
    field: str
    expected: object
    alias: str = ""


# ---------------------------------------------------------------- 顶层声明

@dataclass
class TypeDecl:
    name: str
    params: tuple            # tuple[TypeParam]
    body: object             # 解析后的类型表达式
    where: tuple = ()        # tuple[Constraint]
    line: int = 0


@dataclass(frozen=True)
class TypeParam:
    name: str
    bound: object = None     # TCon 形式的上界，None 表示无约束
    line: int = 0


@dataclass(frozen=True)
class Constraint:
    path: tuple              # 相对记录字段的路径，空元组表示整体
    field: str
    expected: object         # 右端类型表达式，通常是类型形参
    line: int = 0


@dataclass
class ExternDecl:
    name: str
    version: int
    type: object
    line: int = 0


@dataclass
class Param:
    name: str
    type: object
    optional: bool = False
    line: int = 0


@dataclass
class FragmentDecl:
    name: str
    params: tuple            # tuple[TypeParam]
    args: tuple              # tuple[Param]
    result: object
    body: object = None      # CallExpr 或 None（无体片段由宿主提供）
    line: int = 0


@dataclass(frozen=True)
class CallExpr:
    """形如 legacy.resolve(ask, source) 的外部调用。"""

    target: str              # 点分路径，如 legacy.resolve
    args: tuple
    line: int = 0


@dataclass
class PublishDecl:
    table: str
    using: tuple             # tuple[str]
    line: int = 0


@dataclass
class Program:
    types: dict = field(default_factory=dict)
    externs: dict = field(default_factory=dict)
    fragments: dict = field(default_factory=dict)
    publishes: tuple = ()
