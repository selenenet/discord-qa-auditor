# Discord Q&A Auditor

[![License: MIT](https://img.shields.io/badge/License-MIT-indigo.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](./pyproject.toml)
[![MCP v2](https://img.shields.io/badge/MCP-2.x-22c55e.svg)](https://modelcontextprotocol.io)

专为 Discord 技术/社区答疑区**身份组申请审核（“盾构答疑记录”）**打造的 **MCP Server + Agent Skill + 极简离线单页可视化报告** 开源套件。

兼容 **Antigravity、Claude Code、Cursor、Codex、Cherry Studio** 等支持 MCP 与 Agent Skills 的客户端。

---

## 核心特性

1. **双引擎抗限速抓取 + 本地 SQLite 缓存**
   - **盾构抓人（Search Batch）**：兼容 Discord v10 只读消息网关（支持 `total_limit` 异步 Batch 轮询、`include_nsfw=true`、超过 `offset <= 9975` 自动按 Snowflake 时间窗分段续挖）；落库本地 SQLite + FTS5 中文 `trigram` 索引，同一申请者二次复审 **0 耗时**。
   - **案发现场还原（高速 `/messages` 上下文回填）**：由于 `search` 接口不附带被回复的原问题文本，内置 `hydrate_qa_context` 走独立高速通道（5 req/s，不占慢速 `search` 额度），秒级还原 **`【他人原提问】→【前文背景】→【申请者回答】→【后续闭环反馈】`**。
2. **两步锁表 + `200 条/批` AI 语义分类（告别死板正则）**
   - **Step 1 锁表**：采用 **「默认题型主干 + 允许 AI 动态补充 1~3 个个人特长类 + 固定非答疑底盘（提问 / 敷衍无效 / 水群）」** 结构，自动过滤 0 文字纯表情包省批次。
   - **Step 2 分批精标 + 代码零漏标校验**：按时间正序吐出 `#1 ~ #200` 极简单行文本（每批仅 ~5,500 Token，保留连续对话语境）；AI 提交紧凑标签（支持 `1-4:api, 5:water, 12:deploy*多轮排错`），由服务端 Python 精确校验漏标并做 **100% 精确计数**（杜绝大模型心算加法幻觉）。
3. **可热修改的五维评分与加减分提示词体系（`rubric.md`）**
   - 默认五维：**有效答疑 (30%)**、**技术准确性 (25%)**、**解决问题闭环 (20%)**、**态度耐心 (15%)**、**水群比例控制 (10%)**；
   - 内置加减分核查规范：重点结合上下文区分 **「实测复现 / 图文手把手教学 / 疑难闭环」** 与 **「纯复制 AI 未核验 / 机械甩置顶敷衍 / 脾气差怼萌新」**。
4. **单文件极简可视化 HTML 报告（零外部 CDN 依赖）**
   - 一屏呈现：身份与结论徽章、一行 5 项核心硬指标、综合评语与加减分条、**AI 语义精标实心 SVG 饼状图**、五维评分明细、带真实 Discord 原消息跳转链接的上下文对话证据（服务端直接从数据库注入一字不差的原话，**防 AI 编造引用**）、默认折叠的抽样明细抽屉，以及右上角 **「一键复制 Discord Markdown 审核评语」** 与暗/亮主题切换。

---

## 快速安装

### 方式一：免克隆一键接入（`uvx` + `npx skills`）

1. **安装 Agent Skill**（自动装入客户端 Skills 目录）：
   ```bash
   npx skills add selenenet/discord-qa-auditor
   ```
2. **配置 MCP Server**（将以下配置加入客户端的 `mcp_config.json`，无需手动克隆代码，缓存与报告默认保存在 `~/.discord-qa-auditor/`）：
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

### 方式二：本地克隆部署（推荐需要自定义 `rubric.md` 审核标准的团队）

```bash
git clone https://github.com/selenenet/discord-qa-auditor.git
cd discord-qa-auditor
cp .env.example .env
# 编辑 .env 填入你的网关 URL、Token、Guild ID 与白名单频道映射
uv sync
```

然后将 `skills/discord-qa-auditor` **完整复制**到你的 Agent Skills 目录（例如 `~/.gemini/config/skills/discord-qa-auditor` 或 `~/.agents/skills/discord-qa-auditor`；注意 Windows 下请直接复制实体目录 `Copy-Item -Recurse`，不要用 `Junction` 目录联接，以免客户端技能扫描器跳过软链接目录），并在 `mcp_config.json` 中指向本地环境：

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

---

## 环境变量说明

| 变量名 | 必填 | 说明 |
| :--- | :---: | :--- |
| `DISCORD_GATEWAY_URL` | 是 | Discord v10 兼容只读消息网关地址（如 `https://...`） |
| `DISCORD_GATEWAY_TOKEN` | 是 | 网关鉴权 Key（请求头自动拼为 `Authorization: Bot <TOKEN>`） |
| `DISCORD_GUILD_ID` | 是 | 目标 Discord 服务器 Guild Snowflake ID |
| `DISCORD_CHANNELS` | 是 | 要检索的答疑频道配置：既可直接填单个/逗号分隔纯频道 ID（如 `123456789`），也可填 JSON 映射（如 `{"123456789": "答疑区"}`）以便在报告中展示中文频道名 |
| `AUDIT_TIMEZONE_OFFSET` | 否 | 报告与时间切片时区偏移小时数，默认 `8`（`UTC+8`） |
| `AUDIT_DATA_DIR` | 否 | 自定义 SQLite 缓存目录（本地克隆默认 `./data`，`uvx` 默认 `~/.discord-qa-auditor/data`） |
| `AUDIT_REPORTS_DIR` | 否 | 自定义 HTML 报告输出目录（本地克隆默认 `./reports`，`uvx` 默认 `~/.discord-qa-auditor/reports`） |

---

## MCP 工具一览（共 12 个）

| 工具名 | 功能说明 |
| :--- | :--- |
| `list_configured_channels` | 查看当前服务器/频道配置、缓存路径及最近任务与报告 |
| `probe_applicant` | `limit=1` 秒探目标用户在各答疑频道的发言总量与预计抓取耗时 |
| `fetch_applicant_history` | 启动/续传网关 Search Batch 抓取落库（超时自动转后台异步，超 9975 条自动分段） |
| `check_fetch_status` | 轮询后台抓取进度与剩余 ETA |
| `get_applicant_metrics` | 秒算基础活跃天数、帮助人数、多轮互动及启发式初筛信号 |
| `query_applicant_messages` | 支持 `balanced_audit` 分层抽样、风险筛查与中文 FTS5 全文搜索 |
| `init_ai_classification` | **AI 分类第 1 步**：锁定「统一主干 + 可选个人特长类 + 固定底盘」分类表并切分 200 条/批会话 |
| `get_classification_batch` | **AI 分类第 2 步**：按时间正序读取 `#1~#200` 极简纯文本消息流 |
| `submit_classification_batch` | **AI 分类第 3 步**：提交紧凑标签，自动校验该批是否漏标并落库 |
| `get_ai_classification_summary` | 读取 Python 100% 精确汇总的分类饼图数据与打标备注消息 |
| `hydrate_qa_context` | 走高速 `/messages` 接口批量回填被回复的原提问与前后对话上下文 |
| `generate_visual_report` | 自动注入 AI 语义分类饼图与数据库真实原话证据链，生成单页 HTML 报告 + Discord Markdown 评语 |

---

## 自定义审核标准与提示词

无需修改任何 Python 代码，直接编辑以下 Markdown 文件即刻生效：
- **评分权重与加减分细则**：[`skills/discord-qa-auditor/references/rubric.md`](./skills/discord-qa-auditor/references/rubric.md)
- **Agent 6 步审卷 SOP**：[`skills/discord-qa-auditor/SKILL.md`](./skills/discord-qa-auditor/SKILL.md)
- **常用审核提示词模板**：[`skills/discord-qa-auditor/references/prompt_templates.md`](./skills/discord-qa-auditor/references/prompt_templates.md)

日常使用示例：
> 「帮我盾构用户 `123456789012345678` 的答疑记录，按身份组标准完成分批语义分类与上下文核验，并生成可视化报告。」

---

## License

[MIT](./LICENSE)
