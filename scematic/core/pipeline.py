"""Сквозной процесс: фото -> анализ -> воксели -> превью -> файлы схематик."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .exporters import EXPORTERS, block_report, save_report
from .palette import Palette
from .photo import analyze
from .render import render_isometric, render_sheet, save_png
from .voxel import BuildSettings, VoxelModel, build_model

ProgressFn = Callable[[str, float], None]


def _noop(stage: str, fraction: float) -> None:  # pragma: no cover
    pass


@dataclass
class BuildRequest:
    photo: str | Path
    out_dir: str | Path = "build"
    name: str = ""
    settings: BuildSettings = field(default_factory=BuildSettings)
    formats: tuple[str, ...] = ("schem", "litematic")
    make_preview: bool = True
    make_report: bool = True
    max_preview_size: int = 1200


@dataclass
class BuildResult:
    model: VoxelModel
    files: list[Path] = field(default_factory=list)
    preview: Path | None = None
    sheet: Path | None = None
    report: Path | None = None
    report_text: str = ""


def build(request: BuildRequest, progress: ProgressFn | None = None) -> BuildResult:
    progress = progress or _noop
    photo = Path(request.photo)
    if not photo.exists():
        raise FileNotFoundError(f"Нет такого файла: {photo}")

    out_dir = Path(request.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = request.name or photo.stem

    progress("Читаю фото и ищу фон…", 0.05)
    analysis = analyze(
        photo,
        mode=request.settings.mode,
        tolerance=request.settings.bg_tolerance,
        remove_background=request.settings.remove_background,
    )

    progress("Собираю постройку из блоков…", 0.25)
    if request.settings.banned_blocks or request.settings.preset != "all":
        palette = Palette.from_preset(request.settings.preset)
        if request.settings.banned_blocks:
            palette = Palette(
                [b for b in palette.blocks if b.id not in set(request.settings.banned_blocks)],
                palette.preset,
            )
    else:
        palette = Palette.from_preset("all")
    model = build_model(analysis, palette, request.settings)

    result = BuildResult(model=model)
    result.report_text = block_report(model)

    progress("Рисую превью…", 0.6)
    iso = render_isometric(model, max_size=request.max_preview_size)
    if request.make_preview:
        result.preview = save_png(iso, out_dir / f"{name}_preview.png")
        result.sheet = save_png(
            render_sheet(model, photo, max_size=request.max_preview_size, title=name),
            out_dir / f"{name}_sheet.png",
        )

    progress("Сохраняю схематику…", 0.8)
    for fmt in request.formats:
        try:
            writer = EXPORTERS[fmt]
        except KeyError:
            raise ValueError(f"Неизвестный формат: {fmt}") from None
        path = out_dir / f"{name}.{fmt}"
        try:
            writer(model, path, name=name, author="scematic")
        except TypeError:  # у структуры другая подпись
            writer(model, path, name=name)
        result.files.append(path)

    if request.make_report:
        result.report = save_report(model, out_dir / f"{name}_blocks.txt")

    progress("Готово", 1.0)
    return result
