#!/usr/bin/env python3
r"""make_canary.py — 保形金丝雀：把一份真实会话日志变成可附在公开 issue 里的结构样本。

用法：
    python scripts/make_canary.py your-session.jsonl --out canary.jsonl
    python scripts/make_canary.py export.zip --out canary.zip            # 只转换 JSONL 成员
    python scripts/make_canary.py session.v4.jsonl.zstd --out canary.jsonl  # 需要解压后端

保留什么（解析器赖以分支的结构）：键名、嵌套、数组顺序、布尔 / null、受控枚举值
（记录类型 / 块类型 / 来源 / 状态 / 内置工具名）、小整数（|n| < 100）、空串与
仅空白串、大写标签（<USER_REQUEST> 这类包裹符）、ISO 时间戳的格式，以及标识符
之间的相等关系——同一个 callId / parentUuid 永远映射到同一个占位符，调用配对与
父链得以还原。

替换什么（内容）：其余字符串 → CANARY 文本 / id 令牌；大整数 → ±100；浮点 →
±1.0 / 0.0；时间戳 → 2000-01-01 起的合成时间；非标识符形态的键名 → key 令牌；
ZIP 成员名 → member-NNNN.jsonl；Markdown 成员整体丢弃（正文即内容，无法保形）。

确定性：同一输入逐字节同一输出；不使用随机数与墙钟时间。

硬门（fail-closed）：写出前做两道独立检查——
  A. 输出白名单核对：金丝雀里的每个字符串必须是占位符形态、受控枚举值或合成时间戳，
     键名必须是标识符形态或 key 令牌，数字必须落在小整数 / ±1.0 范围。
     任何原样内容都不在白名单里。
  B. 残留扫描：复用 redact.py 的规则复检 + 独立宽形态探测。
任一命中 → exit 5，不写任何文件；终端只打印行号与 JSON 路径，不回显原文。

只读取用户明确传入的这一个文件。退出码：0 成功 | 2 用法错误 | 3 输入不可识别 /
不支持（Markdown、缺 zstd 后端）| 5 泄漏自检未过。
"""

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import normalize as nz   # noqa: E402
import redact as rd       # noqa: E402
import zstd_in as zi      # noqa: E402

EXIT_OK, EXIT_USAGE, EXIT_INPUT, EXIT_REDACT = 0, 2, 3, 5

# 受控枚举：解析器据以分支的格式词汇（公开的格式词，不是会话内容），原样保留。
VOCAB = frozenset((
    # 简单 JSONL：记录 type / role / kind
    "user", "assistant", "system", "developer", "tool", "tool_call", "tool_result",
    "check", "verification", "automation", "schedule", "deliverable",
    # 简单 JSONL：status 取值
    "ok", "fail", "error", "success", "passed", "failed", "done", "pending", "running",
    # DSH 官方信封：头行与事件 type、块 type
    "session", "user/message", "assistant/message", "tool/call", "tool/result",
    "session/title", "job/registered", "job/settled", "text", "tool-call", "file", "image",
    # Claude Code：记录 type、块 type、userType
    "summary", "queue-operation", "file-history-snapshot", "tool_use", "tool_result",
    "external", "internal",
    # Antigravity：source / type / status
    "USER_EXPLICIT", "MODEL", "SYSTEM", "USER_INPUT", "PLANNER_RESPONSE", "GENERIC",
    "RUN_COMMAND", "VIEW_FILE", "CODE_ACTION", "ASK_QUESTION", "CHECKPOINT",
    "SYSTEM_MESSAGE", "COMMAND_STATUS", "EPHEMERAL_MESSAGE", "DONE", "ERROR",
    # 内置工具名（命令执行类工具的识别依赖它们）
    "Bash", "Read", "Edit", "Write", "Glob", "Grep", "Task", "TodoWrite", "WebSearch",
    "WebFetch", "NotebookEdit", "KillShell", "BashOutput",
    "run_command", "view_file", "replace_file_content", "ask_question", "search_web",
    "list_directory", "grep_search", "write_to_file", "read_file", "edit_file", "web_fetch",
))

_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]{0,63}$")
_KEY_TOKEN_RE = re.compile(r"^key\d+$")
_IDENT_RE = re.compile(r"^[A-Za-z0-9_\-][A-Za-z0-9_.\-]{0,63}$")
_ID_TOKEN_RE = re.compile(r"^id\d+$")
_TAG_SPLIT_RE = re.compile(r"(</?[A-Z][A-Z0-9_\-]{0,40}>)")
_PLACEHOLDER_RE = re.compile(r"^(?:CANARY|</?[A-Z][A-Z0-9_\-]{0,40}>|\n| )*$")
_ISO_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(T\d{2}:\d{2}(?::\d{2})?)?(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$")
_SYNTH_DATE = "2000-01-01"
_SMALL_INT = 100

_NOT_JSONL = ("只支持逐行 JSON 记录（DSH 导出 / Claude Code / Antigravity 会话）；"
              "Markdown 会话记录没有可分离的结构（正文即内容），不做金丝雀: {}")


class CanaryInputError(ValueError):
    """输入不可识别或不支持（Markdown、空 ZIP、无 JSONL 成员）。"""


class CanaryLeakError(ValueError):
    """泄漏自检未过：输出里有不在白名单内的值，或残留扫描命中。"""

    def __init__(self, problems):
        super().__init__("; ".join(problems[:10]))
        self.problems = problems


class _Ctx:
    """全输入共享的映射表（跨行、跨 ZIP 成员一致）与计数。"""

    def __init__(self):
        self.ids, self.keys, self.stamps = {}, {}, {}
        self.n_strings = 0

    def ident(self, s):
        tok = self.ids.get(s)
        if tok is None:
            tok = "id{}".format(len(self.ids) + 1)
            self.ids[s] = tok
        self.n_strings += 1
        return tok

    def key(self, k):
        tok = self.keys.get(k)
        if tok is None:
            tok = "key{}".format(len(self.keys) + 1)
            self.keys[k] = tok
        return tok

    def iso(self, s):
        tok = self.stamps.get(s)
        if tok is None:
            m = _ISO_RE.match(s)
            frac, suffix = m.group(3) or "", m.group(4) or ""
            secs = len(self.stamps) % 86400
            tok = _SYNTH_DATE
            if "T" in s:
                tok += "T{:02d}:{:02d}:{:02d}".format(secs // 3600, secs % 3600 // 60, secs % 60)
            if frac:
                tok += "." + "0" * (len(frac) - 1)
            self.stamps[s] = tok + suffix
        self.n_strings += 1
        return self.stamps[s]


def canary_string(s, ctx):
    """内容字符串 → 占位符。空串 / 仅空白保留；受控枚举保留；ISO 时间戳合成；
    大写标签保留、其余文本段替换；标识符形态 → 一致的 id 令牌。"""
    if not s.strip():
        return s
    if s in VOCAB:
        return s
    if _ISO_RE.match(s):
        return ctx.iso(s)
    if _IDENT_RE.match(s):
        return ctx.ident(s)
    out = []
    for i, part in enumerate(_TAG_SPLIT_RE.split(s)):
        if i % 2 == 1:
            out.append(part)
        elif part.strip():
            out.append("CANARY")
    text = "".join(out)
    if "\n" in s:
        text = "CANARY\n" + text
    ctx.n_strings += 1
    return text


def _num(v):
    if isinstance(v, int):
        return v if -_SMALL_INT < v < _SMALL_INT else (_SMALL_INT if v > 0 else -_SMALL_INT)
    return 1.0 if v > 0 else (-1.0 if v < 0 else 0.0)


def canary_value(v, ctx):
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return _num(v)
    if isinstance(v, str):
        return canary_string(v, ctx)
    if isinstance(v, list):
        return [canary_value(x, ctx) for x in v]
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            out[k if _KEY_RE.match(k) else ctx.key(k)] = canary_value(x, ctx)
        return out
    return "CANARY"


def _audit(obj, problems, path):
    """输出白名单核对：递归检查金丝雀里每个键、字符串与数字的形态。"""
    if isinstance(obj, dict):
        for n, (k, v) in enumerate(obj.items(), 1):
            named = _KEY_RE.match(k)
            if not (named or _KEY_TOKEN_RE.match(k)):
                problems.append("{} 的第 {} 个键".format(path, n))   # 键名可能本身是个人信息，不回显
            _audit(v, problems, "{}.{}".format(path, k) if named else "{}[{}]".format(path, k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _audit(v, problems, "{}[{}]".format(path, i))
    elif isinstance(obj, bool) or obj is None:
        return
    elif isinstance(obj, int):
        if not -_SMALL_INT <= obj <= _SMALL_INT:
            problems.append(path)
    elif isinstance(obj, float):
        if obj not in (-1.0, 0.0, 1.0):
            problems.append(path)
    elif isinstance(obj, str):
        ok = (_PLACEHOLDER_RE.match(obj) or _ID_TOKEN_RE.match(obj) or obj in VOCAB
              or (obj.startswith(_SYNTH_DATE) and _ISO_RE.match(obj)))
        if not ok:
            problems.append(path)
    else:
        problems.append(path)


def _is_jsonl(text):
    """前若干非空行里有任何一行可解析为 JSON 即按 JSONL 处理（允许首行就是坏行）。"""
    seen = 0
    for ln in text.splitlines():
        if not ln.strip():
            continue
        try:
            json.loads(ln)
        except json.JSONDecodeError:
            if seen >= nz._SNIFF_LINES:
                return False
            seen += 1
            continue
        return True
    return False


def canary_text(text, ctx, scope):
    """逐行转换 JSONL 文本。坏行保留为同样不可解析的标记行。返回 (文本, 统计)。
    每行在序列化前过两道泄漏自检，任一命中即抛 CanaryLeakError。"""
    out, stats = [], {"records": 0, "bad_lines": 0}
    for line_no, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            out.append("")
            continue
        try:
            rec = json.loads(raw)
        except json.JSONDecodeError:
            stats["bad_lines"] += 1
            out.append("CANARY NON-JSON LINE")
            continue
        stats["records"] += 1
        where = "{} L{}".format(scope, line_no) if scope else "L{}".format(line_no)
        can = canary_value(rec, ctx)
        problems = []
        _audit(can, problems, where + " $")
        hits = rd.residual_scan_tree(can)
        problems += ["{} 残留扫描命中 {}".format(where, rid) for rid in hits]
        if problems:
            raise CanaryLeakError(problems)
        out.append(json.dumps(can, ensure_ascii=False))
    return ("\n".join(out) + "\n") if out else "", stats


def _read_input(path):
    """只读取用户传入的文件。返回 ("zip", None, None) 或 ("jsonl", text, compression)。"""
    p = Path(path)
    if not p.is_file():
        raise CanaryInputError("输入不是文件: {}".format(p))
    with open(p, "rb") as f:
        head = f.read(4)
    if head[:2] == b"PK":
        return "zip", None, None
    if zi.has_zstd_magic(head):
        text = zi.decompress(p.read_bytes()).decode("utf-8", errors="replace")
        if text[:2] == "PK":
            raise CanaryInputError(nz._ZSTD_ZIP_HINT.format(p))
        compression = "zstd"
    else:
        text = p.read_text(encoding="utf-8", errors="replace")
        compression = None
    if not _is_jsonl(text):
        raise CanaryInputError(_NOT_JSONL.format(p))
    return "jsonl", text, compression


def build_canary(path, ctx=None):
    """生成金丝雀。返回 (kind, payload, note)：kind 为 "jsonl" 时 payload 是文本，
    "zip" 时 payload 是 [(成员名, 文本), ...]。两道泄漏自检未过时抛 CanaryLeakError。"""
    ctx = ctx or _Ctx()
    kind, text, compression = _read_input(path)
    note = {"lines": 0, "bad_lines": 0, "ids": 0, "keys": 0, "strings": 0,
            "compression": compression, "skipped_members": 0, "members": 0}
    if kind == "jsonl":
        body, stats = canary_text(text, ctx, "")
        note.update(lines=stats["records"], bad_lines=stats["bad_lines"])
        if not stats["records"]:
            raise CanaryInputError("输入没有可解析的 JSON 记录: {}".format(path))
        payload = body
    else:
        payload = []
        with zipfile.ZipFile(path) as zf:
            for info in sorted(zf.infolist(), key=lambda i: i.filename):
                if info.filename.endswith("/"):
                    continue
                compressed, inner = nz._strip_zstd_suffix(info.filename.lower())
                if not inner.endswith(".jsonl"):
                    note["skipped_members"] += 1
                    continue
                data = zf.read(info)
                if compressed:
                    data = zi.decompress(data)
                body, stats = canary_text(data.decode("utf-8", errors="replace"), ctx,
                                         "member-{:04d}".format(len(payload) + 1))
                note["lines"] += stats["records"]
                note["bad_lines"] += stats["bad_lines"]
                payload.append(("member-{:04d}.jsonl".format(len(payload) + 1), body))
        note["members"] = len(payload)
        if not payload:
            raise CanaryInputError("ZIP 内没有 JSONL 成员，无法生成金丝雀: {}".format(path))
    note.update(ids=len(ctx.ids), keys=len(ctx.keys), strings=ctx.n_strings)
    return kind, payload, note


def write_canary(out, kind, payload):
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if kind == "jsonl":
        out.write_text(payload, encoding="utf-8", newline="\n")
        return
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as zf:
        for name, body in payload:
            info = zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = 0o644 << 16
            zf.writestr(info, body)


def check_parseable(path):
    """对生成的金丝雀跑一次解析，返回便于登记 manifest 的摘要；失败如实返回原因。"""
    try:
        run, _report = nz.parse_input(path)
    except Exception as exc:  # 解析失败的金丝雀仍可作缺陷复现样本，不中止
        return "未能解析（{}）: {}".format(type(exc).__name__, exc)
    return "kind={}, contract={}, steps={}, tool_calls={}".format(
        run["source"]["kind"], run["source"]["contract_version"],
        len(run["steps"]), len(run["tool_calls"]))


def _describe_input(kind, note):
    if kind == "zip":
        return "ZIP（{} 个 JSONL 成员，跳过 {} 个非 JSONL 成员）".format(
            note["members"], note["skipped_members"])
    return "JSONL（zstd 解压后转换，输出为明文）" if note["compression"] else "JSONL"


def build_parser():
    p = argparse.ArgumentParser(
        prog="make_canary.py",
        description="保形金丝雀：保留记录结构（键 / 嵌套 / 枚举 / 配对关系），替换全部内容字符串。")
    p.add_argument("input", help="用户明确提供的会话日志：JSONL（含 .jsonl.zstd）或 DSH /export ZIP")
    p.add_argument("--out", required=True, metavar="FILE",
                   help="输出路径：JSONL 输入用 .jsonl，ZIP 输入用 .zip")
    p.add_argument("--force", action="store_true", help="覆盖已存在的输出文件")
    return p


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(argv)
    out = Path(args.out)
    try:
        kind, payload, note = build_canary(args.input)
    except (CanaryInputError, zi.ZstdUnavailableError, zi.ZstdFormatError, OSError) as exc:
        print("输入不可用: {}".format(exc))
        return EXIT_INPUT
    except CanaryLeakError as exc:
        print("金丝雀生成中止：泄漏自检未过，未写任何文件（{} 处）：".format(len(exc.problems)))
        for item in exc.problems[:10]:
            print("  - " + item)
        return EXIT_REDACT
    want = ".zip" if kind == "zip" else ".jsonl"
    if not out.name.lower().endswith(want):
        print("用法错误：{} 输入的 --out 必须以 {} 结尾，得到 {}".format(
            "ZIP" if kind == "zip" else "JSONL", want, out.name))
        return EXIT_USAGE
    if out.exists() and not args.force:
        print("用法错误：输出已存在: {}（覆盖请加 --force）".format(out))
        return EXIT_USAGE
    write_canary(out, kind, payload)
    print("金丝雀已生成: {}".format(out))
    print("  输入: {}；记录 {} 行，坏行 {} 行（保留为不可解析的标记行）".format(
        _describe_input(kind, note), note["lines"], note["bad_lines"]))
    print("  替换: 字符串 {} 个；标识符映射 {} 个；改名的键 {} 个".format(
        note["strings"], note["ids"], note["keys"]))
    print("  泄漏自检: 输出白名单核对通过；残留扫描 0 命中")
    print("  解析检查: {}".format(check_parseable(out)))
    print("提醒：键名与受控枚举值按设计原样保留；附到公开 issue 前请再抽查一遍键名。")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
