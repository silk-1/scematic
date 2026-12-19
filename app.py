#!/usr/bin/env python3
"""Точка входа: запускает окно scematic.

Можно запускать двойным кликом (или через start.bat, он сам поставит зависимости).
"""

from __future__ import annotations

import sys


def main() -> int:
    missing = []
    try:
        import tkinter  # noqa: F401
    except Exception:
        missing.append("tkinter (в Windows он уже есть в Python с python.org)")
    try:
        import numpy  # noqa: F401
    except Exception:
        missing.append("numpy — выполните: python -m pip install -r requirements.txt")
    try:
        import PIL  # noqa: F401
    except Exception:
        missing.append("pillow — выполните: python -m pip install -r requirements.txt")

    if missing:
        print("Не хватает библиотек:")
        for item in missing:
            print("  -", item)
        print("\nПроще всего запускать файлом start.bat — он всё поставит сам.")
        return 1

    from scematic.gui import main as gui_main

    gui_main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
