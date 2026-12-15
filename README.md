# Discord Q&A Auditor

<p align="left">
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-4f46e5.svg" alt="License: MIT" /></a>
  <a href="./pyproject.toml"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB.svg" alt="Python 3.11+" /></a>
  <a href="https://modelcontextprotocol.io"><img src="https://img.shields.io/badge/MCP-2.x-10b981.svg" alt="MCP 2.x" /></a>
  <img src="https://img.shields.io/badge/Storage-SQLite%20%2B%20FTS5-0ea5e9.svg" alt="SQLite + FTS5" />
  <img src="https://img.shields.io/badge/Report-Zero--CDN%20Single%20HTML-8b5cf6.svg" alt="Single HTML Report" />
</p>

**专为 Discord 技术与创作者社区「答疑身份组审核（盾构答疑记录）」打造的 MCP Server + Agent Skill + 离线单页可视化报告套件。**

在大型 Discord 答疑频道中审核“答疑员 / Helper”申请时，纯人工翻阅数千条记录耗时费力，传统脚本只能统计发言条数（分不清**真排障**与**水群凑数**），而直接把聊天记录塞给大模型又容易出现**算错比例、漏读消息、脑补编造群友原话**等问题。

**Discord Q&A Auditor** 将 **「AI 的语义与态度理解力」** 与 **「Python + SQLite 的精确计数与原文防幻觉注入」** 结合，开箱即用兼容 **Antigravity、Claude Code、Cursor、Codex、Cherry Studio** 等客户端。

---

## 为什么选择这套方案？

| 审核痛点 | 传统计数 / 正则脚本 | 裸喂大模型直接总结 | **Discord Q&A Auditor** |
| :--- | :--- | :--- | :--- |
| **发言定性与水群识别** | 只能按字数/关键词硬切，极易把“一句切中要害的老手”误判为水群 | 能懂语义，但几千条一起喂会严重注意力丢失 | **两步锁表 + 200 条/批 AI 逐条语义精标**，短句高手与闲聊玩梗精准区分 |
| **数量与比例统计** | 计数准，但分类本身不准 | 心算加法极易幻觉、偷偷漏标 | **`missing_in_batch_count` 零漏标强校验 + Python 100% 精确汇总饼图** |
| **技术准度与闭环核验** | 看不到被回复人的原问题与后续反馈 | 无上下文只能靠单方发言盲猜 | **快慢双通道解耦**：高速回填 `【原提问】→【回答】→【后续反馈】` |
| **态度与“盲贴 AI”甄别** | 无法识别阴阳怪气或未核验的 AI 套话 | 容易断章取义（把熟人互怼当脾气差） | **强制回填前后对话还原真实语境**，无上下文不扣分、不吹捧 |
| **报告可信度与服众度** | 只有冷冰冰的数字，难服众 | 容易篡改原话或编造假跳转链接 | **AI 仅传 `message_id`，原话与 Discord 跳转链接由数据库 100% 原样注入** |

---

## 工作流架构

```mermaid
flowchart LR
    A["1. 全量抓取 & 缓存<br/>Search Batch 严格1并发<br/>SQLite 双向无断层增量"] --> B["2. 动态锁表<br/>4大主干 + 可选个人特长类<br/>自动预筛0文字纯表情包"]
    B --> C["3. 200条/批 AI精标<br/>#seq 区间压缩语法<br/>Python 零漏标校验与计数"]
    C --> D["4. 高速上下文还原<br/>独立 /messages 通道<br/>拼回原提问与闭环反馈"]
    D --> E["5. 五维打分 & 单页报告<br/>热加载 rubric.md 准则<br/>数据库原文防幻觉直出 HTML"]
```

---

## 核心特性

### 1. 抗限速全量抓取 + 本地 SQLite 双向增量缓存
- **默认全量覆盖**：默认拉取申请者在白名单答疑频道的**全部**历史发言（超过 Discord Search `offset <= 9975` 上限时自动按 Snowflake 时间窗口分段续挖；自动携带 `include_nsfw=true` 兼容年龄限制频道）。
- **严格单并发保护**：内置全局 HTTP 信号量与 Batch 全生命周期互斥锁，杜绝多任务争抢同一 Guild 上游限速桶导致排队超时。
- **双向无断层续拉（`mode="auto"`）**：落盘本地 SQLite（含 FTS5 `trigram` 中文全文索引）。二次复审同一用户时，自动执行 **“向新处增量补齐 + 向早期 `dig_older` 续挖”**，不重复消耗 1 条慢速网关配额。

### 2. 「统一主干 + 个人特长动态扩展」全量 AI 语义分类
- **既有全服统一尺子，又不掩盖个人专长**：
  - 默认主干：API与反代渠道（`api`）、酒馆部署与插件（`deploy`）、预设/正则/世界书（`preset`）、角色卡与基础指引（`basic`）；
  - 动态特长：Agent 初扫样本后可按需补充 1~2 个专属领域（如 `移动端与故障急救`、`ComfyUI生图/TTS`）；
  - 固定非答疑底盘：自身提问求助（`ask`）、敷衍/无效回复（`invalid`）、水群/闲聊玩梗（`water`）。
- **高密度低开销打标**：按时间正序输出 `#1 ~ #200` 极简单行流水（保留连续多轮排障语境），支持 `1-5:api, 6:water, 12:preset*深夜实测复现` 紧凑写法，所有 `invalid` 风险项自动置顶保留、同日连续多轮备注自动折叠去重。

### 3. 可热修改的五维评分与加减分准则（[`rubric.md`](./skills/discord-qa-auditor/references/rubric.md)）
无需改动任何 Python 代码，直接编辑 Markdown 即可自定义团队标准：
- **五维权重**：有效答疑（`30%`）· 技术准确性（`25%`）· 解决问题闭环（`20%`）· 态度耐心（`15%`）· 水群比例控制（`10%`）
- **实证加减分**：重点嘉奖 **「亲自复现 / 截图圈重点教学 / 疑难闭环 / 账号密钥防泄露提醒」**，严格甄别 **「未核验盲贴 AI 幻觉 / 机械甩置顶敷衍 / 对萌新脾气差」**。

### 4. 极简离线单页 HTML 报告（零外部 CDN）
生成单个 `.html` 文件即可直接发入审核群离线打开：
- 顶部身份卡片、建议结论徽章（`推荐通过` / `待观察` / `暂不建议通过`）与一行五项核心硬指标；
- 综合评语、加减分证据条与 **AI 全量语义精标原生 SVG 饼状图**；
- 五维得分进度条与 **100% 数据库原文直出的上下文对话证据卡**（每条均带真实 Discord 消息跳转链接）；
- 右上角支持 **「一键复制 Discord Markdown 审核评语」** 与 **暗色 / 亮色主题切换**。

---

## 快速开始

### 方式一：免克隆一键接入（`uvx` + `npx skills`）

1. **安装 Agent Skill**：
   ```bash
   npx skills add selenenet/discord-qa-auditor
   ```
2. **挂载 MCP Server**（加入客户端 `mcp_config.json`，缓存与报告默认保存在 `~/.discord-qa-auditor/`）：
   ```json
   {
     "mcpServers": {
       "discord-qa-auditor": {
         "command": "uvx",
         "args": [
           "--from",
           "git+https://github.com/selenenet/discord-qa-auditor",
           "discord-qa-auditor"
         ],
         "env": {
           "DISCORD_GATEWAY_URL": "https://your-discord-gateway.example.com",
           "DISCORD_GATEWAY_TOKEN": "YOUR_GATEWAY_TOKEN_HERE",
           "DISCORD_GUILD_ID": "YOUR_DISCORD_GUILD_ID",
           "DISCORD_CHANNELS": "{\"YOUR_QA_CHANNEL_ID\": \"答疑区\"}",
           "AUDIT_TIMEZONE_OFFSET": "8",
           "PYTHONUTF8": "1"
         }
       }
     }
   }
   ```

### 方式二：本地克隆部署（推荐需要自定义 `rubric.md` 评分细则的团队）

```bash
git clone https://github.com/selenenet/discord-qa-auditor.git
cd discord-qa-auditor
cp .env.example .env
# 编辑 .env 填入网关地址、Token、Guild ID 与答疑频道 ID
uv sync
```

将 `skills/discord-qa-auditor` **完整复制**到你的客户端 Skills 目录（如 `~/.gemini/config/skills/discord-qa-auditor` 或 `~/.agents/skills/discord-qa-auditor`；*Windows 下请使用 `Copy-Item -Recurse` 实体复制，避免使用 `Junction` 目录联接*），并在 `mcp_config.json` 中配置：

```json
{
  "mcpServers": {
    "discord-qa-auditor": {
      "command": "uv",
      "args": ["run", "--directory", "/absolute/path/to/discord-qa-auditor", "discord-qa-auditor"],
      "env": { "PYTHONUTF8": "1" }
    }
  }
}
```

### 日常使用示例
配置完成后，直接对 Agent 说：
> `123456789012345678 盾构一下这个用户的答疑记录`
>
> 或限定观察期：
> `帮我盾构 <@123456789012345678> 最近 60 天在答疑区的表现并生成可视化报告`

更多场景模板见 [`prompt_templates.md`](./skills/discord-qa-auditor/references/prompt_templates.md)。

---

## 环境变量配置

| 变量名 | 必填 | 说明 |
| :--- | :---: | :--- |
| `DISCORD_GATEWAY_URL` | 是 | Discord v10 兼容只读消息网关地址（如 `https://...`） |
| `DISCORD_GATEWAY_TOKEN` | 是 | 网关鉴权密钥（请求头自动拼装 `Authorization: Bot <TOKEN>`） |
| `DISCORD_GUILD_ID` | 是 | 目标 Discord 服务器 Guild Snowflake ID |
| `DISCORD_CHANNELS` | 是 | 白名单答疑父频道：支持纯 ID（单个或逗号分隔）或 JSON 映射 `{"频道ID": "展示名称"}` |
| `AUDIT_TIMEZONE_OFFSET` | 否 | 统计与报告时区偏移小时数，默认 `8`（`UTC+8`） |
| `AUDIT_DATA_DIR` | 否 | 自定义 SQLite 缓存目录（本地默认 `./data`，`uvx` 默认 `~/.discord-qa-auditor/data`） |
| `AUDIT_REPORTS_DIR` | 否 | 自定义 HTML 报告输出目录（本地默认 `./reports`，`uvx` 默认 `~/.discord-qa-auditor/reports`） |

---

## MCP 工具清单（12 Tools）

| 阶段 | 工具名 | 说明 |
| :---: | :--- | :--- |
| **配置与探测** | `list_configured_channels` | 查看频道配置、缓存位置、近期抓取任务与历史报告 |
| **配置与探测** | `probe_applicant` | `limit=1` 秒探用户在答疑区的总发言规模与预计耗时 |
| **全量抓取** | `fetch_applicant_history` | 单并发全量抓取或双向无断层增量补齐（长耗时自动转后台异步） |
| **全量抓取** | `check_fetch_status` | 查询后台抓取实时进度与网关动态 ETA |
| **初筛与检索** | `get_applicant_metrics` | 秒算活跃天数、连续满勤、独立帮助人数、24h 分布与初筛信号 |
| **初筛与检索** | `query_applicant_messages` | 分层抽样、风险初筛与本地 FTS5 中文全文关键词检索 |
| **AI 语义精标** | `init_ai_classification` | 锁定「主干 + 个人特长 + 固定底盘」分类表并生成分批会话 |
| **AI 语义精标** | `get_classification_batch` | 按时间正序读取 `#1~#200` 高密度单行文本流 |
| **AI 语义精标** | `submit_classification_batch` | 提交紧凑区间标签，自动拦截漏标并落库 |
| **AI 语义精标** | `get_ai_classification_summary` | 输出 Python 100% 精确统计的饼图切片与置顶风险/高光列表 |
| **阅卷与出报告** | `hydrate_qa_context` | 走独立高速通道批量回填被回复的原提问与后续对话闭环 |
| **阅卷与出报告** | `generate_visual_report` | 数据库原文防幻觉注入，导出离线单页 HTML 报告 + Discord 评语 |

---

## 开发与测试

```bash
uv run python -m unittest discover -s tests -v
```

## License

Released under the [MIT License](./LICENSE).
