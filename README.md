# AgentHarness Solo

**把编码 Agent 的回答变成可验证、可下载、可回退的代码交付。**

Solo 是单模型、本地运行的编码 Agent。它在 Docker 隔离副本里改代码，按任务开始前冻结的用例验收候选文件，并在 SQLite 中保留执行回执。通过验收的版本可下载、查看差异或回退隔离副本。

**技术栈** · Python · SQLite · Docker · Git · Responses API

## 架构

```mermaid
flowchart LR
    A["任务 + 交付契约"] --> B["Solo Engine<br/>单模型工具循环"]
    B <-->|"编辑 / 自测反馈"| C["Docker 隔离工作副本"]
    B <-->|"用量、工具回执、恢复检查点"| D[("SQLite")]
    C -->|"候选文件"| E["冻结用例<br/>独立行为验收"]
    A -->|"预设断言"| E
    E -->|"通过"| F["ZIP 交付 + Git 版本"]
    E -->|"失败"| G["失败回执"]
    C -.->|"候选产物与回执"| H["EvalHarness<br/>独立评分与配对对照"]
```

| 工程机制 | 可核验结果 |
| --- | --- |
| **交付门禁** | 固定写入范围，在单独容器里运行冻结用例。自测退出码为 0 的错解仍被拒绝，正确实现才产生下载文件。[行为验收](solo/behavior.py) · [正反例测试](tests/test_verified_delivery.py) |
| **中断恢复** | 持久化工具写入意图与回执，进程退出后只在可对账的批次边界续跑。结果未知的写入保留记录并阻止重放。[运行时](solo/runtime.py) · [SQLite 账本](solo/ledger.py) |
| **版本回退** | 每个已交付版本保留 Git 差异。回退只改变隔离副本的当前版本，原目录和历史下载可独立核对。[版本管理](solo/history.py) · [回退测试](tests/test_verified_delivery.py) |

## 改价审批与中断恢复

商家要求把大杯拿铁从 25 元改到 28 元，审批期间又改口为 26 元。用固定模型和独立的 SQLite 商品库模拟这笔操作，审批、工具派发和重启恢复走 Solo 运行时。[查看三项测试](tests/test_menu_recovery.py)

| 发生了什么 | 重启或审批后核对到的结果 |
| --- | --- |
| 收到更正后，旧审批仍返回同意 | 28 元的操作没有派发。重新审批后只写入一次 26 元，库存仍为 7。 |
| 工具写入前进程退出，商家手动改到 26 元 | 商品库只记录商家的写入。Solo 将调用标为 `unknown`，拒绝重试。 |
| 工具已写入 26 元，进程在回执落盘前退出 | 商品库只记录 Solo 的一次写入。重启后同样拒绝重试。 |

后两种情况的价格、库存和版本号完全相同。要判断这笔操作是否成功，还需要能关联到本次请求的回执。测试用商品库的写入明细核对实际执行者。

安装测试依赖后可离线运行 `python -m pytest -q tests/test_menu_recovery.py`，无需 Docker 或模型密钥。

类似的过期确认问题也出现在 [OceanBase PowerContext #3346](https://github.com/oceanbase/powercontext/pull/3346)。我补充了跨客户端回归测试和中英文文档。[上游评审](https://github.com/oceanbase/powercontext/pull/3346#pullrequestreview-6395065697)确认，另一端编辑或遗忘记录后，提交旧预览会返回 HTTP 409，记录保持不变。该 PR 已合并。

## 评测证据

在一组 **12 题实模开发集压力测试**中，模型、任务、容器和评分器固定，每个检查点最多 3 次模型请求。加入「验证后显式提交」后，独立验收从 **5/12 提升至 12/12**，实报输入和输出 Token 合计减少 **28.2%**。后续候选在同样紧预算的分布外留出集上为 **0/5 → 0/5**。评测记录中保留了失败终态和重新标定资源后的对照。[评测口径与收据](docs/evidence.md)

## 本地复现

需要 Python 3.12、Git 和可用的 Linux Docker 容器环境。模型使用固定协议夹具，运行时、容器、SQLite 与 Git 走实际代码，模型 API 调用为 0。

```bash
docker pull python:3.12-slim
python -m pip install -r requirements-test.txt
python -m pytest -q tests
```

独立评分与评测门禁参见 [EvalHarness](https://github.com/egg666rafa/eval-harness)。
