"""Экспорт постройки в файлы схематик.

Поддерживаются:
  * .schem     — Sponge Schematic v2 (WorldEdit, FAWE, Axiom, Servers) 1.13+
  * .litematic — Litematica / Syncmatica (мод на клиенте), версия 6
  * .nbt       — ванильная «структура» (structure block)

Все три — NBT-файлы, сжатые gzip, поэтому пишутся своим nbt.py без зависимостей.
"""

from __future__ import annotations

import math
import time
from pathlib import Path

import numpy as np

from . import nbt
from .nbt import ByteArray, Compound, Int, IntArray, List, Long, Short, String
from .voxel import VoxelModel

# DataVersion Minecraft 1.20.2 — с ней WorldEdit/Litematica понимают блоки
MC_DATA_VERSION = 3578
SPONGE_VERSION = 2
LITEMATICA_VERSION = 6


def _varint_bytes(values: np.ndarray) -> np.ndarray:
    """Векторизованное кодирование varint (Sponge v2 BlockData)."""
    vals = values.astype(np.uint64)
    sizes = (
        1
        + (vals >= 1 << 7).astype(np.uint8)
        + (vals >= 1 << 14).astype(np.uint8)
        + (vals >= 1 << 21).astype(np.uint8)
        + (vals >= 1 << 28).astype(np.uint8)
    )
    offsets = np.cumsum(sizes.astype(np.int64)) - sizes
    out = np.zeros(int(sizes.sum()), dtype=np.uint8)
    for k in range(5):
        sel = sizes > k
        byte = ((vals[sel] >> np.uint64(7 * k)) & np.uint64(0x7F)).astype(np.uint8)
        byte |= (sizes[sel] > k + 1).astype(np.uint8) * 0x80
        out[offsets[sel] + k] = byte
    return out


def _used_palette(model: VoxelModel) -> tuple[list[str], np.ndarray]:
    """Список блоков (id) и перекодировка grid -> индексы этого списка."""
    counts = model.block_counts()
    order = [idx for idx, _ in counts]
    ids = ["minecraft:air"] + [model.palette.blocks[i].id for i in order]
    remap = np.zeros(len(model.palette) + 1, dtype=np.uint16)
    for new_idx, old_idx in enumerate(order, start=1):
        remap[old_idx + 1] = new_idx
    return ids, remap[model.grid]


def write_schem(
    model: VoxelModel,
    path: str | Path,
    name: str = "build",
    author: str = "scematic",
    description: str = "",
) -> Path:
    path = Path(path)
    ids, remapped = _used_palette(model)
    h, d, w = model.grid.shape

    data = remapped.transpose(0, 1, 2).reshape(-1)  # Y, Z, X — как ждёт WorldEdit
    block_data = _varint_bytes(data)

    palette_tag = Compound()
    for i, block_id in enumerate(ids):
        palette_tag[block_id] = Int(i)

    metadata = Compound()
    metadata["Name"] = String(name)
    metadata["Author"] = String(author)
    metadata["Description"] = String(description or "Сделано в scematic из фотографии")

    root = Compound()
    root["Version"] = Int(SPONGE_VERSION)
    root["DataVersion"] = Int(MC_DATA_VERSION)
    root["Width"] = Short(w)
    root["Height"] = Short(h)
    root["Length"] = Short(d)
    root["Offset"] = IntArray([0, 0, 0])
    root["Metadata"] = metadata
    root["PaletteMax"] = Int(len(ids))
    root["Palette"] = palette_tag
    root["BlockData"] = ByteArray(block_data.tobytes())
    root["BlockEntities"] = List([], item_type=nbt.TAG_COMPOUND)

    path.parent.mkdir(parents=True, exist_ok=True)
    nbt.write_nbt(str(path), "Schematic", root)
    return path


def _pack_bits(values: np.ndarray, bits: int) -> list[int]:
    """Упаковка в long[] как в Litematica.

    Биты идут подряд (значение может «переезжать» через границу long),
    внутри long — младшим битом вперёд, байты little-endian.
    """
    step = 8 // math.gcd(bits, 8)
    chunk = max(step, (1 << 20) // step * step)
    out = bytearray()
    total = len(values)
    for start in range(0, total, chunk):
        part = values[start : start + chunk].astype(np.uint64)
        shifts = np.arange(bits, dtype=np.uint64)
        bit_matrix = ((part[:, None] >> shifts[None, :]) & np.uint64(1)).astype(np.uint8)
        packed = np.packbits(bit_matrix.reshape(-1), bitorder="little")
        out.extend(packed.tobytes())
    while len(out) % 8:  # добить до целого long
        out.append(0)
    arr = np.frombuffer(bytes(out), dtype="<u8")
    return [int(v) for v in arr]


def write_litematic(
    model: VoxelModel,
    path: str | Path,
    name: str = "build",
    author: str = "scematic",
    description: str = "",
) -> Path:
    path = Path(path)
    ids, remapped = _used_palette(model)
    h, d, w = model.grid.shape

    palette_tags = []
    for block_id in ids:
        entry = Compound()
        entry["Name"] = String(block_id)
        palette_tags.append(entry)

    bits = max(2, int(math.ceil(math.log2(max(2, len(ids))))))
    flat = remapped.reshape(-1)  # порядок совпадает с (Y, Z, X)
    long_array = _pack_bits(flat, bits)

    region = Compound()
    region["Position"] = Compound({"x": Int(0), "y": Int(0), "z": Int(0)})
    region["Size"] = Compound({"x": Int(w), "y": Int(h), "z": Int(d)})
    region["BlockStatePalette"] = List(palette_tags, item_type=nbt.TAG_COMPOUND)
    region["BlockStates"] = nbt.LongArray(long_array)
    region["Entities"] = List([], item_type=nbt.TAG_COMPOUND)
    region["TileEntities"] = List([], item_type=nbt.TAG_COMPOUND)
    region["PendingBlockTicks"] = List([], item_type=nbt.TAG_COMPOUND)
    region["PendingFluidTicks"] = List([], item_type=nbt.TAG_COMPOUND)

    now = int(time.time() * 1000)
    metadata = Compound()
    metadata["Name"] = String(name)
    metadata["Author"] = String(author)
    metadata["Description"] = String(description or "Сделано в scematic из фотографии")
    metadata["RegionCount"] = Int(1)
    metadata["TotalBlocks"] = Int(model.solid_count)
    metadata["TotalVolume"] = Int(w * h * d)
    metadata["TimeCreated"] = Long(now)
    metadata["TimeModified"] = Long(now)
    metadata["EnclosingSize"] = Compound({"x": Int(w), "y": Int(h), "z": Int(d)})

    root = Compound()
    root["MinecraftDataVersion"] = Int(MC_DATA_VERSION)
    root["Version"] = Int(LITEMATICA_VERSION)
    root["Metadata"] = metadata
    root["Regions"] = Compound({"Scematic": region})

    path.parent.mkdir(parents=True, exist_ok=True)
    nbt.write_nbt(str(path), "Litematic", root)
    return path


def write_structure(
    model: VoxelModel,
    path: str | Path,
    name: str = "build",
) -> Path:
    """.nbt для блока-структуры (ванильный, до 48 блоков по стороне)."""
    path = Path(path)
    ids, remapped = _used_palette(model)
    h, d, w = model.grid.shape
    if max(w, h, d) > 48:
        raise ValueError(
            f"Структурный блок Minecraft принимает максимум 48 блоков по стороне "
            f"(у вас {w}×{h}×{d}). Возьмите .schem или .litematic."
        )

    palette_tags = []
    for block_id in ids:
        entry = Compound()
        entry["Name"] = String(block_id)
        palette_tags.append(entry)

    grid = remapped
    ys, zs, xs = np.nonzero(grid)
    blocks = []
    order = np.argsort(xs + zs * w + ys * w * d, kind="stable")
    for i in order:
        entry = Compound()
        entry["pos"] = List(
            [Int(int(xs[i])), Int(int(ys[i])), Int(int(zs[i]))], item_type=nbt.TAG_INT
        )
        entry["state"] = Int(int(grid[ys[i], zs[i], xs[i]]))
        blocks.append(entry)

    root = Compound()
    root["DataVersion"] = Int(MC_DATA_VERSION)
    root["size"] = List([Int(w), Int(h), Int(d)], item_type=nbt.TAG_INT)
    root["palette"] = List(palette_tags, item_type=nbt.TAG_COMPOUND)
    root["blocks"] = List(blocks, item_type=nbt.TAG_COMPOUND)
    root["entities"] = List([], item_type=nbt.TAG_COMPOUND)
    root["author"] = String(name)

    path.parent.mkdir(parents=True, exist_ok=True)
    nbt.write_nbt(str(path), "", root)
    return path


EXPORTERS = {
    "schem": write_schem,
    "litematic": write_litematic,
    "nbt": write_structure,
}


def block_report(model: VoxelModel, top: int = 40) -> str:
    counts = model.block_counts()
    total = model.solid_count
    w, h, d = model.size
    lines = [
        f"Размер: {w} × {h} × {d} блоков",
        f"Блоков всего: {total:,}".replace(",", " "),
        f"Разных блоков: {len(counts)}",
        "",
        "Сколько чего нужно:",
    ]
    for idx, count in counts[:top]:
        block = model.palette.blocks[idx]
        lines.append(f"  {count:>9,}".replace(",", " ") + f"  {block.short_name}")
    if len(counts) > top:
        lines.append(f"  ... и ещё {len(counts) - top} видов")
    return "\n".join(lines)


def save_report(model: VoxelModel, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(block_report(model), encoding="utf-8")
    return path
