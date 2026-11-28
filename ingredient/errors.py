"""三类可区分的失败。

* SourceError        —— 源语言自身的声明/赋值错误，编译期即可判定。
* PluginContractError —— 插件承诺了输出型别，运行时却拿不出相符的值。
* CallbackArgError    —— 使用方调用宿主回调时传入了声明域之外的参数。
"""


class IngredientError(Exception):
    """所有配料声明相关错误的共同基类。"""


class SourceError(IngredientError):
    def __init__(self, message, line=None):
        self.line = line
        location = f"（第 {line} 行）" if line is not None else ""
        super().__init__(f"{message}{location}")


class BoundaryError(IngredientError):
    """跨越动态边界时的失败基类，携带发生位置与调用编号。"""

    kind = "boundary"

    def __init__(self, message, path=(), call_id=None):
        self.path = tuple(path)
        self.call_id = call_id
        location = ".".join(self.path) if self.path else "<根>"
        prefix = f"调用 {call_id} " if call_id is not None else ""
        super().__init__(f"{prefix}{location}: {message}")

    def as_report(self):
        return {
            "class": self.kind,
            "call": self.call_id,
            "path": list(self.path),
            "message": self.args[0],
        }


class PluginContractError(BoundaryError):
    kind = "plugin_contract"


class CallbackArgError(BoundaryError):
    kind = "callback_arg"
