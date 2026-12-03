#!/usr/bin/env python3
"""zstd_in.py — zstd 压缩输入的只读支持（RFC 8878，多帧）。

运行时仅标准库的约束不变：解压后端是可选项，按顺序探测——
  1. compression.zstd   Python 3.14+ 标准库
  2. zstandard         pip install zstandard
  3. pyzstd             pip install pyzstd
任一缺失都清晰降级：ZstdUnavailableError（CLI exit 3），不崩溃、不静默跳过。
后端名称只用于终端提示，绝不写入任何产物（同一输入字节 → 同一产物）。

帧边界只读帧头与块头（RFC 8878 §3.1.1.3 / §3.1.1.2），不依赖后端；
随后逐帧交给后端解压。DSH 导出的 session.v4.jsonl.zstd 是多帧拼接，
部分后端的单次整文件解压只解出首帧或直接报错，逐帧解压对所有后端一致。
全内存解压：不落临时明文文件。
"""

import importlib

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_ZSTD_MAGIC_NUM = 0xFD2FB528
_SKIPPABLE_MIN, _SKIPPABLE_MAX = 0x184D2A50, 0x184D2A5F

BACKEND_ORDER = ("compression.zstd", "zstandard", "pyzstd")

UNAVAILABLE_HINT = (
    "输入是 zstd 压缩文件，但当前 Python 环境没有可用的 zstd 解压后端。三选一：\n"
    "  1) pip install zstandard（或 pip install pyzstd）\n"
    "  2) 升级到 Python 3.14+（标准库自带 compression.zstd）\n"
    "  3) 先手动解压再交给本工具：zstd -d <文件>")


class ZstdUnavailableError(RuntimeError):
    """没有可用的 zstd 解压后端（标准库 3.14+ / zstandard / pyzstd 均缺失）。"""


class ZstdFormatError(ValueError):
    """数据不是合法 zstd 帧（帧头 / 块头损坏或截断）。"""


def has_zstd_magic(data):
    """前 4 字节是 zstd 帧魔数或 skippable frame 魔数（有些写入器以元数据帧开头）。"""
    if len(data) < 4:
        return False
    magic = int.from_bytes(data[:4], "little")
    return magic == _ZSTD_MAGIC_NUM or _SKIPPABLE_MIN <= magic <= _SKIPPABLE_MAX


def split_frames(data):
    """按帧头 / 块头切分 zstd 字节流，返回各内容帧的字节切片。
    skippable frame（无内容）直接跳过；损坏或截断抛 ZstdFormatError。"""
    frames = []
    pos, size = 0, len(data)
    while pos < size:
        start = pos
        if size - pos < 4:
            raise ZstdFormatError("zstd 帧头被截断（偏移 {}）".format(pos))
        magic = int.from_bytes(data[pos:pos + 4], "little")
        pos += 4
        if _SKIPPABLE_MIN <= magic <= _SKIPPABLE_MAX:
            if size - pos < 4:
                raise ZstdFormatError("zstd skippable 帧头被截断（偏移 {}）".format(pos))
            skip = int.from_bytes(data[pos:pos + 4], "little")
            pos += 4 + skip
            if pos > size:
                raise ZstdFormatError("zstd skippable 帧被截断（偏移 {}）".format(start))
            continue
        if magic != _ZSTD_MAGIC_NUM:
            raise ZstdFormatError("zstd 帧魔数不符（偏移 {}）".format(start))
        if size - pos < 1:
            raise ZstdFormatError("zstd 帧头描述符被截断（偏移 {}）".format(pos))
        fhd = data[pos]
        pos += 1
        fcs_flag = fhd >> 6
        single_segment = (fhd >> 5) & 1
        checksum_flag = (fhd >> 2) & 1
        dict_flag = fhd & 3
        if not single_segment:
            pos += 1  # Window_Descriptor
        pos += (0, 1, 2, 4)[dict_flag]  # Dictionary_ID
        if fcs_flag == 0:
            pos += 1 if single_segment else 0
        else:
            pos += (2, 4, 8)[fcs_flag - 1]
        while True:
            if size - pos < 3:
                raise ZstdFormatError("zstd 块头被截断（偏移 {}）".format(pos))
            header = int.from_bytes(data[pos:pos + 3], "little")
            pos += 3
            last_block = header & 1
            block_type = (header >> 1) & 3
            block_size = header >> 3
            if block_type == 3:
                raise ZstdFormatError("zstd 保留块类型（偏移 {}）".format(pos - 3))
            pos += 1 if block_type == 1 else block_size  # RLE 块内容恒为 1 字节
            if pos > size:
                raise ZstdFormatError("zstd 块数据被截断（偏移 {}）".format(pos))
            if last_block:
                break
        if checksum_flag:
            pos += 4
            if pos > size:
                raise ZstdFormatError("zstd 帧校验和被截断（偏移 {}）".format(pos))
        frames.append(data[start:pos])
    return frames


_backend = None
_backend_checked = False


def backend():
    """返回可用后端名（BACKEND_ORDER 之一）；都不可用返回 None。结果缓存。"""
    global _backend, _backend_checked
    if not _backend_checked:
        _backend_checked = True
        for name in BACKEND_ORDER:
            try:
                factory = getattr(importlib.import_module(name), "ZstdDecompressor", None)
            except ImportError:
                continue
            if factory is not None:
                _backend = (name, factory)
                break
    return _backend[0] if _backend else None


def decompress(data):
    """解压 zstd 字节流（多帧拼接），返回明文字节。
    无后端抛 ZstdUnavailableError；数据损坏抛 ZstdFormatError。"""
    if not _backend_checked:
        backend()
    if _backend is None:
        raise ZstdUnavailableError(UNAVAILABLE_HINT)
    factory = _backend[1]
    out = []
    for frame in split_frames(bytes(data)):
        try:
            out.append(factory().decompressobj().decompress(frame))
        except Exception as exc:  # 三种后端异常类型不同，统一收敛为 ZstdFormatError
            raise ZstdFormatError("zstd 解压失败: {}".format(exc)) from None
    return b"".join(out)
