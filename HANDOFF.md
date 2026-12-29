# Attest 开发交接 · D-345

2026-12-29 · 分支 `feature/investigation`，只在本机，未推送 · 起点 `70f0755`（D-322）

目标是同一版本、同一策略在未用于开发的真实改动上，同时达到重大缺陷召回率 ≥85% 和实际告警精确率 ≥99.5%。**目标没有达到。**

## 现在的结果

| | 第一批，17 个改动，`7906da3` | 第二批，14 个改动，`932a502` | v0.3.0 默认设置，两批 |
| --- | ---: | ---: | ---: |
| 重大缺陷，告警描述的就是该缺陷 | 4/7 | 3/5 | 0/7、0/5 |
| 重大缺陷，告警脚本被上游修复修好 | 6/7 | 4/5 | 0/7、0/5 |
| 告警：属实 / 错误 / 无法判定 | 52 / 1 / 3 | 39 / 1 / 2 | 无告警 |
| 告警精确率，无法判定计为错误 | 92.9%（83–97%） | 92.9%（81–98%） | 无法计算 |

两批改动都在运行前固定，每个改动只审一次。数字、样本、核验方法和限制见验收记录：[第一批](docs/acceptance/2026-12-28-investigation-upstream-changes.md)、[第二批](docs/acceptance/2026-12-29-investigation-new-changes.md)。当前分支比 `932a502` 多三处修复（D-343 至 D-345），没有在新改动上测量。

## 新增的能力

`attest investigate` 由本机已登录的命令行代理查找缺陷并写出脚本，Attest 在无网络的隔离环境中对改动前后各回放三次，两名互不可见的评审一致同意才列出告警。它只在本地运行，不认证，不发布。用法见[开发说明](docs/contributing.md#review-a-commit-with-agents-logged-in-on-this-machine)。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/attest --repo /path/to/python-project investigate --base 'HEAD^'
```

需要 Linux 和 `bwrap`，不需要 Docker 或模型密钥。流程在 [investigation.py](src/attest/review/investigation.py)，代理会话在 [agents.py](src/attest/review/agents.py)，项目环境在 [environment.py](src/attest/review/environment.py)，查找与评审的规则在 [finder.md](src/attest/data/finder.md) 和 [judge.md](src/attest/data/judge.md)。默认的 `attest review` 及其认证、发布条件没有改变。

## 下一步

1. 在新的上游改动上测量当前分支。已经审查过的改动只作开发数据，每次改规则之后都要换新的。
2. 漏报大多已经找到并复现，只是没有列出。先处理评审对“有意为之”的误判，再看查找。
3. 盲评材料和标注留在本机，勿放进公开分支或用于开发。D-322 及更早的实验见[验收目录](docs/acceptance/README.md)。

## 需要所有者决定

1. 是否推送分支并开草稿拉取请求？默认：否。
2. 是否允许以“两名评审一致”为条件在拉取请求上发布，并在旁边标明“未认证”？`AGENTS.md` 目前禁止把模型一致当作发布依据。默认：否。
3. 是否保留新命令 `investigate`？默认：是。
