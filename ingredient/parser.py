"""声明语言的词法与语法分析。

语法速览（# 起始为行注释）::

    type Name[U, T <: Bound] = <类型> [where path.field == <类型>, ...]
    extern name@version : <类型>
    fragment name[T <: Bound](p: T, q: T?) : T
      := target.path(arg, ...)
    publish table using fragment, ...

类型表达式支持：具名型与实例化 Amount[g]、记录字面量 {f: T, g: T?, ..extra}、
可选 T?、回调 (A -> B)。
"""

import re

from .errors import SourceError
from .model import (
    CallExpr,
    Constraint,
    ExternDecl,
    FragmentDecl,
    Param,
    Program,
    PublishDecl,
    RecordField,
    TCon,
    TFun,
    TOptional,
    TRecord,
    TypeDecl,
    TypeParam,
)

_TOKEN_RE = re.compile(
    r"""
    (?P<skip>[ \t]+|\#[^\n]*)
  | (?P<newline>\n)
  | (?P<number>[0-9]+)
  | (?P<dots>\.\.(?:\.\.)?|->|:=|==|<=|>=|<:|[,:()\[\]{}?@<>,.=])
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
    """,
    re.VERBOSE,
)

_KEYWORDS = {
    "type", "extern", "fragment", "publish", "using", "where",
}


class _Lexer:
    def __init__(self, text):
        self.tokens = []
        for match in _TOKEN_RE.finditer(text):
            kind = match.lastgroup
            if kind in ("skip",):
                continue
            if kind == "newline":
                self.tokens.append(("NL", "\n", match.start()))
                continue
            value = match.group()
            if kind == "ident":
                kind = value if value in _KEYWORDS else "IDENT"
            elif kind == "dots":
                kind = value
            self.tokens.append((kind, value, self._line_of(text, match.start())))
        self.tokens.append(("EOF", "", self._line_of(text, len(text))))
        self._eof_line = self.tokens[-1][2]

    @staticmethod
    def _line_of(text, offset):
        return text.count("\n", 0, offset) + 1


class Parser:
    def __init__(self, text):
        lexer = _Lexer(text)
        self.tokens = lexer.tokens
        self.pos = 0

    # ------------------------------------------------------------ 基础工具
    @property
    def head(self):
        return self.tokens[self.pos]

    def _advance(self):
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def _eat(self, kind, value=None):
        token = self.head
        if token[0] != kind or (value is not None and token[1] != value):
            expected = value if value is not None else kind
            raise SourceError(f"期望 {expected}，实际遇到 {token[1] or '文件结尾'}", token[2])
        return self._advance()

    def _accept(self, kind, value=None):
        token = self.head
        if token[0] == kind and (value is None or token[1] == value):
            return self._advance()
        return None

    def _newline(self):
        if self.head[0] != "NL":
            return
        while self._accept("NL"):
            pass

    # ------------------------------------------------------------ 入口
    def parse(self):
        program = Program()
        self._newline()
        while self.head[0] != "EOF":
            kind, word, line = self.head
            if kind == "type":
                decl = self._type_decl()
            elif kind == "extern":
                decl = self._extern_decl()
            elif kind == "fragment":
                decl = self._fragment_decl()
            elif kind == "publish":
                decl = self._publish_decl()
            else:
                raise SourceError(f"无法识别的顶层声明 {word!r}", line)
            self._store(program, decl)
            self._newline()
        return program

    def _store(self, program, decl):
        if isinstance(decl, TypeDecl):
            if decl.name in program.types:
                raise SourceError(f"类型 {decl.name} 重复定义", decl.line)
            program.types[decl.name] = decl
        elif isinstance(decl, ExternDecl):
            key = (decl.name, decl.version)
            if key in program.externs:
                raise SourceError(f"外部插件 {decl.name}@{decl.version} 重复声明", decl.line)
            program.externs[key] = decl
        elif isinstance(decl, FragmentDecl):
            if decl.name in program.fragments:
                raise SourceError(f"片段 {decl.name} 重复定义", decl.line)
            program.fragments[decl.name] = decl
        else:
            program.publishes = (*program.publishes, decl)

    # ------------------------------------------------------------ type
    def _type_decl(self):
        line = self._eat("type")[2]
        name = self._eat("IDENT")[1]
        params = ()
        if self._accept("["):
            params = self._type_params()
            self._eat("]")
        self._eat("=")
        body = self._parse_type()
        where = ()
        if self._accept("where"):
            where = self._constraints()
        return TypeDecl(name, params, body, where, line)

    def _type_params(self):
        params = []
        while True:
            line = self.head[2]
            pname = self._eat("IDENT")[1]
            bound = None
            if self._accept("<:"):
                bound = self._parse_type()
            params.append(TypeParam(pname, bound, line))
            if not self._accept(","):
                break
        return tuple(params)

    def _constraints(self):
        constraints = []
        while True:
            line = self.head[2]
            path = [self._eat("IDENT")[1]]
            while self._accept("."):
                path.append(self._eat("IDENT")[1])
            field = path.pop()
            self._eat("==")
            expected = self._parse_type()
            constraints.append(Constraint(tuple(path), field, expected, line))
            if not self._accept(","):
                break
        return tuple(constraints)

    # ------------------------------------------------------------ extern
    def _extern_decl(self):
        line = self._eat("extern")[2]
        name = self._eat("IDENT")[1]
        version = 1
        if self._accept("@"):
            version = int(self._eat("number")[1])
        self._eat(":")
        declared = self._parse_type()
        return ExternDecl(name, version, declared, line)

    # ------------------------------------------------------------ fragment
    def _fragment_decl(self):
        line = self._eat("fragment")[2]
        name = self._eat("IDENT")[1]
        params = ()
        if self._accept("["):
            params = self._type_params()
            self._eat("]")
        self._eat("(")
        args = self._value_params()
        self._eat(")")
        self._eat(":")
        result = self._parse_type()
        body = None
        self._newline()
        if self._accept(":="):
            target_parts = [self._eat("IDENT")[1]]
            while self._accept("."):
                target_parts.append(self._eat("IDENT")[1])
            self._eat("(")
            call_args = []
            if self.head[1] != ")":
                while True:
                    call_args.append(self._eat("IDENT")[1])
                    if not self._accept(","):
                        break
            self._eat(")")
            body = CallExpr(".".join(target_parts), tuple(call_args), line)
        return FragmentDecl(name, params, args, result, body, line)

    def _value_params(self):
        params = []
        if self.head[1] == ")":
            return tuple(params)
        while True:
            line = self.head[2]
            pname = self._eat("IDENT")[1]
            self._eat(":")
            ptype = self._parse_type()
            optional = isinstance(ptype, TOptional)
            params.append(Param(pname, ptype, optional, line))
            if not self._accept(","):
                break
        return tuple(params)

    # ------------------------------------------------------------ publish
    def _publish_decl(self):
        line = self._eat("publish")[2]
        table = self._eat("IDENT")[1]
        self._eat("using")
        using = []
        while True:
            using.append(self._eat("IDENT")[1])
            if not self._accept(","):
                break
        return PublishDecl(table, tuple(using), line)

    # ------------------------------------------------------------ 类型表达式
    def _parse_type(self):
        token = self.head
        if token[0] == "IDENT":
            return self._named_type()
        if token[1] == "{":
            return self._record_type()
        if token[1] == "(":
            return self._fun_type()
        raise SourceError(f"期望类型表达式，实际遇到 {token[1] or '文件结尾'}", token[2])

    def _named_type(self):
        line = self.head[2]
        name = self._eat("IDENT")[1]
        args = ()
        if self._accept("["):
            args = []
            while True:
                args.append(self._parse_type())
                if not self._accept(","):
                    break
            self._eat("]")
            args = tuple(args)
        result = TCon(name, args, line)
        if self._accept("?"):
            result = TOptional(result)
        return result

    def _record_type(self):
        line = self._eat("{")[2]
        fields = []
        open_record = False
        while self.head[1] != "}":
            if self.head[1] in ("..", "..."):
                self._advance()
                if self.head[0] == "IDENT":
                    self._eat("IDENT")
                open_record = True
                if self.head[1] != "}":
                    self._eat(",")
                continue
            field_line = self.head[2]
            fname = self._eat("IDENT")[1]
            self._eat(":")
            ftype = self._parse_type()
            # _parse_type 已把 T? 包成 TOptional；字段可选性据此恢复。
            optional = isinstance(ftype, TOptional)
            fields.append(RecordField(fname, ftype, optional, field_line))
            if self.head[1] != "}":
                self._eat(",")
        self._eat("}")
        return TRecord(tuple(fields), open_record)

    def _fun_type(self):
        line = self._eat("(")[2]
        params = []
        optional = []
        while self.head[1] != "->":
            if self.head[1] == ")":
                raise SourceError("函数型别缺少 -> 返回型别", line)
            ptype = self._parse_type()
            is_optional = False
            if self._accept("?"):
                is_optional = True
                ptype = TOptional(ptype) if not isinstance(ptype, TOptional) else ptype
            params.append(ptype)
            optional.append(is_optional)
            if self.head[1] != "->":
                self._eat(",")
        self._eat("->")
        result = self._parse_type()
        result_optional = False
        if self._accept("?"):
            result_optional = True
            result = TOptional(result) if not isinstance(result, TOptional) else result
        self._eat(")")
        return TFun(tuple(params), result, tuple(optional), result_optional)


def parse(text):
    return Parser(text).parse()
