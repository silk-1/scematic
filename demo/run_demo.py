#!/usr/bin/env python3
"""Пересобирает примеры в demo/out: башня (тело вращения) и дом (объём).

Запуск из корня репозитория:
    python demo/run_demo.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scematic.core.pipeline import BuildRequest, build  # noqa: E402
from scematic.core.voxel import BuildSettings  # noqa: E402

EXAMPLES = [
    # фото, папка, режим, ширина, толщина стенок
    ("baiterek.jpg", "out", "lathe", 100, 2),
    ("house.jpg", "out_house_facade", "facade", 120, 2),
    ("house.jpg", "out_house_volume", "volume", 100, 2),
]


def main() -> int:
    demo_dir = Path(__file__).resolve().parent
    for name, folder, mode, width, shell in EXAMPLES:
        photo = demo_dir / name
        if not photo.exists():
            print(f"нет файла {photo} — пропускаю")
            continue
        print(f"\n{name}: режим {mode}, ширина {width}")
        request = BuildRequest(
            photo=photo,
            out_dir=demo_dir / folder,
            name=photo.stem,
            settings=BuildSettings(width=width, mode=mode, shell=shell),
            formats=("schem", "litematic"),
        )
        result = build(request, lambda stage, k: print(f"  [{int(k * 100):>3}%] {stage}"))
        print(f"  -> {result.files[0]}  ({result.model.solid_count} блоков)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
