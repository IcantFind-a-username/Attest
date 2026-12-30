# Attest 开发交接 · D-355

2026-12-29 · 分支 `feature/investigation-new-code`，只在本机，未推送 · 起点 `70f0755`（D-322）

目标是同一版本、同一策略在未用于开发的真实改动上，同时达到重大缺陷召回率 ≥85% 和实际告警精确率 ≥99.5%。**目标没有达到。**

## 现在的结果

| | 第一批，17 个改动，`7906da3` | 第二批，14 个改动，`932a502` | v0.3.0 默认设置，两批 |
| --- | ---: | ---: | ---: |
| 重大缺陷，告警描述的就是该缺陷 | 4/7 | 3/5 | 0/7、0/5 |
| 重大缺陷，告警脚本被上游修复修好 | 6/7 | 4/5 | 0/7、0/5 |
| 告警：属实 / 错误 / 无法判定 | 52 / 1 / 3 | 39 / 1 / 2 | 无告警 |
| 告警精确率，无法判定计为错误 | 92.9%（83–97%） | 92.9%（81–98%） | 无法计算 |

两批改动都在运行前固定，每个改动只审一次。数字、样本、核验方法和限制见验收记录：[第一批](docs/acceptance/2026-12-28-investigation-upstream-changes.md)、[第二批](docs/acceptance/2026-12-29-investigation-new-changes.md)。

当前分支比 `932a502` 多了 D-343 至 D-355，**没有在新改动上测量**。最大的变化是告警规则（D-347）：两名评审另开会话，估计 100 名维护者中有多少人会修，平均 60 以上才告警；有评审不赞成上报时要 75。在这两批已审查的改动上重算，110 条告警中 107 条属实、3 条无法判定，12 个已知重大缺陷全部有告警。规则和界限正是在这些数据上选的，所以这不是对新改动的估计。D-349 至 D-353 修的是项目环境的安装，原因来自对克隆项目的逐个检查：litestar、mkdocs、narwhals、parsel、soupsieve 等此前装不上或测试跑不起来，现在可以。D-355 让第一名评审在另一名的会话被服务商中断时代为评审，不再因此整次没有告警。

## 新增的能力

`attest investigate` 由本机已登录的命令行代理查找缺陷并写出脚本，Attest 在无网络的隔离环境中对改动前后各回放三次，两名互不可见的评审核对事实并估计维护者会不会修，据此列出告警。它只在本地运行，不认证，不发布。用法见[开发说明](docs/contributing.md#review-a-commit-with-agents-logged-in-on-this-machine)。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/attest --repo /path/to/python-project investigate --base 'HEAD^'
```

需要 Linux 和 `bwrap`，不需要 Docker 或模型密钥。流程在 [investigation.py](src/attest/review/investigation.py)，代理会话在 [agents.py](src/attest/review/agents.py)，项目环境在 [environment.py](src/attest/review/environment.py)，查找与评审的规则在 [finder.md](src/attest/data/finder.md)、[judge.md](src/attest/data/judge.md) 和 [weigh.md](src/attest/data/weigh.md)。默认的 `attest review` 及其认证、发布条件没有改变。

## 下一步

1. 在新的上游改动上测量当前分支：版本、样本、顺序和核验规则先写下再审查。已经审查过的改动只作开发数据，每次改规则之后都要换新的。
2. 要证明精确率 ≥99.5%，至少需要 200 条告警，其中最多 1 条不属实。每个改动的告警中位数是 4 条，约需 50 个新改动。
3. 盲评材料和标注留在本机，勿放进公开分支或用于开发。D-322 及更早的实验见[验收目录](docs/acceptance/README.md)。

## 需要所有者决定

1. 是否推送分支并开草稿拉取请求？默认：否。
2. 是否允许以两名评审的判断为条件在拉取请求上发布，并在旁边标明“未认证”？`AGENTS.md` 目前禁止把模型一致当作发布依据。默认：否。
3. 是否保留新命令 `investigate`？默认：是。
