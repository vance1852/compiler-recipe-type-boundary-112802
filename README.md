# 配料声明的渐进类型与旧版插件交接

fixtures/program.txt 是一份源码样例，fixtures/inputs.json 是对应的合成业务输入。manifest.json 记录交接时的原始字节指纹。

## 对接约定

声明中 Dynamic 仅表示边界还没有型别保证；[U] 用于单位形参，..extra 表示允许携带额外字段。某份外部调用与其 package 版本相联系。callbacks 是外部传给保留的宿主回调的记录，returns 是最后从插件收到的内容。groups 描述分组发布约定；需要一致批号时，确认依据是该次实际接收的配料身份，依赖字段失效的分组可等待。

## 检查输入

使用 Python 3.11 或更新版本，仅需标准库。运行 `python3 -m unittest -v` 核验实际目录及资料。运行 `python3 fixture_tool.py inspect` 查看源文件行数和输入项，`python3 fixture_tool.py show` 可原样显示源码。--fixtures 参数接受另一份同结构的交接目录。数字、字符、缩进及换行均保留为交接时记录的内容。
