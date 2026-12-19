"""Минимальный NBT-писатель (big-endian + gzip).

Нужен, чтобы не тянуть сторонние библиотеки: схематика, litematic и структура —
это обычные NBT-файлы, сжатые gzip.

Типы значений:
    Byte, Short, Int, Long, Float, Double  — обёртки над int/float
    String                                  — обычная python-строка
    ByteArray, IntArray, LongArray          — массивы
    Compound                                — dict
    List                                    — список
"""

from __future__ import annotations

import gzip
import io
import struct
from typing import Any

TAG_END = 0
TAG_BYTE = 1
TAG_SHORT = 2
TAG_INT = 3
TAG_LONG = 4
TAG_FLOAT = 5
TAG_DOUBLE = 6
TAG_BYTE_ARRAY = 7
TAG_STRING = 8
TAG_LIST = 9
TAG_COMPOUND = 10
TAG_INT_ARRAY = 11
TAG_LONG_ARRAY = 12


class Tag:
    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def __repr__(self) -> str:  # pragma: no cover - отладка
        return f"{type(self).__name__}({self.value!r})"


class Byte(Tag):
    pass


class Short(Tag):
    pass


class Int(Tag):
    pass


class Long(Tag):
    pass


class Float(Tag):
    pass


class Double(Tag):
    pass


class String(str):
    """Строка (TAG_String); нужна как явный тип в палитрах и метаданных."""


class IntArray(Tag):
    pass


class LongArray(Tag):
    pass


class ByteArray(Tag):
    pass


class Compound(dict):
    """dict, который всегда пишется как TAG_Compound."""


class List(list):
    """Список с обязательным типом элементов (в NBT списки однотипные)."""

    def __init__(self, items=(), item_type: int = TAG_COMPOUND) -> None:
        super().__init__(items)
        self.item_type = item_type


def _write_string(buf: io.BytesIO, text: str) -> None:
    data = text.encode("utf-8")
    buf.write(struct.pack(">H", len(data)))
    buf.write(data)


def _tag_type(value: Any) -> int:
    if isinstance(value, Byte):
        return TAG_BYTE
    if isinstance(value, Short):
        return TAG_SHORT
    if isinstance(value, Int):
        return TAG_INT
    if isinstance(value, Long):
        return TAG_LONG
    if isinstance(value, Float):
        return TAG_FLOAT
    if isinstance(value, Double):
        return TAG_DOUBLE
    if isinstance(value, ByteArray):
        return TAG_BYTE_ARRAY
    if isinstance(value, IntArray):
        return TAG_INT_ARRAY
    if isinstance(value, LongArray):
        return TAG_LONG_ARRAY
    if isinstance(value, str):
        return TAG_STRING
    if isinstance(value, dict):
        return TAG_COMPOUND
    if isinstance(value, (list, tuple)):
        return TAG_LIST
    if isinstance(value, bool):
        return TAG_BYTE
    if isinstance(value, int):
        return TAG_INT
    if isinstance(value, float):
        return TAG_DOUBLE
    raise TypeError(f"Не знаю, как записать в NBT: {type(value)!r}")


def _write_payload(buf: io.BytesIO, tag_type: int, value: Any) -> None:
    if tag_type == TAG_BYTE:
        buf.write(struct.pack(">b", value if isinstance(value, Byte) else int(value)))
    elif tag_type == TAG_SHORT:
        buf.write(struct.pack(">h", int(value.value if isinstance(value, Tag) else value)))
    elif tag_type == TAG_INT:
        buf.write(struct.pack(">i", int(value.value if isinstance(value, Tag) else value)))
    elif tag_type == TAG_LONG:
        raw = int(value.value if isinstance(value, Tag) else value) & 0xFFFFFFFFFFFFFFFF
        buf.write(struct.pack(">Q", raw))
    elif tag_type == TAG_FLOAT:
        buf.write(struct.pack(">f", float(value.value if isinstance(value, Tag) else value)))
    elif tag_type == TAG_DOUBLE:
        buf.write(struct.pack(">d", float(value.value if isinstance(value, Tag) else value)))
    elif tag_type == TAG_BYTE_ARRAY:
        data = bytes(value.value if isinstance(value, Tag) else value)
        buf.write(struct.pack(">i", len(data)))
        buf.write(data)
    elif tag_type == TAG_STRING:
        _write_string(buf, value)
    elif tag_type == TAG_LIST:
        items = list(value)
        item_type = getattr(value, "item_type", None)
        if item_type is None:
            item_type = _tag_type(items[0]) if items else TAG_END
        buf.write(struct.pack(">b", item_type))
        buf.write(struct.pack(">i", len(items)))
        for item in items:
            _write_payload(buf, item_type, item)
    elif tag_type == TAG_COMPOUND:
        for key, item in value.items():
            item_type = _tag_type(item)
            buf.write(struct.pack(">b", item_type))
            _write_string(buf, key)
            _write_payload(buf, item_type, item)
        buf.write(struct.pack(">b", TAG_END))
    elif tag_type == TAG_INT_ARRAY:
        data = list(value.value if isinstance(value, Tag) else value)
        buf.write(struct.pack(">i", len(data)))
        for item in data:
            buf.write(struct.pack(">i", int(item)))
    elif tag_type == TAG_LONG_ARRAY:
        data = list(value.value if isinstance(value, Tag) else value)
        buf.write(struct.pack(">i", len(data)))
        for item in data:
            raw = int(item) & 0xFFFFFFFFFFFFFFFF
            buf.write(struct.pack(">Q", raw))
    else:
        raise ValueError(f"Неизвестный тип NBT: {tag_type}")


def write_nbt(path: str, root_name: str, root: Compound, compress: bool = True) -> None:
    """Пишет NBT-файл. root_name — имя корневого тега ("" у структуры)."""
    buf = io.BytesIO()
    buf.write(struct.pack(">b", TAG_COMPOUND))
    _write_string(buf, root_name)
    _write_payload(buf, TAG_COMPOUND, root)
    data = buf.getvalue()
    if compress:
        with open(path, "wb") as raw, gzip.GzipFile(
            filename="", mode="wb", fileobj=raw, mtime=0
        ) as f:
            f.write(data)
    else:
        with open(path, "wb") as f:
            f.write(data)


def dumps(root_name: str, root: Compound, compress: bool = True) -> bytes:
    buf = io.BytesIO()
    buf.write(struct.pack(">b", TAG_COMPOUND))
    _write_string(buf, root_name)
    _write_payload(buf, TAG_COMPOUND, root)
    data = buf.getvalue()
    if compress:
        out = io.BytesIO()
        with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0) as f:
            f.write(data)
        return out.getvalue()
    return data
