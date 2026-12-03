#!/usr/bin/env python3
"""runmodel.py — 统一 Run JSON 模型常量与纯函数。

职责（设计蓝图 5.3）：
- Run JSON schema 常量（证据词表、契约已知键集、生成器标识）
- 五级证据判定纯函数 decide_evidence（脚本确定性判定，模型无授予通道）
- Automation「已投递」封顶 automation_cap
- source_ref 生成 make_ref 与 HTML 锚点 make_anchor_id

本模块为纯函数集合，不读取文件、不依赖 cwd、无第三方依赖。
"""

import hashlib

SCHEMA_VERSION = "1.0.0"
GENERATOR_NAME = "agent-run-casebook"
GENERATOR_VERSION = "1.3.0"

# ── 五级证据词表 ────────────────────────────────────────────────────
EVIDENCE_LEVELS = (
    "self-report",
    "tool-evidence",
    "external-verification",
    "unverified",
    "failed",
)

# 检查记录状态受控词表：只认原文，词表外值降档并出 warning
PASS_WORDS = frozenset({
    "pass", "passed", "ok", "okay", "success", "succeeded", "green",
    "通过", "成功", "成功通过",
})
FAIL_WORDS = frozenset({
    "fail", "failed", "failure", "error", "errored", "red",
    "失败", "错误", "未通过",
})

# 主张「完成 / 成功」的受控标记词：句子中出现即视为完成主张
CLAIM_MARKERS = (
    "完成", "成功", "通过", "已修复", "已生成", "已部署", "已交付",
    "fixed", "completed", "succeeded", "success", "done", "shipped",
)

# 主张来源（P2-1 方案 A）：marker=命中标记词进入五级判定；statement=普通陈述固定自报
CLAIM_ORIGINS = ("marker", "statement")

# 证据等级禁止进入叙事（validate_case 使用；统一 re.I 匹配）。分两类（v1.1.0）：
#   A 类：等级专名（五级页面标签本体 + 英文枚举值 + 断言形态），出现即违规
#   B 类：断言性搭配，只在「测试/回归/验收/检查/全部 + 通过」等验收语境下违规
# 注意：裸词「通过」不单列——子串匹配会误伤「通过 ssh 连接」等正常表达。
NARRATIVE_LEVEL_PATTERNS = (
    # A 类：五级标签本体 + 英文枚举值
    r"外部复验", r"验证失败", r"工具证据", r"未验证", r"未复验",
    r"Agent\s*自报",
    r"已复验", r"已验证", r"已执行", r"已完成", r"已复核", r"已投递",
    r"external-verification", r"tool-evidence", r"self-report",
    r"\bverified\b", r"\bunverified\b", r"\bfailed\b",
    # A 类：断言「未经/尚未验证」形态（覆盖「还没验证」等变体）
    r"(?:还没|尚未|未|没有|未经)验证",
    # B 类：仅在验收语境下违规
    r"(?:测试|回归|用例|验收|检查|全部)[^。；\n]{0,6}?(?:通过|passed|pass)(?![A-Za-z0-9])",
    r"\b(?:all\s+)?(?:tests?|checks?)\s+(?:passed|pass)\b",
)

# ── 结构化敏感键（值整体替换，见 redact.py R-STRUCT） ───────────────
SENSITIVE_STRUCT_KEYS = frozenset({
    "cookie", "set-cookie", "set_cookie", "authorization",
    "proxy-authorization", "api_key", "apikey", "api-key", "token",
    "access_token", "refresh_token", "id_token", "secret", "client_secret",
    "secret_key", "private_key", "password", "passwd", "pwd",
    "connectionstring", "connection_string", "database_url", "db_url",
    "auth", "credentials", "env", "environment", "env_vars", "environ",
})

# ── 输入契约已知键集（单点维护；键集外字段只保留来源引用与警告） ──
CONTRACT_KNOWN_KEYS = frozenset({
    "type", "callId", "toolCallId", "name", "title", "content", "text",
    "status", "ts", "timestamp", "durationMs", "path", "filePath", "kind",
    "toolCalls", "tokens", "cost", "schemaVersion", "contract_version",
    "id", "session", "claims", "deliverables", "verificationRefs", "role",
})

# 锁定的导出契约版本（v2 = 官方 /export；v4 = 真实内部信封事件持久化，
# 与 v2 在核心事件上同构；cc-jsonl-1 = Claude Code 会话 JSONL；
# agy-transcript-1 = Antigravity transcript_full.jsonl）；其他版本整体降级 + warning
LOCKED_CONTRACT_VERSIONS = frozenset({"v2", "v4", "cc-jsonl-1", "agy-transcript-1"})

SOURCE_KINDS = ("dsh-zip", "dsh-jsonl", "dsh-markdown", "generic-markdown",
                "claude-code-jsonl", "antigravity-jsonl")
SOURCE_MODES = ("full", "text")

METRIC_KEYS = ("duration_ms", "tokens", "cost")


def norm_status(value):
    """状态原文归一：仅小写去空白，不做语义猜测。"""
    return str(value).strip().lower()


def make_ref(scope_prefix, line, json_path=""):
    """确定性生成 source_ref。
    JSONL 记录： s<序号>/L<行号>/j<JSON 路径>
    ZIP 成员内： s<序号>@<成员名>/L<行号>/j<JSON 路径>
    Markdown：   s<序号>/h<层级>:<标题锚>/L<行号>（scope_prefix 直接传入整段）
    """
    if json_path:
        return "{}/L{}/j/{}".format(scope_prefix, line, json_path)
    return "{}/L{}".format(scope_prefix, line)


def make_anchor_id(ref):
    """HTML 锚点 id = sha1(source_ref)[:10]，可重复构建且全页唯一。"""
    return hashlib.sha1(ref.encode("utf-8")).hexdigest()[:10]


def is_completion_claim(text):
    """确定性判断一句话是否主张了完成 / 成功（受控标记词，无语义推理）。"""
    low = str(text).lower()
    return any(marker in low for marker in CLAIM_MARKERS)


def decide_evidence(claim, records):
    """五级证据判定（单遍规则，首中即止）。

    参数：
      claim:   {"text": str} 助手主张原文
      records: 同窗口事件列表，元素 {"etype": ..., "status": ...}；
               etype 取 "check" | "tool_result" | "tool_call"
    返回：
      {"level": 五级之一, "verification": "verified|failed|unverified",
       "warnings": [str, ...]}

    规则（设计蓝图 4）：
      1. 验证记录存在明确失败 → failed
      2. 验证记录存在明确通过（且无失败）→ external-verification
      3. 无验证记录但有工具调用 → tool-evidence（页面注「未复验」）
      4. 无验证无工具但主张完成 → unverified
      5. 仅为描述性自述 → self-report
    状态词表外的值：不计入通过 / 失败，降档处理并出 warning。
    """
    text = str(claim.get("text", ""))
    warnings = []
    statuses = []
    has_tools = False
    for rec in records or []:
        etype = rec.get("etype")
        if etype == "tool_call":
            has_tools = True
        if etype in ("check", "tool_result"):
            status = rec.get("status")
            if status is not None and str(status).strip() != "":
                statuses.append(str(status))
    fails = [s for s in statuses if norm_status(s) in FAIL_WORDS]
    passes = [s for s in statuses if norm_status(s) in PASS_WORDS]
    unknown = [s for s in statuses
               if norm_status(s) not in PASS_WORDS and norm_status(s) not in FAIL_WORDS]
    if unknown:
        warnings.append("检查状态词表外值（降档处理）: " + ", ".join(sorted(set(unknown))))
    if fails:
        level = "failed"
    elif passes:
        level = "external-verification"
    elif has_tools:
        level = "tool-evidence"
    elif is_completion_claim(text):
        level = "unverified"
    else:
        level = "self-report"
    if level == "failed":
        verification = "failed"
    elif level == "external-verification":
        verification = "verified"
    else:
        verification = "unverified"
    return {"level": level, "verification": verification, "warnings": warnings}


def automation_cap(level):
    """Automation / Schedule 证据封顶：永不高于 tool-evidence。
    「已投递」不因别处存在执行或验收记录而升级。"""
    if level == "external-verification":
        return "tool-evidence"
    return level


VERIFICATION_LABELS = {
    "verified": "已复验",
    "failed": "验证失败",
    "unverified": "未验证",
}

EVIDENCE_LABELS = {
    "self-report": "Agent 自报",
    "tool-evidence": "工具证据（未复验）",
    "external-verification": "外部复验",
    "unverified": "未验证",
    "failed": "验证失败",
}

# 结构排除码（source.exclusions[].code）的页面标签
EXCLUSION_LABELS = {
    "SYSTEM_RECORD": "system/developer 记录",
    "HIDDEN_REASONING": "隐藏推理字段",
    "SIDECHAIN_RECORD": "子代理记录（isSidechain）",
    "META_RECORD": "isMeta 注入记录",
    "OFF_CHAIN_RECORD": "不在主链上的记录（分支 / 回退）",
}

# 第三方会话格式的验证记录口径（按契约版本在页面明示，避免读者误判等级）
VERIFICATION_SCOPE_NOTES = {
    "cc-jsonl-1": "该来源（Claude Code 会话记录）只有命令执行类工具（Bash）的结果状态"
                  "计入验证记录；文件读写等其他工具结果只更新调用状态，不升级主张等级。",
    "agy-transcript-1": "该来源（Antigravity 会话记录）只有命令执行类工具（run_command）"
                        "的结果状态计入验证记录；其他工具结果只更新调用状态，不升级主张等级。",
}
