#!/usr/bin/env python3
"""Проверки форматов и геометрии. Запуск: python tests/test_formats.py

Тесты не требуют pytest и сторонних библиотек: проверяют, что NBT-файлы
складываются по спецификации (Pillow/numpy нужны только для палитры).
Дополнительно, если установлена litemapy, .litematic сверяется её парсером.
"""

from __future__ import annotations

import gzip
import struct
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scematic.core.nbt import (  # noqa: E402
    ByteArray,
    Compound,
    Int,
    LongArray,
    Short,
    dumps,
)
from scematic.core.exporters import (  # noqa: E402
    _pack_bits,
    _varint_bytes,
    write_litematic,
    write_schem,
    write_structure,
)
from scematic.core.palette import Palette  # noqa: E402
from scematic.core.pipeline import (  # noqa: E402
    BuildRequest,
    finalize,
    prepare,
)
from scematic.core.voxel import (  # noqa: E402
    BuildSettings,
    VoxelModel,
    despeckle,
    erode,
    keep_shell,
)

FAILED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        FAILED.append(name)


def make_model(width: int = 6, height: int = 5, depth: int = 4) -> VoxelModel:
    palette = Palette.from_preset("all")
    grid = np.zeros((height, depth, width), dtype=np.uint16)
    ids = [i + 1 for i, _ in enumerate(palette.blocks[:10])]
    for y in range(height):
        for z in range(depth):
            for x in range(width):
                if (x + y + z) % 3:
                    grid[y, z, x] = ids[(x * y + z) % len(ids)]
    return VoxelModel(grid=grid, palette=palette)


def decode_varints(data: bytes) -> list[int]:
    out, i = [], 0
    while i < len(data):
        value, shift = 0, 0
        while True:
            byte = data[i]
            i += 1
            value |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                break
        out.append(value)
    return out


class MiniNbt:
    """Крошечный читатель NBT — чтобы проверять записанные файлы независимо."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def u1(self) -> int:
        v = self.data[self.pos]
        self.pos += 1
        return v

    def i1(self) -> int:
        v = struct.unpack(">b", self.data[self.pos : self.pos + 1])[0]
        self.pos += 1
        return v

    def i2(self) -> int:
        v = struct.unpack(">h", self.data[self.pos : self.pos + 2])[0]
        self.pos += 2
        return v

    def i4(self) -> int:
        v = struct.unpack(">i", self.data[self.pos : self.pos + 4])[0]
        self.pos += 4
        return v

    def i8(self) -> int:
        v = struct.unpack(">q", self.data[self.pos : self.pos + 8])[0]
        self.pos += 8
        return v

    def string(self) -> str:
        length = struct.unpack(">H", self.data[self.pos : self.pos + 2])[0]
        self.pos += 2
        text = self.data[self.pos : self.pos + length].decode("utf-8")
        self.pos += length
        return text

    def payload(self, tag: int):
        if tag == 1:
            return self.i1()
        if tag == 2:
            return self.i2()
        if tag == 3:
            return self.i4()
        if tag == 4:
            return self.i8()
        if tag == 5:
            self.pos += 4
            return 0.0
        if tag == 6:
            self.pos += 8
            return 0.0
        if tag == 7:
            n = self.i4()
            data = self.data[self.pos : self.pos + n]
            self.pos += n
            return data
        if tag == 8:
            return self.string()
        if tag == 9:
            item_type = self.i1()
            n = self.i4()
            return [self.payload(item_type) for _ in range(n)]
        if tag == 10:
            out = {}
            while True:
                t = self.i1()
                if t == 0:
                    return out
                name = self.string()
                out[name] = self.payload(t)
        if tag == 11:
            n = self.i4()
            vals = [self.i4() for _ in range(n)]
            return vals
        if tag == 12:
            n = self.i4()
            vals = [self.i8() for _ in range(n)]
            return vals
        raise ValueError(f"неизвестный тег {tag}")

    def read_file(self) -> tuple[str, dict]:
        tag = self.i1()
        assert tag == 10, "корень должен быть compound"
        name = self.string()
        return name, self.payload(10)


def load_nbt(path: Path) -> tuple[str, dict]:
    with gzip.open(path, "rb") as f:
        data = f.read()
    return MiniNbt(data).read_file()


def test_varints() -> None:
    print("varint (Sponge BlockData)")
    values = np.array([0, 1, 127, 128, 300, 16383, 16384, 70000, 2_000_000], dtype=np.uint64)
    encoded = _varint_bytes(values).tobytes()
    check("кодирование/декодирование", decode_varints(encoded) == list(values))
    check("127 — один байт", len(_varint_bytes(np.array([127]))) == 1)
    check("128 — два байта", len(_varint_bytes(np.array([128]))) == 2)


def test_bits() -> None:
    print("упаковка битов Litematica")
    for bits in (2, 3, 4, 5, 8, 9, 13, 16):
        values = np.arange(1, 40, dtype=np.uint64) % (1 << bits)
        packed = _pack_bits(values, bits)
        words = np.array([v & ((1 << 64) - 1) for v in packed], dtype=np.uint64)
        got = []
        for i, expected in enumerate(values):
            start = i * bits
            word_index = start >> 6
            offset = start & 0x3F
            value = int(words[word_index]) >> offset
            if offset + bits > 64:
                value |= int(words[word_index + 1]) << (64 - offset)
            got.append(value & ((1 << bits) - 1))
        check(f"bits={bits}", got == [int(v) for v in values])


def test_schem() -> None:
    print(".schem (Sponge v2)")
    model = make_model()
    path = Path("/tmp/_test.schem")
    write_schem(model, path, name="test")
    root_name, root = load_nbt(path)
    check("корневой тег Schematic", root_name == "Schematic")
    w, h, d = model.size
    check("размеры", (root["Width"], root["Height"], root["Length"]) == (w, h, d))
    check("PaletteMax = размер палитры", root["PaletteMax"] == len(root["Palette"]))
    data = decode_varints(root["BlockData"])
    check("длина BlockData", len(data) == w * h * d, f"{len(data)} != {w*h*d}")

    ids = {v: k for k, v in root["Palette"].items()}
    bad = 0
    for y in range(h):
        for z in range(d):
            for x in range(w):
                value = model.grid[y, z, x]
                expected = "minecraft:air" if value == 0 else model.palette.blocks[value - 1].id
                got = ids[data[(y * d + z) * w + x]]
                if got != expected:
                    bad += 1
    check("все блоки на своих местах", bad == 0, f"ошибок {bad}")
    check("DataVersion есть", root.get("DataVersion", 0) > 3000)


def test_litematic() -> None:
    print(".litematic (Litematica v6)")
    model = make_model()
    path = Path("/tmp/_test.litematic")
    write_litematic(model, path, name="test")
    root_name, root = load_nbt(path)
    check("корневой тег Litematic", root_name == "Litematic")
    check("Version = 6", root["Version"] == 6)
    region = root["Regions"]["Scematic"]
    w, h, d = model.size
    size = region["Size"]
    check("размер региона", (size["x"], size["y"], size["z"]) == (w, h, d))
    palette = [entry["Name"] for entry in region["BlockStatePalette"]]
    bits = max(2, (len(palette) - 1).bit_length())
    words = np.array([v & ((1 << 64) - 1) for v in region["BlockStates"]], dtype=np.uint64)
    expected_words = -(-(w * h * d) * bits // 64)
    check("длина BlockStates", len(words) == expected_words, f"{len(words)} != {expected_words}")

    bad = 0
    for y in range(h):
        for z in range(d):
            for x in range(w):
                index = (y * w * d) + z * w + x
                start = index * bits
                offset = start & 0x3F
                value = int(words[start >> 6]) >> offset
                if offset + bits > 64:
                    value |= int(words[(start >> 6) + 1]) << (64 - offset)
                value &= (1 << bits) - 1
                expected = model.grid[y, z, x]
                if palette[value] != ("minecraft:air" if expected == 0 else
                                      model.palette.blocks[expected - 1].id):
                    bad += 1
    check("все блоки на своих местах", bad == 0, f"ошибок {bad}")

    try:  # сторонняя проверка, если есть litemapy
        import litemapy

        sch = litemapy.Schematic.load(str(path))
        reg = list(sch.regions.values())[0]
        ok = all(
            (reg[x, y, z].id if hasattr(reg[x, y, z], "id") else str(reg[x, y, z]))
            == ("minecraft:air" if model.grid[y, z, x] == 0 else
                model.palette.blocks[model.grid[y, z, x] - 1].id)
            for x in range(w) for y in range(h) for z in range(d)
        )
        check("litemapy читает без расхождений", ok)
    except ImportError:
        print("  --   litemapy не установлена, проверка внешним парсером пропущена")


def test_structure() -> None:
    print(".nbt (структурный блок)")
    model = make_model()
    path = Path("/tmp/_test.nbt")
    write_structure(model, path, name="test")
    root_name, root = load_nbt(path)
    check("корневое имя пустое", root_name == "")
    w, h, d = model.size
    check("size", root["size"] == [w, h, d])
    check("палитра начинается с воздуха", root["palette"][0]["Name"] == "minecraft:air")
    check("блоков столько же, сколько непустых", len(root["blocks"]) == model.solid_count)
    bad = 0
    for entry in root["blocks"]:
        x, y, z = entry["pos"]
        state = entry["state"]
        expected = model.grid[y, z, x]
        if root["palette"][state]["Name"] != model.palette.blocks[expected - 1].id:
            bad += 1
    check("состояния совпадают", bad == 0, f"ошибок {bad}")

    big = make_model(width=50, height=3, depth=3)
    try:
        write_structure(big, Path("/tmp/_big.nbt"))
        check("слишком большая структура отвергается", False)
    except ValueError:
        check("слишком большая структура отвергается", True)


def test_geometry() -> None:
    print("геометрия вокселей")
    grid = np.zeros((5, 5, 5), dtype=np.uint16)
    grid[1:4, 1:4, 1:4] = 1
    shell = keep_shell(grid, 1)
    check("стенки: центр пустой", shell[2, 2, 2] == 0)
    check("стенки: грань на месте", shell[1, 2, 2] == 1)
    check("толщина 2 заполняет всё", keep_shell(grid, 2)[2, 2, 2] == 1)

    isolated = np.zeros((5, 5, 5), dtype=np.uint16)
    isolated[2, 2, 2] = 1
    isolated[1, 2, 2] = 1
    check("despeckle убирает одиночки", despeckle(isolated).sum() == 0)

    eroded = erode(np.ones((3, 3, 3), dtype=bool))
    check("эрозия съедает границы", eroded.sum() == 1)


def test_palette() -> None:
    print("палитра")
    palette = Palette.from_preset("all")
    check("блоков достаточно", len(palette) > 100, f"{len(palette)}")
    idx = palette.index_of_color(np.array([[255, 255, 255], [20, 20, 20], [60, 120, 200]]))
    names = [palette.blocks[i].short_name for i in idx]
    check("белый -> светлый блок", "white" in names[0] or "quartz" in names[0]
          or "snow" in names[0] or "calcite" in names[0], names[0])
    check(
        "чёрный -> тёмный блок",
        any(k in names[1] for k in ("black", "coal", "deepslate", "obsidian")),
        names[1],
    )


def test_pipeline_stages() -> None:
    """Сначала превью (без файлов), потом сохранение — как в окне программы."""
    print("два этапа: превью -> подтверждение -> файлы")
    from PIL import Image, ImageDraw

    photo = Path("/tmp/_stage_photo.png")
    img = Image.new("RGB", (320, 400), (120, 170, 220))
    draw = ImageDraw.Draw(img)
    draw.rectangle((110, 90, 210, 380), fill=(230, 228, 220))
    draw.ellipse((95, 40, 225, 150), fill=(200, 170, 60))
    img.save(photo)

    out_dir = Path("/tmp/_stage_out")
    if out_dir.exists():
        import shutil

        shutil.rmtree(out_dir)

    settings = BuildSettings(width=48, mode="lathe", shell=1)
    request = BuildRequest(photo=photo, out_dir=out_dir, name="stage", settings=settings)

    result = prepare(request)
    check("превью нарисовано", result.preview_image is not None)
    check(
        "файлов пока нет",
        result.files == [] and not any(out_dir.glob("stage.*")),
    )

    finalize(result, request)
    check("файлы появились", len(result.files) == 2 and all(f.exists() for f in result.files))
    check("превью сохранено файлом", result.preview is not None and result.preview.exists())
    check("список блоков сохранён", result.report is not None and result.report.exists())
    check("результат помечен подтверждённым", result.confirmed and result.saved)


def main() -> int:
    print("Проверка scematic\n")
    for test in (
        test_varints, test_bits, test_palette, test_geometry,
        test_schem, test_litematic, test_structure, test_pipeline_stages,
    ):
        test()
        print()
    if FAILED:
        print(f"ПРОВАЛЕНО: {len(FAILED)} — {', '.join(FAILED)}")
        return 1
    print("Все проверки пройдены.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
