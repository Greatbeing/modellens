<!-- mcp-name: io.github.Greatbeing/modellens -->

<div align="center">

# 🔭 ModelLens

### 知道你的网关上哪些模型真的能用。

**面向 OpenAI 兼容网关的 usage-first 证据层。** 网关自己的请求日志就是证据：状态、成功率、TTFT、新鲜度、样本量，来自真实流量 —— 零 token。探针是可选、带预算的准入审计，只给没有流量的模型用。

[![PyPI](https://greatbeing.github.io/modellens/badges/version.svg)](https://pypi.org/project/modellens-mcp/)
[![downloads](https://greatbeing.github.io/modellens/badges/downloads.svg)](https://pypistats.org/packages/modellens-mcp)
[![tests](https://greatbeing.github.io/modellens/badges/tests.svg)](https://github.com/Greatbeing/modellens/actions/workflows/test.yml)
[![Python](https://greatbeing.github.io/modellens/badges/python.svg)](https://github.com/Greatbeing/modellens/blob/main/pyproject.toml)
[![dependencies](https://greatbeing.github.io/modellens/badges/dependencies.svg)](https://github.com/Greatbeing/modellens/blob/main/pyproject.toml)
[![license](https://greatbeing.github.io/modellens/badges/license.svg)](https://github.com/Greatbeing/modellens/blob/main/LICENSE)
<br>
[![MCP Registry](https://greatbeing.github.io/modellens/badges/registry.svg)](https://registry.modelcontextprotocol.io/servers/io.github.Greatbeing/modellens)
[![website](https://greatbeing.github.io/modellens/badges/website.svg)](https://greatbeing.github.io/modellens/)
[![Magpie community](https://greatbeing.github.io/modellens/badges/magpie.svg)](https://github.com/magpie-community/plugins/tree/main/packages/modellens)
[![Magpie models alive](https://greatbeing.github.io/modellens/badges/models-alive.svg)](https://greatbeing.github.io/modellens/api/gateways.json)

</div>

<p align="center"><a href="https://github.com/Greatbeing/modellens/blob/main/README.md">English</a> · <b>简体中文</b></p>

## 从你已经付过钱的证据开始

网关本来就在写请求日志。`modellens checkup <log>` 把它变成一次决定 —— **状态 → 归因 → 建议 → 复测** —— 零 token、不发探针：

```bash
modellens checkup ~/.config/magpie/usage.jsonl
```

```
# ModelLens usage — state from real traffic only (zero tokens)

Window: last 24h · 12 models with attempts · 1,727 attempts · success 92.8%

| model                              | state    | n    | success | Wilson LB | TTFT p50 |
|------------------------------------|----------|-----:|--------:|----------:|---------:|
| workbuddy-ai/deepseek-v4.1-flash   | healthy  |  278 |   99.3% |      0.97 |     3398 |
| trae-cn/deepseek-v4.1-flash        | healthy  |   92 |   97.8% |      0.92 |     2908 |
| opendesign-go/deepseek-v4.1-flash-1214 | degraded | 1151 | 93.1% |   0.92 |     7568 |
| radeon-cloud/DeepSeek-V4.1-Flash   | degraded |   58 |   72.4% |      0.60 |    17884 |
...
Picked (highest Wilson LB among healthy): workbuddy-ai/deepseek-v4.1-flash
Fastest healthy: trae-cn/deepseek-v4.1-flash
```

同一次运行还给出失败归因（责任层）、waste bill、demand map、routing regret 和速度证据（TTFT / decode / goodput）。

**一条命令跑完整条流水线：`modellens checkup <log>`。** 改路由前存档，改完对比：

```bash
modellens checkup <log> --save before.json
modellens checkup <log> --compare before.json
```

### 接受的日志（`--format auto|magpie|newapi|litellm`）

| 格式 | 来源 | 说明 |
|---|---|---|
| `magpie` | Magpie `usage.jsonl` | 每次请求（含失败）、TTFT、in/out/cache_read |
| `newapi` | New API / one-api 的 **SQLite**（`logs` + `channels`） | type 2 = consume，New API type 5 = 错误日志；`use_time` 是秒（new-api），`elapsed_time` 是毫秒（one-api）；one-api 只记成功消费 → 没有失败侧，成功率会读成 ~100% |
| `litellm` | LiteLLM **SQLite**（`LiteLLM_SpendLogs` + `LiteLLM_ErrorLogs`） | SpendLogs 记成功（startTime/endTime → ms），ErrorLogs 记失败（带 `status_code`） |

TTFT 只有日志里有才给（Magpie）。不认识的 schema 会明确报错，不会静默把所有模型变成 `unknown`。详见 [docs/checkup.md](https://github.com/Greatbeing/modellens/blob/main/docs/checkup.md)。

### 五个定义

| 量 | 规则 |
|---|---|
| attempt | 真实（非合成）请求、记在真正服务的模型名下；用户取消和客户端错误不算 attempt |
| 成功率 | ok / attempts，带 95% Wilson 下界 |
| 延迟 | 成功 attempt 的 TTFT p50/p95（总 ms 会报，但不参与排名） |
| 新鲜度 | 距最新 attempt / 最新成功的小时数；超过 `--fresh-hours` 即 stale |
| 样本量 | n = attempts；低于 `--min-evidence`（5）为 `low_evidence` |

`state`：unknown → stale → low_evidence → failing（<50%）→ degraded（50–95%）→ healthy（≥95%）。

### Doctor —— 谁都能看懂的健康报告

`modellens doctor audit.json` 把一份保存的 `modellens/audit@1` 快照变成白话版 Gateway Health Report —— 四个数、要注意什么、下一步做什么：

```
ModelLens Gateway Health Report

359 models advertised
214 models responded
201 models passed streaming
145 models failed both chat attempts

Attention required:
  27 quota or rate-limit failures
  25 payment-required failures
  13 responders without a successful stream check
...

Recommendations:
  Review provider quotas
  Recheck affected channels
  Verify streaming before enabling stream-only clients
```

`--json` 输出 `modellens/doctor@1`。详见 [docs/doctor.md](https://github.com/Greatbeing/modellens/blob/main/docs/doctor.md)。

### 没有日志？做一次带预算的准入审计

读不到日志时（第三方网关、全新网关），用一次带预算的 `audit`（每个模型一次真实 completion），再跑 `doctor`：

```bash
modellens --config config.json --data history.json --once audit \
  --endpoint gw --limit 3 --no-stream --plan          # 先看上限
modellens --config config.json --data history.json --once audit \
  --endpoint gw --limit 3 --no-stream \
  --max-requests 12 --max-output-tokens 20000 --max-cost 0.50
```

`--plan` 输出 `modellens/plan@1`：各检查的 calls、`max_requests`、`max_output_tokens`、`cost_usd`（按广告单价估算）、`exceeded`。`--max-cost` 超限拒绝，任一目标价格未知也拒绝。`--daily-budget` 走本地账本（`MODELLENS_SPEND_FILE`，默认 `~/.config/modellens/spend.json`）。详见 [docs/cli.md](https://github.com/Greatbeing/modellens/blob/main/docs/cli.md)。

---

## 安装

```bash
pip install modellens-mcp
modellens checkup ~/.config/magpie/usage.jsonl
```

或者从源码直接跑 —— 零依赖、无需安装：

```bash
curl -fsSL https://raw.githubusercontent.com/Greatbeing/modellens/main/modellens.py -o modellens.py
python3 modellens.py checkup ~/.config/magpie/usage.jsonl
```

零依赖：Python 3.9+ 标准库。

## 配置（只有 probe/audit 路径需要）

`config.json` 列出一个或多个 OpenAI 兼容端点：`name`、`base_url`、可选 `api_key`、可选 `models` 过滤、`enabled`。

```json
{"endpoints": [{"name": "gw", "base_url": "https://your-gateway/v1",
                "api_key_env": "GATEWAY_API_KEY"}]}
```

完整选项与预设：[docs/configuration.md](https://github.com/Greatbeing/modellens/blob/main/docs/configuration.md)。

## Magpie 用户

```bash
modellens magpie            # 零配置：读 ~/.config/magpie/usage.jsonl，只输出状态
modellens magpie --full     # + 归因 / waste / demand（等同 checkup）
```

Magpie 社区插件提供 `modellens_probe` + `modellens_status`（PR #2574 / #2635 已合并）。见 [integrations/magpie](https://github.com/Greatbeing/modellens/tree/main/integrations/magpie/)。

## 作为 MCP server 运行

把任意 MCP 客户端指向 `modellens`（带 `--config` 和 `--data`）；stdio 上暴露七个工具（`list_models`、`probe`、`ranking`、`recommend`、`report`、`analyze`、`audit`）。`audit` 和 `report` 接受 `format: "json"`。

客户端配置与工具参数：[docs/mcp-server.md](https://github.com/Greatbeing/modellens/blob/main/docs/mcp-server.md)。

## 箱子里还有（完整套件）

usage-first 流水线是默认路径；探针工具箱仍在，用于没有日志、或要验证能力的场景。

| 工具 | 作用 |
|---|---|
| `audit` | 对网关做一遍：广告 vs 可用、延迟、失败分类、逐模型判定（Markdown + JSON） |
| `probe` | 每个模型一次真实对话请求；可选 streaming/TTFT、tool calls、JSON mode |
| `ranking` / `recommend` | Wilson 下界评分；`--require stream,tools,json --min-samples 5` |
| `explain` | 针对一份快照解释单个模型的证据（`explain audit.json --model ID`） |
| `verify` | 离线资格门禁，给 CI 用（`--require`、`--max-age-hours`、`--fail-on`） |
| `diff` | 前后对比：added/removed/lost/recovered/lost streaming/slower |
| `monitor` | 常驻探测，自适应节奏 + 来自 Magpie 日志的被动证据 |
| `proxy` | OpenAI 兼容路由代理（`model: "auto"`），可选 strict evidence |

集成：Open WebUI Pipe、LiteLLM `model_list`、New API cleanup、Magpie usage log、Magpie 社区插件、MCP server、公开 JSON API、健康徽章。见 [docs/integrations.md](https://github.com/Greatbeing/modellens/blob/main/docs/integrations.md)。

## 文档

[Quickstart](https://github.com/Greatbeing/modellens/blob/main/docs/quickstart.md) ·
[checkup](https://github.com/Greatbeing/modellens/blob/main/docs/checkup.md) ·
[doctor](https://github.com/Greatbeing/modellens/blob/main/docs/doctor.md) ·
[analyze](https://github.com/Greatbeing/modellens/blob/main/docs/analyze.md) ·
[CLI](https://github.com/Greatbeing/modellens/blob/main/docs/cli.md) ·
[audit](https://github.com/Greatbeing/modellens/blob/main/docs/audit.md) ·
[scoring](https://github.com/Greatbeing/modellens/blob/main/docs/scoring.md) ·
[monitor](https://github.com/Greatbeing/modellens/blob/main/docs/monitor.md) ·
[proxy](https://github.com/Greatbeing/modellens/blob/main/docs/proxy.md) ·
[integrations](https://github.com/Greatbeing/modellens/blob/main/docs/integrations.md) ·
[configuration](https://github.com/Greatbeing/modellens/blob/main/docs/configuration.md) ·
[MCP server](https://github.com/Greatbeing/modellens/blob/main/docs/mcp-server.md) ·
[positioning](https://github.com/Greatbeing/modellens/blob/main/docs/positioning.md) ·
[pain points](https://github.com/Greatbeing/modellens/blob/main/docs/pain-points.md) ·
[benchmarks](https://github.com/Greatbeing/modellens/blob/main/benchmarks/README.md) ·
[website](https://greatbeing.github.io/modellens/)

## 诚实说明

- **usage 证据只覆盖发生过的流量。** 没有 attempt 的模型是 `unknown` 或 `stale` —— 沉默不是健康。audit 探针填的是日志填不了的冷启动空白。
- **它是观察性的。** 测的是成功、延迟、取消；不测回答质量。难题会被路由到强模型、失败更多 —— 排名前先在同一 agent/task 层里比。
- **成功率需要 attempt 做分母。** 合成行、用户取消、客户端错误都排除（`--state` 和 `checkup` 用这个口径；`analyze` 自 0.8.2 起一致）。
- **探测要花 token。** 每次探测都是一次真实 completion。`--plan`、`--max-requests`、`--max-output-tokens`、`--max-cost`、`--daily-budget` 会在第一个请求前拒绝。成本是广告单价的上限估算，不是账单；价格未知 → 拒绝。
- **预算覆盖一次 CLI/MCP 的 `probe`/`audit`。** `modellens-monitor` 和 proxy 的后台探测有自己的批次/间隔限制。
- **一次探测是弱证据。** n=2 是 `low_evidence`；报告处处给出样本量与 Wilson 下界。
- **对话成功不代表有能力。** 各 check 分开记录（`visible`、`exact`、`stream`、`complete`、`tools`、`json`）；unknown、无日期或 stale 的 check 不算通过。
- **HTTP 200 不等于成功。** 200 带 `{"error": ...}`、空 choices 或 HTML 都算失败。
- **延迟取决于你。** 你的网络也在测量里。
- **`ranking`/`recommend`/`report` 只读但非离线** —— 会 GET 各端点的 `/models`（不推理、不花 token）。

## 开发

零依赖，只用标准库。跑单测（网络已 stub）：

```bash
python -m unittest discover -s tests -v
```

`tests/` 覆盖评分、判定、历史存储、推荐、发现/价格解析、流式探测、MCP 协议、proxy、usage-first 定义与日志适配（`test_adapters.py`）、`checkup`、`doctor` 与成本预算。CI 在 Python 3.9–3.13 上运行，并跑 `ruff check .`。

## 致谢

感谢 [**OpenDesign Go**](https://go.open-design.ai/?utm_source=affiliate&utm_medium=creator&utm_campaign=affiliate_evergreen&utm_content=aff_038&ref=d3f2ddeaef9e4c35979f48f0b744a653) —— ModelLens 的合作伙伴 —— 提供试用额度，支持了早期的模型探测实验。

## 许可

MIT。拿去用、发布、fork。
