# AgentHarness Solo · 电商库存诊断与售后对账

**两笔订单都在发货前取消了。店里都剩 5 件 A、2 件 B，为什么一笔要暂缓，另一笔只补 1 件 B？**

**[对照两笔订单](https://egg666rafa.github.io/agent-harness-solo/)**　·　[看 37 秒短片](https://egg666rafa.github.io/agent-harness-solo/#video)　·　[试试审批后改库存](https://egg666rafa.github.io/agent-harness-solo/#approve)　·　[本地复现](commerce/README.md)

[![T07 的 2 件 A 来自人工导入，T09 的 2 件 A 由订单退回。点击查看两笔订单的库存流水。](docs/preview.png)](https://egg666rafa.github.io/agent-harness-solo/)

下单前，店里有 5 件 A、3 件 B。顾客买了 2 件 A 和 1 件 B。取消后，两笔订单里 A 都从 3 件变回了 5 件。

| 工单 | 查到的流水 | 处理结果 |
| --- | --- | --- |
| **T07** | 人工导入把 A 调回了 5 件，原订单仍记着扣了 2 件 A。 | 先查导入凭证，保留原数。实验中直接按行回补，购物车能加到 **7 件 A**。 |
| **T09** | 原订单已退回两件 A，轮到 B 时程序中断。 | 调用整单恢复，跳过 A，**只补回 1 件 B**，清除整单扣减标记。 |

[试一次按行回补](https://egg666rafa.github.io/agent-harness-solo/#blind) · [对照处理结果](https://egg666rafa.github.io/agent-harness-solo/#safe) · [店铺原始记录](commerce/evidence/reconcile.json)

## 从处理建议到实际写入

| 环节 | 实验结果 | 实现与记录 |
| --- | --- | --- |
| 重现问题 | 以公开商家报障为线索，在 2 个 WooCommerce 版本、3 种配置下各跑 11 条取消与退款路径，共 **33 次**。 | [案例来源](commerce/data/after_sales.json) · [回放](commerce/after_sales.py) · [结果](commerce/evidence/after_sales.json) |
| 诊断 | 同一组 18 张工单换序再测。规则、单次模型和 Solo 的最终建议均为 **18/18**。Solo 记录每次查过的证据。 | [诊断与判分](commerce/diagnosis.py) · [对照结果](commerce/evidence/triage/score.json) |
| 执行前复查 | 3 份回补方案各测 3 种状态，执行 **3 次**，拦下 **6 次**。其中 3 次库存已经调回原数，流水仍有新改动。 | [复查逻辑](commerce/settle.py) · [9 次记录](commerce/evidence/triage/settlement.json) |
| 重启后对账 | 在 6 个位置中断进程，再加入 3 次人工改量。9 个现场中，**1 次重新回补，3 次确认已完成，5 次转人工**。 | [逐个查看](https://egg666rafa.github.io/agent-harness-solo/#restart) · [SQLite 账本](solo/ledger.py) · [恢复逻辑](commerce/restart.py) · [记录](commerce/evidence/triage/restart.json) |

例如，店铺已经写入，回执却没来得及保存。Solo 账本把原调用标为 `unknown`，阻止直接重发。重启后，程序核对订单行、扣减标记和库存流水，确认 A、B 都已回库，新增写入为 **0 次**。

**另一组对账实验。** Olist 的 625 笔取消订单中，有 461 笔能比较商品、运费和支付金额。直接关联商品与支付明细会重复计数，出现 59 笔差异。按订单分别汇总再比较，差异剩 2 笔。[SQL 与数据来源](commerce/fulfillment.py) · [汇总结果](commerce/evidence/fulfillment.json)

个人项目，使用 Docker 隔离店和公开数据，未连接真实商家或支付系统。egg666rafa 确定业务场景和核验重点，使用 Codex 辅助开发和验证。浏览器页面回放已保存的记录，可直接切换不同处理方式。

---

<details>
<summary><strong>Solo 执行引擎 · 编码 Agent、交付验收与版本回退</strong></summary>

## 编码 Agent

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

</details>
