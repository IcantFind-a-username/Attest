# Attest 开发交接 · D-322

2026-12-28 · 分支 `feature/client-probe-replay` · [已验证的代码和实验快照](https://github.com/IcantFind-a-username/Attest/commit/44c736016004976b252b3847203f815ed0d035e9)

目标是同一版本、同一审查策略在未用于开发的真实改动上，同时达到重大缺陷召回率 ≥85% 和实际告警精确率 ≥99.5%。**两项真实指标均未测得。** 保留每次漏测、弃权及失败，禁止将私有诊断、合成测试或无告警计为命中或精确率。

## 在新机器上继续

先读 [AGENTS.md](AGENTS.md)、[开发说明](docs/contributing.md) 和 [验收标准](docs/acceptance/evolution-gates.md)。从空目录开始，使用 Python 3.12。

```bash
git clone --branch feature/client-probe-replay https://github.com/IcantFind-a-username/Attest.git
cd Attest
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pytest -q -o addopts='' tests/test_generator_pairs.py tests/test_state_pairs.py tests/test_blind_ballots.py
```

启用 Docker 后，可对已有两个提交的本地 Python 项目运行以下命令。替换示例路径。只读取已提交的版本，私有诊断写入目标项目的 `.attest/ledger.jsonl`。此模式无需模型密钥。

```bash
.venv/bin/attest --repo /path/to/python-project review --base 'HEAD^' --relations only
```

2026-12-28 起另有 `attest investigate`：由本机已登录的命令行代理查找，Attest 在隔离环境中对改动前后各回放三次，两名互不可见的评审一致同意才列出告警。只在本地运行，不认证，不发布，用法见[开发说明](docs/contributing.md#review-a-commit-with-agents-logged-in-on-this-machine)。召回率和精确率未测。

## 已验证的结果

- [D-322 完整回放](docs/acceptance/2026-12-28-current-relations.md)保留 225 个开发改动，198 个进入当前检查，18 个尝试调用，15 个完成比较，4 个出现稳定分歧。没有对外发出告警。
- [D-311 离线认证](docs/acceptance/2026-12-28-development-policy.md)在 18 个已知引入点中命中 2 个，16 个漏测或弃权。该实验与 D-322 使用不同流程，不能合并。
- [D-319 工程验证](docs/acceptance/2026-12-28-generator-pairs.md)在 Mac arm64、Python 3.12.16 上通过 3,051 个不同测试。六组共 3,039 项，另有 12 项盲评材料检查。认证及执行内核覆盖率 93%。正式验证使用 [工具链锁文件](requirements-toolchain.lock)。
- [D-316 样本准备](docs/acceptance/2026-12-28-maintenance-pairing.md)累计 17 组候选、14 个项目。[D-320 双份盲评草稿](docs/acceptance/2026-12-28-whole-change-packets.md)覆盖 34 个改动，尚未分发，人工裁决为零。

## 下一步与数据边界

1. 在开发集上优先处理 175 个没有适用调用对的改动。先分析旧测试的参数绑定和调用路径，再用冻结策略对整批重跑。沿用现有认证、意图、执行隔离和发布条件。
2. 独立评估方继续补足至少 120 组、20 个项目的样本，按[盲评协议](benchmarks/studies/blind-review/protocol.md)安排两名独立评审及一名仲裁者。对所有实际告警逐条核验语义和送达，保持沉默改动的分母。
3. Git 包含代码、协议、测试、脱敏报告和摘要。原 Mac 的 `.attest/corpora/`、`.attest/goal-85995/`、原始账本、容器镜像和待评审材料留在本机。部分历史审计命令依赖这些文件。需要复验时由独立评估方在原机执行或受控迁移，勿把盲评资料放进公开分支或用于开发。

核心入口为 [relation_shadow.py](src/attest/review/relation_shadow.py)、[usage_traces.py](src/attest/review/usage_traces.py) 和 [current_relations.py](scripts/corpus/current_relations.py)。省略 `--relations` 即关闭成对诊断。本分支没有改变默认发布策略。
