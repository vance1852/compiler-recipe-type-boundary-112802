# 配料声明的渐进类型与旧版插件交接

fixtures/program.txt 是一份源码样例，fixtures/inputs.json 是对应的合成业务输入。manifest.json 记录交接时的原始字节指纹。

## 对接约定

声明中 Dynamic 仅表示边界还没有型别保证；[U] 用于单位形参，..extra 表示允许携带额外字段，字段或参数后的 ? 表示可选择的子记录。某份外部调用与其 package 版本相联系。callbacks 是外部传给保留的宿主回调的记录，returns 是最后从插件收到的内容。groups 描述分组发布约定；需要一致批号时，确认依据是该次实际接收的配料身份，依赖字段失效的分组可等待。

## 编译器与运行时

`ingredient/` 实现了声明语言的编译和版本钉住的插件运行时：

- `parser.py` / `model.py` —— 词法语法与 AST；支持带单位的基本值、可选子记录、带约束的类型参数、开放记录与泛型片段。
- `compiler.py` —— 解析型别、按型别筛选后给出三档事实：`static`（声明内已证明）、`runtime`（Dynamic 边界后运行时核定）、`missing`（可选子记录等值出现前尚未成立）。Dynamic 不会被当成已证明；静态路线不会因共享定义中另有 Dynamic 路线而被拒。回调参数按逆变核验是否覆盖声明允许的全部输入。
- `runtime.py` —— 每次外部调用在开始时冻结 package、单位、数据范围与型别；换发布包之后才到达的延迟回调、以及嵌套回调都按旧约定解释。插件可直接返字段，也可先保存回调稍后调用。
- `errors.py` —— 三类可区分的失败：`SourceError`（源语言赋值/声明错误）、`PluginContractError`（插件不能兑现承诺的输出）、`CallbackArgError`（使用方给回调传错参数）。

签发语义：静态安全部分可先预览；某个插件抛出类型问题时只暂停依赖它的发布范围，独立范围继续。正式签发要求同批号时，批号不一致的各节不会拼成一个结果。已发凭据可经 `identify_legacy_artifact` 回查实际旧产物（如 legacy@2#pkg2）及其边界约定。

## 检查输入

使用 Python 3.11 或更新版本，仅需标准库。运行 `python3 -m unittest -v` 核验实际目录及资料（含 28 项编译器/运行时行为测试）。运行 `python3 fixture_tool.py inspect` 查看源文件行数和输入项，`python3 fixture_tool.py show` 可原样显示源码。--fixtures 参数接受另一份同结构的交接目录。数字、字符、缩进及换行均保留为交接时记录的内容。

发布员命令（隔离模式，不读取环境与当前目录的第三方模块）：

- `python3 -I publish.py compile --fixtures fixtures`：编译下一套声明与插件清单，输出三档约束与清单。
- `python3 -I publish.py run --fixtures fixtures`：编译并驱动整套请求、回调、返回、预览与分组签发。
