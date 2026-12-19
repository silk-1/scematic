"""Сквозной процесс: фото -> анализ -> воксели -> превью -> файлы схематик.

Процесс разбит на два шага, чтобы можно было сначала посмотреть 3D-превью
и только потом согласиться на сохранение:

    result = prepare(request)     # считает постройку и рисует превью (быстро)
    ... пользователь смотрит и подтверждает ...
    finalize(result, request)     # пишет .schem / .litematic / .nbt и файлы

build() — сразу оба шага (удобно для командной строки и скриптов).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from PIL import Image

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
    # картинки держим в памяти: их показываем до сохранения (файлов ещё нет)
    preview_image: Image.Image | None = None
    sheet_image: Image.Image | None = None
    confirmed: bool = False

    @property
    def saved(self) -> bool:
        return bool(self.files)


def _palette_for(settings: BuildSettings) -> Palette:
    palette = Palette.from_preset(settings.preset)
    if settings.banned_blocks:
        banned = set(settings.banned_blocks)
        palette = Palette([b for b in palette.blocks if b.id not in banned], palette.preset)
    return palette


def prepare(request: BuildRequest, progress: ProgressFn | None = None) -> BuildResult:
    """Считает постройку и рисует превью. Ничего не пишет на диск."""
    progress = progress or _noop
    photo = Path(request.photo)
    if not photo.exists():
        raise FileNotFoundError(f"Нет такого файла: {photo}")

    progress("Читаю фото и ищу фон…", 0.08)
    analysis = analyze(
        photo,
        mode=request.settings.mode,
        tolerance=request.settings.bg_tolerance,
        remove_background=request.settings.remove_background,
    )

    progress("Собираю постройку из блоков…", 0.35)
    model = build_model(analysis, _palette_for(request.settings), request.settings)

    result = BuildResult(model=model, report_text=block_report(model))

    progress("Рисую 3D-превью…", 0.7)
    if request.make_preview:
        result.preview_image = render_isometric(model, max_size=request.max_preview_size)
        try:
            result.sheet_image = render_sheet(
                model, photo, max_size=request.max_preview_size,
                title=request.name or photo.stem,
            )
        except Exception:  # превью-лист не критичен
            result.sheet_image = None

    progress("Готово — посмотрите превью", 1.0)
    return result


def finalize(
    result: BuildResult,
    request: BuildRequest,
    progress: ProgressFn | None = None,
) -> BuildResult:
    """Сохраняет файлы схематики после подтверждения превью."""
    progress = progress or _noop
    photo = Path(request.photo)
    out_dir = Path(request.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = request.name or photo.stem

    if request.make_preview:
        progress("Сохраняю превью…", 0.1)
        if result.preview_image is None:
            result.preview_image = render_isometric(result.model, max_size=request.max_preview_size)
        result.preview = save_png(result.preview_image, out_dir / f"{name}_preview.png")
        if result.sheet_image is None:
            try:
                result.sheet_image = render_sheet(
                    result.model, photo, max_size=request.max_preview_size,
                    title=name,
                )
            except Exception:
                result.sheet_image = None
        if result.sheet_image is not None:
            result.sheet = save_png(result.sheet_image, out_dir / f"{name}_sheet.png")

    for i, fmt in enumerate(request.formats):
        progress(f"Сохраняю {fmt}…", 0.3 + 0.6 * i / max(1, len(request.formats)))
        try:
            writer = EXPORTERS[fmt]
        except KeyError:
            raise ValueError(f"Неизвестный формат: {fmt}") from None
        path = out_dir / f"{name}.{fmt}"
        try:
            writer(result.model, path, name=name, author="scematic")
        except TypeError:  # у структуры другая подпись
            writer(result.model, path, name=name)
        result.files.append(path)

    if request.make_report:
        result.report = save_report(result.model, out_dir / f"{name}_blocks.txt")

    result.confirmed = True
    progress("Файлы сохранены", 1.0)
    return result


def build(request: BuildRequest, progress: ProgressFn | None = None) -> BuildResult:
    """Полный цикл без остановки на подтверждение (CLI, скрипты)."""
    result = prepare(request, progress)
    return finalize(result, request, progress)
