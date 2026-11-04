"""共享的文件记录工具：原子写、JSON 读写与 SHA256 摘要。

全项目唯一的原子写实现（此前在 candidates/queue/manager/ghidra 等
各模块重复实现，2026-11-03 收敛于此），所有调用方直接导入使用。
"""

import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write_json(path, value):
    write_text_atomic(path, json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def write_text_atomic(path, text):
    """先写同目录临时文件再原子替换；写失败不破坏原文件。"""
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=Path(path).parent,
                            prefix='.records-', suffix='.tmp', newline='', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(text)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
