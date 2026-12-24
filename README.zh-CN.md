<!-- mcp-name: io.github.Greatbeing/modellens -->

<div align="center">

# 🔭 ModelLens

### 看清网关里哪些模型真的能用。

**面向 OpenAI 兼容网关的 usage-first 证据层。** 以网关自己的请求日志为证据：从真实流量得出状态、成功率、TTFT、新鲜度、样本量——零 token。探针只是可选、有预算的准入审计。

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

<p align="center"><a href="README.md">English</a> · <b>简体中文</b></p>

**某网关宣称提供 359 个模型，其中 145 个（40%）从未成功回答过一次真实请求。**
渠道级健康检查每个渠道只测一个模型，同一渠道下其余的死模型照样留在列表里。免费模型静默失败：额度耗尽、上游消失、模型名写错。

ModelLens 测量列表仅仅宣称的东西。八项能力，共用一份历史记录——按需取用，或跑完整闭环：

| 能力 | 你能得到什么 | 解决什么问题 |
|---|---|---|
| 🔎&nbsp;**发⁠现** | 读取每个已配置端点的 `/v1/models`；网关公布价格时一并带上。不发补全，不耗 token。 | “网关说有 359 个模型——实际有什么，多少钱？” |
| 🧪&nbsp;**探⁠测** | 给每个模型发送一次真实补全——和用户会发的请求一样——记录成功率、延迟 p50/p90、流式 TTFT、工具调用支持，以及**失败原因**（400/402/403/404/410 对比 429、超时、5xx）。 | “列表里有——但它真的能答吗？多快？那个 400 是模型死了，还是它不能聊天？” |
| 📊&nbsp;**排⁠名** | 给每个模型打分：成功率取 95% **Wilson 下界**（50%），速度（30%），稳定性（20%）。少于 5 次探测会标 `low_evidence`。 | “只答对一次的模型不该压过稳定答对四十次的——昨天的赢家也不该默认继续排第一。” |
| 🎯&nbsp;**推⁠荐** | `fast` / `cheap` / `capable` 三档按实测证据选出最合适的模型，并附上理由与样本量。 | “这个请求现在该用哪个模型？” |
| 📋&nbsp;**审⁠计** | 一条命令，生成整个网关可分享的 Markdown + JSON 报告：宣称 vs 存活、延迟、失败分布、逐模型结论。`--passes` 增强证据；`--json` 输出 `modellens/audit@1`。 | “把整个目录的真相给我看——并且能交给别人。” |
| 📡&nbsp;**监⁠控** | 常驻运行。只探到期的模型（自适应间隔 + 结构性失败退避），发现**新增与下架**的模型，记录上下线，还能把网关自己的请求日志当作**零 token 证据**。输出 `status.json` + `status.md`。 | “模型挂了或上新了告诉我——但别每小时重探 150 个死模型。” |
| 🧭&nbsp;**路⁠由** | OpenAI 兼容代理：`model: "auto"`（或 `auto:fast` / `auto:capable` / `auto:cheap` / `auto:balanced`）路由到实测最好的模型，带故障转移、熔断、粘性会话、成本上限、能力门槛和 Prometheus 指标。真实模型 ID 原样透传。 | “我的路由器挑列表第一个——恰好是最慢或最死的那个。” |
| 🔌&nbsp;**处⁠处⁠可⁠用** | MCP 服务器（六个给 Agent 用的工具）、Open WebUI Pipe（把死模型从选择器里藏掉）、LiteLLM `model_list` 生成器、New API 渠道×模型审计 + `--apply-prune` 清理、公开 JSON API 和 shields 徽章。 | “界面里还显示死模型”；“Agent 不知道哪个模型能用”；“New API 一个测试模型活着就判整条渠道健康。” |

所有能力共用一份 `history.json` 和同一套评分模型：
**发现 → 探测 → 排名 → 推荐 → 路由**；**审计**用来看清一次完整现状，**监控**用来持续维护。

**实测，不是口号**——本仓库自带这些数字，可用 [benchmarks/reproduce.py](benchmarks/reproduce.py) 复现：

- **359 个模型 → 214 个至少答过一次；145 个从未。**
- **真实流量只有在不是我们自己探测的时候才算证据。** 在一份本地 Magpie 日志里排除 ModelLens 自己的探测行（`agent: Python-urllib`）后，24 小时内只有 **5/359 个模型（1.4%）** 有真实客户端流量。我们此前报告的 72.4% 把自身探测也算了进去，现已撤回；详见 [benchmarks](benchmarks/README.md#2-your-own-traffic-is-a-free-probe)。
- 两台线上云机的 monitor 从约 **12,000 → 1,600 次请求/天**（自适应间隔 + 结构性失败退避 + 4 小时节奏，未计入任何被动流量）。

**正在用 Magpie？** monitor 可以直接把 Magpie 的请求日志当作免费存活证据；[Magpie 社区插件](https://github.com/magpie-community/plugins/tree/main/packages/modellens) 已经给 Agent 提供 `modellens_probe`，`modellens_status`（零 token 缓存状态）已在 2026-12-16 合并进 Magpie 插件仓库（PR #2574 / #2635）。[Magpie 接入指南 →](integrations/magpie/)

## 60 秒上手

**离线体验：** 在源码根目录运行 `python benchmarks/reproduce.py`，无需联网、网关或密钥，重算已发布数字；或运行 `python modellens.py demo` 评估随包附带的审计快照（214 个模型至少回答过一次，其中只有 201 个至少通过一次流式检查；全部 359 个模型均为小样本）。`doctor`、`explain` 和 `diff` 可检查任何保存的 `modellens/audit@1` 快照，不访问网络或凭据。

**检查自己的网关：** 替换示例地址，鉴权时预先设置环境变量 `GATEWAY_API_KEY`。第一段审计最多发出 3 次补全请求；第二段持续监控按需单独启动，会继续产生请求。

```bash
pip install modellens-mcp

cat > config.json <<'EOF'
{"endpoints": [{"name": "gw", "base_url": "https://your-gateway/v1", "api_key_env": "GATEWAY_API_KEY"}]}
EOF

# 一轮，不追加流式检查
modellens --config config.json --data history.json --once audit --endpoint gw --limit 3 --no-stream
```

```bash
# 保持状态新鲜：存活模型每 4 小时探一次，从 Magpie 日志免费拿存活证据
modellens-monitor --config config.json --data history.json --status status.json \
  --alive-interval 14400 --usage-log ~/.config/magpie/usage.jsonl
```

`status.json` 是 `modellens/status@1`：每个模型的状态、失败原因、上次成功时间和下次到期时间。任何路由、界面或 Agent 都能读它；实时数据面板发布在 [greatbeing.github.io/modellens](https://greatbeing.github.io/modellens/#live)。

**文档：** [快速开始](docs/quickstart.md) · [Monitor](docs/monitor.md) · [评分](docs/scoring.md) · [集成](docs/integrations.md) · [基准](benchmarks/README.md) · [网站](https://greatbeing.github.io/modellens/)

ModelLens 免费开源（MIT），没有付费版，也没有托管服务。零依赖：只用 Python 3.9+ 标准库；[`integrations/`](integrations/) 里的可选插件运行在别的应用内部，使用宿主应用自己的库。[OpenDesign Go](https://go.open-design.ai/?utm_source=affiliate&utm_medium=creator&utm_campaign=affiliate_evergreen&utm_content=aff_038&ref=d3f2ddeaef9e4c35979f48f0b744a653) 是 ModelLens 的合作伙伴，并为早期的模型探测实验提供体验使用额度。

## 为什么

如果你接入了不止一个模型供应商，你早就遇到过这些问题：

- 网关宣称提供 89 个模型。真的能答的有几个？
- 哪个是*今天*快的？昨天的答案已经过时。
- 你的路由器永远挑列表第一项——而第一项恰好很慢。
- 失败是隐形的，直到用户来投诉。

ModelLens 让这些变得可见。它区分了“相信模型列表”和“测量模型列表”两种情况。

一个线上网关的真实例子（89 个模型，探测 16 个）：

```
magpie/kilo/nvidia/nemotron-3.5-super-vl:free     97.6  100.0%    0.0%      628ms   healthy
magpie/auto/beam-free                             96.6  100.0%    0.0%      909ms   healthy
magpie/longcat/LongCat-2.5                        88.4  100.0%    0.0%     3104ms   mixed
magpie/group/daily                                70.0  100.0%    0.0%    77345ms   mixed
magpie/radeon-cloud/DeepSeek-V4.1-Flash           70.0  100.0%    0.0%    87388ms   mixed
magpie/nvidia/deepseek-ai/deepseek-v4.1-flash     0.0    0.0%  100.0%         -    unreliable
magpie/modelscope/Qwen/Qwen3.8-27B                 0.0    0.0%    0.0%         -    quota_blocked
```

默认路由组把一个 87 秒的模型排在第一位，而把一个 0.9 秒的模型排在第三。ModelLens 一遍就发现了。

---

## 安装

```bash
# 从 PyPI
pip install modellens-mcp
modellens --config config.json --data history.json --once ranking
```

或者直接从源码运行——零依赖，不用安装：

```bash
curl -fsSL https://raw.githubusercontent.com/Greatbeing/modellens/main/modellens.py -o modellens.py
python3 modellens.py --config config.json --data history.json --once ranking
```

## 配置

`config.json` 列出一个或多个 OpenAI 兼容端点：`name`、`base_url`，可选的 `api_key`、`models` 过滤器和 `enabled`。可选预设只预填 URL 和密钥环境变量——从不影响评分或路由。任何 OpenAI 兼容网关无需预设也能用。

完整选项和预设：[docs/configuration.md](docs/configuration.md)。

---

## 作为 MCP 服务器运行

把任何 MCP 客户端指向 `modellens`，传 `--config` 和 `--data`；通过 stdio 暴露六个工具（`list_models`、`probe`、`ranking`、`recommend`、`report`、`audit`）。`audit` 和 `report` 接受 `format: "json"`。

客户端配置、DeepSeek Harness 注册方式和工具参数：[docs/mcp-server.md](docs/mcp-server.md)。

---

## 审计一个网关

一条命令，一份可分享的报告：宣称的模型里有多少真的回答、有多快、其余的为什么失败。

```bash
modellens --config config.json --data history.json --once audit --endpoint gw --limit 100 > audit.md
```

每次探测都是一次真实补全；`--passes` 会把每个模型探测多次，以得到可发布的快照。参数、失败分类和 JSON schema：[docs/audit.md](docs/audit.md)。

---

## Monitor：让模型状态保持新鲜

`audit` 是一次性快照，跑完即止；免费模型每小时都在变。`modellens-monitor` 常驻运行：只探到期的模型，按探测结果自适应调整节奏，并写出一个人或另一个工具都能读的实时状态文件。完整参数、成本模型和注意事项：[docs/monitor.md](docs/monitor.md)。

```bash
modellens-monitor --config config.json --data history.json --status status.json
```

- **自适应节奏**——回答过的模型在 `--alive-interval`（默认 3600 秒）后复查；下线的等待 `--down-interval`（默认 21600 秒）。从未探过的优先，其次是最久没探的。
- **自己不会好的失败，很少检查。** 上次探测返回 400、402、403、404 或 410 的模型是被下架、欠费、无权限或拒绝聊天——等下去不会变。它们等待 `--structural-interval`（默认 86400 秒），而不是 `--down-interval`。在实测的网关上，下线模型里有 72% 和 85% 属于这一类，正是浪费配额的大部分。暂时性失败（429、超时、5xx）保持较短的间隔，因为它们真的可能恢复。
- **默认串行，可开并发**——`--concurrency N` 让最多 N 个探测同时在飞（实测：16 并发下 11 个模型 9.3 倍、24 个健康模型 14,927 probes/h，0 个 429）；并发时出现的 429 会串行复核，自伤的 429 不会被记成模型故障。`--batch` 限制每次 pass 探测多少模型；`--adaptive-timeout` 按模型自身历史推导超时，不再统一 90 秒。
- **状态跃迁**——`alive → down` 与 `down → alive` 记录在 `status.json`（最近 100 条）并打印；`--webhook URL` 会把每条 POST 为 JSON。
- **目录变化**——每个 `--discover-interval`（默认 600 秒）重新读 `/models` 并与上一次列表做 diff：新出现的模型记入 `catalog.changes`（并向 `--webhook` POST `{"event":"catalog",…}`），下一轮就会探测它——新上架的免费模型还没有证据，所以排在最前。被移除的模型从列表消失。
- **被动证据，零 token**——`--usage-log` 指向网关自己的请求日志（Magpie 的 `~/.config/magpie/usage.jsonl`）。真实客户端的请求才是证据：刚回答过的模型无需探测即证明存活，失败记录下原因；之后它只每 `--usage-interval`（默认 10800 秒）探测一次——必须短于路由的 6 小时新鲜度门槛，否则被真实流量证明的模型会在两次探测之间失去可路由证据。**探测流量不是证据**——ModelLens 自己的主动探测（`agent: Python-urllib`）和 Magpie 的 provider 测试（`agent: magpie` / `source: probe`）会被跳过，否则探测就会把自己认证成“真实流量”。日志按字节偏移读取，每个模型只保留最新样本。真实客户端流量可能很稀疏：在一份 359 个模型的审计目录上，24 小时内只覆盖 **5 个模型（1.4%）**，所以除非用户真的会调用很多模型，否则探测仍是主要证据。此前的 72.4% 统计包含了自身探测，现已撤回。
- **两个文件**——`status.json`（schema `modellens/status@1`）和 `status.md`。

`--once` 探测最多 `--batch` 个到期模型，写状态后退出（适合 cron / systemd-timer）。`--no-stream` 把每次探测的请求数减半；`--contains` 用模型 ID 子串限制监控范围。

```json
{
  "schema": "modellens/status@1",
  "gateway": "magpie",
  "updated_at": "2026-12-16T01:00:00Z",
  "summary": {"advertised": 359, "monitored": 359, "alive": 214, "down": 145,
              "structural_down": 102, "passive_alive": 164, "passive_down": 96,
              "unknown": 0, "alive_pct": 59.6},
  "models": [
    {"id": "agnes/agnes-3.0-flash", "state": "alive", "fail": null,
     "fail_status": null, "evidence": "usage",
     "latency_ms": 797.0, "probed_at": "2026-12-16T00:59:00Z",
     "last_ok_at": "2026-12-16T00:59:00Z", "next_due_at": "2026-12-16T01:59:00Z"}
  ],
  "transitions": [
    {"at": "2026-12-16T00:55:00Z", "model": "auto/x", "from": "alive", "to": "down",
     "fail": "quota / rate limit (429)"}
  ],
  "catalog": {"checked_at": "2026-12-16T01:00:00Z", "total": 359,
              "ids": ["agnes/agnes-3.0-flash"],
              "changes": [{"at": "2026-12-16T01:00:00Z", "change": "added",
                           "model": "auto/new-free:free"}]},
  "usage": {"log": "~/.config/magpie/usage.jsonl", "offset": 32048061,
            "max_age_s": 86400.0, "models": 260}
}
```

作为服务运行：[`deploy/modellens-monitor.service`](deploy/modellens-monitor.service)。

## 集成

模型列表被信任并展示给人看的地方，ModelLens 最有用。

| 集成 | 做什么 | 状态 |
|---|---|---|
| **[Magpie](integrations/magpie/)** | ModelLens 的实测就来自 Magpie：monitor 把 Magpie 的 `usage.jsonl` 当作零 token 存活证据；社区插件 [`@magpie-community/tools-modellens`](https://github.com/magpie-community/plugins/tree/main/packages/modellens) 给 Agent 提供 `modellens_probe`（opt-in 的即时检查）和 `modellens_status`（读缓存状态，零 token；v0.2.0 审核中）。 | ready |
| **[Open WebUI Pipe](integrations/openwebui/)** | 在 Open WebUI 里挡在网关前面，只列出审计实测存活的模型——一次线上运行里，356 个宣称的模型变成 215 个可见。`REQUIRE_CHECKS`（如 `stream,tools`）按实测检查过滤；无效值打印警告后忽略（fail open）。审计读不到时同样放行显示全部，而不是清空选择器。 | ready |
| **[LiteLLM](integrations/litellm/)** | 生成只包含应答过模型的 `model_list`。`--require stream,tools` 按实测检查过滤。LiteLLM 对你配置的模型做健康检查；这个工具决定该配置哪些。 | ready |
| **[New API](integrations/newapi/)** | 通过 New API 管理 API 做模型级健康审计：对每个渠道 × 它宣称的每个模型，调用 New API 自己的渠道测试端点。New API 的渠道健康只测每个渠道一个模型。`--apply-prune` 现在必须带 `--confirm-audit` 指向同网关、早 1 小时至 7 天的审计，只移除两次都确认的显式模型级失败；429、超时、5xx、泛化 404 或账户级故障只留待复查。先写备份；`--restore` 校验网关且频道未漂移。不加 `--apply-prune` 则只读 + 输出 dry-run 候选。 | ready |
| **JSON API** | [`api/gateways.json`](https://greatbeing.github.io/modellens/api/gateways.json) 和 [`api/<gateway>.json`](https://greatbeing.github.io/modellens/api/magpie.json)——任何做模型路由的东西都能读 | live |
| **Badge** | 给任意网关 README 用的实测健康徽章（见上） | live |
| **MCP** | 通过 MCP 提供 `audit` / `report`，支持 `format=json` | live |

## 如何评分

每次探测都是真实请求，所以数字是证据，不是估计。

**一行公式：**

```math
\text{score} = 0.5 \times \text{success} + 0.3 \times \text{speed} + 0.2 \times \text{stability}
```

每部分都是 0–100 的数：

| 部分 | 权重 | 衡量什么 | 怎么算 |
|---|---|---|---|
| 🎯&nbsp;**成⁠功⁠率** | 50% | 它答不答？ | 成功率，**小样本会打折**（见下） |
| ⚡&nbsp;**速⁠度** | 30% | 有多快？ | `100 × (1 − median / 8 s)`：0 s → 100，4 s → 50，≥ 8 s → 0 |
| 🛡️&nbsp;**稳⁠定⁠性** | 20% | 它会卡住或被截断吗？ | `100 − 2 × cancel rate`：0% → 100，50% → 0 |

**成功率为 0% 的模型得 0 分**，无论多快。

#### 为什么“小样本会打折”？

一次走运的回复不是证据。ModelLens 用 [Wilson](https://en.wikipedia.org/wiki/Binomial_proportion_confidence_interval#Wilson_score_interval) 95% 置信下界来给成功率打分：*我们能有 95% 把握模型超过的成功率*。探测越少，折扣越大：

| 成功的探测 | 原始成功率 | 计入的分数 |
|---|---|---|
| 1 / 1 | 100% | **21%** |
| 5 / 5 | 100% | **57%** |
| 20 / 20 | 100% | **84%** |
| 40 / 40 | 100% | **91%** |

<details>
<summary>公式（给好奇的人）</summary>

设 $n$ 次探测中成功 $k$ 次，$\hat p = k/n$，$z = 1.96$：

```math
\text{success} = 100 \times \frac{\hat p + \frac{z^2}{2n} - z\sqrt{\frac{\hat p(1-\hat p)}{n} + \frac{z^2}{4n^2}}}{1 + \frac{z^2}{n}}
```

</details>

#### 计算示例

| | 走运的模型 | 被证明的模型 |
|---|---|---|
| 证据 | 1/1 成功，150 ms | 40/40 成功，400 ms |
| 成功率 × 0.5 | 21 × 0.5 = 10.3 | 91 × 0.5 = 45.6 |
| 速度 × 0.3 | 98 × 0.3 = 29.4 | 95 × 0.3 = 28.5 |
| 稳定性 × 0.2 | 100 × 0.2 = 20.0 | 100 × 0.2 = 20.0 |
| **得分** | **59.8** | **94.1** |

走运的模型更快，但被证明的模型排前面。少于 5 次探测的行同样会被标 `low_evidence`。

历史按模型保存在 `history.json`（每个模型最新 200 条探测），所以用得越多排名越准。一个文件可被多个写入者共享——CLI 和 MCP 服务器通过建议性文件锁协调并在写入时合并，并发探测批次不会被覆盖；无法解析的历史文件会被复制为 `history.json.corrupt-<ts>` 保存，而不是直接被覆盖。

---

## 代理：按证据路由

`modellens_proxy.py` 是一个 OpenAI 兼容的 `/v1/chat/completions` 代理，它根据实测证据选择模型，并在上游行为异常时故障转移。发送 `model: "auto"`（或 `auto:fast`、`auto:capable`）；真实模型 ID 原样透传。

```bash
python3 modellens_proxy.py --config config.json --data history.json
```

档位、故障转移、熔断、成本上限和配置：[docs/proxy.md](docs/proxy.md)。

---

## CLI

`modellens.py` 同时是 CLI：`--once probe|ranking|recommend|report|audit`，可用 `--limit`、`--passes`、`--contains`、`--endpoint`、`--check-tools`、`--check-json`、`--plan`、`--max-requests`、`--max-output-tokens`，以及 `recommend` 的 `--require`、`--min-samples`。不带 `--once` 时，它通过 stdio 说 MCP。

**预算预检：** 给 `probe`/`audit` 加 `--plan` 只打印最坏情况下的请求数和输出 token 上限，不发出探测；`--max-requests`、`--max-output-tokens` 在计划超限时让运行在第一次补全前停止。输出 token 是按请求上限算的界，不是金额估算，因为价格未收集。这些预算只覆盖单次 CLI/MCP `probe`/`audit` 运行；常驻的 `modellens-monitor` 和代理后台探测由各自的 batch/间隔设置约束。

**离线证据检查**只读保存的 `modellens/audit@1` 快照，不访问网络或凭据：

```bash
python modellens.py demo                                   # 随包快照，无需密钥
python modellens.py doctor audit.json --require stream,tools --min-samples 5 --max-age-hours 6
python modellens.py explain audit.json --model vendor/model --require stream
python modellens.py diff before.json after.json --require stream --fail-on loss
```

每项检查的状态为 `pass`、`fail`、`thin`、`unknown` 或 `stale`；未知检查不会通过。新审计带逐项 `checks.<name>`（`tested`、`passed`、`last`、`at`），按最近一次结果及时间判断。旧审计只有布尔或计数字段：最多证明曾观察到一次通过，不能证明最近一次或具体时间，因此新鲜度只能以快照的 `generated_at` 为界。支持 `--json`；`demo`、`doctor` 可用 `--html NEW_FILE` 写独立报告（从不覆盖已有文件）；四个命令都支持 `--fail-on empty|excluded`（`diff` 用 `--fail-on loss|change`）在 CI 中触发退出码 1，输入无效退出码 2。超过六小时的快照在 JSON 中标为 `snapshot_stale`，文本输出会多一行警告：资格判断是历史结果，不代表当前仍然健康。

完整列表：[docs/cli.md](docs/cli.md)。

---

## 使用场景

- **选模型之前**——`recommend(profile="fast")`
- **某个供应商安静下来时**——`ranking` 会在你的用户发现之前显示它掉队
- **路由器行为异常时**——比较同组成员，找出慢的那个
- **成本控制**——找出那个很贵却从没被选中的模型
- **接入新供应商**——探一次，看看什么真的能用

---

## 状态与路线图

今天已经可用：发现、探测（流式/TTFT、工具调用、JSON）、按证据评分、排名、可选必需检查的推荐、Markdown 和 JSON 报告、MCP stdio、CLI、路由代理（可选严格证据与显式 stale 回退）、`modellens-monitor`（自适应节奏、结构性失败退避、目录变化检测、来自 Magpie 使用日志的被动证据）、离线 `demo`/`doctor`/`explain`/`diff`、预算预检，以及 Open WebUI、LiteLLM 和 New API 集成。已发布的审计、公开 JSON API 和 shields 徽章在 [greatbeing.github.io/modellens](https://greatbeing.github.io/modellens/)。

路线图：更多公共网关审计（需要密钥）、HuggingFace 数据集发布、更丰富的 New API 治理、覆盖更多网关。目前只支持 OpenAI 兼容的 `/v1/models`；Anthropic 和 Gemini 传输尚未实现。

---

## 致谢

感谢 ModelLens 的合作伙伴 [**OpenDesign Go**](https://go.open-design.ai/?utm_source=affiliate&utm_medium=creator&utm_campaign=affiliate_evergreen&utm_content=aff_038&ref=d3f2ddeaef9e4c35979f48f0b744a653) 提供体验使用额度，支持了早期的模型探测实验。

---

## 许可证

MIT。用吧，发布它，fork 它。

---

## 诚实说明

- **探测要花 token。** 每次探测都是真实补全。`limit` 设得合理点，别每分钟探一百个模型。
- **一次探测是弱证据。** 多次探测之后得分才有意义；报告会写 `n=1`，让你看到样本量。
- **推荐看最近一次成功。** 已知最近成功距今超过 6 小时，即使刚刚探测失败，也会退出推荐。只有无时间戳成功记录的旧历史仍可参与，成功时间显示为未知。排名表保留最近尝试时间和失败诊断。
- **能力证据不能由普通聊天推断。** 新审计逐项记录 `visible`、`exact`、`stream`、`complete`、`tools`、`json` 的 `last`、计数和 `probed_at`。旧审计里的 `stream_ok: true` / `tools_ok: true` 只表示曾观察到至少一次通过，不代表最近一次通过。未知、无时间戳、未来时间或过期的检查不会通过必需项。`recommend --require` 与代理可选的 `strict_evidence` 模式要求新鲜实测证据；它们宁可返回“没有已验证候选”，也不退回仅聊天成功的模型。非聊天响应和客户端侧拦截不计入能力证据；如果某个模型的每次尝试都被探测客户端拦截（例如 Cloudflare 1010），审计结论是 `blocked` 而不是 `down`，集成会跳过它，而不会把它当成已损坏模型。
- **路由默认不假设证据仍然新鲜。** 超过 6 小时的证据不参与路由。显式设置 `allow_stale_fallback: true` 时，只有没有任何新鲜候选合格才会使用 stale 候选，并标记 `stale_fallback`；`strict_evidence: true` 会禁用该回退和 `permissive_caps`（未验证能力），同时要求新鲜、重复的聊天证据和新鲜实测能力。
- **预算是上界，不是账单。** `--plan` 与 `--max-requests` / `--max-output-tokens` 在任何请求发出前按请求的补全次数与输出 token 上限计算最坏情况，不知道价格。它们只覆盖单次 CLI/MCP `probe`/`audit` 运行，不约束 `modellens-monitor` 或代理后台探测（那些由各自的 batch/间隔限制控制）。代理的 `budget.max_cost_usd` 使用端点公布的价格，未公布价格时默认超出预算，除非开启 `allow_unpriced`。两者都不能替代供应商侧的消费限额。
- **延迟取决于你。** 测量里包含你的网络，不只是供应商。在 Agent 所在的地方跑它。
- **`fast` 保留 ≥90% 的成功率门槛。** 没有达标者时它会直说，而不是给你一个不稳的“快”模型。
- **`cheap` 对价格是诚实的。** 它优先端点宣称输入/输出为 $0 的模型；没有公布价格时，就退回到可靠性、再是延迟，并明确说明——真实每 token 成本并未收集。
- **默认串行探测。** `workers>1` 更快，但并发探测可能自己触发 429，误判模型真实质量。
- **HTTP 200 不等于成功。** 网关经常返回 200 但带 `{"error": ...}`、空的 `choices`，或一个 HTML 页面。这些都被记为失败（带传输原因，例如 `timeout` / `dns_error`），因为只看状态码会让坏模型显得健康。
- **`ranking`/`recommend`/`report` 只读，但并非离线。** 它们会实时 GET 各端点的 `/models` 列表（不推理，不耗 token）。

## 开发

零依赖，只用标准库。跑单元测试（网络已打桩，所以又快又确定）：

```bash
python -m unittest discover -s tests -v
```

`tests/test_modellens.py` 覆盖评分、结论、p95、历史存储、推荐、发现/价格解析、响应校验、流式探测、参数解析和 MCP 线协议；`tests/test_proxy.py` 端到端覆盖路由代理。CI 在每次 push 和 PR 上对 Python 3.9 到 3.13 跑整套测试。
