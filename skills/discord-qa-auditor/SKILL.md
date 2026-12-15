---
name: discord-qa-auditor
description: >-
  Audits a Discord user's Q&A contribution history in the whitelisted 类脑答疑区 channels
  for role-application review ("盾构答疑记录 / 身份组审核"). Use whenever the user asks to
  dig into, audit, evaluate, or visualize a specific user's Discord Q&A logs, check
  eligibility for a helper/答疑 role, or generate an HTML audit report via the
  discord-qa-auditor MCP server.
---

# 类脑答疑区「盾构审核」标准作业流程 (SOP)

本 Skill 配合 `discord-qa-auditor` MCP Server 使用，采用 **「两步锁表 + 200 条/批 AI 语义精标 + 高速上下文回填」** 流程，彻底摆脱死板正则分类，同时由服务端 Python 代码精确校验计数（零漏标、零心算误差），最终生成极简流线型单页 HTML 可视化报告。

## 开工前必读准则
- 五维评分权重、默认题型主干、加减分项见：[rubric.md](./references/rubric.md)（每次审核前先读取，用户改该文件即刻生效）。
- 常用审核指令模板见：[prompt_templates.md](./references/prompt_templates.md)。

---

## 标准 6 步审核流程

### 第 1 步：先探后挖，落库本地 SQLite
1. 提取纯数字 `user_id`（去掉 `<@!>`）和可选时间窗口（如 `start_date="60d"`）。
2. 调用 **`probe_applicant(user_id, ...)`** 查看总发言量与本地缓存现状。
3. 调用 **`fetch_applicant_history`**：
   - **默认全量拉取**：直接传入 `max_messages=max(total_results, 5000)` 一次性拉取该用户的**全部**答疑区历史记录（`<= 1350` 条通常 5~30 秒完成；`> 1350` 条网关会自动按每 6 秒 25 条流式续拉，或本地已有缓存时用 `mode="dig_older"` / `"incremental"` 增量补齐，除非用户主动要求只看近 N 天/前 N 条）；
   - 若返回 `job.status == "running"`，向用户简述 ETA 并循环调用 `check_fetch_status` 直至完成。

### 第 2 步：速览样本 → 锁定分类表 (`init_ai_classification`)
1. 先调用一次 **`query_applicant_messages(user_id, mode="balanced_audit", limit=24)`**（或 `get_applicant_metrics`）快速摸底该用户的答疑方向与基础时间跨度。
2. 决策是否需要补充 **个人特长类（Mode C：统一主干 + 动态特长）**：
   - 默认主干包含 4 个标准有效答疑类：`api`（API与反代渠道）、`deploy`（酒馆部署与插件）、`preset`（预设/正则/世界书）、`basic`（角色卡与基础指引），外加 3 个固定非答疑底盘：`ask`（自身提问求助）、`invalid`（敷衍/无效回复）、`water`（水群/闲聊玩梗）。
   - 若发现该用户在某个未单列的专长方向（如 `生图/ComfyUI`、`TTS语音`、`前端CSS美化`）占比明显，可通过 `extra_categories=[{"code": "media", "label": "生图与语音扩展"}]` 动态补充 **1 ~ 2 个**特长类；否则不传即可保持全服统一口径。
3. 调用 **`init_ai_classification(user_id, max_messages=10000, batch_size=200, auto_tag_pure_emoji=True, ...)`**（覆盖已抓取的全量历史消息）：
   - 服务端会自动将 100% 确定的 **0 文字纯表情包**（无文字/无链接/无附件）预归入 `water` 省批次，并生成每批 **200 条** 的连续短序号会话 `session_id`。

### 第 3 步：分批（200 条/批）AI 语义打标 + 代码零漏标校验
> 🚫 **严禁跳过打标直接心算估计比例！必须逐批打标交由服务端精确统计。**

- **常规规模（<= 12 批 / 约 <= 2,500 条，推荐首选）**：主 Agent 每次并行调用 2~3 个 `get_classification_batch(session_id, batch_index=i)`（每批极简文本仅 ~5KB），直接阅读并调用 **`submit_classification_batch(session_id, batch_index=i, labels="...")`** 提交，既快又能保证全卷评判尺度 100% 统一。
- **超大规模（> 12 批 / > 2,500 条）**：若需派子 Agent 并行分担，必须开启 `EnableMCPTools=True` 且保持 `Model="inherit"`（不要强指定轻量模型以免模型路由 404 或尺度漂移），并在子 Agent 提示词中附带当前 `locked_schema` 说明。
- **高效打标技巧**：
  - 支持紧凑区间写法：`1:api, 2:deploy, 3-6:water, 7:ask`；
  - 阅读时看到值得深挖上下文的代表作、多轮排错或态度/AI复制嫌疑，直接顺手加 `*备注`（如 `12:api*高光解析, 19:deploy*多轮跟进, 45:invalid*敷衍甩置顶`）！
  - 提交后检查返回的 **`missing_in_batch_count`**：若 `> 0`，立刻对 `missing_in_batch_preview` 里列出的漏标序号补交一次，确保覆盖率 **100%**！
- 全部批次完成后，调用 **`get_ai_classification_summary(user_id, max_messages=10000)`** 获取 Python 100% 精确汇总的分类饼图数据、真实有效答疑率/水群率，以及你刚顺手标出的 `notable_or_invalid_messages` 列表。

### 第 4 步：高速上下文回填与实质阅卷 (`hydrate_qa_context`)
> 🚫 **单条回复不含别人的原提问！凡涉及定性“技术准不准、闭环没、是不是真脾气差/盲贴AI”，必须回填上下文！**

1. 从第 3 步通读时标记的 `notable_or_invalid_messages` 及各主要答疑类别中挑选 **8 ~ 12 条** `message_id`（覆盖：核心技术解答、连续跟进闭环、`invalid`/风险嫌疑核查、随机日常样本）。
2. 调用 **`hydrate_qa_context(message_ids=[...], around_limit=10)`**（走高速 `/messages` 接口，秒级拼回 `【原提问】→【申请者原话】→【后续反馈】`）。
3. 结合原提问和后续互动客观核验：
   - 排查方案是否切中根因、技术上准确无误导？
   - 对方追问后是否跟进到底、有无“解决了谢谢大佬”的明确闭环？
   - 疑似 `invalid` / 语气冲 / AI 模板长文，在真实语境下究竟是**实锤扣分项**还是**熟人玩梗 / 人工核验过的清晰教程**？（若回填后发现原分类有误，可随时调 `submit_classification_batch` 修正该条标签！）

### 第 5 步：对照 Rubric 评分并导出单页可视化报告 (`generate_visual_report`)
严格依据 [rubric.md](./references/rubric.md) 打出五维分数与加减分项，调用 **`generate_visual_report`**：
- 服务端会**自动读取 SQLite 中刚完成的 AI 语义分类结果**渲染实心饼状图，并用 AI 精标后的真实有效答疑数与水群比例更新顶部核心指标；
- `evidence_cases` 只需传 5~8 条核实过的 `{message_id, case_type, title, ai_note}`，服务端自动填入一字不差的原话与真实 Discord 跳转链接。

### 第 6 步：向审核者交付精炼结论
直接给出：
1. **审核结论与综合评分**（`推荐通过` / `待观察` / `暂不建议通过`）
2. **AI 精标核心数据与题型分布摘要**
3. **五维评分与加减分依据**
4. **单页可视化 HTML 报告链接**（`file:///...`，提示右上角可一键复制 Discord Markdown 评语）。
