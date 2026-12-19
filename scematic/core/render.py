"""Превью постройки: изометрия из блоков + вид спереди + исходное фото.

Рендер полностью на numpy + Pillow: никакого OpenGL, работает везде.
Алгоритм — «художник»: сначала дальние воксели, потом ближние, и только
видимые грани (внутренние не рисуются).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .voxel import VoxelModel


def _font(size: int = 16) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in (
        "DejaVuSans.ttf",
        "arial.ttf",
        "Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        try:
            return ImageFont.truetype(name, size)
        except Exception:  # шрифт не найден — не критично
            continue
    return ImageFont.load_default()


def front_view(model: VoxelModel) -> tuple[np.ndarray, np.ndarray]:
    """Цвета передней стороны: (H, W, 3) и маска (H, W)."""
    grid = model.grid
    h, d, w = grid.shape
    flipped = grid[:, ::-1, :]
    has = flipped > 0
    first = np.argmax(has, axis=1)  # индекс от передней грани
    idx = np.take_along_axis(flipped, first[:, None, :], axis=1)[:, 0, :]
    colors = model.palette.colors()
    rgb = np.zeros((h, w, 3), dtype=np.uint8)
    solid = idx > 0
    if solid.any():
        rgb[solid] = colors[idx[solid] - 1]
    return rgb[::-1], solid[::-1]


def render_isometric(
    model: VoxelModel,
    max_size: int = 1400,
    background: tuple[int, int, int] = (244, 247, 250),
    show_edges: bool = False,
) -> Image.Image:
    grid = model.grid
    h, d, w = grid.shape
    colors = model.palette.colors()
    solid = grid > 0
    if not solid.any():
        return Image.new("RGB", (32, 32), background)

    proj_w = (w + d) * 0.866
    proj_h = (w + d) * 0.5 + h
    scale = max(1.0, min(48.0, max_size / max(proj_w, proj_h)))
    tw, th, tv = 0.866 * scale, 0.5 * scale, scale
    pad = int(scale * 2) + 8
    img_w = int((w + d) * tw) + pad * 2
    img_h = int((w + d) * th + h * tv) + pad * 2
    ox = pad + d * tw
    oy = pad + h * tv

    # какие грани видны (сосед по направлению — воздух)
    above = np.zeros_like(solid)
    above[:-1, :, :] = solid[1:, :, :]
    near_x = np.zeros_like(solid)
    near_x[:, :, :-1] = solid[:, :, 1:]
    near_z = np.zeros_like(solid)
    near_z[:, :-1, :] = solid[:, 1:, :]

    parts = []
    for kind, visible, bright in (
        (0, solid & ~above, 1.0),        # верх (y+1)
        (1, solid & ~near_x, 0.80),      # грань +X
        (2, solid & ~near_z, 0.62),      # грань +Z
    ):
        yy, zz, xx = np.nonzero(visible)
        if not len(yy):
            continue
        parts.append((kind, bright, xx, yy, zz))

    fx = np.concatenate([p[2] for p in parts])
    fy = np.concatenate([p[3] for p in parts])
    fz = np.concatenate([p[4] for p in parts])
    fkind = np.concatenate(
        [np.full(len(p[2]), p[0], dtype=np.int8) for p in parts]
    )
    fbright = np.concatenate([np.full(len(p[2]), p[1], dtype=np.float32) for p in parts])
    fvals = grid[fy, fz, fx]
    frgb = colors[fvals - 1].astype(np.float32)

    # «художник»: дальние (меньше x+y+z) рисуем первыми
    order = np.argsort(fx + fy + fz, kind="stable")

    img = Image.new("RGB", (img_w, img_h), background)
    draw = ImageDraw.Draw(img)
    edge = (35, 35, 35) if show_edges else None

    for i in order:
        x = int(fx[i]) + 1
        y = int(fy[i]) + 1
        z = int(fz[i]) + 1
        if fkind[i] == 0:
            pts = [
                (ox + (x - 1 - (z - 1)) * tw, oy - y * tv + (x - 1 + z - 1) * th),
                (ox + (x - (z - 1)) * tw, oy - y * tv + (x + z - 1) * th),
                (ox + (x - z) * tw, oy - y * tv + (x + z) * th),
                (ox + (x - 1 - z) * tw, oy - y * tv + (x - 1 + z) * th),
            ]
        elif fkind[i] == 1:
            pts = [
                (ox + (x - (z - 1)) * tw, oy - (y - 1) * tv + (x + z - 1) * th),
                (ox + (x - (z - 1)) * tw, oy - y * tv + (x + z - 1) * th),
                (ox + (x - z) * tw, oy - y * tv + (x + z) * th),
                (ox + (x - z) * tw, oy - (y - 1) * tv + (x + z) * th),
            ]
        else:
            pts = [
                (ox + (x - 1 - z) * tw, oy - (y - 1) * tv + (x - 1 + z) * th),
                (ox + (x - z) * tw, oy - (y - 1) * tv + (x + z) * th),
                (ox + (x - z) * tw, oy - y * tv + (x + z) * th),
                (ox + (x - 1 - z) * tw, oy - y * tv + (x - 1 + z) * th),
            ]
        k = float(fbright[i])
        col = (
            min(255, int(frgb[i, 0] * k)),
            min(255, int(frgb[i, 1] * k)),
            min(255, int(frgb[i, 2] * k)),
        )
        draw.polygon(pts, fill=col, outline=edge)
    return img


def render_front_image(model: VoxelModel, scale: int = 4) -> Image.Image:
    rgb, solid = front_view(model)
    rgba = np.dstack([rgb, np.where(solid, 255, 0).astype(np.uint8)])
    img = Image.fromarray(rgba, mode="RGBA")
    if scale > 1:
        img = img.resize((img.width * scale, img.height * scale), Image.NEAREST)
    return img


def render_sheet(
    model: VoxelModel,
    photo_path: str | Path | None = None,
    max_size: int = 1200,
    title: str = "",
) -> Image.Image:
    """Одна картинка: фото | вид спереди | изометрия (с подписями)."""
    iso = render_isometric(model, max_size=max_size)
    front = render_front_image(model, scale=max(1, iso.height // max(1, model.grid.shape[0])))
    panels: list[tuple[str, Image.Image]] = []
    if photo_path:
        try:
            photo = Image.open(photo_path).convert("RGB")
            photo.thumbnail((iso.height, iso.height), Image.LANCZOS)
            panels.append(("фото", photo))
        except Exception:
            pass
    panels.append(("вид спереди (из блоков)", front))
    panels.append(("постройка в 3D", iso))

    gap, header, caption = 14, 38, 30
    body_h = max(p[1].height for p in panels)
    width = sum(p[1].width for p in panels) + gap * (len(panels) + 1)
    height = header + body_h + caption + gap
    sheet = Image.new("RGB", (width, height), (238, 242, 246))
    draw = ImageDraw.Draw(sheet)
    font = _font(16)
    small = _font(13)
    if title:
        draw.text((gap, 10), title, fill=(30, 40, 60), font=font)
    x = gap
    for label, img in panels:
        y = header + (body_h - img.height) // 2
        sheet.paste(img, (x, y))
        draw.text((x + 2, header + body_h + 6), label, fill=(90, 102, 120), font=small)
        x += img.width + gap
    return sheet


def save_png(img: Image.Image, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)
    return path
