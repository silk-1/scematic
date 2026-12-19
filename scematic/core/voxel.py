"""Сборка воксельной модели из фото: пиксели -> блоки.

Оси модели (как в Minecraft):
    X — ширина (слева направо),
    Y — высота (снизу вверх),
    Z — глубина (0 = дальняя стенка, D-1 = сторона, которую видно на фото).

grid имеет форму (H, D, W), значения: 0 = воздух, i+1 = индекс в palette.blocks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

import numpy as np

from .palette import Palette
from .photo import (
    PhotoAnalysis,
    _distance_to_colors,
    crop_to_subject,
    fill_background_holes,
    resize_all,
)

MODES = {
    "facade": "Здание (фасад с рельефом)",
    "volume": "Объект (полный объём)",
    "lathe": "Башня (тело вращения)",
    "flat": "Плоская картинка (1 блок)",
}


@dataclass
class BuildSettings:
    width: int = 160                 # ширина постройки в блоках
    mode: str = "volume"
    depth_blocks: int = 0            # 0 = подобрать автоматически
    shell: int = 2                   # толщина стен, 0 = заливать целиком
    preset: str = "all"              # набор палитры
    banned_blocks: tuple[str, ...] = ()
    remove_background: bool = True
    bg_tolerance: int = 32
    dither: int = 5                  # разброс цвета, чтобы не было «пятен»
    despeckle: bool = True
    cut_through: bool = True         # вырезать небо/щели насквозь (а не закрашивать)
    max_voxels: int = 30_000_000

    def validate(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"Неизвестный режим: {self.mode}")
        self.width = int(max(8, min(1024, self.width)))
        self.shell = int(max(0, min(16, self.shell)))
        self.dither = int(max(0, min(40, self.dither)))


@dataclass
class VoxelModel:
    grid: np.ndarray
    palette: Palette
    mode: str = "volume"
    notes: list[str] = field(default_factory=list)

    @property
    def size(self) -> tuple[int, int, int]:
        h, d, w = self.grid.shape
        return w, h, d  # (width, height, length) — порядок как в .schem

    @property
    def volume(self) -> int:
        return int(self.grid.size)

    def block_counts(self) -> list[tuple[int, int]]:
        """[(индекс блока, количество), ...] по убыванию количества."""
        counts = np.bincount(self.grid.ravel(), minlength=len(self.palette) + 1)
        items = [(i - 1, int(c)) for i, c in enumerate(counts) if i > 0 and c > 0]
        items.sort(key=lambda p: -p[1])
        return items

    @property
    def solid_count(self) -> int:
        return int(np.count_nonzero(self.grid))


def auto_depth(width: int, height: int, mode: str) -> int:
    if mode == "flat":
        return 1
    if mode == "lathe":
        return max(8, min(400, int(round(width * 0.9))))
    if mode == "facade":
        return max(6, min(64, int(round(min(width, height) * 0.22))))
    return max(8, min(96, int(round(min(width, height) * 0.5))))


def erode(mask: np.ndarray) -> np.ndarray:
    """Одна итерация эрозии по 6 соседям; край карты = воздух."""
    out = mask.copy()
    out[1:, :, :] &= mask[:-1, :, :]
    out[:-1, :, :] &= mask[1:, :, :]
    out[:, 1:, :] &= mask[:, :-1, :]
    out[:, :-1, :] &= mask[:, 1:, :]
    out[:, :, 1:] &= mask[:, :, :-1]
    out[:, :, :-1] &= mask[:, :, 1:]
    out[0, :, :] = False
    out[-1, :, :] = False
    out[:, 0, :] = False
    out[:, -1, :] = False
    out[:, :, 0] = False
    out[:, :, -1] = False
    return out


def keep_shell(grid: np.ndarray, thickness: int) -> np.ndarray:
    """Оставляет только внешние слои постройки (экономит блоки)."""
    if thickness <= 0:
        return grid
    solid = grid > 0
    inner = solid
    for _ in range(int(thickness)):
        inner = erode(inner)
        if not inner.any():
            return grid
    out = grid.copy()
    out[inner] = 0
    return out


def despeckle(grid: np.ndarray, rounds: int = 1) -> np.ndarray:
    """Убирает одиночные блоки и «мосты» из одного блока."""
    for _ in range(rounds):
        solid = grid > 0
        if not solid.any():
            return grid
        neighbours = np.zeros(solid.shape, dtype=np.uint8)
        padded = np.pad(solid, 1, constant_values=False)
        for axis in range(3):
            for shift in (-1, 1):
                sl = [slice(1, -1)] * 3
                sl2 = [slice(1, -1)] * 3
                sl[axis] = slice(1 + shift, padded.shape[axis] - 1 + shift)
                sl2[axis] = slice(1, padded.shape[axis] - 1)
                neighbours += padded[tuple(sl)]
        weak = solid & (neighbours < 2)
        if not weak.any():
            return grid
        grid = grid.copy()
        grid[weak] = 0
    return grid


def _classify(rgb: np.ndarray, palette: Palette, dither: int, seed: int = 7) -> np.ndarray:
    if dither > 0:
        rng = np.random.default_rng(seed)
        noise = rng.integers(-dither, dither + 1, size=rgb.shape, dtype=np.int16)
        rgb = np.clip(rgb.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    return palette.index_of_color(rgb)


def _build_relief(idx: np.ndarray, depth: np.ndarray, mask: np.ndarray, d: int) -> np.ndarray:
    h, w = mask.shape
    n = np.where(mask, np.clip(np.rint(depth * d), 1, d), 0).astype(np.int32)
    z = np.arange(d, dtype=np.int32)[None, :, None]
    filled = z < n[:, None, :]
    grid = np.where(filled, idx[:, None, :] + 1, 0).astype(np.uint16)
    return grid


def _build_lathe(idx: np.ndarray, mask: np.ndarray, d: int, width: int) -> np.ndarray:
    h, w = mask.shape
    row_w = mask.sum(axis=1).astype(np.float32)
    radius = row_w / 2.0
    xs = np.arange(w, dtype=np.float32)
    zs = np.arange(d, dtype=np.float32)
    col_weight = mask.sum(axis=0).astype(np.float64)
    cx = float((col_weight * (np.arange(w) + 0.5)).sum() / max(mask.sum(), 1))
    dist = np.sqrt(
        (xs[None, None, :] + 0.5 - cx) ** 2 + (zs[None, :, None] + 0.5 - d / 2.0) ** 2
    )
    filled = dist <= radius[:, None, None]
    filled &= mask[:, None, :]  # не выходим за силуэт по X
    grid = np.where(filled, idx[:, None, :] + 1, 0).astype(np.uint16)
    return grid


def build_model(analysis: PhotoAnalysis, palette: Palette, settings: BuildSettings) -> VoxelModel:
    settings.validate()
    notes = list(analysis.notes)

    rgb, mask, depth = crop_to_subject(analysis.rgb, analysis.mask, analysis.depth)
    rgb, mask, depth = resize_all(rgb, mask, depth, settings.width)
    h, w = mask.shape

    if settings.mode == "lathe":
        d = settings.depth_blocks or auto_depth(w, h, settings.mode)
        d = max(4, int(d))
    else:
        d = settings.depth_blocks or auto_depth(w, h, settings.mode)
        d = max(1, int(d))

    while w * h * d > settings.max_voxels and w > 24:
        w = max(24, int(w * 0.85))
        rgb, mask, depth = resize_all(rgb, mask, depth, w)
        h = mask.shape[0]
        d = max(1, int(d * 0.9))
    if w * h * d > settings.max_voxels:
        raise ValueError(
            f"Модель слишком большая: {w}×{h}×{d} = {w * h * d:,} блоков. "
            "Уменьшите ширину или глубину."
        )

    # «просветы» фона: небо сквозь решётку, щели между ветками и т.п.
    if settings.remove_background and analysis.bg_colors is not None and mask.any():
        bg_dist = _distance_to_colors(rgb, np.asarray(analysis.bg_colors, dtype=np.float32))
        see_through = mask & (bg_dist < float(settings.bg_tolerance))
        # низ кадра (земля, газон, дорожка) не вырезаем: это часть диорамы
        rows = np.arange(h)[:, None] < h * 0.78
        see_through = see_through & rows
        if see_through.any():
            if settings.mode == "lathe" or not settings.cut_through:
                rgb, patched = fill_background_holes(
                    rgb, mask, analysis.bg_colors, analysis.background_rgb,
                    tolerance=float(settings.bg_tolerance) * 1.8,
                )
                if patched:
                    notes.append("просветы фона закрашены цветом постройки")
            else:
                mask = mask & ~see_through
                notes.append("сквозь щели видно фон — там будет воздух")

    idx = _classify(rgb, palette, settings.dither)

    if settings.mode == "lathe":
        grid = _build_lathe(idx, mask, d, w)
    else:
        grid = _build_relief(idx, depth, mask, d)

    grid = grid[::-1, :, :]  # строка 0 фото = верх постройки

    if settings.shell > 0:
        grid = keep_shell(grid, settings.shell)
        notes.append(f"оставлены только стенки толщиной {settings.shell}")
    if settings.despeckle:
        grid = despeckle(grid, rounds=1)

    model = VoxelModel(grid=grid, palette=palette, mode=settings.mode, notes=notes)
    if model.solid_count == 0:
        raise ValueError(
            "Получилось пусто: похоже, фон отделился неправильно. "
            "Попробуйте выключить «убрать фон» или изменить порог."
        )
    return model


def allowed_blocks_from(palette: Palette, banned: Iterable[str]) -> Palette:
    banned = set(banned)
    keep = [b for b in palette.blocks if b.id not in banned]
    return Palette(keep, palette.preset)
