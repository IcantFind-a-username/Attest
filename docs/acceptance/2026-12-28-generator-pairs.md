# 在私有成对检查中执行生成器

2026-12-28 · D-319 · R-01

在旧测试中找到可绑定的生成器调用后，将同一组元素分别作为普通序列和单次迭代器传入。
检查两个版本各自前 16 项的类型名称及字符串值。保留原有每次最多两对调用的预算，
新检查仅使用剩余位置。普通审查行为和发布条件不变。启用方式为
`attest review --base 'HEAD^' --relations only` 或 `--relations shadow`。

## 真实历史改动

沿用 [D-312](2026-12-28-state-pairs.md) 的 225 个开发改动。27 个在范围外，191 个没有适用位置，
4 个没有合适示例，3 个进入新规则。最初三次都因断言信息不完整而弃权。
对第一个失败进行单独诊断，发现 JUnit 中 544 个字符的消息带有截断提示。
保留原始弃权。在模拟库里让生成器首项超过消息长度，确认它会遮住后续差异。

修改后在隔离进程内按顺序序列化整个观测前缀，然后比较其摘要。没有从标准输出回填证据，
也不接受部分断言、截断记录或不一致结果。前后两版改动清单、顺序及既有检查的请求一致。
第二次按完整清单重新执行，**3 次比较都完成，36 次执行均满足原有重复和触达要求，未发现分歧**。
不同对象可能有相同的文本表现，前缀一致不能证明整个序列相同。没有新增认证或发布。

## 工程核验

先在一个模拟库复现缺口，生成器输出未被消费，预期发现一次差异而实际为零。
补充识别旧测试中用 `list` 或 `tuple` 直接包裹的调用，保持其他调用方默认行为。
加入长输出回归后再验证两种运行方式。审查了静态输入范围、旧版来源、参数遮蔽、
顺序、私有内容、适用条件和容器要求。未改动认证与执行内核，未调用付费模型。

在 Mac arm64、macOS 26.5.2、Python 3.12.16 上执行。基线为
`5ecbdb769ae78cff0a86fb44bde72c6de65fb8b4`，工具链锁文件 SHA-256 为
`76908dd8dc527b59e95ab856cf67656946a4c1bf8eecbb0d95430a2161341c11`。
产品及直接测试的 18 文件补丁 SHA-256 为
`1cbefadd913a12ade6b33d158ba94bea360b9eba28a0b74a429a6febf70802db`。

专项 226 项和相邻 143 项通过。原工作区以 `python .attest/generator-pairs/gate.py`
运行六组测试，共 3,039 项通过。随后单独运行 `python -m pytest -q -o addopts='' tests/test_whole_change_packets.py`，
补齐分组后新增的 12 项。以 `python -m pytest -o addopts='' --collect-only -q tests` 核对，
合计 **3,051 个不同的测试项**。专项与相邻测试不重复相加。六组覆盖率合并后认证及执行内核为 93%，
审查模块 89%，新增生成器检查 91%，CLI 91%，GitHub 93%，基准 89%，Core 99%。
`python -m ruff check .`、`python -m mypy src/attest` 和 `git diff --check` 均通过。

[协议](../../benchmarks/studies/generator-pairs/protocol.md) ·
[首次执行](evidence/2026-12-28-generator-pairs/first.json) ·
[首次清单](evidence/2026-12-28-generator-pairs/first-manifest.json) ·
[重新执行](evidence/2026-12-28-generator-pairs/report.json) ·
[摘要](evidence/2026-12-28-generator-pairs/manifest.json)。
原工作区可用 `python -W ignore scripts/corpus/generator_pair_audit.py audit` 核验第二轮记录。
查看[全部私有检查](2026-12-28-current-relations.md)和[扩大开发范围的结果](2026-12-28-lazy-expansion.md)。
