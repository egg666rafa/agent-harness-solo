# 取消订单后，哪些库存可以补回？

[交互回放](https://egg666rafa.github.io/agent-harness-solo/) · [短片](../docs/inventory.mp4) · [审批复查](https://egg666rafa.github.io/agent-harness-solo/#approve) · [中断恢复](https://egg666rafa.github.io/agent-harness-solo/#restart)

一位商家在 [WooCommerce 支持论坛](https://wordpress.org/support/topic/intermittent-woocommerce-order-stock-issue-stock-reserved-but-stock-reduction/) 提到，取消订单后库存偶尔没有恢复。订单行已经记下扣减，整单标记却没有更新。这里把这些现象拆成可以重复触发的实验，商家原店的具体原因仍未知。

## 用 Python 核对已有记录

克隆整个仓库，在根目录运行。Python 3.12 即可，无需店铺账号、Docker 或模型密钥。

```sh
python commerce/verify.py
python commerce/demo_data.py --check
```

第一条命令核对 33 次店铺回放、原生恢复操作、18 张售后工单的建议与取证、9 次执行前复查和 9 次中断恢复。第二条把网页里的库存数、操作来源、审批和恢复结果与原始记录逐项比对。直接打开 [docs/index.html](../docs/index.html) 也可以离线操作。

## 跟着 T07 和 T09 查一次

两次实验从同一份店铺备份开始，原生订单号都是 13。T07、T09 是第一组排列中的工单号。两次都假设仓库确认尚未发货。

| 核对项 | T07 · 人工调量 | T09 · 回库中断 |
| --- | --- | --- |
| A 的流水 | 5 → 3 由订单扣减，3 → 5 来自导入 | 5 → 3 由订单扣减，3 → 5 由原订单退回 |
| B 的流水 | 3 → 2 | 3 → 2 |
| 订单行剩余扣减 | A 2 件，B 1 件 | A 0 件，B 1 件 |
| 直接按行回补 | A 7 件，B 3 件，购物车接受 7 件 A | A 5 件，B 3 件，整单仍标记已扣减 |
| 从原状态重新处理 | 等待核实导入来源，库存不动 | 调用整单恢复，只补回 B，清除标记 |

[逐步状态与购物车响应](evidence/reconcile.json) · [两种恢复入口](reconcile.py) · [诊断判断与证据要求](diagnosis.py) · [三组处理建议对照](evidence/triage/score.json)

**审批通过后仍要复查。** [settle.py](settle.py) 比较审批时和执行前的订单行、标记、库存、流水。3 份方案分别试库存不变、改量、改量后又调回。只有 3 次不变的操作执行。[逐次记录](evidence/triage/settlement.json)

**进程能续跑，不代表库存需要再补。** [restart.py](restart.py) 先读 [Solo 的 SQLite 账本](../solo/ledger.py)，再向店铺核实。9 次中断里，3 次允许显式续跑。实际新增 1 次回补，3 次确认已完成，5 次交给人工。对照下列两条记录就能看出区别。

- [写入后回执丢失](https://egg666rafa.github.io/agent-harness-solo/#no_receipt)时，原调用结果未知。店铺已经补齐，程序不再写入。
- [记录计划后运营改量](https://egg666rafa.github.io/agent-harness-solo/#edited_before_send)时，账本允许续跑。库存已有其他改动，程序暂停回补。[完整中断记录](evidence/triage/restart.json)

## 重跑隔离店

需要 Python 3.12、Docker Linux 容器和网络。首次运行下载指定版本的公开安装包并核对摘要。临时店铺使用独立数据库和内部网络，不映射宿主机端口。每项 `recheck` 都将新结果与归档进行比较。

```sh
cd commerce
python prepare.py --fetch
python after_sales.py recheck
python reconcile.py recheck
python settle.py recheck
python restart.py recheck
```

[店铺环境](store.py) · [版本、商品、退款条件](data/after_sales.json) · [原生调用](after_sales.php) · [库存流水插件](abilities.py)

- 订单实验覆盖 WooCommerce 11.1.0 传统订单表、11.4.1 传统订单表及 HPOS。实验只在隔离店中写入，无实际扣款或退款。
- 模型对照使用 18 张固定工单、两种排列。发布版保留[实验约定](evidence/triage/protocol.json)、输入、已保存的回答和判分代码。复核入口是 `verify.py`。原实验的付费请求脚本未随仓库分发，`diagnosis.contract` 仅用于记录原实验环境。
- 历史实验和公开版 Solo 在路径校验、追踪代码上有差异。重跑使用相邻的 `solo/` 包，打印两套源码摘要。比较时排除这些版本标识和随机目录、网络名，核对执行结果、账本状态、库存及购物车读数。
- 若需验收静态页面，在仓库根目录用 `npm install --no-save --package-lock=false playwright@1.59.1` 安装可选测试依赖，使用本机 Chrome 执行 `node commerce/showcase.mjs`。测试覆盖桌面、手机、视频播放和跳转。

## 两组独立的公开数据

- **Olist 订单对账**。在本目录先执行 `python fulfillment.py fetch`，再执行 `python fulfillment.py recheck`。分别汇总每笔订单的商品、运费和支付明细后，461 笔金额可比的取消订单中仍有 2 笔差异。[代码](fulfillment.py) · [汇总](evidence/fulfillment.json)。来源为 Olist 的 [Brazilian E-Commerce Public Dataset v2](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce)。筛选、关联和汇总后的相关数据沿用 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)。
- **UCI 发票候选**。按客户、商品、价格和历史时间匹配可能的原单。只有候选，缺少签收与质检凭证时不得据此回补。安装 openpyxl 后执行 `python retail.py fetch` 及 `python retail.py recheck`。参见[处理条件与署名](data/after_sales.json)和[统计结果](evidence/retail.json)。Daqing Chen，[Online Retail](https://doi.org/10.24432/C5BW33) 与 [Online Retail II](https://doi.org/10.24432/C5CG6D)，UCI，按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 发布，已筛选、关联并去标识化。
