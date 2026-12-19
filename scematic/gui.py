"""Окно программы scematic (Tkinter — есть в любом Python на Windows).

Порядок работы: открыть фото -> выбрать тип постройки -> «Построить» ->
посмотреть превью -> сохранить .schem / .litematic / .nbt.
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
from .core.pipeline import BuildRequest, BuildResult, build
from .core.render import render_isometric, render_sheet, save_png
from .core.voxel import MODES, BuildSettings

PALETTE_BY_LABEL = {label: key for key, label in PALETTE_PRESETS.items()}

APP_TITLE = "scematic — постройка Minecraft по фото"
BG = "#eef2f7"

MODE_HINTS = {
    "volume": "Объём: силуэт «надувается» — памятники, машины, статуи, здания целиком.",
    "facade": "Фасад: рельеф по яркости, тонкая постройка — как стена с выступами.",
    "lathe": "Тело вращения: силуэт крутится вокруг оси — башни, колонны, купола (Байтерек, ёлка).",
    "flat": "Плоская картинка: 1 блок толщиной — логотипы, пиксель-арт, панно.",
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
        self._placeholder = "Здесь появится превью постройки"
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
        self.canvas = tk.Canvas(self, width=width, bg=BG, highlightthickness=0,
                                bd=0)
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
        delta = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(delta * 2, "units")


class ScematicApp(ttk.Frame):
    def __init__(self, root: tk.Tk) -> None:
        super().__init__(root, padding=10)
        self.root = root
        self.pack(fill="both", expand=True)

        self.photo_path: Path | None = None
        self.result: BuildResult | None = None
        self.events: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None

        self.mode = tk.StringVar(value="volume")
        self.width_var = tk.IntVar(value=160)
        self.depth_var = tk.StringVar(value="авто")
        self.shell_var = tk.IntVar(value=2)
        self.palette_var = tk.StringVar(value=PALETTE_PRESETS["all"])
        self.remove_bg = tk.BooleanVar(value=True)
        self.tolerance_var = tk.IntVar(value=32)
        self.dither_var = tk.IntVar(value=5)
        self.status_var = tk.StringVar(value="Откройте фотографию постройки")
        self.info_var = tk.StringVar(value="Пока ничего не построено")

        self._build_style()
        self._build_layout()
        self._set_buttons_enabled(False)
        self.after(120, self._poll_events)

        root.bind("<Control-o>", lambda _e: self.choose_photo())
        root.bind("<Control-Return>", lambda _e: self.start_build())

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
        style.configure("Accent.TButton", font=("Segoe UI Semibold", 11), padding=10)
        style.configure("TButton", padding=6)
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
        right.rowconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)

        header = ttk.Frame(left)
        header.pack(fill="x", pady=(0, 8))
        ttk.Label(header, text="scematic", style="H1.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Фото → схематика Minecraft (.schem / .litematic)",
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
        self._scale_row(card, "Ширина", 32, 400, 160, " блоков",
                        on_change=self.width_var.set)
        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x", pady=(6, 0))
        ttk.Label(row, text="Глубина", style="Card.TLabel").pack(side="left")
        ttk.Combobox(
            row, width=8, state="readonly", textvariable=self.depth_var,
            values=["авто"] + [str(v) for v in (1, 2, 4, 8, 12, 16, 24, 32, 48, 64, 96, 128)],
        ).pack(side="right")
        self._scale_row(card, "Толщина стенок", 0, 8, 2, " блоков",
                        on_change=self.shell_var.set)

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
        self._scale_row(card, "Порог фона", 8, 90, 32, "",
                        on_change=self.tolerance_var.set)
        self._scale_row(card, "Разброс цвета", 0, 30, 5, "",
                        on_change=self.dither_var.set)
        ttk.Label(
            card,
            text="Если фон отделился плохо — сдвиньте порог или выключите галочку.",
            style="Hint.TLabel", wraplength=300, justify="left",
        ).pack(anchor="w", pady=(4, 0))

        # --- 5. построить
        self.build_btn = ttk.Button(
            left, text="5. Построить   (Ctrl+Enter)",
            style="Accent.TButton", command=self.start_build,
        )
        self.build_btn.pack(fill="x", pady=(2, 6))
        self.progress = ttk.Progressbar(left, mode="determinate", maximum=100)
        self.progress.pack(fill="x")
        ttk.Label(left, textvariable=self.status_var, style="Status.TLabel",
                  wraplength=330, justify="left").pack(anchor="w", pady=(4, 8))

        # --- 6. сохранить
        card = self._card(left, "6. Сохранить схематику")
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

        # --- правая часть
        self.preview = PreviewCanvas(right)
        self.preview.grid(row=0, column=0, sticky="nsew")

        bottom = ttk.Frame(right)
        bottom.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        bottom.columnconfigure(0, weight=1)
        ttk.Label(bottom, textvariable=self.info_var, style="Status.TLabel",
                  justify="left").grid(row=0, column=0, sticky="w")
        self.open_dir_btn = ttk.Button(bottom, text="Открыть папку",
                                       command=self.open_output_dir)
        self.open_dir_btn.grid(row=0, column=1, sticky="e")

    # ---------- обработчики ----------
    def _update_mode_hint(self) -> None:
        self.mode_hint.config(text=MODE_HINTS.get(self.mode.get(), ""))

    def _set_buttons_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for btn in (
            self.save_all_btn, self.schem_btn, self.lite_btn, self.nbt_btn,
            self.preview_btn, self.report_btn, self.open_dir_btn,
        ):
            btn.config(state=state)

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
        self.status_var.set("Фото загружено — нажмите «Построить»")
        self.progress["value"] = 0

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
            bg_tolerance=self.tolerance_var.get(),
            dither=self.dither_var.get(),
        )

    def start_build(self) -> None:
        if self.worker is not None and self.worker.is_alive():
            return
        if not self.photo_path:
            messagebox.showinfo("Нужно фото", "Сначала откройте фотографию постройки.")
            return
        settings = self._read_settings()
        out_dir = self.photo_path.parent / f"{self.photo_path.stem}_scematic"
        request = BuildRequest(
            photo=self.photo_path,
            out_dir=out_dir,
            name=self.photo_path.stem,
            settings=settings,
            make_preview=True,
            make_report=True,
        )
        self.build_btn.config(state="disabled")
        self.status_var.set("Считаю…")
        self.progress["value"] = 0

        def progress(stage: str, fraction: float) -> None:
            self.events.put(("progress", stage, fraction))

        def work() -> None:
            try:
                self.events.put(("done", build(request, progress)))
            except Exception as exc:  # noqa: BLE001 — текст покажем пользователю
                self.events.put(("error", str(exc), traceback.format_exc()))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _poll_events(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "progress":
                    _, stage, fraction = event
                    self.status_var.set(stage)
                    self.progress["value"] = fraction * 100
                elif event[0] == "done":
                    self._on_build_done(event[1])
                elif event[0] == "error":
                    self._on_build_error(event[1], event[2])
        except queue.Empty:
            pass
        self.after(120, self._poll_events)

    def _on_build_done(self, result: BuildResult) -> None:
        self.result = result
        self.build_btn.config(state="normal")
        self.progress["value"] = 100
        model = result.model
        w, h, d = model.size
        self.status_var.set(
            f"Готово: {w}×{h}×{d} блоков, всего блоков {model.solid_count:,}".replace(",", " ")
        )
        top = ", ".join(
            f"{model.palette.blocks[i].short_name} ×{c}" for i, c in model.block_counts()[:5]
        )
        notes = "; ".join(model.notes[-2:]) if model.notes else ""
        self.info_var.set(
            f"Постройка {w} × {h} × {d}.  Чаще всего: {top}\n{notes}"
        )
        image = None
        if result.preview and Path(result.preview).exists():
            try:
                image = Image.open(result.preview).convert("RGB")
            except Exception:
                image = None
        if image is None:
            image = render_isometric(model, max_size=1400)
        self.preview.set_image(image)
        self._set_buttons_enabled(True)

    def _on_build_error(self, message: str, trace: str) -> None:
        self.build_btn.config(state="normal")
        self.progress["value"] = 0
        self.status_var.set("Не получилось построить")
        print(trace, file=sys.stderr)
        messagebox.showerror(
            "Ошибка",
            f"{message}\n\nПодсказка: попробуйте другой тип постройки, "
            f"меньшую ширину или выключите «Убирать фон».",
        )

    # ---------- сохранение ----------
    def _need_result(self) -> BuildResult | None:
        if self.result is None:
            messagebox.showinfo("Пока нечего сохранять", "Сначала постройте схематику.")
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
        save_png(render_isometric(result.model, max_size=1600), path)
        try:
            save_png(
                render_sheet(result.model, self.photo_path, max_size=1200,
                             title=self._base_name()),
                str(Path(path).with_name(Path(path).stem + "_sheet.png")),
            )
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
        save_png(render_isometric(result.model, max_size=1600), out / f"{name}_preview.png")
        save_png(
            render_sheet(result.model, self.photo_path, max_size=1200, title=name),
            out / f"{name}_sheet.png",
        )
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
    root.geometry("1280x820")
    root.minsize(1060, 680)
    root.configure(bg=BG)
    ScematicApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
