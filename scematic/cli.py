"""Командная строка: python -m scematic.cli foto.jpg -o build --mode facade"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .core.palette import PALETTE_PRESETS
from .core.pipeline import BuildRequest, build, prepare
from .core.voxel import MODES, BuildSettings


def make_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="scematic",
        description="Делает схематику Minecraft из фотографии (.schem / .litematic / .nbt)",
    )
    p.add_argument("photo", help="файл фотографии (jpg/png/webp)")
    p.add_argument("-o", "--out", default="build", help="папка для результата")
    p.add_argument("-n", "--name", default="", help="имя файлов (по умолчанию — имя фото)")
    p.add_argument("-w", "--width", type=int, default=160, help="ширина постройки в блоках")
    p.add_argument("-m", "--mode", choices=list(MODES), default="volume", help="тип постройки")
    p.add_argument("-d", "--depth", type=int, default=0, help="глубина в блоках (0 = авто)")
    p.add_argument("-s", "--shell", type=int, default=2, help="толщина стенок, 0 = заливать")
    p.add_argument("--palette", choices=list(PALETTE_PRESETS), default="all")
    p.add_argument("--no-bg", action="store_true", help="не убирать фон")
    p.add_argument(
        "--no-cut",
        action="store_true",
        help="не вырезать просветы фона насквозь (закрашивать их)",
    )
    p.add_argument("--tolerance", type=int, default=32, help="порог отделения фона")
    p.add_argument("--dither", type=int, default=5, help="разброс цвета (0..40)")
    p.add_argument(
        "--formats",
        default="schem,litematic",
        help="через запятую: schem,litematic,nbt",
    )
    p.add_argument("--no-preview", action="store_true", help="не рисовать превью")
    p.add_argument(
        "--preview-only",
        action="store_true",
        help="только 3D-превью (PNG), без файлов схематики",
    )
    p.add_argument("--no-report", action="store_true", help="не писать список блоков")
    p.add_argument("--preview-size", type=int, default=1200)
    return p


def main(argv: list[str] | None = None) -> int:
    args = make_parser().parse_args(argv)
    settings = BuildSettings(
        width=args.width,
        mode=args.mode,
        depth_blocks=args.depth,
        shell=args.shell,
        preset=args.palette,
        remove_background=not args.no_bg,
        cut_through=not args.no_cut,
        bg_tolerance=args.tolerance,
        dither=args.dither,
    )
    request = BuildRequest(
        photo=args.photo,
        out_dir=args.out,
        name=args.name,
        settings=settings,
        formats=tuple(f.strip() for f in args.formats.split(",") if f.strip()),
        make_preview=not args.no_preview,
        make_report=not args.no_report,
        max_preview_size=args.preview_size,
    )

    def progress(stage: str, fraction: float) -> None:
        print(f"[{int(fraction * 100):>3}%] {stage}")

    try:
        if args.preview_only:
            result = prepare(request, progress)
            out_dir = Path(args.out)
            out_dir.mkdir(parents=True, exist_ok=True)
            if result.preview_image is not None:
                from .core.render import save_png

                result.preview = save_png(
                    result.preview_image, out_dir / f"{(args.name or Path(args.photo).stem)}_preview.png"
                )
            print()
            print(result.report_text)
            print()
            if result.preview:
                print(f"превью:    {result.preview}")
            print("Файлы схематики не сохранены (--preview-only).")
            return 0
        result = build(request, progress)
    except Exception as exc:  # noqa: BLE001 — в CLI показываем текст ошибки
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1

    print()
    print(result.report_text)
    print()
    for f in result.files:
        print(f"схематика: {f}")
    if result.preview:
        print(f"превью:    {result.preview}")
    if result.sheet:
        print(f"лист:      {result.sheet}")
    if result.report:
        print(f"блоки:     {result.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
