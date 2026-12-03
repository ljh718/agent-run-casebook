# Antigravity（反重力）会话 transcript 适配说明与已知限制

本技能适配 Google Antigravity 的完整会话日志 `transcript_full.jsonl`（位于会话
brain 目录下的 `.system_generated/logs/`，由用户明确提供；本技能不扫描个人目录）。
该格式没有官方文档，映射口径来自多个开源读取器的交叉核对；因此本适配器比 DSH /
Claude Code 适配器更保守：只读文本、工具名与状态。契约标识 `agy-transcript-1`
（在锁定集内），来源类型 `antigravity-jsonl`。

## 输入形态

- 支持的输入：`transcript_full.jsonl`，以及含此类成员的 ZIP。
- 文件级识别：扫描前 10 个非空行，记录带 `source`（USER_EXPLICIT / MODEL / SYSTEM）
  与非空 `type` 即识别为 Antigravity transcript。
- 只读 JSONL：protobuf（`.pb`）与 SQLite 存储不在范围内。
- 截断版 `transcript.jsonl` 的超长字段被截断并带 `truncated_fields`，解析时出
  INPUT_TRUNCATED 警告并提示改用 `transcript_full.jsonl`。

## 记录映射

| 记录 | 映射 |
|------|------|
| `source=USER_EXPLICIT`，`type=USER_INPUT` | user 事件：content 取 `<USER_REQUEST>…</USER_REQUEST>` 内文；无该标签取全文（`<ADDITIONAL_METADATA>` 等不计入任务目标） |
| `source=MODEL`，`type=PLANNER_RESPONSE` | assistant 事件（content）+ `tool_calls[]` → tool_call（工具名=`name`） |
| `source=MODEL`，其余类型（RUN_COMMAND / VIEW_FILE / CODE_ACTION / GENERIC 等） | 工具结果：按顺序与本轮尚未配对的调用一一对应；`status` DONE → ok，ERROR → fail |
| `source=SYSTEM`（SYSTEM_MESSAGE / CHECKPOINT 等） | 结构排除（SYSTEM_RECORD 计数，值不保留） |
| `thinking` 字段 | 结构排除（HIDDEN_REASONING 计数，值不保留） |
| USER_EXPLICIT 的其他 type、既无文本也无调用的 PLANNER_RESPONSE | UNKNOWN_FIELD 警告 + 保留来源引用，不生成事件 |

## 工具结果配对（无调用 id）

transcript 记录不带工具调用 id，结果靠**顺序**配对，规则（确定性）：

- 内部 id 按「行号-序号」生成（如 `agy-12-0`），仅用于配对与页面展示。
- 本轮 PLANNER_RESPONSE 之后的结果记录依次对应该轮 `tool_calls` 的顺序。
- 下一轮 PLANNER_RESPONSE 到来时仍未配对的调用按「无结果」保留（状态留空）并出
  TOOL_RESULT_MISSING 警告——不与更晚的结果错配。
- 没有待配对调用的结果记录不猜语义：只保留来源引用并出 UNPAIRED_TOOL_RESULT 警告。
- 词表外状态词（如 CANCELLED）原样透传：按未知状态降档并出 EVIDENCE_STATUS_UNKNOWN，
  绝不当作通过。

## 验证记录口径（重要）

- 只有命令执行类工具（`run_command`）的结果状态计入验证记录；`view_file` /
  `replace_file_content` / `search_web` 等结果只更新调用状态，不参与五级判定。
- 页面「证据面板」顶部显示这条口径说明。
- 主张归属沿用统一规则（状态记录归属到最近的主张句，见 input-contract.md）；用于
  复现问题的失败运行会让相邻主张判为「验证失败」，读者应结合来源锚点判断。

## 不进入运行模型的字段

- `thinking`：隐藏推理，整体排除。
- `tool_calls[].args`（命令行、文件路径、提问选项等）不读取；工具输出 `content` /
  `formatted_output` 不读取，只取状态。
- token / 成本字段口径未核实，不计入指标、不估算。

## 明确不做

- 不读取实时会话，不扫描个人目录，不调用任何平台接口。
- 不解析 protobuf / SQLite 存储，不读取截断版的被截断内容以外的信息。

## 已知限制

1. **真实样本验证范围**：本适配器基于开源读取器的交叉核对与人工构造的合成样本
   （tests/fixtures/good/antigravity/transcript_full.jsonl），**尚未用真实会话做端到端
   验证**。未识别字段以 UNKNOWN_FIELD 警告暴露；欢迎提供脱敏样本修订映射表。
2. **顺序配对的固有风险**：一次回复内多个调用的结果记录缺失或交错时可能错配；
   TOOL_RESULT_MISSING / UNPAIRED_TOOL_RESULT 警告用于暴露此类情况，出现时应
   人工核对来源锚点。
3. **ASK_QUESTION**：提问的回答以 USER_INPUT 形式出现，提问调用本身没有结果记录，
   状态留空属预期行为。
4. **契约演进**：字段变化以警告暴露，不猜语义；结构变化后需回到本文件与实现同步修订。
