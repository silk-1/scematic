"""Разбор фотографии: фон, маска объекта, карта глубины.

Всё считается без нейросетей и без интернета — на numpy + Pillow, чтобы
программа работала на любом ноутбуке офлайн.

Глубина — приблизительная, но для постройки этого достаточно:
  * "фасад"  — рельеф по яркости (тёмное = глубже),
  * "объём"  — раздутие силуэта (как будто объект выпуклый) + тени,
  * "тело вращения" — силуэт вращается вокруг вертикальной оси (башни, колонны),
  * "плоская картинка" — один слой блоков.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter


@dataclass
class PhotoAnalysis:
    rgb: np.ndarray            # (H, W, 3) uint8
    mask: np.ndarray           # (H, W) bool — где объект
    depth: np.ndarray          # (H, W) float 0..1
    background_rgb: tuple[int, int, int] = (255, 255, 255)
    bg_colors: np.ndarray | None = None   # основные цвета фона (кластеры)
    notes: list[str] = field(default_factory=list)


def load_image(path: str | Path) -> Image.Image:
    img = Image.open(path)
    img.load()
    return img


def _to_rgb(im: Image.Image) -> tuple[np.ndarray, np.ndarray | None]:
    """Возвращает RGB-массив и (если было) альфа-канал."""
    alpha = None
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        arr = np.asarray(im, dtype=np.uint8)
        alpha = arr[..., 3]
        rgb = arr[..., :3]
    else:
        rgb = np.asarray(im.convert("RGB"), dtype=np.uint8)
    return rgb, alpha


def _flood_from_border(paintable: np.ndarray, seeds: list[tuple[int, int]]) -> np.ndarray:
    """Заливка связных областей из краёв кадра (свой scanline flood fill).

    Pillow-евский floodfill на изображениях в градациях серого ведёт себя
    по-разному в разных версиях, поэтому алгоритм свой — заодно он векторизован
    по строкам и работает быстро.
    """
    h, w = paintable.shape
    filled = np.zeros((h, w), dtype=bool)
    stack: list[tuple[int, int]] = []
    for x, y in seeds:
        if 0 <= x < w and 0 <= y < h and paintable[y, x] and not filled[y, x]:
            stack.append((x, y))

    while stack:
        x, y = stack.pop()
        if filled[y, x] or not paintable[y, x]:
            continue
        x1 = x
        while x1 > 0 and paintable[y, x1 - 1] and not filled[y, x1 - 1]:
            x1 -= 1
        x2 = x
        while x2 < w - 1 and paintable[y, x2 + 1] and not filled[y, x2 + 1]:
            x2 += 1
        filled[y, x1 : x2 + 1] = True
        for ny in (y - 1, y + 1):
            if not (0 <= ny < h):
                continue
            row = paintable[ny, x1 : x2 + 1] & ~filled[ny, x1 : x2 + 1]
            if not row.any():
                continue
            idxs = np.flatnonzero(row)
            if len(idxs) == 1:
                stack.append((x1 + int(idxs[0]), ny))
                continue
            breaks = np.flatnonzero(np.diff(idxs) > 1)
            starts = idxs[np.concatenate(([0], breaks + 1))]
            for start in starts:
                stack.append((x1 + int(start), ny))
    return filled


def _border_seeds(h: int, w: int, step: int = 4) -> list[tuple[int, int]]:
    seeds: list[tuple[int, int]] = [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]
    for x in range(0, w, step):
        seeds.append((x, 0))
        seeds.append((x, h - 1))
    for y in range(0, h, step):
        seeds.append((0, y))
        seeds.append((w - 1, y))
    return seeds


def _kmeans(samples: np.ndarray, k: int = 5, iters: int = 12, seed: int = 3) -> tuple[np.ndarray, np.ndarray]:
    """Простой k-means: возвращает (центры, доли кластеров)."""
    rng = np.random.default_rng(seed)
    n = len(samples)
    k = max(1, min(k, n))
    centers = samples[rng.choice(n, size=k, replace=False)].astype(np.float64)
    labels = np.zeros(n, dtype=np.int32)
    for _ in range(iters):
        d = ((samples[:, None, :] - centers[None, :, :]) ** 2).sum(axis=2)
        labels = np.argmin(d, axis=1)
        for c in range(k):
            sel = labels == c
            if sel.any():
                centers[c] = samples[sel].mean(axis=0)
    counts = np.bincount(labels, minlength=k).astype(np.float64)
    return centers, counts / max(n, 1)


def _border_pixels(rgb: np.ndarray, width: int = 3) -> np.ndarray:
    h, w = rgb.shape[:2]
    width = max(1, min(width, h // 2, w // 2))
    return np.concatenate(
        [
            rgb[:width, :, :].reshape(-1, 3),
            rgb[h - width :, :, :].reshape(-1, 3),
            rgb[:, :width, :].reshape(-1, 3),
            rgb[:, w - width :, :].reshape(-1, 3),
        ]
    ).astype(np.float32)


def _dominant_border_colors(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Главные цвета фона: кластеры краёв кадра, которых много."""
    border = _border_pixels(rgb)
    if len(border) > 4000:
        idx = np.linspace(0, len(border) - 1, 4000).astype(np.int64)
        border = border[idx]
    centers, shares = _kmeans(border, k=5)
    keep = shares >= max(0.12, 0.35 * shares.max())
    if not keep.any():
        keep = shares == shares.max()
    return centers[keep], shares[keep]


def _distance_to_colors(rgb: np.ndarray, colors: np.ndarray) -> np.ndarray:
    h, w = rgb.shape[:2]
    flat = rgb.reshape(-1, 3).astype(np.float32)
    c2 = (colors.astype(np.float32) ** 2).sum(axis=1)
    best = np.full(flat.shape[0], 1e9, dtype=np.float32)
    chunk = 262144
    for start in range(0, flat.shape[0], chunk):
        part = flat[start : start + chunk]
        d2 = (part ** 2).sum(axis=1)[:, None] + c2[None, :] - 2.0 * part @ colors.T
        best[start : start + chunk] = np.sqrt(np.maximum(d2.min(axis=1), 0.0))
    return best.reshape(h, w)


def detect_background(
    rgb: np.ndarray, tolerance: int = 32
) -> tuple[np.ndarray, tuple[int, int, int], np.ndarray, bool]:
    """Отделяет объект от фона.

    Маска True = объект. Возвращает (маска, цвет фона, удалось ли отделить).
    Фон — это «много цвета на краях кадра» (небо, стена, стол), а не любой
    цвет, который случайно встретился на краю.
    """
    h, w = rgb.shape[:2]
    colors, shares = _dominant_border_colors(rgb)
    dist = _distance_to_colors(rgb, colors)
    similar = dist <= float(tolerance)
    bg_region = _flood_from_border(similar, _border_seeds(h, w))
    mask = ~bg_region

    # чистка: убрать одиночные пиксели, закрыть дырки
    m = Image.fromarray((mask * 255).astype(np.uint8), mode="L")
    m = m.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.MinFilter(5))
    m = m.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))
    mask = np.asarray(m) > 127

    # залить внутренние дырки (белое окно того же цвета, что небо)
    holes = _flood_from_border(~mask, _border_seeds(h, w))
    hole_mask = (~mask) & (~holes)
    if 0 < hole_mask.mean() < 0.35:
        mask = mask | hole_mask

    ok = True
    share = float(mask.mean())
    if share > 0.9 or share < 0.02:
        mask = np.ones((h, w), dtype=bool)
        ok = False

    bg_pixels = rgb[bg_region] if bg_region.any() else rgb.reshape(-1, 3)
    bg_rgb = tuple(int(v) for v in np.median(bg_pixels, axis=0))  # type: ignore[assignment]
    if not ok:
        bg_rgb = (255, 255, 255)
    return mask, bg_rgb, colors, ok  # type: ignore[return-value]


def fill_background_holes(
    rgb: np.ndarray,
    mask: np.ndarray,
    bg_colors: np.ndarray | None = None,
    bg_rgb: tuple[int, int, int] = (255, 255, 255),
    tolerance: int = 58,
) -> tuple[np.ndarray, bool]:
    """Убирает «просветы» фона внутри объекта (небо сквозь решётку башни).

    Такие пиксели заменяются цветом соседей — иначе в постройке появятся
    дырки цвета неба.
    """
    if not mask.any():
        return rgb, False
    if bg_colors is not None and len(bg_colors):
        dist = _distance_to_colors(rgb, np.asarray(bg_colors, dtype=np.float32))
    else:
        bg = np.array(bg_rgb, dtype=np.float32)
        dist = np.sqrt(((rgb.astype(np.float32) - bg) ** 2).sum(axis=2))
    holes = mask & (dist < float(tolerance))
    # «просветы» — это ещё и полупрозрачные края решётки: расширим их немного
    holes_img = Image.fromarray((holes * 255).astype(np.uint8), mode="L")
    holes = np.asarray(holes_img.filter(ImageFilter.MaxFilter(3))) > 127
    holes &= mask
    if holes.mean() < 0.002 or holes.sum() < 32:
        return rgb, False

    work = rgb.astype(np.float32).copy()
    filled = ~holes
    iterations = int(max(8, min(60, max(mask.shape) * 0.05)))
    for _ in range(iterations):
        if filled[holes].all():
            break
        blur = np.asarray(
            Image.fromarray(np.clip(work, 0, 255).astype(np.uint8)).filter(
                ImageFilter.BoxBlur(2)
            ),
            dtype=np.float32,
        )
        grow = holes & ~filled
        work[grow] = blur[grow]
        filled |= grow
    return np.clip(work, 0, 255).astype(np.uint8), True


def luminance(rgb: np.ndarray) -> np.ndarray:
    arr = rgb.astype(np.float32)
    return 0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]


def _normalize(values: np.ndarray, mask: np.ndarray, low: float = 2.0, high: float = 98.0) -> np.ndarray:
    if not mask.any():
        return np.zeros_like(values)
    sample = values[mask]
    lo, hi = np.percentile(sample, [low, high])
    if hi - lo < 1e-6:
        return np.zeros_like(values)
    out = (values - lo) / (hi - lo)
    return np.clip(out, 0.0, 1.0)


def _blur(arr: np.ndarray, radius: float) -> np.ndarray:
    if radius <= 0:
        return arr
    img = Image.fromarray((np.clip(arr, 0, 1) * 255).astype(np.uint8), mode="L")
    img = img.filter(ImageFilter.GaussianBlur(radius))
    return np.asarray(img, dtype=np.float32) / 255.0


def depth_map(
    rgb: np.ndarray,
    mask: np.ndarray,
    mode: str = "volume",
    strength: float = 1.0,
    dither_seed: int = 0,
) -> np.ndarray:
    """Карта глубины 0..1 (0 — далеко/фон, 1 — близко к зрителю)."""
    h, w = mask.shape
    big = max(h, w)
    shade = _normalize(luminance(rgb), mask)
    shade = _blur(shade, big * 0.004)

    if mode in ("flat",):
        depth = np.ones((h, w), dtype=np.float32)
    elif mode == "facade":
        depth = np.clip(shade * strength, 0.0, 1.0)
    elif mode == "lathe":
        # для тела вращения нужен ровный «стакан»: глубина не используется,
        # важен только силуэт, но сохраним мягкое раздутие
        bump = _blur(mask.astype(np.float32), big * 0.02)
        depth = np.clip(bump / max(bump.max(), 1e-6), 0.0, 1.0)
    else:  # volume
        bump = _blur(mask.astype(np.float32), big * 0.045)
        bump = bump / max(bump.max(), 1e-6)
        depth = np.clip(0.72 * bump + 0.28 * shade, 0.0, 1.0) * strength
        depth = np.clip(depth, 0.0, 1.0)

    depth = depth * mask
    return depth.astype(np.float32)


def cut_ground(
    rgb: np.ndarray, mask: np.ndarray, depth: np.ndarray, manual: float = 0.0
) -> tuple[np.ndarray, np.ndarray, np.ndarray, str | None]:
    """Отрезает «землю» — широкую полосу у нижнего края кадра.

    На фото зданий и башен снизу почти всегда газон/площадь/дорога, которые
    в постройке не нужны. Ищем самую верхнюю строку, где объект занимает
    больше 60% ширины, и обрезаем всё ниже неё (если выше есть узкая часть).
    manual — дополнительная обрезка снизу в процентах высоты.
    """
    h = mask.shape[0]
    note = None
    cut = h
    if manual > 0:
        cut = int(h * (1.0 - min(90.0, manual) / 100.0))
    else:
        widths = mask.mean(axis=1)
        if h > 8 and widths.max() > 0.6:
            wide_rows = np.flatnonzero(widths > 0.6)
            candidate = int(wide_rows.min())
            if candidate > h * 0.5:
                above = widths[max(0, candidate - int(h * 0.3)) : candidate]
                if len(above) and above.min() < 0.4:
                    cut = candidate
                    note = "земля/площадка внизу отрезана"
    if cut >= h or cut < 2:
        return rgb, mask, depth, note
    return rgb[:cut], mask[:cut], depth[:cut], note


def analyze(
    path: str | Path,
    mode: str = "volume",
    tolerance: int = 32,
    remove_background: bool = True,
    max_side: int = 1024,
    strength: float = 1.0,
    dither_seed: int = 0,
    remove_ground: bool = True,
) -> PhotoAnalysis:
    im = load_image(path)
    rgb, alpha = _to_rgb(im)
    notes: list[str] = []

    # альфа-канал — лучшая маска, если он есть
    bg_colors = None
    if alpha is not None and alpha.min() < 250:
        mask = alpha > 127
        bg_rgb = (255, 255, 255)
        notes.append("фон взят из прозрачности PNG")
    elif remove_background:
        mask, bg_rgb, bg_colors, ok = detect_background(rgb, tolerance)
        bg_colors = None if not ok else bg_colors
        if ok:
            notes.append("фон отделён автоматически")
        else:
            notes.append(
                "фон отделить не удалось (он пёстрый или объект занимает весь кадр) — "
                "взял весь кадр; попробуйте изменить порог фона"
            )
    else:
        mask = np.ones(rgb.shape[:2], dtype=bool)
        bg_rgb = (255, 255, 255)
        notes.append("фон не удалялся")

    h, w = rgb.shape[:2]
    if max(h, w) > max_side:
        k = max_side / max(h, w)
        nw, nh = max(1, int(w * k)), max(1, int(h * k))
        rgb = np.asarray(Image.fromarray(rgb).resize((nw, nh), Image.LANCZOS))
        mask_img = Image.fromarray((mask * 255).astype(np.uint8), mode="L")
        mask = np.asarray(mask_img.resize((nw, nh), Image.BILINEAR)) > 127
        notes.append(f"фото уменьшено до {nw}×{nh}")

    depth = depth_map(rgb, mask, mode=mode, strength=strength, dither_seed=dither_seed)
    if remove_ground:
        rgb, mask, depth, ground_note = cut_ground(rgb, mask, depth)
        if ground_note:
            notes.append(ground_note)
    return PhotoAnalysis(
        rgb=rgb, mask=mask, depth=depth, background_rgb=bg_rgb, bg_colors=bg_colors, notes=notes
    )


def crop_to_subject(
    rgb: np.ndarray, mask: np.ndarray, depth: np.ndarray, margin: int = 2
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Обрезает всё лишнее вокруг объекта (фон по краям)."""
    ys, xs = np.where(mask)
    if len(ys) == 0:
        return rgb, mask, depth
    y0 = max(0, int(ys.min()) - margin)
    y1 = min(rgb.shape[0], int(ys.max()) + margin + 1)
    x0 = max(0, int(xs.min()) - margin)
    x1 = min(rgb.shape[1], int(xs.max()) + margin + 1)
    return rgb[y0:y1, x0:x1], mask[y0:y1, x0:x1], depth[y0:y1, x0:x1]


def resize_all(
    rgb: np.ndarray, mask: np.ndarray, depth: np.ndarray, width: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Приводит фото к нужной ширине в блоках, сохраняя пропорции."""
    h, w = rgb.shape[:2]
    width = max(4, int(width))
    height = max(1, int(round(h * width / w)))
    rgb_r = np.asarray(Image.fromarray(rgb).resize((width, height), Image.LANCZOS))
    mask_r = (
        np.asarray(
            Image.fromarray((mask * 255).astype(np.uint8), mode="L").resize(
                (width, height), Image.BILINEAR
            )
        )
        > 127
    )
    depth_r = (
        np.asarray(
            Image.fromarray((np.clip(depth, 0, 1) * 255).astype(np.uint8), mode="L").resize(
                (width, height), Image.BILINEAR
            )
        ).astype(np.float32)
        / 255.0
    )
    return rgb_r, mask_r, depth_r
