# Claude Code 会话记录适配说明与已知限制

本技能适配 Claude Code 的会话日志 JSONL（`~/.claude/projects/<项目>/<会话>.jsonl`，
由用户明确提供；本技能不扫描个人目录）。该格式没有稳定的公开契约，可能随版本
演进；映射口径来自对社区解析器与公开样例的交叉核对，未核实的字段一律按未知处理。
契约标识 `cc-jsonl-1`（在锁定集内），来源类型 `claude-code-jsonl`。

## 输入形态

- 支持的输入：单个会话 `.jsonl` 文件，以及含此类成员的 ZIP。
- 文件级识别：扫描前 10 个非空行，命中记录形态（`type=user` / `assistant` 记录带
  `message` 对象与 `uuid`；`type=summary` 记录带 `summary` 字符串）即识别为 Claude Code
  会话。逐条记录也按同样形态识别，因此首行不是会话记录（summary、快照、队列操作）
  不影响识别，混合成员的 ZIP 同样可用。
- DSH 官方信封与简单 JSONL 的记录形态与 Claude Code 不重叠，互不误判。

## 记录映射

| 记录 | 映射 |
|------|------|
| `type=user`，`message.content` 为字符串或 text 块 | user 事件（任务目标取首条） |
| `type=user`，`content[].type=tool_result` | tool_result（toolCallId=`tool_use_id`；`is_error` → fail，否则 ok） |
| `type=assistant`，text 块 | assistant 事件；同一 `message.id` 的多条流式记录合并为一个事件 |
| `type=assistant`，`tool_use` 块 | tool_call（callId=`id`，工具名=`name`） |
| `type=summary` | 标题（run.task.title） |
| `type=system` | 结构排除（SYSTEM_RECORD 计数，值不保留） |
| `isSidechain=true`（子代理） | 结构排除（SIDECHAIN_RECORD 计数，值不保留） |
| `isMeta=true`（本地命令、注入的提醒内容） | 结构排除（META_RECORD 计数，值不保留） |
| 不在 parentUuid 主链上的记录（回退 / 分支） | 结构排除（OFF_CHAIN_RECORD 计数） |
| 其他记录类型（queue-operation、file-history-snapshot 等） | UNKNOWN_FIELD 警告 + 保留来源引用，不生成事件 |

结构排除的计数与标签显示在页面「复现与未知事项」区块与页脚。

## 流式记录合并

Claude Code 把同一条助手消息按内容块拆成多条记录（同一 `message.id`）。合并规则
（确定性）：

- 后一条文本以前一条开头 → 视为累积内容，整体替换；
- 前一条以后一条开头 → 保留前一条；
- 两者互不包含 → 视为新增文本块，以换行拼接；
- 事件时间取同 id 的最后一条记录（结束时刻），来源引用保留首条记录的位置；
- 只有工具调用、没有文本的记录不产生空的 assistant 事件，其工具调用归属前一步骤。

## parentUuid 主链重建

- 从最后一条主链会话记录（`type` 为 user / assistant / system 且非子代理）沿
  `parentUuid` 回溯到根；不在链上的记录视为回退 / 分支，排除并计入 OFF_CHAIN_RECORD。
- 两种情况**不排除任何记录**并出 CHAIN_INCOMPLETE 警告（宁可全量保留，不误删历史）：
  父节点不在文件中（链断裂）；根节点不是文件首条会话记录（上下文压缩后的新根，或
  parentUuid 缺失）——此时无法区分「分支」与「历史」。

## 验证记录口径（重要）

- 只有命令执行类工具（`Bash`）的结果状态计入验证记录；`Read` / `Edit` / `Write`
  等工具结果只更新调用状态（页面上显示 ok / fail），不参与五级判定，不升级也不降级
  主张等级。
- 与 DSH 口径的差异：DSH 的 tool/result 全部计入验证记录。Claude Code 里「文件写入
  成功」不等于「任务完成」，因此收紧。页面「证据面板」顶部会显示这条口径说明。
- 主张归属沿用统一规则：状态记录归属到最近的主张句（见 input-contract.md）。用于
  复现问题的失败运行会让相邻主张判为「验证失败」，读者应结合来源锚点判断——这是
  确定性规则的已知保守行为，不是误报修正的对象。

## 不进入运行模型的字段

- `usage` / `costUSD`：流式记录的 token 口径未核实，不计入指标、不估算（页面相应
  徽章不渲染）。
- `cwd` / `gitBranch` / `version` / `requestId` / `toolUseResult` / `message.model`：
  环境与结构字段，可能含本机路径与用户名，不保留、不渲染。
- 工具入参（`tool_use.input`）与工具输出文本（`tool_result.content`）：只取工具名与
  状态，不读取内容。

## 明确不做

- 不读取实时会话，不扫描个人目录，不调用任何平台接口。
- 不把子代理、system、isMeta 与隐藏推理内容带入产物。

## 已知限制

1. **真实样本验证范围**：回归使用人工构造的合成会话
   （tests/fixtures/good/claude-code/session.jsonl），字段形态经交叉核对，但未经大量
   真实会话验证；未识别字段以 UNKNOWN_FIELD 警告暴露，欢迎提供脱敏样本修订。
2. **契约演进**：记录新增字段不影响解析；记录结构变化时相关记录按未知类型保留
   来源引用并告警，不猜语义。
3. **续接会话**：上下文压缩后根节点改变，按全量保留处理（见上），历史记录可能
   在页面中全部呈现，不做去重。
