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

## 评测证据

在一组 **12 题实模开发集压力测试**中，模型、任务、容器和评分器固定，每个检查点最多 3 次模型请求。加入「验证后显式提交」后，独立验收从 **5/12 提升至 12/12**，实报输入和输出 Token 合计减少 **28.2%**。后续候选在同样紧预算的分布外留出集上为 **0/5 → 0/5**。评测记录中保留了失败终态和重新标定资源后的对照。[评测口径与收据](docs/evidence.md)

## 本地复现

需要 Python 3.12、Git 和可用的 Linux Docker 容器环境。模型使用固定协议夹具，运行时、容器、SQLite 与 Git 走实际代码，模型 API 调用为 0。

```bash
docker pull python:3.12-slim
python -m pip install -r requirements-test.txt
python -m pytest -q tests
```

公开快照的 15 项测试已通过。本仓展示持续开发项目的核心工程链路。独立评分与评测门禁参见 [EvalHarness](https://github.com/egg666rafa/eval-harness)。
