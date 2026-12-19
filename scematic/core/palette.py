"""Палитра блоков Minecraft и подбор ближайшего блока по цвету.

Цвета блоков лежат в scematic/data/blocks.json — это средний цвет текстур
Minecraft 1.20.2 (см. tools/build_palette.py). Подбор идёт в пространстве
CIE Lab: там «похожесть на глаз» считается заметно лучше, чем по RGB.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np

DATA_FILE = Path(__file__).resolve().parent.parent / "data" / "blocks.json"

# Наборы для быстрой/дешёвой постройки
BUDGET_FAMILIES = ("wool", "concrete", "terracotta", "planks", "glass", "stained_glass")
STONE_WOOD_FAMILIES = ("stone", "planks", "log", "wood", "leaves")

PALETTE_PRESETS = {
    "all": "Все блоки (250)",
    "budget": "Бюджетная: шерсть, бетон, терракота, доски",
    "stone_wood": "Камень, дерево, листва",
    "no_glass": "Всё, кроме стекла",
}

FAMILY_RU = {
    "stone": "камень",
    "wool": "шерсть",
    "concrete": "бетон",
    "terracotta": "терракота",
    "glazed_terracotta": "глазурь",
    "planks": "доски",
    "log": "бревно",
    "wood": "древесина",
    "leaves": "листва",
    "glass": "стекло",
    "stained_glass": "стекло",
    "metal": "блок",
}


@dataclass(frozen=True)
class Block:
    id: str
    color: tuple[int, int, int]
    family: str
    lab: tuple[float, float, float] = (0.0, 0.0, 0.0)

    @property
    def short_name(self) -> str:
        return self.id.split(":", 1)[1]

    @property
    def hex(self) -> str:
        return "#%02x%02x%02x" % self.color

    @property
    def name_ru(self) -> str:
        return self.short_name.replace("_", " ")


def srgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    """rgb: (..., 3) uint8/float 0..255 -> Lab (..., 3)."""
    arr = np.asarray(rgb, dtype=np.float64) / 255.0
    arr = np.where(arr <= 0.04045, arr / 12.92, ((arr + 0.055) / 1.055) ** 2.4)
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    x = r * 0.4124564 + g * 0.3575761 + b * 0.1804375
    y = r * 0.2126729 + g * 0.7151522 + b * 0.0721750
    z = r * 0.0193339 + g * 0.1191920 + b * 0.9503041
    x /= 0.95047
    z /= 1.08883

    def f(t: np.ndarray) -> np.ndarray:
        return np.where(t > 0.008856, np.cbrt(t), 7.787 * t + 16.0 / 116.0)

    fx, fy, fz = f(x), f(y), f(z)
    return np.stack([116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)], axis=-1)


def load_blocks(path: Path | None = None) -> list[Block]:
    data = json.loads((path or DATA_FILE).read_text(encoding="utf-8"))
    blocks: list[Block] = []
    for item in data["blocks"]:
        hex_color = item["color"].lstrip("#")
        rgb = (
            int(hex_color[0:2], 16),
            int(hex_color[2:4], 16),
            int(hex_color[4:6], 16),
        )
        blocks.append(Block(id=item["id"], color=rgb, family=item.get("family", "stone")))
    labs = srgb_to_lab(np.array([b.color for b in blocks], dtype=np.float64))
    return [
        Block(id=b.id, color=b.color, family=b.family, lab=tuple(map(float, lab)))
        for b, lab in zip(blocks, labs)
    ]


class Palette:
    """Набор доступных блоков + быстрый подбор ближайшего цвета."""

    def __init__(self, blocks: Sequence[Block], preset: str = "custom") -> None:
        if not blocks:
            raise ValueError("Палитра пуста")
        self.blocks: tuple[Block, ...] = tuple(blocks)
        self.preset = preset
        self._lab = np.array([b.lab for b in self.blocks], dtype=np.float64)

    @classmethod
    def from_preset(cls, preset: str = "all") -> "Palette":
        all_blocks = load_blocks()
        if preset in ("all", "", None):
            return cls(all_blocks, "all")
        if preset == "budget":
            keep = [b for b in all_blocks if b.family in BUDGET_FAMILIES]
        elif preset == "stone_wood":
            keep = [b for b in all_blocks if b.family in STONE_WOOD_FAMILIES]
        elif preset == "no_glass":
            keep = [b for b in all_blocks if b.family not in ("glass", "stained_glass")]
        else:
            raise ValueError(f"Неизвестный набор палитры: {preset}")
        return cls(keep or all_blocks, preset)

    @classmethod
    def excluding(cls, banned: Iterable[str], preset: str = "all") -> "Palette":
        banned = set(banned)
        base = cls.from_preset(preset)
        keep = [b for b in base.blocks if b.id not in banned]
        return cls(keep or base.blocks, preset)

    def __len__(self) -> int:
        return len(self.blocks)

    def index_of_color(self, rgb: np.ndarray) -> np.ndarray:
        """rgb: (N, 3) -> индексы блоков (N,), подбор по Lab."""
        rgb = np.asarray(rgb)
        shape = rgb.shape[:-1]
        if rgb.size == 0:
            return np.zeros(shape, dtype=np.int32)
        lab = srgb_to_lab(rgb.reshape(-1, 3))
        out = np.empty(lab.shape[0], dtype=np.int32)
        step = 65536
        for start in range(0, lab.shape[0], step):
            chunk = lab[start : start + step]
            d = chunk[:, None, :] - self._lab[None, :, :]
            dist = np.einsum("ijk,ijk->ij", d, d)
            out[start : start + step] = np.argmin(dist, axis=1)
        return out.reshape(shape)

    def colors(self) -> np.ndarray:
        return np.array([b.color for b in self.blocks], dtype=np.uint8)
