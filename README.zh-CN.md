# Agent Run Casebook · Agent 运行报告生成器

**把一次 Agent 运行记录变成证据分级、可分享的报告——单个离线 HTML 文件，零 JavaScript。**

> **English**: Turn one agent session log into an evidence-graded, shareable report. Five evidence levels decided by deterministic rules, full-tree redaction with a fail-closed gate, traceable source anchors. Supports DSH exports, Claude Code sessions, Antigravity transcripts and structured Markdown. **[Full English README](README.md)**

![生成的案例页截图：任务标题、叙事概览、带证据徽章的交付物、关键路径与五级证据面板](docs/casebook-preview.png)

## 为什么不直接看回放？

回放器告诉你 Agent **说了什么**；案例册告诉你**哪些话有证据**：

- **五级证据，由代码判定，不由 Agent 自评。** 记录中的每句主张都按工具调用与检查记录的确定性规则归为 `self-report` / `tool-evidence` / `external-verification` / `unverified` / `failed`。Agent 自己的叙事没有任何渠道能升级证据等级。
- **缺失的指标就让它缺失。** 日志里没有 Token 或成本？对应区块直接不渲染，绝不估算。定时任务只标「已投递」，绝不标「已完成」。
- **要么能分享，要么不产出。** 整个运行模型全树脱敏（密钥、Token、Cookie、连接串、Windows / POSIX 路径、明文凭据、中文 PII 形态），再用一套独立的形态探测器复检；有任何可疑残留，**一个文件都不写**。
- **可回溯。** 每条主张与交付物都能回跳到它来自的那一行脱敏后原文。
- **一个 HTML 文件，无 JavaScript、无外部请求。** CSS 内联、严格 CSP、全字段转义。同一输入，产物逐字节一致。

## 支持的输入

| 来源 | 喂给它什么 | 模式 |
|---|---|---|
| **DSH**（DeepSeek Harness） | `/export` ZIP、`session.v2.jsonl` / `session.v4.jsonl`，或内部持久化的 `session.v4.jsonl.zstd`（多帧 zstd） | 完整 |
| **Claude Code** | `~/.claude/projects/<project>/<session>.jsonl` 会话文件 | 完整 |
| **Antigravity**（反重力） | 会话 `.system_generated/logs/` 目录下的 `transcript_full.jsonl` | 完整 |
| 结构化 Markdown | 任何带用户 / 助手 / 工具标题的会话记录 | 文本 |
| 简单 JSONL | `{"type":"user"\|"assistant"\|"tool"\|"check", …}` 记录 | 取决于字段 |

*完整* = 使用日志中的工具调用、结果、耗时与用量；*文本* = 仅叙事，不渲染工具统计。未知记录类型只保留来源引用并给出警告，绝不猜测语义。

zstd 输入、Claude Code 会话与 Antigravity transcript 为 **v1.3.0** 新增。读取 `.zstd` 文件需要一个可选的 zstd 库（`pip install zstandard`；Python 3.14+ 自带）。没有装库时工具会给出清晰提示并停止，不会静默失败。格式映射表见 `references/dsh-export.md`、`references/claude-code-jsonl.md`、`references/antigravity-transcript.md`。

Claude Code 与 Antigravity 会话只有命令执行类工具（`Bash` / `run_command`）的结果计入验证记录；其他工具结果只更新调用状态，不会提升主张的证据等级。页面在证据面板旁明示这条口径。

## 产物

```text
casebook.html          # 离线单文件案例页（可分享）
casebook.md            # Markdown 摘要（可分享）
run.json               # 脱敏后的结构化运行模型，带 schema_version（可分享）
redaction-report.txt   # 本地审计用，含原文敏感片段（不可分享）
```

## 快速开始

### 60 秒演示，无需任何输入

```bash
git clone https://github.com/ljh718/agent-run-casebook.git
cd agent-run-casebook
python scripts/example.py --out /tmp/arc-demo      # 构建自带的三个示例
xdg-open /tmp/arc-demo/01-bugfix/casebook.html     # macOS 用 open，Windows 用 start
```

### 在你的 Agent 里用

整个目录是一个[技能](SKILL.md)：DSH 与 WorkBuddy 从技能目录加载，任何能读 `SKILL.md` 的 Agent 都能按它执行。装好后直接说：

```text
把这个 DSH /export 导出整理成案例页。
读取这份 Claude Code 会话记录，生成一份带证据分级的运行报告。
把这份反重力（Antigravity）会话 transcript 整理成案例页。
```

### 本地命令行

Python 3.10+，仅标准库。

```bash
python scripts/casebook.py all <input> --out <output-dir>

# 可选：由模型撰写的叙事文件（脚本核验，不得新增事实 / 指标 / 等级）
python scripts/casebook.py all <input> --out <output-dir> --narrative narrative.json

# 可选：额外脱敏词条（姓名、公司名、内部代号，每行一条）
python scripts/casebook.py all <input> --out <output-dir> --denylist terms.txt

# 自检
python scripts/casebook.py --selftest     # 脱敏 / 转义 / 证据 / 幂等向量
python scripts/casebook.py --fixtures     # 正反样本回归
```

退出码：`0` 成功 · `2` 用法错误 · `3` 输入不可识别 · `4` 校验失败 · `5` 脱敏硬门（不落盘）· `6` 构建错误。

## 安装

| 你的环境 | 怎么装 |
|---|---|
| **DSH**（推荐） | 在发现页 / 市场设置中添加下方索引 URL，然后安装 **Agent 运行报告生成器**。离线安装可用 Release 中的 tarball 或仓库内 `dsh-bundle/`，详见 [DSH-MARKET.md](DSH-MARKET.md)。 |
| **DSH / 任意 Agent，手动复制** | 把仓库复制到 `~/.dsh/skills/agent-run-casebook`、`~/.agents/skills/agent-run-casebook` 或 `<project>/.dsh/skills/agent-run-casebook`。 |
| **WorkBuddy** | 把仓库复制到 `~/.workbuddy/skills/agent-run-casebook`，或把最新 Release 中的 `agent-run-casebook-openplatform-<version>.zip` 上传到 open.workbuddy.cn（ZIP 第一层必须是 `agent-run-casebook/`）。 |
| **纯命令行** | `git clone` 后在任意目录运行 `python scripts/casebook.py`；资源路径以脚本位置解析，与工作目录无关。 |

DSH 市场索引：

```text
https://raw.githubusercontent.com/ljh718/agent-run-casebook/main/dsh-market/index.json
```

国内网络镜像：

```text
https://cdn.jsdelivr.net/gh/ljh718/agent-run-casebook@main/dsh-market/index.json
```

## 目录结构

```text
agent-run-casebook/
├── SKILL.md            # Agent 的触发条件与工作流程
├── scripts/            # casebook.py（CLI）+ normalize / redact / build / validate 模块
├── references/         # 输入契约、证据模型、API 参考
├── assets/             # HTML 模板与 CSS（内联，无 JS）
├── tests/              # 316 项单测 + 正反样本 + 金丝雀清单
├── examples/           # 三个合成示例，用于演示
├── dsh-market/         # DSH 市场索引
├── dsh-bundle/         # 可离线安装的 bundle（技能副本）
├── CHANGELOG.md
└── requirements.txt    # 无必需依赖
```

## 安全边界

- 只处理你明确传入的文件。不扫描个人目录，不读取实时会话，不自动发布到任何平台。
- 脱敏是 fail-closed 硬门：残留扫描跑两遍（规则在最终字节上复检 + 独立形态探测），任一不过就不写任何文件。
- `normalize` 子命令生成的中间文件 `run.raw.json` **未脱敏**，不得分享。
- `redaction-report.txt` 按设计包含原文敏感片段，请只留在本地。
- 已知限制如实写在文档里，不藏：超大规模真实 DSH 导出未压测；Claude Code 日志格式不是稳定的公开契约；Antigravity transcript 格式无官方文档，尚未用真实会话验证。未知字段一律以警告形式暴露。详见 `references/`。

## 参与贡献与安全报告

欢迎提 bug、新输入格式和文档修正，见 [CONTRIBUTING.md](CONTRIBUTING.md)。**请勿把未脱敏的会话日志贴进 issue**：先用 `scripts/make_canary.py` 生成只保留结构、替换全部内容的金丝雀，附金丝雀即可。安全问题请走 [SECURITY.md](SECURITY.md)（GitHub 私密漏洞报告，无需真实姓名或邮箱）。

## License

MIT，见 [LICENSE](LICENSE)。
