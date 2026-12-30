# Lean AI Metering · AI 用量和费用对账

用 Lean 4 逐笔核对 AI 网关调用、供应商账单和客户扣款。

[English](README.md) · [用自己的导出记录对账](#用自己的导出记录对账) · [重新采集](#重新采集) · [LeanFactory](https://github.com/shencebebetterme/LeanFactory)

**两次 SQLite 运行的客户扣款总额都是 3,360,000 纳美元。其中一次给租户 7 少计了 480,000，给租户 9 多计了同样的金额。** 两次运行成功交付的请求相同，供应商账单连缓存词元数都逐项一致。

## 重放这次错账

在仓库根目录使用 [Lean 4.35.0](lean-toolchain) 和 Python 3.11 及以上版本。离线复验只需要 Lean 自带的库和 Python 标准库。

```sh
lake build
python3 -S scripts/verify.py examples/good.json

# 预期退出 1。查看 shifted、unexpected 和 missing。
python3 -S scripts/verify.py examples/bad.json

# 预期退出 1。客户账本正确，供应商仍缺第 11 次调用的明细。
python3 -S scripts/verify.py examples/pending.json
```

[网关](examples/source/good/attempts.jsonl)在调用 11 收到了 stop，随后连接断开，最后的用量统计没有送达。请求 102 先成功，随后请求 101 重试成功。[供应商](examples/source/good/statement.csv)记录了三次调用成本。示例约定仅向客户收取确认交付的那一次费用。

| 调用 | 请求 · 租户 | 输入 / 其中缓存 / 输出 | 供应商费用 | 客户扣款 |
|---|---|---:|---:|---:|
| 11 · 中断 | 101 · 7 | 1,408 / 0 / 48 | 3,200,000 | 0 |
| 12 · 已交付 | 102 · 9 | 1,152 / 1,024 / 24 | 960,000 | 1,440,000 |
| 13 · 重试后交付 | 101 · 7 | 1,408 / 1,280 / 48 | 1,280,000 | 1,920,000 |
| 合计 | | | **5,440,000** | **3,360,000** |

金额均为整数，每 10⁹ 纳美元等于 1 美元。[费率](examples/source/good/rates.json)仅供测试。仅用网关收到的用量尾包估算成本会漏掉 3,200,000 纳美元。

[正确的分录](examples/source/good/ledger.csv)按请求 ID 关联订单与实际交付。[故障注入](scripts/capture.py)改为将按请求号排列的订单与按调用号排列的交付逐行配对。[错误的分录](examples/source/bad/ledger.csv)把调用 12 记到请求 101，把调用 13 记到请求 102。请求号和调用号各自仍唯一，总额也一致。修复时按请求号连接，并逐条核对调用号、租户和金额。

## 如何读结果

| 退出码 | 状态 | 处理方法 |
|---|---|---|
| 0 | `closed` | 每次调用都有对应的供应商明细，客户扣款全部匹配。 |
| 1 | `mismatch` | 已发现具体冲突。按报告查看 `conflict`、`badAttempts`、`badExpenses`、`duplicateExpenses`、`unexpected`、`missing` 和 `shifted`。 |
| 1 | `pending` | 已有记录相符。结账前按 `pending` 补取供应商明细。 |
| 2 | 未判定 | 排查输入格式错误、证书不符、文件错误或内核复验失败。 |

缺少供应商明细并伴随其他冲突时，优先报告冲突。`verified: true` 仅表示内核复验成功。`providerObservedNanoUSD` 只累加已提交的供应商分录。调用历史相互矛盾时，`retailDueNanoUSD` 和客户扣款对比字段为空。某一种分录出现次数不匹配时，报告列出次数较多一侧的全部同类分录。

```sh
work=$(mktemp -d)
python3 -S scripts/verify.py examples/good.json --write "$work/Good.lean"
python3 -S scripts/verify.py examples/good.json --verify "$work/Good.lean"
python3 -S scripts/verify.py examples/baseline.json
python3 -S scripts/verify.py examples/alternate.json
```

[基线样例](examples/baseline.json)只有一次成功调用。[另一份样例](examples/alternate.json)在 stop 之前断开，未重试的调用仍有供应商明细。签发和核验证书都保留原有退出码，包括[错账](examples/bad.json)和[未决账单](examples/pending.json)。[复验工具](scripts/verify.py)绑定原始 JSON 字节摘要与类型化记录，重新生成证书并逐字节核对，仅将重新生成的源码送入 `lean --trust=0`。写证书时请提供新路径。

## 用自己的导出记录对账

按[导出样例](examples/source/good)准备一个目录。三个来源对同一对象使用一致的匿名整数编号。请勿把提示词、回复或密钥写入对账文件。

| 文件 | 约定 |
|---|---|
| [rates.json](examples/source/good/rates.json) | 供应商和客户各一份价格表，分别给出普通输入、缓存输入和输出的每词元整数单价。 |
| [attempts.jsonl](examples/source/good/attempts.jsonl) | 每次实际调用一行，按发生顺序排列。`id` 唯一。同一请求重试时保持 `request` 和 `tenant` 不变。`stop` 和 `delivered` 为布尔值。`usage` 取简化后的 SDK 用量对象或 null。 |
| [statement.csv](examples/source/good/statement.csv) | 按调用号给出四个词元计数和实际费用，零费用也要单列。 |
| [ledger.csv](examples/source/good/ledger.csv) | 实际入账的请求号、租户、调用号和金额。已交付且价格为零的请求也需零金额分录。 |

严格沿用样例字段和 CSV 表头。选取同一套文本费率和客户入账已完成的时间段。缓存输入计入总输入。确认交付要求同时收到 stop 和用量。中断时也可能已收到用量。两套价格分别按“普通输入单价 ×（输入数 − 缓存数）＋ 缓存单价 × 缓存数 ＋ 输出单价 × 输出数”计算。

```sh
work=$(mktemp -d)
python3 -S scripts/export.py examples/source/good "$work/day1.json"
python3 -S scripts/export.py examples/source/reopened "$work/day2.json"
python3 -S scripts/verify.py "$work/day1.json"
python3 -S scripts/verify.py "$work/day2.json"
python3 -S scripts/export.py examples/source/good "$work/both.json" --then examples/source/reopened

# 预期退出 1，retryAfterDelivery。请求 101 在调用 13 已交付，调用 14 又发起了一次。
python3 -S scripts/verify.py "$work/both.json"
```

**两段记录分别通过，合并核对却能发现重复扣款。** 导出时应保留跨时间段的原始请求号。[导出工具](scripts/export.py)在相同费率下直接拼接记录，保持原始顺序和重复项。[合并定理](AIMetering.lean)给出了两段均有效时合并后仍有效的充要条件。调用号不能重复，跨时间段出现的同一请求必须保持租户不变，且在前一段未曾确认交付。

`ai-metering-v1` 每份 JSON 接受 1–64 次调用、最多 64 条供应商明细和 64 条客户分录。编号和单笔金额在 0 到 2⁶³−1 之间，词元计数不超过 2³¹−1，单价不超过 10⁹。排查某个请求时请保留它的全部重试记录。

## 重新采集

已在 Linux、CPython 3.13.2 和 SQLite 3.47.1 上实测。安装[锁定的依赖](requirements.txt)后，采集仅使用本机回环地址和测试密钥。

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: -r requirements.txt
work=$(mktemp -d)
.venv/bin/python scripts/capture.py "$work/data" --sources "$work/source"
cmp examples/good.json "$work/data/good.json"
scripts/check.sh
scripts/check.sh --live
```

[采集器](scripts/capture.py)通过 OpenAI Python 3.76.1 向本地 HTTP 测试服务发送合成文本。[流式接口](https://developers.openai.com/api/reference/resources/chat/subresources/completions/streaming-events)在连接中断时可能收不到最后的用量块。服务提前关闭连接，发出的正文短于 HTTP 声明的长度。SDK 捕获传输异常，重试场景由网关主动重新调度。

测试服务使用 tiktoken 0.14.0 和本地 `cl100k_base` 词表统计消息正文与回复。示例按租户缓存完整的 256 词元前缀页，开始前预热两条前缀。[LiteLLM](https://github.com/BerriAI/litellm/blob/main/litellm/cost/dispatch.py) 1.116.0 按本地模型的费率调用 `cost_per_token`，转换为最近的整数纳美元时要求差值小于 0.000001 纳美元。SQLite 使用整数独立计算客户扣款。导出时重新打开两个数据库读取已提交记录。未决样例故意暂不导出最后一笔供应商明细。

## 证明范围

[模型](AIMetering/Model.lean)定义可执行检查和目标性质。[可靠性与完备性证明](AIMetering.lean)把检查结果与 `Valid` 联系起来。通过时，每次实际调用恰有一条供应商明细，每个确认交付的逻辑请求按客户费率计费一次，未交付的调用没有客户扣款，各租户总额正确。若仅缺一笔供应商明细，且该调用也缺少用量尾包，另一定理证明任何自洽的计数都能补成有效记录。[联合证明](tests/Window.lean.in)对比两种 SQL 连接、未决账单和跨时间段重复交付。[测试](tests/test_offline.py)覆盖主样例中供应商和客户分录的全部排列、计数改动、格式错误、证书替换及 64 行边界。

证明依赖真实完整的网关记录、可信导出、一致的编号、固定价格和完整的客户账本。如果所有来源同时缺失一次调用，本工具无法发现。当前模型不涉及税费、退款、阶梯价格、工具和多模态用量。演示使用真实 SDK、分词器、计价代码和数据库，服务与业务数据为本地模拟，错误由应用层主动注入。结论限于所给记录，不代表生产账单、上游缺陷或分词器、存储引擎、网络的整体正确性。
