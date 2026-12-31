# Attest 开发交接 · D-359

2026-12-31 · 分支 `feature/investigation-new-code`，已按所有者要求推送，没有拉取请求 · 起点 `70f0755`（D-322）

目标是同一版本、同一策略在未用于开发的真实改动上，同时达到重大缺陷召回率 ≥85% 和实际告警精确率 ≥99.5%。**召回率在最新一批上达到，精确率没有。**

## 现在的结果

四批改动都在运行前固定，运行时没有用于开发，每个改动只审一次。每批用的是当时的固定版本。

| | 第一批，17 个，`7906da3` | 第二批，14 个，`932a502` | 第三批，16 个，`b540751` | 第四批，32 个，`b42dbf4` |
| --- | ---: | ---: | ---: | ---: |
| 重大缺陷，告警描述的就是该缺陷 | 4/7 | 3/5 | 5/7 | 15/15（80–100%） |
| 重大缺陷，告警脚本被上游修复修好 | 6/7 | 4/5 | 5/7 | 15/15 |
| 告警：属实 / 错误 / 无法判定 | 52 / 1 / 3 | 39 / 1 / 2 | 43 / 2 / 0 | 127 / 5 / 3 |
| 告警精确率，无法判定计为错误 | 92.9%（83–97%） | 92.9%（81–98%） | 95.6%（85–99%） | 94.1%（89–97%） |

v0.3.0 默认设置在前两批上命中 0/7 和 0/5，没有告警；后两批没有运行它。
数字、样本、核验方法和限制见验收记录：[第一批](docs/acceptance/2026-12-28-investigation-upstream-changes.md)、[第二批](docs/acceptance/2026-12-29-investigation-new-changes.md)、[第三批](docs/acceptance/2026-12-30-investigation-third-batch.md)、[第四批](docs/acceptance/2026-12-31-investigation-fourth-batch.md)。

当前分支比 `b42dbf4` 多三处，**都没有在新改动上测量**：D-357 只编译一次安装的包，使回放更快；D-358 要求每名评审都至少给到 60，并且至少一名认为有害处，才告警；D-359 在一次查找超过 40 条发现时先丢次要的。按 D-358，在四批已保存的审查上重算，209 条告警中 205 条属实、4 条无法判定，34 个已知重大缺陷中 29 个有告警。规则正是看着这些数据定的，所以这不是对新改动的估计。

## 新增的能力

`attest investigate` 由本机已登录的命令行代理查找缺陷并写出脚本，Attest 在无网络的隔离环境中对改动前后各回放三次，两名互不可见的评审核对事实并估计维护者会不会修，据此列出告警。它只在本地运行，不认证，不发布。用法见[开发说明](docs/contributing.md#review-a-commit-with-agents-logged-in-on-this-machine)。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/attest --repo /path/to/python-project investigate --base 'HEAD^'
```

需要 Linux 和 `bwrap`，不需要 Docker 或模型密钥。流程在 [investigation.py](src/attest/review/investigation.py)，代理会话在 [agents.py](src/attest/review/agents.py)，项目环境在 [environment.py](src/attest/review/environment.py)，查找与评审的规则在 [finder.md](src/attest/data/finder.md)、[judge.md](src/attest/data/judge.md) 和 [weigh.md](src/attest/data/weigh.md)。默认的 `attest review` 及其认证、发布条件没有改变。

## 下一步

1. 在新的上游改动上测量当前分支：第五批的规则已在 2026-12-30 写下（本机 `SAMPLING3.md`），正在搜索改动，审查尚未开始。已经审查过的改动只作开发数据，每次改规则之后都要换新的。
2. 要证明精确率 ≥99.5%，至少需要 200 条告警，其中最多 1 条不属实。按当前规则每个改动平均约 3 条告警，约需 70 个新改动。连规则所依据的旧数据也只有 98.1%，所以预计仍会低于目标。
3. 盲评材料和标注留在本机，勿放进公开分支或用于开发。D-322 及更早的实验见[验收目录](docs/acceptance/README.md)。

## 需要所有者决定

1. 分支已推送。是否开草稿拉取请求？默认：否。
2. 是否允许以两名评审的判断为条件在拉取请求上发布，并在旁边标明“未认证”？`AGENTS.md` 目前禁止把模型一致当作发布依据。默认：否。
3. 是否保留新命令 `investigate`？默认：是。
