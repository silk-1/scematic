"""Окно программы scematic (Tkinter — есть в любом Python на Windows).

Порядок работы:
    фото → «Построить» → смотрим 3D-превью → «Да, это то» → файлы сохраняются.
Если не то — меняем настройки (или жмём быструю правку) и строим снова.
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from . import __version__
from .core.exporters import (
    block_report,
    save_report as write_report_file,
    write_litematic,
    write_schem,
    write_structure,
)
from .core.palette import PALETTE_PRESETS
from .core.pipeline import (
    BuildRequest,
    BuildResult,
    finalize,
    prepare,
)
from .core.render import render_front_image, render_isometric, render_sheet, save_png
from .core.voxel import MODES, BuildSettings

APP_TITLE = "scematic — постройка Minecraft по фото"
BG = "#eef2f7"
GOOD = "#1f8b4c"
BAD = "#b23b3b"

PALETTE_BY_LABEL = {label: key for key, label in PALETTE_PRESETS.items()}

MODE_HINTS = {
    "volume": "Объём: силуэт «надувается» — памятники, машины, статуи, здания целиком.",
    "facade": "Фасад: рельеф по яркости, тонкая постройка — как стена с выступами.",
    "lathe": "Тело вращения: силуэт крутится вокруг оси — башни, колонны, купола (Байтерек, ёлка).",
    "flat": "Плоская картинка: 1 блок толщиной — логотипы, пиксель-арт, панно.",
}

PREVIEW_TABS = {
    "iso": "3D",
    "sheet": "Фото + 3D",
    "front": "Вид спереди",
}


def _set_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:  # чтобы шрифты не мылились на ноутбуках с масштабом 125–150%
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


class PreviewCanvas(tk.Canvas):
    """Показывает картинку, вписывая её в доступное место."""

    def __init__(self, master: tk.Misc, **kw) -> None:
        kw.setdefault("bg", "#ffffff")
        kw.setdefault("highlightthickness", 1)
        kw.setdefault("highlightbackground", "#cfd8e3")
        super().__init__(master, **kw)
        self._image: Image.Image | None = None
        self._tk_image: ImageTk.PhotoImage | None = None
        self._placeholder = "Здесь появится 3D-превью постройки"
        self.bind("<Configure>", lambda _e: self._redraw())

    def set_image(self, image: Image.Image | None, placeholder: str | None = None) -> None:
        self._image = image
        if placeholder:
            self._placeholder = placeholder
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        width = max(20, self.winfo_width())
        height = max(20, self.winfo_height())
        if self._image is None:
            self.create_text(
                width // 2,
                height // 2,
                text=self._placeholder,
                fill="#93a3b8",
                font=("Segoe UI", 12),
                width=max(60, width - 40),
                justify="center",
            )
            return
        k = min((width - 16) / self._image.width, (height - 16) / self._image.height, 1.0)
        shown = self._image
        if k < 1.0:
            size = (max(1, int(shown.width * k)), max(1, int(shown.height * k)))
            shown = shown.resize(size, Image.LANCZOS)
        self._tk_image = ImageTk.PhotoImage(shown)
        self.create_image(width // 2, height // 2, image=self._tk_image)


class ScrollablePanel(ttk.Frame):
    """Левая колонка с прокруткой (на маленьких экранах всё влезает)."""

    def __init__(self, master: tk.Misc, width: int = 350) -> None:
        super().__init__(master)
        self.canvas = tk.Canvas(self, width=width, bg=BG, highlightthickness=0, bd=0)
        bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas)
        self._window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")

        self.inner.bind(
            "<Configure>",
            lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas.bind(
            "<Configure>", lambda e: self.canvas.itemconfigure(self._window, width=e.width)
        )
        self.canvas.bind("<Enter>", self._bind_wheel)
        self.canvas.bind("<Leave>", self._unbind_wheel)

    def _bind_wheel(self, _event: object) -> None:
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)
        self.canvas.bind_all("<Button-4>", lambda _e: self.canvas.yview_scroll(-2, "units"))
        self.canvas.bind_all("<Button-5>", lambda _e: self.canvas.yview_scroll(2, "units"))

    def _unbind_wheel(self, _event: object) -> None:
        self.canvas.unbind_all("<MouseWheel>")
        self.canvas.unbind_all("<Button-4>")
        self.canvas.unbind_all("<Button-5>")

    def _on_wheel(self, event: tk.Event) -> None:
        delta = -1 if getattr(event, "delta", 0) > 0 else 1
        self.canvas.yview_scroll(delta * 2, "units")


class ScematicApp(ttk.Frame):
    def __init__(self, root: tk.Tk) -> None:
        super().__init__(root, padding=10)
        self.root = root
        self.pack(fill="both", expand=True)

        self.photo_path: Path | None = None
        self.result: BuildResult | None = None
        self._views: dict[str, Image.Image] = {}
        self._view = tk.StringVar(value="iso")
        self.events: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self._busy_kind = ""
        self._ready = False

        self.mode = tk.StringVar(value="volume")
        self.width_var = tk.IntVar(value=160)
        self.depth_var = tk.StringVar(value="авто")
        self.shell_var = tk.IntVar(value=2)
        self.palette_var = tk.StringVar(value=PALETTE_PRESETS["all"])
        self.remove_bg = tk.BooleanVar(value=True)
        self.cut_through = tk.BooleanVar(value=True)
        self.tolerance_var = tk.IntVar(value=32)
        self.dither_var = tk.IntVar(value=5)
        self.status_var = tk.StringVar(value="Откройте фотографию постройки")
        self.info_var = tk.StringVar(value="Пока ничего не построено")
        self.confirm_var = tk.StringVar(value="")
        self.quickfix_hint = tk.StringVar(
            value="Не то? Правьте настройки слева или жмите быструю правку — "
                  "превью пересчитается сразу."
        )

        self._build_style()
        self._build_layout()
        self._set_buttons_enabled(False)
        self.after(120, self._poll_events)

        root.bind("<Control-o>", lambda _e: self.choose_photo())
        root.bind("<Control-Return>", lambda _e: self.start_build())

        for var in (
            self.mode, self.width_var, self.depth_var, self.shell_var,
            self.palette_var, self.remove_bg, self.cut_through,
            self.tolerance_var, self.dither_var,
        ):
            var.trace_add("write", self._on_settings_changed)
        self._ready = True

    # ---------- оформление ----------
    def _build_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        base = ("Segoe UI", 10)
        style.configure(".", font=base, background=BG)
        style.configure("TFrame", background=BG)
        style.configure("Card.TFrame", background="#ffffff")
        style.configure("TLabel", background=BG, font=base)
        style.configure("Card.TLabel", background="#ffffff")
        style.configure("H1.TLabel", font=("Segoe UI Semibold", 16), background=BG)
        style.configure("H2.TLabel", font=("Segoe UI Semibold", 11), background="#ffffff")
        style.configure("Hint.TLabel", foreground="#6b7a8f", background="#ffffff",
                        font=("Segoe UI", 9))
        style.configure("Status.TLabel", foreground="#2b3a4f", background=BG)
        style.configure("Banner.TLabel", background="#ffffff", font=("Segoe UI Semibold", 12))
        style.configure("Accent.TButton", font=("Segoe UI Semibold", 11), padding=10)
        style.configure("Good.TButton", font=("Segoe UI Semibold", 11), padding=9)
        style.configure("Plain.TButton", padding=6)
        style.configure("Tab.TButton", padding=(10, 4))
        style.configure("TRadiobutton", background="#ffffff")
        style.configure("TCheckbutton", background="#ffffff")

    def _card(self, parent: tk.Misc, title: str) -> ttk.Frame:
        card = ttk.Frame(parent, style="Card.TFrame", padding=10)
        card.pack(fill="x", pady=(0, 8))
        ttk.Label(card, text=title, style="H2.TLabel").pack(anchor="w", pady=(0, 6))
        return card

    def _scale_row(
        self,
        card: ttk.Frame,
        title: str,
        from_: int,
        to: int,
        initial: int,
        suffix: str = "",
        on_change=None,
    ) -> ttk.Scale:
        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x", pady=(4, 0))
        ttk.Label(row, text=title, style="Card.TLabel").pack(side="left")
        value_label = ttk.Label(row, text=f"{initial}{suffix}", style="Card.TLabel")
        value_label.pack(side="right")

        def handler(raw: str) -> None:
            value = int(float(raw))
            value_label.config(text=f"{value}{suffix}")
            if on_change:
                on_change(value)

        scale = ttk.Scale(card, from_=from_, to=to, orient="horizontal", command=handler)
        scale.set(initial)
        scale.pack(fill="x")
        scale._value_label = value_label  # type: ignore[attr-defined]
        scale._suffix = suffix  # type: ignore[attr-defined]
        return scale

    # ---------- разметка ----------
    def _build_layout(self) -> None:
        self.columnconfigure(0, weight=0)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)

        panel = ScrollablePanel(self, width=350)
        panel.grid(row=0, column=0, sticky="nsw", padx=(0, 10))
        left = panel.inner

        right = ttk.Frame(self)
        right.grid(row=0, column=1, sticky="nsew")
        right.rowconfigure(1, weight=1)
        right.columnconfigure(0, weight=1)

        header = ttk.Frame(left)
        header.pack(fill="x", pady=(0, 8))
        ttk.Label(header, text="scematic", style="H1.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Фото → 3D-превью → подтверждение → схематика",
            style="Status.TLabel",
        ).pack(anchor="w")

        # --- 1. фото
        card = self._card(left, "1. Фотография")
        ttk.Button(card, text="Открыть фото…   (Ctrl+O)",
                   command=self.choose_photo).pack(fill="x")
        self.photo_canvas = PreviewCanvas(card, height=150, bg="#f6f8fb")
        self.photo_canvas.pack(fill="x", pady=6)
        self.photo_canvas.set_image(None, "тут будет миниатюра фото")
        self.photo_label = ttk.Label(card, text="файл не выбран", style="Hint.TLabel")
        self.photo_label.pack(anchor="w")

        # --- 2. тип
        card = self._card(left, "2. Что на фото")
        for key, label in MODES.items():
            ttk.Radiobutton(
                card, text=label, value=key, variable=self.mode,
                command=self._update_mode_hint,
            ).pack(anchor="w")
        self.mode_hint = ttk.Label(card, text=MODE_HINTS["volume"], style="Hint.TLabel",
                                   wraplength=300, justify="left")
        self.mode_hint.pack(anchor="w", pady=(4, 0))

        # --- 3. размер и блоки
        card = self._card(left, "3. Размер и блоки")
        self.width_scale = self._scale_row(
            card, "Ширина", 32, 400, 160, " блоков", on_change=self.width_var.set
        )
        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x", pady=(6, 0))
        ttk.Label(row, text="Глубина", style="Card.TLabel").pack(side="left")
        ttk.Combobox(
            row, width=8, state="readonly", textvariable=self.depth_var,
            values=["авто"] + [str(v) for v in (1, 2, 4, 8, 12, 16, 24, 32, 48, 64, 96, 128)],
        ).pack(side="right")
        self.shell_scale = self._scale_row(
            card, "Толщина стенок", 0, 8, 2, " блоков", on_change=self.shell_var.set
        )

        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x", pady=(6, 0))
        ttk.Label(row, text="Палитра", style="Card.TLabel").pack(side="left")
        ttk.Combobox(
            row, width=20, state="readonly", textvariable=self.palette_var,
            values=list(PALETTE_PRESETS.values()),
        ).pack(side="right")

        # --- 4. фон
        card = self._card(left, "4. Фон и качество")
        ttk.Checkbutton(card, text="Убирать фон автоматически",
                        variable=self.remove_bg).pack(anchor="w")
        ttk.Checkbutton(card, text="Вырезать небо/щели насквозь",
                        variable=self.cut_through).pack(anchor="w")
        self.tol_scale = self._scale_row(card, "Порог фона", 8, 90, 32, "",
                                         on_change=self.tolerance_var.set)
        self.dither_scale = self._scale_row(card, "Разброс цвета", 0, 30, 5, "",
                                            on_change=self.dither_var.set)
        ttk.Label(
            card,
            text="Если фон отделился плохо — сдвиньте порог или выключите галочку. "
                 "Снятая галочка «насквозь» закрашивает просветы цветом постройки.",
            style="Hint.TLabel", wraplength=300, justify="left",
        ).pack(anchor="w", pady=(4, 0))

        # --- 5. построить
        self.build_btn = ttk.Button(
            left, text="5. Построить 3D-превью   (Ctrl+Enter)",
            style="Accent.TButton", command=self.start_build,
        )
        self.build_btn.pack(fill="x", pady=(2, 6))
        self.progress = ttk.Progressbar(left, mode="determinate", maximum=100)
        self.progress.pack(fill="x")
        ttk.Label(left, textvariable=self.status_var, style="Status.TLabel",
                  wraplength=330, justify="left").pack(anchor="w", pady=(4, 8))

        # --- 6. сохранить
        card = self._card(left, "6. Сохранить схематику")
        ttk.Label(
            card,
            text="Кнопки включатся после «Да, это то».",
            style="Hint.TLabel", wraplength=300, justify="left",
        ).pack(anchor="w", pady=(0, 6))
        self.save_all_btn = ttk.Button(card, text="Сохранить всё в папку…",
                                       command=self.save_all)
        self.save_all_btn.pack(fill="x", pady=(0, 4))
        self.schem_btn = ttk.Button(card, text=".schem  (WorldEdit / сервер)",
                                    command=self.save_schem)
        self.schem_btn.pack(fill="x", pady=1)
        self.lite_btn = ttk.Button(card, text=".litematic  (Litematica)",
                                   command=self.save_litematic)
        self.lite_btn.pack(fill="x", pady=1)
        self.nbt_btn = ttk.Button(card, text=".nbt  (структурный блок)",
                                  command=self.save_structure)
        self.nbt_btn.pack(fill="x", pady=1)
        self.preview_btn = ttk.Button(card, text="Превью PNG",
                                      command=self.save_preview)
        self.preview_btn.pack(fill="x", pady=1)
        self.report_btn = ttk.Button(card, text="Список блоков .txt",
                                     command=self.save_report_file_dialog)
        self.report_btn.pack(fill="x", pady=1)

        # ================= правая часть =================
        toolbar = ttk.Frame(right)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(toolbar, text="Превью:", style="Status.TLabel").pack(side="left")
        self.tab_buttons = {}
        for key, label in PREVIEW_TABS.items():
            btn = ttk.Button(
                toolbar, text=label, style="Tab.TButton",
                command=lambda k=key: self._switch_view(k),
            )
            btn.pack(side="left", padx=(6, 0))
            self.tab_buttons[key] = btn
        self.tab_hint = ttk.Label(
            toolbar, text="", style="Status.TLabel"
        )
        self.tab_hint.pack(side="right")

        self.preview = PreviewCanvas(right)
        self.preview.grid(row=1, column=0, sticky="nsew")

        # --- баннер подтверждения
        self.confirm_bar = ttk.Frame(right, style="Card.TFrame", padding=12)
        self.confirm_bar.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.confirm_bar.columnconfigure(0, weight=1)
        ttk.Label(
            self.confirm_bar, textvariable=self.confirm_var, style="Banner.TLabel",
            wraplength=760, justify="left",
        ).grid(row=0, column=0, sticky="w")
        buttons = ttk.Frame(self.confirm_bar, style="Card.TFrame")
        buttons.grid(row=0, column=1, sticky="e")
        self.yes_btn = ttk.Button(
            buttons, text="✓ Да, это то — сохранить", style="Good.TButton",
            command=self.confirm_yes,
        )
        self.yes_btn.pack(side="left", padx=(0, 8))
        self.no_btn = ttk.Button(
            buttons, text="✗ Не то", style="Plain.TButton", command=self.confirm_no
        )
        self.no_btn.pack(side="left")
        self.confirm_bar.grid_remove()

        # --- быстрые правки
        self.quickfix_bar = ttk.Frame(right, style="Card.TFrame", padding=10)
        self.quickfix_bar.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(
            self.quickfix_bar, textvariable=self.quickfix_hint, style="Hint.TLabel",
            wraplength=760, justify="left",
        ).pack(anchor="w", pady=(0, 6))
        fixes = ttk.Frame(self.quickfix_bar, style="Card.TFrame")
        fixes.pack(anchor="w")
        for text, kind in (
            ("Крупнее ×1.5", "bigger"),
            ("Мельче ÷1.5", "smaller"),
            ("Глубже ×1.5", "deeper"),
            ("Площе ÷1.5", "flatter"),
            ("Сменить режим", "mode"),
            ("Фон: вкл/выкл", "bg"),
        ):
            ttk.Button(
                fixes, text=text, style="Plain.TButton",
                command=lambda k=kind: self.quick_fix(k),
            ).pack(side="left", padx=(0, 6))
        self.quickfix_bar.grid_remove()

        bottom = ttk.Frame(right)
        bottom.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        bottom.columnconfigure(0, weight=1)
        ttk.Label(bottom, textvariable=self.info_var, style="Status.TLabel",
                  justify="left").grid(row=0, column=0, sticky="w")
        self.open_dir_btn = ttk.Button(bottom, text="Открыть папку",
                                       command=self.open_output_dir)
        self.open_dir_btn.grid(row=0, column=1, sticky="e")

    # ---------- состояние ----------
    def _update_mode_hint(self) -> None:
        self.mode_hint.config(text=MODE_HINTS.get(self.mode.get(), ""))

    def _set_buttons_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for btn in (
            self.save_all_btn, self.schem_btn, self.lite_btn, self.nbt_btn,
            self.preview_btn, self.report_btn, self.open_dir_btn,
        ):
            btn.config(state=state)

    def _on_settings_changed(self, *_args: object) -> None:
        if not self._ready or self.result is None:
            return
        if self.result.saved:
            self.status_var.set(
                "Настройки изменены. Нажмите «Построить», чтобы сделать новую версию."
            )
            return
        # старое превью больше не соответствует настройкам
        self.confirm_bar.grid_remove()
        self.quickfix_bar.grid_remove()
        self.status_var.set("Настройки изменены — нажмите «Построить» и посмотрите превью")

    def _switch_view(self, key: str) -> None:
        self._view.set(key)
        self._refresh_preview()

    def _refresh_preview(self) -> None:
        key = self._view.get()
        image = self._views.get(key)
        if image is None and self.result is not None and key == "front":
            model = self.result.model
            image = render_front_image(model, scale=max(1, 1400 // max(1, model.grid.shape[0])))
            self._views["front"] = image
        if image is None and self.result is not None:
            image = self._views.get("iso")
        self.preview.set_image(image)
        for name, btn in self.tab_buttons.items():
            btn.config(text=("● " if name == key else "") + PREVIEW_TABS[name])

    # ---------- фото ----------
    def choose_photo(self) -> None:
        path = filedialog.askopenfilename(
            title="Выберите фотографию постройки",
            filetypes=[
                ("Изображения", "*.jpg *.jpeg *.png *.webp *.bmp"),
                ("Все файлы", "*.*"),
            ],
        )
        if not path:
            return
        try:
            thumb = Image.open(path).convert("RGB")
            thumb.thumbnail((600, 600), Image.LANCZOS)
        except Exception as exc:
            messagebox.showerror("Не открывается", f"Не получилось открыть фото:\n{exc}")
            return
        self.photo_path = Path(path)
        self.photo_label.config(text=self.photo_path.name)
        self.photo_canvas.set_image(thumb)
        self.result = None
        self._views.clear()
        self.confirm_bar.grid_remove()
        self.quickfix_bar.grid_remove()
        self._set_buttons_enabled(False)
        self.preview.set_image(None)
        self.status_var.set("Фото загружено — нажмите «Построить 3D-превью»")
        self.info_var.set("Пока ничего не построено")
        self.progress["value"] = 0

    # ---------- шаг 1: превью ----------
    def _read_settings(self) -> BuildSettings:
        depth_text = self.depth_var.get()
        depth = 0 if depth_text in ("авто", "", None) else int(depth_text)
        return BuildSettings(
            width=self.width_var.get(),
            mode=self.mode.get(),
            depth_blocks=depth,
            shell=self.shell_var.get(),
            preset=PALETTE_BY_LABEL.get(self.palette_var.get(), "all"),
            remove_background=self.remove_bg.get(),
            cut_through=self.cut_through.get(),
            bg_tolerance=self.tolerance_var.get(),
            dither=self.dither_var.get(),
        )

    def _request(self) -> BuildRequest:
        assert self.photo_path is not None
        return BuildRequest(
            photo=self.photo_path,
            out_dir=self.photo_path.parent / f"{self.photo_path.stem}_scematic",
            name=self.photo_path.stem,
            settings=self._read_settings(),
            make_preview=True,
            make_report=True,
        )

    def start_build(self) -> None:
        if self._busy():
            return
        if not self.photo_path:
            messagebox.showinfo("Нужно фото", "Сначала откройте фотографию постройки.")
            return
        request = self._request()
        self.confirm_bar.grid_remove()
        self.quickfix_bar.grid_remove()
        self._set_buttons_enabled(False)
        self.build_btn.config(state="disabled")
        self.progress["value"] = 0
        self.status_var.set("Считаю постройку…")

        def work() -> None:
            try:
                self.events.put(("preview", prepare(request, self._progress), request))
            except Exception as exc:  # noqa: BLE001
                self.events.put(("error", str(exc), traceback.format_exc()))

        self._start_worker(work, "preview")

    # ---------- шаг 2: подтверждение ----------
    def confirm_yes(self) -> None:
        if self.result is None or self._busy():
            return
        result = self.result
        request = self._request()
        if result.saved:
            self.status_var.set("Файлы уже сохранены")
            return
        self.confirm_bar.grid_remove()
        self.quickfix_bar.grid_remove()
        self.yes_btn.config(state="disabled")
        self.status_var.set("Сохраняю файлы схематики…")

        def work() -> None:
            try:
                self.events.put(("saved", finalize(result, request, self._progress)))
            except Exception as exc:  # noqa: BLE001
                self.events.put(("error", str(exc), traceback.format_exc()))

        self._start_worker(work, "save")

    def confirm_no(self) -> None:
        self.confirm_bar.grid_remove()
        self.quickfix_bar.grid_remove()
        self.status_var.set(
            "Не то — поправьте настройки слева (тип, ширина, глубина, фон) "
            "или выберите быструю правку."
        )
        self.quickfix_bar.grid()

    # ---------- быстрые правки ----------
    def _set_scale(self, scale: ttk.Scale, value: float) -> None:
        low = float(scale.cget("from"))
        high = float(scale.cget("to"))
        value = max(low, min(high, float(value)))
        scale.set(value)
        label = getattr(scale, "_value_label", None)
        if label is not None:
            label.config(text=f"{int(value)}{getattr(scale, '_suffix', '')}")

    def quick_fix(self, kind: str) -> None:
        if not self.photo_path:
            return
        width = max(32, min(400, int(self.width_var.get())))
        if kind == "bigger":
            self._set_scale(self.width_scale, min(400, round(width * 1.5)))
        elif kind == "smaller":
            self._set_scale(self.width_scale, max(32, round(width / 1.5)))
        elif kind == "deeper":
            self._nudge_depth(1.5)
        elif kind == "flatter":
            self._nudge_depth(1 / 1.5)
        elif kind == "mode":
            order = list(MODES.keys())
            self.mode.set(order[(order.index(self.mode.get()) + 1) % len(order)])
        elif kind == "bg":
            self.remove_bg.set(not self.remove_bg.get())
        self._update_mode_hint()
        self.start_build()

    def _nudge_depth(self, factor: float) -> None:
        text = self.depth_var.get()
        if text in ("авто", "", None):
            current = {"volume": 24, "facade": 14, "lathe": 70, "flat": 1}[self.mode.get()]
        else:
            current = int(text)
        value = max(1, min(128, round(current * factor)))
        self.depth_var.set(str(value))

    # ---------- потоки ----------
    def _busy(self) -> bool:
        if self.worker is not None and self.worker.is_alive():
            return True
        return False

    def _start_worker(self, work, kind: str) -> None:
        self._busy_kind = kind
        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _progress(self, stage: str, fraction: float) -> None:
        self.events.put(("progress", stage, fraction))

    def _poll_events(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "progress":
                    _, stage, fraction = event
                    self.status_var.set(stage)
                    self.progress["value"] = fraction * 100
                elif event[0] == "preview":
                    self._on_preview_ready(event[1])
                elif event[0] == "saved":
                    self._on_saved(event[1])
                elif event[0] == "error":
                    self._on_error(event[1], event[2])
        except queue.Empty:
            pass
        self.after(120, self._poll_events)

    def _on_preview_ready(self, result: BuildResult) -> None:
        self.result = result
        self._busy_kind = ""
        self.build_btn.config(state="normal")
        self.yes_btn.config(state="normal")
        self.progress["value"] = 100
        self._views = {}
        if result.preview_image is not None:
            self._views["iso"] = result.preview_image
        if result.sheet_image is not None:
            self._views["sheet"] = result.sheet_image
        model = result.model
        w, h, d = model.size
        top = ", ".join(
            f"{model.palette.blocks[i].short_name} ×{c}" for i, c in model.block_counts()[:5]
        )
        notes = "; ".join(model.notes[-2:]) if model.notes else ""
        self.info_var.set(f"Постройка {w} × {h} × {d}.  Чаще всего: {top}\n{notes}")
        self.confirm_var.set(
            f"3D-превью готово: {w} × {h} × {d} блоков, всего {model.solid_count:,}.".replace(",", " ")
            + "  То, что нужно?"
        )
        self.status_var.set("Посмотрите превью: «Да, это то» — и сохраню файлы")
        self._refresh_preview()
        self.confirm_bar.grid()
        self.quickfix_bar.grid_remove()
        self._set_buttons_enabled(False)

    def _on_saved(self, result: BuildResult) -> None:
        self.result = result
        self._busy_kind = ""
        self.build_btn.config(state="normal")
        self.progress["value"] = 100
        folder = result.files[0].parent if result.files else ""
        self.status_var.set(f"Файлы сохранены в {folder}")
        self._set_buttons_enabled(True)
        self.quickfix_bar.grid_remove()
        messagebox.showinfo(
            "Готово",
            f"Постройка сохранена:\n{folder}\n\n"
            "Там .schem, .litematic, превью и список блоков.\n"
            "Кнопки слева помогут сохранить файлы ещё куда-нибудь.",
        )

    def _on_error(self, message: str, trace: str) -> None:
        self._busy_kind = ""
        self.build_btn.config(state="normal")
        self.yes_btn.config(state="normal")
        self.progress["value"] = 0
        self.status_var.set("Не получилось построить")
        print(trace, file=sys.stderr)
        messagebox.showerror(
            "Ошибка",
            f"{message}\n\nПодсказка: попробуйте другой тип постройки, "
            f"меньшую ширину или выключите «Убирать фон».",
        )

    # ---------- сохранение вручную ----------
    def _need_result(self) -> BuildResult | None:
        if self.result is None:
            messagebox.showinfo("Пока нечего сохранять", "Сначала постройте превью.")
            return None
        return self.result

    def _base_name(self) -> str:
        return self.photo_path.stem if self.photo_path else "build"

    def _default_dir(self) -> str:
        if self.result is not None and self.result.files:
            return str(self.result.files[0].parent)
        if self.photo_path:
            return str(self.photo_path.parent)
        return str(Path.home())

    def save_schem(self) -> None:
        result = self._need_result()
        if result is None:
            return
        path = filedialog.asksaveasfilename(
            title="Сохранить .schem (WorldEdit)",
            defaultextension=".schem",
            initialfile=self._base_name() + ".schem",
            initialdir=self._default_dir(),
            filetypes=[("Sponge schematic", "*.schem")],
        )
        if not path:
            return
        write_schem(result.model, path, name=self._base_name())
        self.status_var.set(f"Сохранено: {path}")
        messagebox.showinfo(
            "Готово",
            "Файл .schem сохранён.\n\n"
            "В игре: положите его в папку schematics и выполните\n"
            "//schem load <имя>, затем //paste.",
        )

    def save_litematic(self) -> None:
        result = self._need_result()
        if result is None:
            return
        path = filedialog.asksaveasfilename(
            title="Сохранить .litematic (Litematica)",
            defaultextension=".litematic",
            initialfile=self._base_name() + ".litematic",
            initialdir=self._default_dir(),
            filetypes=[("Litematica", "*.litematic")],
        )
        if not path:
            return
        write_litematic(result.model, path, name=self._base_name())
        self.status_var.set(f"Сохранено: {path}")
        messagebox.showinfo(
            "Готово",
            "Файл .litematic сохранён.\n\n"
            "Положите его в .minecraft/schematics и загрузите в Litematica "
            "(Load Schematic).",
        )

    def save_structure(self) -> None:
        result = self._need_result()
        if result is None:
            return
        path = filedialog.asksaveasfilename(
            title="Сохранить .nbt (структурный блок)",
            defaultextension=".nbt",
            initialfile=self._base_name() + ".nbt",
            initialdir=self._default_dir(),
            filetypes=[("Structure", "*.nbt")],
        )
        if not path:
            return
        try:
            write_structure(result.model, path, name=self._base_name())
        except ValueError as exc:
            messagebox.showerror("Слишком большая постройка", str(exc))
            return
        self.status_var.set(f"Сохранено: {path}")

    def save_preview(self) -> None:
        result = self._need_result()
        if result is None:
            return
        path = filedialog.asksaveasfilename(
            title="Сохранить превью",
            defaultextension=".png",
            initialfile=self._base_name() + "_preview.png",
            initialdir=self._default_dir(),
            filetypes=[("PNG", "*.png")],
        )
        if not path:
            return
        image = result.preview_image or render_isometric(result.model, max_size=1600)
        save_png(image, path)
        try:
            sheet = result.sheet_image or render_sheet(
                result.model, self.photo_path, max_size=1200, title=self._base_name()
            )
            save_png(sheet, str(Path(path).with_name(Path(path).stem + "_sheet.png")))
        except Exception:
            pass
        self.status_var.set(f"Превью сохранено: {path}")

    def save_report_file_dialog(self) -> None:
        result = self._need_result()
        if result is None:
            return
        path = filedialog.asksaveasfilename(
            title="Сохранить список блоков",
            defaultextension=".txt",
            initialfile=self._base_name() + "_blocks.txt",
            initialdir=self._default_dir(),
            filetypes=[("Текст", "*.txt")],
        )
        if not path:
            return
        Path(path).write_text(block_report(result.model), encoding="utf-8")
        self.status_var.set(f"Список сохранён: {path}")

    def save_all(self) -> None:
        result = self._need_result()
        if result is None:
            return
        folder = filedialog.askdirectory(title="Куда сохранить все файлы")
        if not folder:
            return
        out = Path(folder)
        name = self._base_name()
        write_schem(result.model, out / f"{name}.schem", name=name)
        write_litematic(result.model, out / f"{name}.litematic", name=name)
        have_nbt = True
        try:
            write_structure(result.model, out / f"{name}.nbt", name=name)
        except ValueError:
            have_nbt = False
        save_png(
            result.preview_image or render_isometric(result.model, max_size=1600),
            out / f"{name}_preview.png",
        )
        try:
            save_png(
                result.sheet_image or render_sheet(
                    result.model, self.photo_path, max_size=1200, title=name
                ),
                out / f"{name}_sheet.png",
            )
        except Exception:
            pass
        write_report_file(result.model, out / f"{name}_blocks.txt")
        self.status_var.set(f"Сохранено в {out}")
        formats = "schem, litematic" + (", nbt" if have_nbt else "")
        messagebox.showinfo(
            "Готово",
            f"Файлы сохранены в:\n{out}\n\n"
            f"Форматы: {formats}, превью PNG, список блоков TXT.",
        )

    def open_output_dir(self) -> None:
        if self.result is None or not self.result.files:
            messagebox.showinfo(
                "Папка", "Файлы появятся после подтверждения превью (кнопка «Да, это то»)."
            )
            return
        folder = self.result.files[0].parent
        try:
            if sys.platform == "win32":
                os.startfile(str(folder))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except Exception:
            messagebox.showinfo("Папка", str(folder))


def main() -> None:
    _set_dpi_awareness()
    root = tk.Tk()
    root.title(f"{APP_TITLE}  v{__version__}")
    root.geometry("1300x860")
    root.minsize(1080, 700)
    root.configure(bg=BG)
    ScematicApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
