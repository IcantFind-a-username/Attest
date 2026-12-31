# Attest 开发交接 · D-372

2026-12-31 · 分支 `feature/investigation-new-code`，已推送，没有拉取请求，没有发布 · 起点 `70f0755`（D-322），代码终点 `2adeed2`，67 个提交 · 开发从 Linux 主机移交到所有者的 Mac

目标：同一版本、同一策略，在未用于开发的真实改动上，重大缺陷召回率 ≥85%，告警精确率 ≥99.5%，适用于任何语言。**没有达到。现在的版本还没有在未见过的改动上测过。**

## 现在是什么

`attest investigate`：一个强模型读改动并写出脚本；机器把每个脚本在改动前后各跑三次，去查它引用的那句话，再按原因合并。第二步以后没有模型参与，条数没有上限。输出分 `BUGS`、`YOUR DECISION`、`SMALLER` 三段。用本机已登录的命令行代理，不需要密钥，不认证，不发布。用法和 Mac 上的准备见[开发说明](docs/contributing.md#review-a-commit-with-agents-logged-in-on-this-machine)。默认的 `attest review` 及其认证条件没有改变。

代码：[流程](src/attest/review/investigation.py)、[各语言的准备](src/attest/review/toolchains.py)和[每种语言一行的表](src/attest/data/toolchains.toml)、[隔离](src/attest/review/sandbox.py)、[Python 环境](src/attest/review/environment.py)、[大改动的拆分](src/attest/review/parts.py)、[查找规则](src/attest/data/finder.md)。取舍见 `DECISIONS.md` 的 D-323 至 D-372。

## 测到的结果

| 未用于开发的改动，每个只审一次 | 第一批 `7906da3` | 第二批 `932a502` | 第三批 `b540751` | 第四批 `b42dbf4` |
| --- | ---: | ---: | ---: | ---: |
| 重大缺陷找到 | 4/7 | 3/5 | 5/7 | 15/15 |
| 告警：属实 / 错误 / 无法判定 | 52 / 1 / 3 | 39 / 1 / 2 | 43 / 2 / 0 | 127 / 5 / 3 |

全是 Python，用的是带两名模型评审的旧版本。记录：[一](docs/acceptance/2026-12-28-investigation-upstream-changes.md)、[二](docs/acceptance/2026-12-29-investigation-new-changes.md)、[三](docs/acceptance/2026-12-30-investigation-third-batch.md)、[四](docs/acceptance/2026-12-31-investigation-fourth-batch.md)。

现在的版本只有开发数据：在 72 个已保存的 Python 改动上重算，找到 29/33 个重大缺陷，196 条告警中 153 条属实、2 条错误、3 条无法判定、38 条没有核对。

其他语言，每个改动审一次，都是开发数据：

- PHP、C#、Go、Rust、C++ 的 6 个改动含 11 个已知缺陷，找到 9 个，其中 5 个列为 BUG，2 个列为小问题，2 个因回放超时没有显示（时限已放宽）。JS/TS 的 1 个改动，已知缺陷找到并列为 BUG。这 6 个和 1 个 Ruby、1 个 Java 改动共列出 21 个 BUG，20 个属实，1 个无法判定。Ruby 和 Java 还没有有效的已知缺陷可对照。
- Swift、Julia、Erlang、Clojure、Lua、PowerShell、Kotlin、C、Scala、Elixir、Dart 等只证实了真实项目能准备好并离线运行，**还没有真实审查**。R、Haskell、OCaml、Nim 没有准备步骤。

耗时：1.4 个核上每次 7 至 68 分钟，其中模型只占 2 至 8 分钟，其余大多在编译和跑测试。

测试：相邻测试、`ruff`、`mypy` 在 `2adeed2` 上通过。整套测试上次完整跑在 `33fe5f5`，只有 8 个已知失败，与起点 `70f0755` 相同（3 个缺 Docker，5 个 m01 探针，原因未证实）。付费接口调用：无，`DEVSPEND.md` 未变。没有独立复审，认证和执行内核未改。

## 下一步，按此顺序

1. 在 Ruby 和上面没有真实审查的语言里，用上游后来修好的缺陷各审一个真实改动；先不用模型证实该缺陷在修复前后表现不同。
2. 修两类漏报：宏参数被重复求值（spdlog），分隔符（spectre.console）。okio 用新的 1800 秒上限再试。
3. 在真实的超过 600 行的改动上测拆分；核对剩下的 38 条告警。
4. 冻结版本，在未见过的第五批上考试。材料封存在原主机，规则已事先写下，考前谁都不看。盲评材料和标注留在本机，勿放进公开分支或用于开发。
5. `README.md` 仍写着项目暂停、只支持 Python；凭测到的数字改。发布前还要 CI 里的 Docker 测试、`L-01` 清单和 `G-RELEASE-001`。

限制：改动新增的依赖在会运行项目代码的包管理器里取不到，会列为缺口；与 C/Rust 核心平级的 Python/Ruby 项目不会一起准备。撤回：删除 `investigate` 命令，其余功能不受影响。

## 需要所有者决定

1. 是否从自己的账号向上游报告五个真实、未被报告的缺陷，以检验别人是否认可？默认：否。
2. 是否开草稿拉取请求，让 CI 运行？默认：否。
3. 预览发布两周后没有外部仓库使用，就停止投入？默认：是。
