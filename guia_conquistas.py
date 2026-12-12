import ctypes
import logging
import json
import math
import os
import queue
import re
import threading
import time
import tkinter as tk
from ctypes import wintypes
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk
from typing import Any, Callable, Iterator
import winreg
import win32_overlay


_OVERLAY_DEBUG_ENV = "TRUECONQUEST_OVERLAY_DEBUG"


def _configure_overlay_debug_logging() -> Path | None:
    """Ativa log de diagnostico apenas quando solicitado por variavel de ambiente."""
    if os.environ.get(_OVERLAY_DEBUG_ENV) != "1":
        return None

    log_dir = Path(os.environ.get("LOCALAPPDATA", Path(__file__).resolve().parent))
    if "LOCALAPPDATA" in os.environ:
        log_dir /= "TrueConquest"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "overlay_debug.log"
        root_logger = logging.getLogger()
        for handler in root_logger.handlers:
            if isinstance(handler, logging.FileHandler) and Path(handler.baseFilename) == log_path:
                return log_path
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s"
        ))
        root_logger.addHandler(file_handler)
        root_logger.setLevel(min(root_logger.level or logging.INFO, logging.INFO))
        logging.getLogger("trueconquest.win32_overlay").setLevel(logging.INFO)
        logging.getLogger(__name__).info("Overlay debug log: %s", log_path)
        return log_path
    except OSError:
        logging.getLogger(__name__).exception("Nao foi possivel criar overlay_debug.log")
        return None

import keyboard
import mss
import requests
from google import genai
from PIL import Image, ImageDraw, ImageOps, ImageTk, UnidentifiedImageError


APP_ICON_PATH = Path(__file__).resolve().parent / "assets" / "trueconquest.ico"
STEAM_API_URL = "https://api.steampowered.com"
MAX_CONQUISTAS_PARA_IA = 60
MAIN_MIN_WIDTH = 1000
MAIN_MIN_HEIGHT = 740
OVERLAY_TOGGLE_HOTKEY = "f8"
CONFIG_MAGIC = b"TRUECONQUEST1\0"
STEAM_THEME = {
    "window": "#171a21",
    "header": "#101820",
    "panel": "#1b2838",
    "card": "#202d3d",
    "card_hover": "#25364a",
    "field": "#0f1923",
    "border": "#2b3a4b",
    "text": "#c7d5e0",
    "muted": "#8f98a0",
    "accent": "#66c0f4",
    "accent_dark": "#2a475e",
    "accent_hover": "#3b6481",
    "success": "#a4d007",
    "warning": "#f5c46b",
}
OVERLAY_THEME = {
    "background": "#172126",
    "header": "#202c32",
    "card": "#223137",
    "border": "#3a4b51",
    "text": "#e6ecee",
    "muted": "#aab6ba",
    "accent": "#8bd1dd",
}


def _set_window_icon(window: tk.Misc) -> None:
    window.iconbitmap(str(APP_ICON_PATH))


def _set_taskbar_app_window(window: tk.Tk) -> None:
    hwnd = int(window.wm_frame(), 0)
    user32 = ctypes.windll.user32
    get_window_long = user32.GetWindowLongW
    get_window_long.argtypes = (wintypes.HWND, ctypes.c_int)
    get_window_long.restype = ctypes.c_long
    set_window_long = user32.SetWindowLongW
    set_window_long.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_long)
    set_window_long.restype = ctypes.c_long
    set_window_pos = user32.SetWindowPos
    set_window_pos.argtypes = (
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    )
    set_window_pos.restype = wintypes.BOOL

    exstyle_index = -20
    app_window_style = 0x00040000
    tool_window_style = 0x00000080
    extended_style = get_window_long(hwnd, exstyle_index)
    updated_style = (extended_style | app_window_style) & ~tool_window_style
    if updated_style != extended_style:
        ctypes.set_last_error(0)
        previous_style = set_window_long(hwnd, exstyle_index, updated_style)
        if previous_style == 0 and ctypes.get_last_error():
            raise ctypes.WinError(ctypes.get_last_error())
        if not set_window_pos(hwnd, None, 0, 0, 0, 0, 0x0027):
            raise ctypes.WinError(ctypes.get_last_error())


def _download_images(urls: list[str]) -> Iterator[tuple[int, bytes | None]]:
    jobs: queue.Queue[tuple[int, str]] = queue.Queue()
    completed: queue.Queue[tuple[int, bytes | None, Exception | None]] = queue.Queue()
    for index, url in enumerate(urls):
        jobs.put((index, url))

    def download() -> None:
        while True:
            try:
                index, url = jobs.get_nowait()
            except queue.Empty:
                return
            try:
                completed.put((index, _download_image(url), None))
            except Exception as error:
                completed.put((index, None, error))

    workers = [
        threading.Thread(target=download, daemon=True)
        for _ in range(min(8, len(urls)))
    ]
    for worker in workers:
        worker.start()
    for _ in urls:
        index, image_bytes, error = completed.get()
        if error is not None:
            raise error
        yield index, image_bytes
    for worker in workers:
        worker.join()


def _mix_color(first: str, second: str, amount: float) -> str:
    amount = max(0.0, min(1.0, amount))
    first_rgb = tuple(int(first[index : index + 2], 16) for index in (1, 3, 5))
    second_rgb = tuple(int(second[index : index + 2], 16) for index in (1, 3, 5))
    channels = (
        round(start + (end - start) * amount)
        for start, end in zip(first_rgb, second_rgb)
    )
    return "#" + "".join(f"{channel:02x}" for channel in channels)


def _progress_gradient_colors(
    value: float,
    muted_color: str,
    strong_color: str,
) -> tuple[str, str]:
    progress = max(0.0, min(1.0, value / 100))
    intensity = 0.2 + 0.8 * progress
    return (
        _mix_color(muted_color, strong_color, intensity * 0.68),
        _mix_color(muted_color, strong_color, min(1.0, intensity + 0.18)),
    )


def _rounded_style_image(
    master: tk.Misc,
    fill: str,
    size: tuple[int, int],
    radius: int,
    outline: str | None = None,
    background: str | None = None,
) -> ImageTk.PhotoImage:
    scale = 3
    image = Image.new(
        "RGBA",
        (size[0] * scale, size[1] * scale),
        background or (0, 0, 0, 0),
    )
    options: dict[str, Any] = {"fill": fill}
    if outline is not None:
        options["outline"] = outline
        options["width"] = 2 * scale
    ImageDraw.Draw(image).rounded_rectangle(
        (0, 0, size[0] * scale - 1, size[1] * scale - 1),
        radius=radius * scale,
        **options,
    )
    return ImageTk.PhotoImage(
        image.resize(size, Image.Resampling.LANCZOS),
        master=master,
    )


class RoundedPanel(tk.Frame):
    def __init__(
        self,
        master: tk.Misc,
        *,
        fill: str,
        background: str,
        style: str,
        padding: int = 16,
        radius: int = 18,
        content_background: str | None = None,
    ) -> None:
        super().__init__(
            master,
            background=background,
            borderwidth=0,
            highlightthickness=0,
        )
        self._fill = fill
        self._radius = radius
        self._rendered_size: tuple[int, int] | None = None
        self._background_photo: ImageTk.PhotoImage | None = None
        self._render_job: str | None = None
        self._pending_size: tuple[int, int] | None = None
        self._canvas = tk.Canvas(
            self,
            background=background,
            borderwidth=0,
            highlightthickness=0,
            takefocus=0,
            width=1,
            height=1,
        )
        self._canvas.grid(row=0, column=0, sticky="nsew")
        self._background_id = self._canvas.create_image(0, 0, anchor="nw")
        content_padding = max(0, padding - 8)
        if content_background is None:
            self.content = ttk.Frame(
                self,
                style=style,
                padding=content_padding,
            )
        else:
            self.content = tk.Frame(
                self,
                background=content_background,
                borderwidth=0,
                highlightthickness=0,
                padx=content_padding,
                pady=content_padding,
            )
        self.content.grid(
            row=0,
            column=0,
            sticky="nsew",
            padx=8,
            pady=8,
        )
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self._canvas.bind("<Configure>", self._on_configure, add="+")
        self.bind("<Destroy>", self._cancel_background_render, add="+")

    def _on_configure(self, event: tk.Event) -> None:
        self._pending_size = (event.width, event.height)
        if self._render_job is None:
            self._render_job = self.after(16, self._render_pending_background)

    def _render_pending_background(self) -> None:
        self._render_job = None
        size = self._pending_size
        self._pending_size = None
        if size is not None:
            self._render_background(*size)

    def _cancel_background_render(self, event: tk.Event) -> None:
        if event.widget is not self:
            return
        if self._render_job is not None:
            self.after_cancel(self._render_job)
            self._render_job = None
        self._pending_size = None

    def _render_background(self, width: int, height: int) -> None:
        if width < 2 or height < 2 or (width, height) == self._rendered_size:
            return
        image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        ImageDraw.Draw(image).rounded_rectangle(
            (0, 0, width - 1, height - 1),
            radius=self._radius,
            fill=self._fill,
        )
        photo = ImageTk.PhotoImage(image, master=self._canvas)
        self._canvas.itemconfigure(self._background_id, image=photo)
        self._background_photo = photo
        self._rendered_size = (width, height)

    def set_fill(self, fill: str) -> None:
        if self._fill == fill:
            return
        self._fill = fill
        self._rendered_size = None
        if self._render_job is not None:
            self.after_cancel(self._render_job)
            self._render_job = None
        self._pending_size = None
        self._render_background(self._canvas.winfo_width(), self._canvas.winfo_height())


class RoundedBadge(tk.Canvas):
    def __init__(
        self,
        master: tk.Misc,
        text: str,
        *,
        fill: str,
        foreground: str,
        background: str,
        width: int = 104,
        height: int = 27,
    ) -> None:
        super().__init__(
            master,
            width=width,
            height=height,
            background=background,
            borderwidth=0,
            highlightthickness=0,
            takefocus=0,
        )
        self._background_photo = _rounded_style_image(
            self,
            fill,
            (width, height),
            height // 2,
            background=background,
        )
        self.create_image(0, 0, image=self._background_photo, anchor="nw")
        self._text_id = self.create_text(
            width // 2,
            height // 2,
            text=text,
            fill=foreground,
            font=("Segoe UI", 8, "bold"),
        )

    def set_text(self, text: str, foreground: str) -> None:
        self.itemconfigure(self._text_id, text=text, fill=foreground)

    def set_fill(self, fill: str, background: str, foreground: str) -> None:
        width = int(self.cget("width"))
        height = int(self.cget("height"))
        self._background_photo = _rounded_style_image(
            self,
            fill,
            (width, height),
            height // 2,
            background=background,
        )
        self.itemconfigure(self.find_all()[0], image=self._background_photo)
        self.configure(background=background)
        self.itemconfigure(self._text_id, fill=foreground)


class RoundedCheckbutton(tk.Frame):
    def __init__(
        self,
        master: tk.Misc,
        *,
        text: str,
        variable: tk.BooleanVar,
        command: Callable[[], None],
        background: str,
        foreground: str,
        accent: str,
    ) -> None:
        super().__init__(
            master,
            background=background,
            borderwidth=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self._variable = variable
        self._command = command
        self._background = background
        self._foreground = foreground
        self._accent = accent
        self._indicator = tk.Label(
            self,
            background=background,
            borderwidth=0,
            cursor="hand2",
        )
        self._indicator.pack(side="left", padx=(0, 7))
        self._label = tk.Label(
            self,
            text=text,
            background=background,
            foreground=foreground,
            font=("Segoe UI", 9),
            cursor="hand2",
        )
        self._label.pack(side="left")
        for widget in (self, self._indicator, self._label):
            widget.bind("<Button-1>", self._toggle, add="+")
        self._update_indicator()

    def _toggle(self, _event: tk.Event) -> None:
        self._variable.set(not self._variable.get())
        self._update_indicator()
        self._command()

    def _update_indicator(self) -> None:
        scale = 3
        size = 18
        image = Image.new("RGBA", (size * scale, size * scale), self._background)
        draw = ImageDraw.Draw(image)
        if self._variable.get():
            draw.rounded_rectangle(
                (1, 1, size * scale - 2, size * scale - 2),
                radius=5 * scale,
                fill=self._accent,
            )
            draw.line(
                (
                    (4 * scale, 9 * scale),
                    (7 * scale, 12 * scale),
                    (14 * scale, 5 * scale),
                ),
                fill=self._background,
                width=2 * scale,
                joint="curve",
            )
        else:
            draw.rounded_rectangle(
                (1, 1, size * scale - 2, size * scale - 2),
                radius=5 * scale,
                fill=self._background,
                outline=self._muted_color(),
                width=2 * scale,
            )
        photo = ImageTk.PhotoImage(
            image.resize((size, size), Image.Resampling.LANCZOS),
            master=self,
        )
        self._indicator.configure(image=photo)
        self._indicator.image = photo

    def _muted_color(self) -> str:
        return _mix_color(self._background, self._foreground, 0.55)


class RoundedList(tk.Frame):
    def __init__(
        self,
        master: tk.Misc,
        *,
        background: str,
        card_color: str,
        selected_color: str,
        text_color: str,
        muted_color: str,
        accent_color: str,
        success_color: str,
        warning_color: str,
        kind: str,
        canvas_height: int | None = None,
    ) -> None:
        super().__init__(
            master,
            background=background,
            borderwidth=0,
            highlightthickness=0,
        )
        self._background = background
        self._card_color = card_color
        self._selected_color = selected_color
        self._text_color = text_color
        self._muted_color = muted_color
        self._accent_color = accent_color
        self._success_color = success_color
        self._warning_color = warning_color
        self._kind = kind
        self._items: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._selection: str | None = None
        self._bindings: dict[str, list[Callable[[tk.Event], None]]] = {}
        self._tags: dict[str, dict[str, Any]] = {}
        self._yscrollcommand: Callable[[float, float], None] | None = None
        canvas_options = {"height": canvas_height} if canvas_height is not None else {}
        self._canvas = tk.Canvas(
            self,
            background=background,
            borderwidth=0,
            highlightthickness=0,
            takefocus=0,
            **canvas_options,
        )
        self._canvas.pack(side="left", fill="both", expand=True)
        self._rows_frame = tk.Frame(
            self._canvas,
            background=background,
            borderwidth=0,
            highlightthickness=0,
        )
        self._window_id = self._canvas.create_window(
            0,
            0,
            anchor="nw",
            window=self._rows_frame,
        )
        self._canvas.configure(
            yscrollcommand=lambda first, last: self._on_canvas_scroll(first, last)
        )
        scrollbar_options = (
            {"height": canvas_height} if canvas_height is not None else {}
        )
        self._scrollbar = tk.Canvas(
            self,
            width=12,
            background=background,
            borderwidth=0,
            highlightthickness=0,
            takefocus=0,
            cursor="hand2",
            **scrollbar_options,
        )
        self._scrollbar.pack(side="right", fill="y", padx=(5, 0))
        self._scrollbar_thumb_id: int | None = None
        self._scrollbar.bind("<ButtonPress-1>", self._start_scrollbar_drag)
        self._scrollbar.bind("<B1-Motion>", self._drag_scrollbar)
        self._canvas.bind("<Configure>", self._on_canvas_configure, add="+")
        self._rows_frame.bind("<Configure>", self._on_rows_configure, add="+")
        self.bind("<MouseWheel>", self._on_mousewheel, add="+")
        self._canvas.bind("<MouseWheel>", self._on_mousewheel, add="+")
        self._rows_frame.bind("<MouseWheel>", self._on_mousewheel, add="+")
        self._scrollbar_drag_y: int | None = None

    def _on_canvas_scroll(self, first: str, last: str) -> None:
        self._draw_scrollbar()
        if self._yscrollcommand is not None:
            self._yscrollcommand(float(first), float(last))

    def _on_canvas_configure(self, event: tk.Event) -> None:
        self._canvas.itemconfigure(self._window_id, width=event.width)
        self._draw_scrollbar()

    def _on_rows_configure(self, _event: tk.Event) -> None:
        self._canvas.configure(scrollregion=self._canvas.bbox("all"))
        self._draw_scrollbar()

    def _draw_scrollbar(self) -> None:
        height = self._scrollbar.winfo_height()
        width = self._scrollbar.winfo_width()
        if height < 8 or width < 4:
            return
        self._scrollbar.delete("all")
        self._scrollbar.create_line(
            width // 2,
            5,
            width // 2,
            height - 5,
            fill=self._card_color,
            width=4,
            capstyle=tk.ROUND,
        )
        total_height = max(1, self._rows_frame.winfo_reqheight())
        visible_height = max(1, self._canvas.winfo_height())
        if total_height <= visible_height:
            self._scrollbar_thumb_id = None
            return
        first, _last = self._canvas.yview()
        thumb_height = max(28, round(height * visible_height / total_height))
        thumb_top = round(first * height)
        thumb_bottom = min(height - 2, thumb_top + thumb_height)
        self._scrollbar_thumb_id = self._scrollbar.create_line(
            width // 2,
            thumb_top + 2,
            width // 2,
            thumb_bottom - 2,
            fill=self._accent_color,
            width=6,
            capstyle=tk.ROUND,
        )

    def _start_scrollbar_drag(self, event: tk.Event) -> None:
        self._scrollbar_drag_y = event.y
        self._scrollbar_to(event.y)

    def _drag_scrollbar(self, event: tk.Event) -> None:
        if self._scrollbar_drag_y is None:
            return
        self._scrollbar_drag_y = event.y
        self._scrollbar_to(event.y)

    def _scrollbar_to(self, y: int) -> None:
        height = max(1, self._scrollbar.winfo_height())
        self._canvas.yview_moveto(max(0.0, min(1.0, y / height)))
        self._draw_scrollbar()

    def _on_mousewheel(self, event: tk.Event) -> str:
        self._canvas.yview_scroll(-int(event.delta / 120), "units")
        self._draw_scrollbar()
        return "break"

    def yview(self, *args: Any) -> tuple[float, float] | None:
        if args:
            self._canvas.yview(*args)
            self._draw_scrollbar()
            return None
        return self._canvas.yview()

    def configure(self, cnf: Any = None, **kwargs: Any) -> Any:
        callback = kwargs.pop("yscrollcommand", None)
        if callback is not None:
            self._yscrollcommand = callback
        return super().configure(cnf, **kwargs)

    config = configure

    def bind(self, sequence: str | None = None, func: Callable[..., Any] | None = None, add: str | None = None) -> Any:
        if sequence == "<<TreeviewSelect>>" and func is not None:
            self._bindings.setdefault(sequence, []).append(func)
            return None
        return super().bind(sequence, func, add)

    def heading(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def column(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def tag_configure(self, tag: str, **kwargs: Any) -> None:
        self._tags[tag] = kwargs

    def get_children(self, _item: str = "") -> tuple[str, ...]:
        return tuple(self._order)

    def exists(self, iid: str) -> bool:
        return iid in self._items

    def selection(self) -> tuple[str, ...]:
        return (self._selection,) if self._selection is not None else ()

    def selection_set(self, iid: str) -> None:
        if iid in self._items:
            self._selection = iid
            self._update_row_styles()

    def see(self, iid: str) -> None:
        if iid not in self._order:
            return
        row = self._items[iid]["row"]
        row_top = row.winfo_y()
        row_bottom = row_top + row.winfo_height()
        visible_top = self._canvas.canvasy(0)
        visible_bottom = visible_top + self._canvas.winfo_height()
        if row_top < visible_top:
            self._canvas.yview_moveto(row_top / max(1, self._rows_frame.winfo_height()))
        elif row_bottom > visible_bottom:
            self._canvas.yview_moveto(
                max(
                    0.0,
                    (row_bottom - self._canvas.winfo_height())
                    / max(1, self._rows_frame.winfo_height()),
                )
            )
        self._draw_scrollbar()

    def delete(self, *items: str) -> None:
        targets = list(self._order) if items == ("",) else list(items)
        for iid in targets:
            item = self._items.pop(iid, None)
            if item is None:
                continue
            item["row"].destroy()
            self._order.remove(iid)
            if self._selection == iid:
                self._selection = None
        self._on_rows_configure(None)

    def insert(
        self,
        _parent: str,
        index: str | int,
        iid: str | None = None,
        **options: Any,
    ) -> str:
        item_id = iid or f"item-{len(self._items)}"
        if item_id in self._items:
            self.delete(item_id)
        item: dict[str, Any] = {
            "text": options.get("text", ""),
            "values": tuple(options.get("values", ())),
            "tags": tuple(options.get("tags", ())),
            "image": options.get("image"),
            "options": dict(options),
            "row": None,
            "badge": None,
        }
        position = len(self._order) if index == "end" else int(index)
        self._order.insert(max(0, min(position, len(self._order))), item_id)
        self._items[item_id] = item
        self._render_row(item_id)
        return item_id

    def item(self, iid: str, option: str | None = None, **kwargs: Any) -> Any:
        item = self._items[iid]
        if kwargs:
            item.update(kwargs)
            item["options"].update(kwargs)
            self._render_row(iid)
        if option:
            return item.get(option)
        return dict(item)

    def _render_row(self, iid: str) -> None:
        item = self._items[iid]
        old_row = item["row"]
        if old_row is not None:
            old_row.destroy()
        row_fill = self._selected_color if iid == self._selection else self._card_color
        row = RoundedPanel(
            self._rows_frame,
            fill=row_fill,
            background=self._background,
            style="PanelContent.TFrame",
            padding=10,
            radius=12,
            content_background=row_fill,
        )
        row.pack(fill="x", padx=(2, 6), pady=4)
        row.content.columnconfigure(1, weight=1)
        image = item.get("image")
        image_label = tk.Label(
            row.content,
            text="" if image is not None else ("S" if self._kind == "achievement" else "TC"),
            image=image if image is not None else "",
            bg=row_fill,
            fg=self._accent_color,
            font=("Segoe UI", 9, "bold"),
            width=(0 if image is not None else (6 if self._kind == "achievement" else 5)),
            height=(0 if image is not None else 3),
        )
        image_label.grid(row=0, column=0, rowspan=2, padx=(2, 10), sticky="w")
        text_label = tk.Label(
            row.content,
            text=item["text"],
            bg=row_fill,
            fg=self._text_color,
            anchor="w",
            justify="left",
            wraplength=500,
            font=("Segoe UI", 9, "bold"),
        )
        text_label.grid(row=0, column=1, sticky="ew")
        values = item["values"]
        secondary = " · ".join(str(value) for value in values if str(value))
        detail_label = tk.Label(
            row.content,
            text=secondary,
            bg=row_fill,
            fg=self._muted_color,
            anchor="w",
            font=("Segoe UI", 8),
        )
        badge = None
        if self._kind == "achievement" and values:
            status = str(values[0])
            status_color = (
                self._success_color
                if status == "Desbloqueada"
                else self._warning_color
            )
            detail_label.configure(text="")
            badge = RoundedBadge(
                row.content,
                status.upper(),
                fill=_mix_color(row_fill, status_color, 0.2),
                foreground=status_color,
                background=row_fill,
                width=110,
            )
            badge.grid(row=0, column=2, rowspan=2, padx=(10, 4), sticky="e")
        else:
            detail_label.grid(row=1, column=1, sticky="ew", pady=(3, 0))
        item["row"] = row
        item["badge"] = badge
        widgets = [row, row.content, image_label, text_label, detail_label]
        if badge is not None:
            widgets.append(badge)
        for widget in widgets:
            widget.bind("<Button-1>", lambda _event, selected=iid: self._select(selected), add="+")
            widget.bind("<MouseWheel>", self._on_mousewheel, add="+")
            widget.bind("<Enter>", lambda _event, selected=iid: self._set_hover(selected, True), add="+")
            widget.bind("<Leave>", lambda event, selected=iid: self._leave_row(selected, event), add="+")
        if old_row is not None:
            self._repack_rows()

    def _repack_rows(self) -> None:
        for item in self._items.values():
            item["row"].pack_forget()
        for iid in self._order:
            self._items[iid]["row"].pack(fill="x", padx=(2, 6), pady=4)
        self._rows_frame.update_idletasks()
        self._on_rows_configure(None)

    def _select(self, iid: str) -> None:
        self._selection = iid
        self._update_row_styles()
        event = tk.Event()
        event.widget = self
        for callback in self._bindings.get("<<TreeviewSelect>>", []):
            callback(event)

    def _set_hover(self, iid: str, entering: bool) -> None:
        if iid not in self._items or iid == self._selection:
            return
        fill = self._selected_color if entering else self._card_color
        self._set_row_fill(self._items[iid], fill)

    def _leave_row(self, iid: str, event: tk.Event) -> None:
        item = self._items.get(iid)
        if item is None:
            return
        row = item["row"]
        left, top = row.winfo_rootx(), row.winfo_rooty()
        right, bottom = left + row.winfo_width(), top + row.winfo_height()
        if left <= event.x_root < right and top <= event.y_root < bottom:
            return
        self._set_hover(iid, False)

    def _update_row_styles(self) -> None:
        for iid, item in self._items.items():
            fill = self._selected_color if iid == self._selection else self._card_color
            self._set_row_fill(item, fill)

    def _set_row_fill(self, item: dict[str, Any], fill: str) -> None:
        row = item["row"]
        row.set_fill(fill)
        row.content.configure(background=fill)
        for child in row.content.winfo_children():
            if isinstance(child, tk.Label):
                child.configure(background=fill)
            elif isinstance(child, RoundedBadge):
                status = str(item["values"][0])
                status_color = (
                    self._success_color
                    if status == "Desbloqueada"
                    else self._warning_color
                )
                child.set_fill(
                    _mix_color(fill, status_color, 0.2),
                    fill,
                    status_color,
                )

    def _on_scrollbar_configure(self, _event: tk.Event) -> None:
        self._draw_scrollbar()


class GradientProgressbar(tk.Canvas):
    def __init__(
        self,
        master: tk.Misc,
        *,
        background: str,
        track_color: str,
        muted_color: str,
        strong_color: str,
        height: int = 12,
    ) -> None:
        super().__init__(
            master,
            background=background,
            borderwidth=0,
            highlightthickness=0,
            width=1,
            height=height,
            takefocus=0,
        )
        self._track_color = track_color
        self._muted_color = muted_color
        self._strong_color = strong_color
        self._value = 0.0
        self._photo: ImageTk.PhotoImage | None = None
        self._image_id = self.create_image(0, 0, anchor="nw")
        self._rendered_size: tuple[int, int, float] | None = None
        self.bind("<Configure>", self._on_configure, add="+")

    def set(self, value: float) -> None:
        progress = float(value)
        if not math.isfinite(progress):
            raise ValueError("O progresso deve ser um número finito.")
        self._value = max(0.0, min(100.0, progress))
        self._draw()

    def _on_configure(self, event: tk.Event) -> None:
        self._draw(event.width, event.height)

    def _draw(self, width: int | None = None, height: int | None = None) -> None:
        width = width or self.winfo_width()
        height = height or self.winfo_height()
        size = (width, height, self._value)
        if width < 2 or height < 2 or size == self._rendered_size:
            return
        scale = 2
        inset = scale
        image_width, image_height = width * scale, height * scale
        image = Image.new(
            "RGBA",
            (image_width, image_height),
            self.cget("background"),
        )
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle(
            (inset, inset, image_width - inset - 1, image_height - inset - 1),
            radius=max(1, (image_height - inset * 2) // 2),
            fill=self._track_color,
        )

        available_width = max(0, width - 2)
        fill_width = round(available_width * self._value / 100)
        if fill_width:
            pixel_width = fill_width * scale
            fill_height = (height - 2) * scale
            start_color, end_color = _progress_gradient_colors(
                self._value,
                self._muted_color,
                self._strong_color,
            )
            gradient = Image.new("RGB", (pixel_width, 1))
            gradient.putdata(
                [
                    tuple(
                        int(color[index : index + 2], 16)
                        for index in (1, 3, 5)
                    )
                    for color in (
                        _mix_color(
                            start_color,
                            end_color,
                            pixel / max(1, pixel_width - 1),
                        )
                        for pixel in range(pixel_width)
                    )
                ]
            )
            gradient = gradient.resize(
                (pixel_width, fill_height),
                Image.Resampling.NEAREST,
            )
            mask = Image.new("L", (pixel_width, fill_height), 0)
            ImageDraw.Draw(mask).rounded_rectangle(
                (0, 0, pixel_width - 1, fill_height - 1),
                radius=min(fill_height // 2, pixel_width // 2),
                fill=255,
            )
            image.paste(gradient, (inset, inset), mask)

        photo = ImageTk.PhotoImage(
            image.resize((width, height), Image.Resampling.LANCZOS),
            master=self,
        )
        self.itemconfigure(self._image_id, image=photo)
        self._photo = photo
        self._rendered_size = size


@dataclass(frozen=True)
class Config:
    steam_api_key: str
    steam_id: str
    gemini_api_key: str
    gemini_model: str = "gemini-2.5-flash"
    atalho: str = "f9"
    overlay_x: int = 40
    overlay_y: int = 40
    overlay_width: int = 400
    overlay_height: int = 460
    overlay_opacity: int = 90

    @classmethod
    def create(
        cls,
        steam_api_key: str,
        steam_id: str,
        gemini_api_key: str,
        gemini_model: str,
        atalho: str,
        overlay_x: int = 40,
        overlay_y: int = 40,
        overlay_width: int = 400,
        overlay_height: int = 460,
        overlay_opacity: int = 90,
    ) -> "Config":
        steam_api_key = steam_api_key.strip()
        steam_id = steam_id.strip()
        gemini_api_key = gemini_api_key.strip()
        if not steam_api_key:
            raise ValueError("Informe sua chave da Steam.")
        if not steam_id.isdigit() or len(steam_id) != 17:
            raise ValueError("O SteamID64 deve conter exatamente 17 dígitos.")
        if not gemini_api_key:
            raise ValueError("Informe sua chave da API Gemini.")
        if not atalho.strip():
            raise ValueError("Informe uma tecla de atalho.")
        if type(overlay_x) is not int or type(overlay_y) is not int:
            raise ValueError("A posição do overlay deve usar coordenadas inteiras.")
        if (
            type(overlay_width) is not int
            or type(overlay_height) is not int
            or overlay_width < 360
            or overlay_height < 340
        ):
            raise ValueError("O tamanho do overlay deve ser de pelo menos 360 x 340.")
        if type(overlay_opacity) is not int or not 40 <= overlay_opacity <= 100:
            raise ValueError("A transparência do overlay deve estar entre 40% e 100%.")
        return cls(
            steam_api_key=steam_api_key,
            steam_id=steam_id,
            gemini_api_key=gemini_api_key,
            gemini_model=gemini_model.strip() or "gemini-2.5-flash",
            atalho=atalho.strip().lower(),
            overlay_x=overlay_x,
            overlay_y=overlay_y,
            overlay_width=overlay_width,
            overlay_height=overlay_height,
            overlay_opacity=overlay_opacity,
        )


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _dpapi_transform(data: bytes, protect: bool) -> bytes:
    if not _is_windows():
        raise OSError("O armazenamento criptografado requer Windows.")

    crypt32 = ctypes.WinDLL("Crypt32.dll", use_last_error=True)
    kernel32 = ctypes.WinDLL("Kernel32.dll", use_last_error=True)
    input_buffer = ctypes.create_string_buffer(data)
    input_blob = _DataBlob(
        len(data),
        ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_ubyte)),
    )
    output_blob = _DataBlob()
    flags = 0x1

    if protect:
        transform = crypt32.CryptProtectData
        transform.argtypes = [
            ctypes.POINTER(_DataBlob),
            wintypes.LPCWSTR,
            ctypes.POINTER(_DataBlob),
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        succeeded = transform(
            ctypes.byref(input_blob),
            "TrueConquest settings",
            None,
            None,
            None,
            flags,
            ctypes.byref(output_blob),
        )
    else:
        transform = crypt32.CryptUnprotectData
        transform.argtypes = [
            ctypes.POINTER(_DataBlob),
            ctypes.POINTER(wintypes.LPWSTR),
            ctypes.POINTER(_DataBlob),
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        succeeded = transform(
            ctypes.byref(input_blob),
            None,
            None,
            None,
            None,
            flags,
            ctypes.byref(output_blob),
        )

    transform.restype = wintypes.BOOL
    if not succeeded:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel32.LocalFree.argtypes = [ctypes.POINTER(ctypes.c_ubyte)]
        kernel32.LocalFree.restype = ctypes.POINTER(ctypes.c_ubyte)
        kernel32.LocalFree(output_blob.pbData)


def _is_windows() -> bool:
    return os.name == "nt"


def _config_path() -> Path:
    app_data = os.environ.get("LOCALAPPDATA")
    if not app_data:
        raise OSError("O Windows não informou a pasta de dados local do usuário.")
    return Path(app_data) / "TrueConquest" / "config.dat"


def salvar_config(config: Config) -> None:
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {
            "steam_api_key": config.steam_api_key,
            "steam_id": config.steam_id,
            "gemini_api_key": config.gemini_api_key,
            "gemini_model": config.gemini_model,
            "atalho": config.atalho,
            "overlay_x": config.overlay_x,
            "overlay_y": config.overlay_y,
            "overlay_width": config.overlay_width,
            "overlay_height": config.overlay_height,
            "overlay_opacity": config.overlay_opacity,
        }
    ).encode("utf-8")
    encrypted = CONFIG_MAGIC + _dpapi_transform(payload, protect=True)
    temporary_path = path.with_suffix(".tmp")
    temporary_path.write_bytes(encrypted)
    os.replace(temporary_path, path)


def carregar_config() -> Config:
    stored = _config_path().read_bytes()
    if not stored.startswith(CONFIG_MAGIC):
        raise ValueError("O arquivo local de configuração não é reconhecido.")
    payload = _dpapi_transform(stored[len(CONFIG_MAGIC) :], protect=False)
    values = json.loads(payload.decode("utf-8"))
    if not isinstance(values, dict):
        raise ValueError("O arquivo local de configuração está inválido.")
    overlay_width = values.get("overlay_width", 400)
    overlay_height = values.get("overlay_height", 460)
    overlay_opacity = values.get("overlay_opacity", 90)
    if (
        "overlay_opacity" not in values
        and (overlay_width, overlay_height) == (530, 520)
    ):
        overlay_width, overlay_height = 400, 460
    return Config.create(
        values.get("steam_api_key", ""),
        values.get("steam_id", ""),
        values.get("gemini_api_key", ""),
        values.get("gemini_model", ""),
        values.get("atalho", "f9"),
        values.get("overlay_x", 40),
        values.get("overlay_y", 40),
        overlay_width,
        overlay_height,
        overlay_opacity,
    )


def _steam_get_json(endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        response = requests.get(
            f"{STEAM_API_URL}/{endpoint}/",
            params=params,
            timeout=(5, 15),
        )
        response.raise_for_status()
    except requests.RequestException as error:
        status = getattr(getattr(error, "response", None), "status_code", None)
        detail = f"HTTP {status}" if status else type(error).__name__
        raise RuntimeError(f"Falha ao consultar a Steam ({endpoint}; {detail}).") from error

    try:
        data = response.json()
    except ValueError as error:
        raise RuntimeError(f"A Steam retornou uma resposta inválida ({endpoint}).") from error
    if not isinstance(data, dict):
        raise RuntimeError(f"A Steam retornou dados em formato inesperado ({endpoint}).")
    return data


def _read_vdf_value(contents: str, field: str) -> str | None:
    match = re.search(
        rf'"{re.escape(field)}"\s+"((?:[^"\\]|\\.)*)"',
        contents,
    )
    if match is None:
        return None
    return match.group(1).replace(r"\"", '"').replace("\\\\", "\\")


def _steam_library_roots() -> tuple[list[Path], list[str]]:
    warnings = []
    roots: list[Path] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            steam_path, _ = winreg.QueryValueEx(key, "SteamPath")
        roots.append(Path(steam_path))
    except OSError:
        warnings.append("Não foi possível localizar o Steam instalado no Registro do Windows.")

    discovered = list(roots)
    for steam_root in roots:
        library_file = steam_root / "steamapps" / "libraryfolders.vdf"
        try:
            contents = library_file.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            continue
        except OSError as error:
            warnings.append(f"Não foi possível ler {library_file}: {error}")
            continue
        for raw_path in re.findall(
            r'"path"\s+"((?:[^"\\]|\\.)*)"',
            contents,
        ):
            library_path = Path(raw_path.replace(r"\"", '"').replace("\\\\", "\\"))
            discovered.append(library_path)

    unique_roots = []
    seen = set()
    for root in discovered:
        normalized = os.path.normcase(os.path.abspath(root))
        if normalized not in seen:
            seen.add(normalized)
            unique_roots.append(root)
    return unique_roots, warnings


def _find_game_art(steam_roots: list[Path], app_id: int) -> str | None:
    filenames = (
        f"{app_id}_icon.jpg",
        f"{app_id}_header.jpg",
        f"{app_id}_library_600x900.jpg",
        f"{app_id}_library_600x900_2x.jpg",
    )
    for root in steam_roots:
        cache = root / "appcache" / "librarycache"
        for filename in filenames:
            path = cache / filename
            if path.is_file():
                return str(path)
    return None


def _installed_steam_games(steam_roots: list[Path]) -> list[dict[str, Any]]:
    games_by_id: dict[int, dict[str, Any]] = {}
    for root in steam_roots:
        for manifest in (root / "steamapps").glob("appmanifest_*.acf"):
            try:
                contents = manifest.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            app_id_match = re.search(r"appmanifest_(\d+)\.acf$", manifest.name)
            name = _read_vdf_value(contents, "name")
            if app_id_match is None or name is None:
                continue
            app_id = int(app_id_match.group(1))
            install_dir = _read_vdf_value(contents, "installdir")
            games_by_id[app_id] = {
                "appid": app_id,
                "name": name,
                "playtime_forever": 0,
                "installed": True,
                "install_dir": install_dir,
                "image_path": _find_game_art(steam_roots, app_id),
            }
    return list(games_by_id.values())


def buscar_biblioteca(config: Config) -> dict[str, Any]:
    steam_roots, warnings = _steam_library_roots()
    installed_games = _installed_steam_games(steam_roots)
    owned_games: list[dict[str, Any]] = []
    try:
        data = _steam_get_json(
            "IPlayerService/GetOwnedGames/v1",
            {
                "key": config.steam_api_key,
                "steamid": config.steam_id,
                "include_appinfo": 1,
                "include_played_free_games": 1,
            },
        )
        response = data.get("response", {})
        games = response.get("games") if isinstance(response, dict) else None
        if not isinstance(games, list):
            raise RuntimeError(
                "A Steam não retornou a biblioteca. Verifique o SteamID64 e se os "
                "detalhes de jogos do perfil estão públicos."
            )
        for game in games:
            if not isinstance(game, dict) or not isinstance(game.get("appid"), int):
                continue
            app_id = game["appid"]
            owned_games.append(
                {
                    "appid": app_id,
                    "name": game.get("name") or f"App {app_id}",
                    "playtime_forever": int(game.get("playtime_forever") or 0),
                    "icon_hash": game.get("img_icon_url"),
                    "installed": False,
                    "install_dir": None,
                    "image_path": _find_game_art(steam_roots, app_id),
                }
            )
    except RuntimeError as error:
        warnings.append(
            f"A biblioteca online da Steam não pôde ser carregada ({error}); "
            "foram mantidos os jogos instalados localmente."
        )

    merged = {game["appid"]: game for game in owned_games}
    for installed in installed_games:
        app_id = installed["appid"]
        if app_id in merged:
            merged[app_id].update(installed=True, image_path=installed["image_path"])
        else:
            installed["icon_hash"] = None
            installed["source"] = "Compartilhado (instalado)"
            merged[app_id] = installed
    for game in merged.values():
        if "source" not in game:
            game["source"] = "Instalado" if game["installed"] else "Biblioteca Steam"

    return {
        "games": sorted(merged.values(), key=lambda game: game["name"].casefold()),
        "warnings": warnings,
    }


def buscar_dados_jogo(
    config: Config,
    app_id: int,
    local_image_path: str | None = None,
    report_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    if report_progress is not None:
        report_progress("Steam: consultando o progresso de conquistas do perfil...")
    player_data = _steam_get_json(
        "ISteamUserStats/GetPlayerAchievements/v1",
        {
            "key": config.steam_api_key,
            "steamid": config.steam_id,
            "appid": app_id,
            "l": "brazilian",
        },
    )
    player_stats = player_data.get("playerstats", {})
    if not isinstance(player_stats, dict) or not player_stats.get("success"):
        api_error = (
            player_stats.get("error")
            if isinstance(player_stats, dict)
            else None
        )
        detail = f" Detalhe da Steam: {api_error}" if api_error else ""
        raise RuntimeError(
            "A Steam não disponibilizou as conquistas deste jogo. Ele pode não "
            "ter conquistas ou os detalhes de jogos/conquistas do perfil podem "
            f"estar privados.{detail}"
        )
    player_achievements = player_stats.get("achievements")
    if not isinstance(player_achievements, list):
        raise RuntimeError("A resposta da Steam não contém as conquistas do jogo.")

    if report_progress is not None:
        report_progress("Steam: carregando nomes, descrições e imagens das conquistas...")
    schema_data = _steam_get_json(
        "ISteamUserStats/GetSchemaForGame/v2",
        {
            "key": config.steam_api_key,
            "appid": app_id,
            "l": "brazilian",
        },
    )
    game_schema = schema_data.get("game", {})
    available_stats = (
        game_schema.get("availableGameStats", {})
        if isinstance(game_schema, dict)
        else {}
    )
    schema_achievements = (
        available_stats.get("achievements", [])
        if isinstance(available_stats, dict)
        else []
    )
    details = {
        achievement["name"]: achievement
        for achievement in schema_achievements
        if isinstance(achievement, dict) and isinstance(achievement.get("name"), str)
    }

    all_achievements = []
    for player_achievement in player_achievements:
        if not isinstance(player_achievement, dict):
            continue
        achievement_id = player_achievement.get("apiname")
        if not isinstance(achievement_id, str):
            continue
        details_for_achievement = details.get(achievement_id, {})
        unlocked = player_achievement.get("achieved") == 1
        all_achievements.append(
            {
                "id": achievement_id,
                "name": details_for_achievement.get("displayName") or achievement_id,
                "description": details_for_achievement.get("description")
                or "Conquista oculta ou sem descrição fornecida pela Steam.",
                "unlocked": unlocked,
                "icon_url": details_for_achievement.get("icon")
                if unlocked
                else details_for_achievement.get("icongray"),
            }
        )

    unlocked_count = sum(achievement["unlocked"] for achievement in all_achievements)
    total_count = len(all_achievements)
    completion = (unlocked_count / total_count * 100) if total_count else 0.0
    return {
        "name": player_stats.get("gameName") or f"App {app_id}",
        "achievements": all_achievements,
        "unlocked": unlocked_count,
        "total": total_count,
        "completion": completion,
        "image_path": local_image_path,
        "header_url": f"https://cdn.akamai.steamstatic.com/steam/apps/{app_id}/header.jpg",
    }


def _rank_ai_recommendations(
    response_text: str,
    achievements: list[dict[str, Any]],
    limit: int = 3,
) -> list[dict[str, Any]]:
    folded_response = response_text.casefold()
    ranked = []
    for index, achievement in enumerate(achievements):
        if achievement.get("unlocked"):
            continue
        name = str(achievement.get("name") or "").strip()
        position = folded_response.find(name.casefold()) if name else -1
        if position >= 0:
            ranked.append((position, index, achievement))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [achievement for _, _, achievement in ranked[:limit]]


def _filter_sort_games(
    games: list[dict[str, Any]],
    query: str,
    scope: str,
    sort_order: str,
    game_data_cache: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    query = query.casefold().strip()
    filtered = [
        game
        for game in games
        if (not query or query in game["name"].casefold())
        and (
            scope == "Todos"
            or (scope == "Instalados" and game["installed"])
            or (scope == "Não instalados" and not game["installed"])
            or (
                scope == "Família"
                and game["source"] == "Compartilhado (instalado)"
            )
        )
    ]

    if sort_order == "Nome Z–A":
        filtered.sort(key=lambda game: game["name"].casefold(), reverse=True)
    elif sort_order == "Maior conclusão":
        filtered.sort(
            key=lambda game: (
                game["appid"] not in game_data_cache,
                -game_data_cache.get(game["appid"], {}).get("completion", 0),
                game["name"].casefold(),
            )
        )
    elif sort_order == "Menor conclusão":
        filtered.sort(
            key=lambda game: (
                game["appid"] not in game_data_cache,
                game_data_cache.get(game["appid"], {}).get("completion", 0),
                game["name"].casefold(),
            )
        )
    elif sort_order == "Mais jogados":
        filtered.sort(
            key=lambda game: (-game["playtime_forever"], game["name"].casefold())
        )
    elif sort_order == "Menos jogados":
        filtered.sort(
            key=lambda game: (game["playtime_forever"], game["name"].casefold())
        )
    else:
        filtered.sort(key=lambda game: game["name"].casefold())
    return filtered


def _filter_sort_achievements(
    achievements: list[dict[str, Any]],
    query: str,
    status: str,
    sort_order: str,
) -> list[tuple[int, dict[str, Any]]]:
    query = query.casefold().strip()
    filtered = [
        (index, achievement)
        for index, achievement in enumerate(achievements)
        if (not query or query in achievement["name"].casefold())
        and (
            status == "Todas"
            or (status == "Pendentes" and not achievement["unlocked"])
            or (status == "Concluídas" and achievement["unlocked"])
        )
    ]

    if sort_order == "Nome A–Z":
        filtered.sort(key=lambda item: item[1]["name"].casefold())
    elif sort_order == "Nome Z–A":
        filtered.sort(key=lambda item: item[1]["name"].casefold(), reverse=True)
    elif sort_order == "Desbloqueadas primeiro":
        filtered.sort(key=lambda item: (not item[1]["unlocked"], item[1]["name"].casefold()))
    elif sort_order == "Pendentes primeiro":
        filtered.sort(key=lambda item: (item[1]["unlocked"], item[1]["name"].casefold()))
    return filtered


def _download_image(url: str) -> bytes | None:
    try:
        response = requests.get(url, timeout=(4, 8))
        response.raise_for_status()
        if len(response.content) > 5 * 1024 * 1024:
            return None
        with Image.open(BytesIO(response.content)) as image:
            image.verify()
        return response.content
    except (requests.RequestException, OSError, UnidentifiedImageError):
        return None


def _load_image_bytes(path: str | None, url: str) -> bytes | None:
    if path:
        try:
            data = Path(path).read_bytes()
            with Image.open(BytesIO(data)) as image:
                image.verify()
            return data
        except (OSError, UnidentifiedImageError):
            pass
    return _download_image(url)


def tirar_print() -> Image.Image:
    with mss.mss() as capturador:
        if len(capturador.monitors) < 2:
            raise RuntimeError("Não foi possível localizar o monitor principal.")
        monitor = capturador.monitors[1]
        screenshot = capturador.grab(monitor)
        image = Image.frombytes("RGB", screenshot.size, screenshot.bgra, "raw", "BGRX")
        image.thumbnail((1280, 720))
        return image


def consultar_ia(
    nome_jogo: str,
    conquistas: list[dict[str, Any]],
    imagem_tela: Image.Image,
    config: Config,
) -> str:
    candidates = conquistas[:MAX_CONQUISTAS_PARA_IA]
    achievement_text = "\n".join(
        f"- {item['name']} (ID: {item['id']}): {item['description']}"
        for item in candidates
    )
    prompt = f"""
Você é um guia de conquistas de videogame. Estou jogando "{nome_jogo}".
Analise a captura para identificar local, missão, itens, objetivo ou situação
atual do personagem.

Estas são algumas conquistas que ainda estão bloqueadas:
{achievement_text}

Escolha até 3 conquistas que pareçam mais próximas ou viáveis de concluir
com base no que aparece na captura e nas descrições. Liste em ordem, começando
pela mais próxima. Comece cada item pelo nome exato da conquista e explique
passos curtos e práticos para cada uma.
Não trate conquistas já desbloqueadas como pendentes. Se a imagem não der
informação suficiente para estimar o progresso, diga isso e não invente
detalhes do jogo.
"""
    try:
        with genai.Client(api_key=config.gemini_api_key) as client:
            response = client.models.generate_content(
                model=config.gemini_model,
                contents=[imagem_tela, prompt],
            )
    except Exception as error:
        message = str(error).replace(config.gemini_api_key, "[chave ocultada]")
        raise RuntimeError(f"Falha ao consultar a IA: {message}") from error
    if not response.text or not response.text.strip():
        raise RuntimeError("A IA retornou uma resposta vazia.")
    return response.text


class GuiaConquistasApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        _set_window_icon(self.root)
        self.root.title("TrueConquest — Guia de Conquistas")
        self.root.geometry("1120x760")
        self.root.minsize(MAIN_MIN_WIDTH, MAIN_MIN_HEIGHT)
        self.config: Config | None = None
        self.games: list[dict[str, Any]] = []
        self.games_by_id: dict[int, dict[str, Any]] = {}
        self.game_data_cache: dict[int, dict[str, Any]] = {}
        self.selected_app_id: int | None = None
        self.pending_app_id: int | None = None
        self.busy = False
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.settings_window: tk.Toplevel | None = None
        self.overlay_window: tk.Toplevel | None = None
        self.overlay_text: scrolledtext.ScrolledText | None = None
        self.overlay_border_canvas: tk.Canvas | None = None
        self.overlay_panel_window_id: int | None = None
        self.overlay_header: tk.Frame | None = None
        self.overlay_settings_frame: tk.Frame | None = None
        self.overlay_opacity_scale: tk.Scale | None = None
        self.overlay_opacity_label: tk.Label | None = None
        self.overlay_settings_visible = False
        self.overlay_drag_offset: tuple[int, int] | None = None
        self.overlay_resize_origin: tuple[int, int, int, int] | None = None
        self.overlay_resize_job: str | None = None
        self.overlay_resize_size: tuple[int, int] | None = None
        self.overlay_game_label: tk.Label | None = None
        self.overlay_progress: GradientProgressbar | None = None
        self.overlay_status_label: tk.Label | None = None
        self.overlay_rows_frame: tk.Frame | None = None
        self.overlay_section_label: tk.Label | None = None
        self.overlay_image_refs: list[ImageTk.PhotoImage] = []
        self.overlay_position_job: str | None = None
        self.overlay_animation_job: str | None = None
        self.overlay_animation_step = 0
        self.overlay_is_thinking = False
        self.overlay_game_id: int | None = None
        self.overlay_recommendations: list[dict[str, Any]] = []
        self.overlay_ai_text = ""
        self.overlay_hidden = False
        self.guiding_app_id: int | None = None
        self.hotkey_handle: Any = None
        self.overlay_toggle_hotkey_handle: Any = None
        self.overlay_hwnd: int | None = None
        self._last_foreground_hwnd: int | None = None
        self.library_loaded = False
        self.library_photo_refs: dict[int, ImageTk.PhotoImage] = {}
        self.current_game_data: dict[str, Any] | None = None
        self.game_art_photo: ImageTk.PhotoImage | None = None
        self.artwork_cache: dict[
            int,
            tuple[ImageTk.PhotoImage | None, list[ImageTk.PhotoImage | None]],
        ] = {}
        self.artwork_loading: set[int] = set()
        self.library_art_loading: set[int] = set()
        self.main_drag_offset: tuple[int, int] | None = None
        self.main_resize_origin: tuple[int, int, int, int] | None = None
        self.main_resize_job: str | None = None
        self.main_resize_size: tuple[int, int] | None = None

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after_idle(self._ensure_taskbar_button)
        self.root.after(100, self._poll_events)
        self._load_saved_settings()

    def _ensure_taskbar_button(self) -> None:
        try:
            _set_taskbar_app_window(self.root)
        except (OSError, tk.TclError, ValueError) as error:
            messagebox.showerror(
                "Barra de tarefas",
                f"Não foi possível exibir o TrueConquest na barra de tarefas:\n{error}",
                parent=self.root,
            )

    def _build_ui(self) -> None:
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        background = OVERLAY_THEME["background"]
        header_color = OVERLAY_THEME["header"]
        panel = OVERLAY_THEME["header"]
        card = OVERLAY_THEME["card"]
        foreground = OVERLAY_THEME["text"]
        muted = OVERLAY_THEME["muted"]
        accent = OVERLAY_THEME["accent"]
        self.root.configure(bg=background)
        self.root.overrideredirect(True)
        button_images = (
            _rounded_style_image(
                self.root,
                OVERLAY_THEME["card"],
                (160, 44),
                12,
                background=background,
            ),
            _rounded_style_image(
                self.root,
                OVERLAY_THEME["border"],
                (160, 44),
                12,
                background=background,
            ),
            _rounded_style_image(
                self.root,
                "#35484d",
                (160, 44),
                12,
                background=background,
            ),
            _rounded_style_image(
                self.root,
                OVERLAY_THEME["card"],
                (160, 44),
                12,
                outline=accent,
                background=background,
            ),
        )
        header_button_images = (
            _rounded_style_image(
                self.root,
                OVERLAY_THEME["card"],
                (44, 36),
                12,
                background=header_color,
            ),
            _rounded_style_image(
                self.root,
                OVERLAY_THEME["border"],
                (44, 36),
                12,
                background=header_color,
            ),
            _rounded_style_image(
                self.root,
                "#35484d",
                (44, 36),
                12,
                background=header_color,
            ),
            _rounded_style_image(
                self.root,
                OVERLAY_THEME["card"],
                (44, 36),
                12,
                outline=accent,
                background=header_color,
            ),
        )
        accent_button_images = (
            _rounded_style_image(
                self.root,
                accent,
                (180, 36),
                12,
                background=panel,
            ),
            _rounded_style_image(
                self.root,
                "#8dd4ff",
                (180, 36),
                12,
                background=panel,
            ),
            _rounded_style_image(
                self.root,
                "#3b99cf",
                (180, 36),
                12,
                background=panel,
            ),
            _rounded_style_image(
                self.root,
                accent,
                (180, 36),
                12,
                outline="#d9f1ff",
                background=panel,
            ),
        )
        filter_images = (
            _rounded_style_image(
                self.root,
                card,
                (160, 44),
                12,
                background=panel,
            ),
            _rounded_style_image(
                self.root,
                OVERLAY_THEME["border"],
                (160, 44),
                12,
                background=panel,
            ),
            _rounded_style_image(
                self.root,
                "#35484d",
                (160, 44),
                12,
                background=panel,
            ),
            _rounded_style_image(
                self.root,
                card,
                (160, 44),
                12,
                outline=accent,
                background=panel,
            ),
        )
        self._style_images = (
            *button_images,
            *header_button_images,
            *accent_button_images,
            *filter_images,
        )
        style.element_create(
            "RoundedButton.border",
            "image",
            button_images[0],
            ("pressed", button_images[2]),
            ("active", button_images[1]),
            ("focus", button_images[3]),
            border=12,
            sticky="nsew",
        )
        style.element_create(
            "RoundedAccentButton.border",
            "image",
            accent_button_images[0],
            ("pressed", accent_button_images[2]),
            ("active", accent_button_images[1]),
            ("focus", accent_button_images[3]),
            border=12,
            sticky="nsew",
        )
        style.element_create(
            "RoundedHeaderButton.border",
            "image",
            header_button_images[0],
            ("pressed", header_button_images[2]),
            ("active", header_button_images[1]),
            ("focus", header_button_images[3]),
            border=10,
            sticky="nsew",
        )
        style.element_create(
            "RoundedFilter.border",
            "image",
            filter_images[0],
            ("pressed", filter_images[2]),
            ("active", filter_images[1]),
            ("focus", filter_images[3]),
            border=12,
            sticky="nsew",
        )
        button_children = style.layout("TButton")[0][1]["children"]
        button_content = button_children[0][1]["children"]
        style.layout(
            "TButton",
            [("RoundedButton.border", {"sticky": "nsew", "children": button_content})],
        )
        style.layout(
            "Accent.TButton",
            [
                (
                    "RoundedAccentButton.border",
                    {"sticky": "nsew", "children": button_content},
                )
            ],
        )
        style.layout(
            "Header.TButton",
            [
                (
                    "RoundedHeaderButton.border",
                    {"sticky": "nsew", "children": button_content},
                )
            ],
        )
        combobox_children = []
        for element, options in style.layout("TCombobox"):
            if element in ("Combobox.field", "Combobox.border"):
                combobox_children.extend(options.get("children", []))
            else:
                combobox_children.append((element, options))
        style.layout(
            "Filter.TCombobox",
            [
                (
                    "RoundedFilter.border",
                    {"sticky": "nsew", "children": combobox_children},
                )
            ],
        )
        style.configure(
            ".",
            font=("Segoe UI", 10),
            background=background,
            foreground=foreground,
        )
        style.configure("TFrame", background=background)
        style.configure("Header.TFrame", background=header_color)
        style.configure("PanelContent.TFrame", background=panel)
        style.configure("HeroContent.TFrame", background=card)
        style.configure("TLabel", background=background, foreground=foreground)
        style.configure("HeroMuted.TLabel", background=card, foreground=muted)
        style.configure("Hero.TLabel", background=card, foreground=foreground)
        style.configure("Settings.TLabel", background=header_color, foreground=foreground)
        style.configure("SettingsMuted.TLabel", background=header_color, foreground=muted)
        style.configure(
            "Section.TLabel",
            background=panel,
            foreground=foreground,
            font=("Segoe UI", 9, "bold"),
        )
        style.configure(
            "TButton",
            background=card,
            foreground=foreground,
            padding=(12, 8),
            borderwidth=0,
            focusthickness=0,
        )
        style.map(
            "TButton",
            background=[
                ("pressed", OVERLAY_THEME["border"]),
                ("active", OVERLAY_THEME["border"]),
            ],
        )
        style.configure(
            "Accent.TButton",
            background=accent,
            foreground=background,
            font=("Segoe UI", 9, "bold"),
            padding=(12, 4),
        )
        style.configure(
            "Filter.TCombobox",
            fieldbackground=card,
            background=card,
            foreground=foreground,
            arrowcolor=foreground,
            padding=(10, 6),
        )
        style.map(
            "Filter.TCombobox",
            fieldbackground=[("readonly", card)],
            foreground=[("readonly", foreground)],
        )
        self.root.option_add("*Listbox.background", card)
        self.root.option_add("*Listbox.foreground", foreground)
        self.root.option_add("*Listbox.selectBackground", OVERLAY_THEME["border"])
        self.root.option_add("*Listbox.selectForeground", foreground)
        self.root.option_add("*Listbox.selectBorderWidth", 0)
        self.root.option_add("*Listbox.activestyle", "none")
        style.map(
            "Accent.TButton",
            background=[("pressed", accent), ("active", "#a0dce5")],
            foreground=[("active", background)],
        )
        header_panel = RoundedPanel(
            self.root,
            fill=header_color,
            background=background,
            style="Header.TFrame",
            padding=10,
            radius=14,
            content_background=header_color,
        )
        header_panel.pack(fill="x", padx=8, pady=(8, 0))
        header = tk.Frame(header_panel.content, bg=header_color, padx=2, pady=1)
        header.pack(fill="x")
        brand = tk.Canvas(
            header,
            width=24,
            height=24,
            bg=header_color,
            highlightthickness=0,
            bd=0,
        )
        brand.create_oval(2, 2, 22, 22, fill=OVERLAY_THEME["card"], outline="")
        brand.create_text(
            12,
            12,
            text="S",
            fill=accent,
            font=("Segoe UI", 10, "bold"),
        )
        brand.pack(side="left", padx=(0, 8))
        title = tk.Label(
            header,
            text="TRUECONQUEST ACHIEVEMENT TRACKER",
            fg=foreground,
            bg=header_color,
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        )
        title.pack(side="left", fill="x", expand=True)
        controls = tk.Frame(header, bg=header_color)
        controls.pack(side="right")
        ttk.Button(
            controls,
            text="⚙",
            style="Header.TButton",
            command=self.abrir_configuracoes,
            width=3,
        ).pack(side="left", padx=(0, 4))
        ttk.Button(
            controls,
            text="↻",
            style="Header.TButton",
            command=self.carregar_biblioteca,
            width=3,
        ).pack(side="left", padx=(0, 4))
        ttk.Button(
            controls,
            text="×",
            style="Header.TButton",
            command=self.close,
            width=3,
        ).pack(side="left")
        for widget in (header, brand, title):
            widget.bind("<ButtonPress-1>", self._start_main_move, add="+")
            widget.bind("<B1-Motion>", self._move_main, add="+")

        body = tk.Frame(self.root, bg=background)
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)
        left_panel = RoundedPanel(
            body,
            fill=panel,
            background=background,
            style="PanelContent.TFrame",
            padding=14,
        )
        left_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        left_panel.configure(width=320)
        left_panel.grid_propagate(False)
        right_panel = RoundedPanel(
            body,
            fill=panel,
            background=background,
            style="PanelContent.TFrame",
            padding=14,
        )
        left = left_panel.content
        right = right_panel.content
        right_panel.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        ttk.Label(
            left,
            text="SUA BIBLIOTECA",
            style="Section.TLabel",
        ).pack(anchor="w", pady=(1, 8))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._render_library())
        search_panel = RoundedPanel(
            left,
            fill=card,
            background=panel,
            style="PanelContent.TFrame",
            padding=8,
            radius=12,
        )
        search_panel.pack(fill="x", pady=(0, 8))
        search = tk.Entry(
            search_panel.content,
            textvariable=self.search_var,
            bg=card,
            fg=foreground,
            insertbackground=foreground,
            selectbackground=OVERLAY_THEME["border"],
            selectforeground=foreground,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            font=("Segoe UI", 9),
        )
        search.pack(fill="x")
        library_filters = tk.Frame(left, bg=panel)
        library_filters.pack(fill="x", pady=(0, 8))
        self.library_scope_var = tk.StringVar(value="Todos")
        scope_filter = ttk.Combobox(
            library_filters,
            textvariable=self.library_scope_var,
            values=("Todos", "Instalados", "Não instalados", "Família"),
            state="readonly",
            style="Filter.TCombobox",
            width=13,
        )
        scope_filter.pack(side="left", fill="x", expand=True, padx=(0, 4))
        scope_filter.bind(
            "<<ComboboxSelected>>",
            lambda _event: self._render_library(),
        )
        self.library_sort_var = tk.StringVar(value="Nome A–Z")
        library_sort = ttk.Combobox(
            library_filters,
            textvariable=self.library_sort_var,
            values=(
                "Nome A–Z",
                "Nome Z–A",
                "Maior conclusão",
                "Menor conclusão",
                "Mais jogados",
                "Menos jogados",
            ),
            state="readonly",
            style="Filter.TCombobox",
            width=15,
        )
        library_sort.pack(side="left", fill="x", expand=True, padx=(4, 0))
        library_sort.bind(
            "<<ComboboxSelected>>",
            lambda _event: self._render_library(),
        )
        self.library_tree = RoundedList(
            left,
            background=panel,
            card_color=card,
            selected_color=OVERLAY_THEME["border"],
            text_color=foreground,
            muted_color=muted,
            accent_color=accent,
            success_color=STEAM_THEME["success"],
            warning_color=STEAM_THEME["warning"],
            kind="library",
        )
        self.library_tree.pack(fill="both", expand=True)
        self.library_tree.bind("<<TreeviewSelect>>", self._on_game_selected)

        self.status_var = tk.StringVar(value="Configure suas chaves para carregar a biblioteca.")
        status_panel = RoundedPanel(
            self.root,
            fill=header_color,
            background=background,
            style="Header.TFrame",
            padding=10,
            radius=12,
            content_background=header_color,
        )
        status_panel.pack(side="bottom", fill="x", padx=8, pady=(0, 8))
        body.pack(fill="both", expand=True, padx=8, pady=8)
        status_bar = tk.Frame(status_panel.content, bg=header_color, padx=2, pady=1)
        status_bar.pack(fill="x")
        self.status_label = tk.Label(
            status_bar,
            textvariable=self.status_var,
            anchor="w",
            background=header_color,
            foreground=muted,
            font=("Segoe UI", 8),
        )
        self.status_label.pack(fill="x", padx=(0, 20))
        resize_grip = tk.Canvas(
            status_bar,
            width=16,
            height=16,
            bg=header_color,
            highlightthickness=0,
            borderwidth=0,
            cursor="size_nw_se",
        )
        for offset in (5, 9, 13):
            resize_grip.create_line(
                16 - offset,
                16,
                16,
                16 - offset,
                fill=muted,
                width=1,
            )
        resize_grip.place(relx=1, rely=1, anchor="se")
        resize_grip.bind("<ButtonPress-1>", self._start_main_resize)
        resize_grip.bind("<B1-Motion>", self._resize_main)
        resize_grip.bind("<ButtonRelease-1>", self._finish_main_resize)

        self.game_title_var = tk.StringVar(value="Selecione um jogo da biblioteca")
        hero_panel = RoundedPanel(
            right,
            fill=card,
            background=panel,
            style="HeroContent.TFrame",
            padding=12,
            radius=14,
        )
        hero_panel.pack(fill="x", pady=(0, 8))
        hero = hero_panel.content
        self.game_art_label = tk.Label(
            hero,
            text="STEAM",
            bg=card,
            fg=muted,
            width=23,
            height=7,
            font=("Segoe UI", 9, "bold"),
        )
        self.game_art_label.pack(side="left", padx=(0, 12))
        hero_info = ttk.Frame(hero, style="HeroContent.TFrame")
        hero_info.pack(side="left", fill="both", expand=True, pady=8)
        ttk.Label(
            hero_info,
            text="JOGO SELECIONADO",
            style="HeroMuted.TLabel",
        ).pack(anchor="w")
        ttk.Label(
            hero_info,
            textvariable=self.game_title_var,
            style="Hero.TLabel",
            font=("Segoe UI", 14, "bold"),
            wraplength=350,
        ).pack(anchor="w", pady=(3, 4))
        self.game_summary_var = tk.StringVar(
            value="Os dados são carregados quando você seleciona um jogo."
        )
        ttk.Label(
            hero_info,
            textvariable=self.game_summary_var,
            style="Hero.TLabel",
            wraplength=360,
            font=("Segoe UI", 8),
        ).pack(anchor="w", pady=(0, 4))
        self.progress = GradientProgressbar(
            hero_info,
            background=card,
            track_color=OVERLAY_THEME["border"],
            muted_color="#43565c",
            strong_color=accent,
            height=8,
        )
        self.progress.pack(fill="x", pady=(0, 4))

        achievement_heading = tk.Frame(right, bg=panel)
        achievement_heading.pack(fill="x", pady=(1, 6))
        ttk.Label(
            achievement_heading,
            text="CONQUISTAS",
            style="Section.TLabel",
        ).grid(row=0, column=0, sticky="w")
        achievement_heading.grid_columnconfigure(1, weight=1)
        self.achievement_search_var = tk.StringVar()
        self.achievement_search_var.trace_add(
            "write",
            lambda *_: self._on_achievement_filters_changed(),
        )
        achievement_search_panel = RoundedPanel(
            achievement_heading,
            fill=card,
            background=panel,
            style="PanelContent.TFrame",
            padding=6,
            radius=10,
        )
        achievement_search_panel.grid(
            row=0,
            column=1,
            sticky="ew",
            padx=(8, 4),
        )
        achievement_search = tk.Entry(
            achievement_search_panel.content,
            textvariable=self.achievement_search_var,
            bg=card,
            fg=foreground,
            insertbackground=foreground,
            selectbackground=OVERLAY_THEME["border"],
            selectforeground=foreground,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            font=("Segoe UI", 9),
        )
        achievement_search.pack(fill="x")
        self.achievement_status_var = tk.StringVar(value="Todas")
        achievement_status = ttk.Combobox(
            achievement_heading,
            textvariable=self.achievement_status_var,
            values=("Todas", "Pendentes", "Concluídas"),
            state="readonly",
            style="Filter.TCombobox",
            width=12,
        )
        achievement_status.grid(row=0, column=3, padx=(4, 0))
        achievement_status.bind(
            "<<ComboboxSelected>>",
            lambda _event: self._on_achievement_filters_changed(),
        )
        self.achievement_sort_var = tk.StringVar(value="Ordem original")
        achievement_sort = ttk.Combobox(
            achievement_heading,
            textvariable=self.achievement_sort_var,
            values=(
                "Ordem original",
                "Nome A–Z",
                "Nome Z–A",
                "Desbloqueadas primeiro",
                "Pendentes primeiro",
            ),
            state="readonly",
            style="Filter.TCombobox",
            width=20,
        )
        achievement_sort.grid(row=0, column=2, padx=(4, 0))
        achievement_sort.bind(
            "<<ComboboxSelected>>",
            lambda _event: self._on_achievement_filters_changed(),
        )
        self.achievement_tree = RoundedList(
            right,
            background=panel,
            card_color=card,
            selected_color=OVERLAY_THEME["border"],
            text_color=foreground,
            muted_color=muted,
            accent_color=accent,
            success_color=STEAM_THEME["success"],
            warning_color=STEAM_THEME["warning"],
            kind="achievement",
            canvas_height=190,
        )
        self.achievement_tree.pack(fill="both", expand=True)
        self.achievement_tree.tag_configure(
            "unlocked",
            foreground=STEAM_THEME["success"],
        )
        self.achievement_tree.tag_configure(
            "locked",
            foreground=STEAM_THEME["warning"],
        )
        self.achievement_tree.bind("<<TreeviewSelect>>", self._on_achievement_selected)

        description_panel = RoundedPanel(
            right,
            fill=card,
            background=panel,
            style="PanelContent.TFrame",
            padding=8,
            radius=12,
        )
        description_panel.pack(fill="x", pady=(8, 6))
        self.description_text = tk.Text(
            description_panel.content,
            height=3,
            wrap=tk.WORD,
            font=("Segoe UI", 8),
            bg=card,
            fg=foreground,
            insertbackground=foreground,
            relief="flat",
            borderwidth=0,
            padx=4,
            pady=4,
            state="disabled",
        )
        self.description_text.pack(fill="x")
        footer = tk.Frame(right, bg=panel)
        footer.pack(fill="x")
        self.guide_button = ttk.Button(
            footer,
            text="Analisar tela e abrir guia",
            style="Accent.TButton",
            command=self.ao_pressionar_atalho,
        )
        self.guide_button.pack(side="left")
        self.hotkey_var = tk.StringVar(value="F9 · Guia de conquistas")
        tk.Label(
            footer,
            textvariable=self.hotkey_var,
            bg=panel,
            fg=muted,
            font=("Segoe UI", 8),
        ).pack(side="left", padx=10)

    def _start_main_move(self, event: tk.Event) -> None:
        self.main_drag_offset = (
            event.x_root - self.root.winfo_x(),
            event.y_root - self.root.winfo_y(),
        )

    def _move_main(self, event: tk.Event) -> None:
        if self.main_drag_offset is None:
            return
        x = event.x_root - self.main_drag_offset[0]
        y = event.y_root - self.main_drag_offset[1]
        self.root.geometry(f"{self.root.winfo_width()}x{self.root.winfo_height()}{x:+d}{y:+d}")

    def _start_main_resize(self, event: tk.Event) -> None:
        self.main_resize_origin = (
            event.x_root,
            event.y_root,
            self.root.winfo_width(),
            self.root.winfo_height(),
        )

    def _resize_main(self, event: tk.Event) -> None:
        if self.main_resize_origin is None:
            return
        start_x, start_y, start_width, start_height = self.main_resize_origin
        self.main_resize_size = (
            max(MAIN_MIN_WIDTH, start_width + event.x_root - start_x),
            max(MAIN_MIN_HEIGHT, start_height + event.y_root - start_y),
        )
        if self.main_resize_job is None:
            self.main_resize_job = self.root.after(16, self._apply_main_resize)

    def _apply_main_resize(self) -> None:
        self.main_resize_job = None
        size = self.main_resize_size
        self.main_resize_size = None
        if size is None:
            return
        width, height = size
        self.root.geometry(
            f"{width}x{height}+{self.root.winfo_x()}+{self.root.winfo_y()}"
        )

    def _finish_main_resize(self, _event: tk.Event) -> None:
        if self.main_resize_job is not None:
            self.root.after_cancel(self.main_resize_job)
            self.main_resize_job = None
        self._apply_main_resize()
        self.main_resize_origin = None

    def _load_saved_settings(self) -> None:
        try:
            self.config = carregar_config()
        except FileNotFoundError:
            self.abrir_configuracoes()
            return
        except (OSError, ValueError, json.JSONDecodeError) as error:
            messagebox.showerror(
                "Configuração",
                f"Não foi possível abrir as configurações criptografadas:\n{error}",
                parent=self.root,
            )
            self.abrir_configuracoes()
            return

        self._bind_hotkey()
        self.carregar_biblioteca()

    def abrir_configuracoes(self) -> None:
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.lift()
            return

        window = tk.Toplevel(self.root)
        self.settings_window = window
        _set_window_icon(window)
        window.title("Configurações — TrueConquest")
        window.resizable(False, False)
        window.overrideredirect(True)
        window.configure(bg=OVERLAY_THEME["background"])
        window.transient(self.root)
        shell = RoundedPanel(
            window,
            fill=OVERLAY_THEME["header"],
            background=OVERLAY_THEME["background"],
            style="Header.TFrame",
            padding=10,
            radius=14,
            content_background=OVERLAY_THEME["header"],
        )
        shell.pack(fill="both", expand=True, padx=8, pady=8)
        titlebar = tk.Frame(shell.content, bg=OVERLAY_THEME["header"])
        titlebar.pack(fill="x", pady=(0, 8))
        brand = tk.Canvas(
            titlebar,
            width=24,
            height=24,
            bg=OVERLAY_THEME["header"],
            highlightthickness=0,
            bd=0,
        )
        brand.create_oval(2, 2, 22, 22, fill=OVERLAY_THEME["card"], outline="")
        brand.create_text(
            12,
            12,
            text="S",
            fill=OVERLAY_THEME["accent"],
            font=("Segoe UI", 10, "bold"),
        )
        brand.pack(side="left", padx=(0, 8))
        settings_title = tk.Label(
            titlebar,
            text="CONFIGURAÇÕES",
            bg=OVERLAY_THEME["header"],
            fg=OVERLAY_THEME["text"],
            font=("Segoe UI", 9, "bold"),
        )
        settings_title.pack(side="left", fill="x", expand=True)

        def close_settings() -> None:
            if window.winfo_exists():
                window.grab_release()
                window.destroy()

        ttk.Button(
            titlebar,
            text="×",
            style="Header.TButton",
            command=close_settings,
            width=3,
        ).pack(side="right")

        drag_offset: list[tuple[int, int] | None] = [None]

        def start_move(event: tk.Event) -> None:
            drag_offset[0] = (
                event.x_root - window.winfo_x(),
                event.y_root - window.winfo_y(),
            )

        def move_window(event: tk.Event) -> None:
            if drag_offset[0] is None:
                return
            x = event.x_root - drag_offset[0][0]
            y = event.y_root - drag_offset[0][1]
            window.geometry(f"+{x}+{y}")

        for widget in (titlebar, brand, settings_title):
            widget.bind("<ButtonPress-1>", start_move, add="+")
            widget.bind("<B1-Motion>", move_window, add="+")

        frame = ttk.Frame(shell.content, style="PanelContent.TFrame", padding=8)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text="Conecte suas contas",
            style="Settings.TLabel",
            font=("Segoe UI", 15, "bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
        ttk.Label(
            frame,
            text="As chaves ficam criptografadas pelo Windows para sua conta de usuário.",
            wraplength=420,
            style="SettingsMuted.TLabel",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 12))

        current = self.config
        fields = [
            ("Chave da Steam", current.steam_api_key if current else "", True),
            ("SteamID64 (17 dígitos)", current.steam_id if current else "", False),
            ("Chave da API Gemini", current.gemini_api_key if current else "", True),
            ("Modelo Gemini", current.gemini_model if current else "gemini-2.5-flash", False),
            ("Atalho do overlay", current.atalho if current else "f9", False),
        ]
        self.settings_vars: dict[str, tk.StringVar] = {}
        self.settings_entries: list[tuple[tk.Entry, bool]] = []
        for index, (label, value, secret) in enumerate(fields, start=2):
            ttk.Label(frame, text=label, style="Settings.TLabel").grid(
                row=index,
                column=0,
                sticky="w",
                pady=5,
                padx=(0, 12),
            )
            variable = tk.StringVar(value=value)
            self.settings_vars[label] = variable
            field_panel = RoundedPanel(
                frame,
                fill=OVERLAY_THEME["card"],
                background=OVERLAY_THEME["header"],
                style="HeroContent.TFrame",
                padding=6,
                radius=10,
            )
            field_panel.grid(row=index, column=1, sticky="ew", pady=4)
            entry = tk.Entry(
                field_panel.content,
                textvariable=variable,
                width=43,
                show="*" if secret else "",
                bg=OVERLAY_THEME["card"],
                fg=OVERLAY_THEME["text"],
                insertbackground=OVERLAY_THEME["text"],
                selectbackground=OVERLAY_THEME["border"],
                selectforeground=OVERLAY_THEME["text"],
                relief="flat",
                borderwidth=0,
                highlightthickness=0,
                font=("Segoe UI", 9),
            )
            entry.pack(fill="x")
            self.settings_entries.append((entry, secret))

        show_secrets = tk.BooleanVar(value=False)

        def toggle_secrets() -> None:
            for entry, secret in self.settings_entries:
                if secret:
                    entry.configure(show="" if show_secrets.get() else "*")

        RoundedCheckbutton(
            frame,
            text="Mostrar chaves",
            variable=show_secrets,
            command=toggle_secrets,
            background=OVERLAY_THEME["header"],
            foreground=OVERLAY_THEME["text"],
            accent=OVERLAY_THEME["accent"],
        ).grid(row=7, column=1, sticky="w", pady=(2, 10))
        actions = ttk.Frame(frame, style="PanelContent.TFrame")
        actions.grid(row=8, column=0, columnspan=2, sticky="e")
        ttk.Button(
            actions,
            text="Cancelar",
            style="Header.TButton",
            command=close_settings,
        ).pack(
            side="right", padx=(8, 0)
        )
        ttk.Button(
            actions,
            text="Salvar e carregar",
            style="Accent.TButton",
            command=self._save_settings,
        ).pack(
            side="right"
        )
        frame.columnconfigure(1, weight=1)
        window.update_idletasks()
        x = self.root.winfo_x() + max(
            0,
            (self.root.winfo_width() - window.winfo_reqwidth()) // 2,
        )
        y = self.root.winfo_y() + max(
            0,
            (self.root.winfo_height() - window.winfo_reqheight()) // 2,
        )
        window.geometry(f"+{x}+{y}")
        window.deiconify()
        window.lift()
        window.after_idle(window.grab_set)

    def _save_settings(self) -> None:
        if self.settings_window is None or not self.settings_window.winfo_exists():
            return
        values = self.settings_vars
        try:
            config = Config.create(
                values["Chave da Steam"].get(),
                values["SteamID64 (17 dígitos)"].get(),
                values["Chave da API Gemini"].get(),
                values["Modelo Gemini"].get(),
                values["Atalho do overlay"].get(),
                self.config.overlay_x if self.config else 40,
                self.config.overlay_y if self.config else 40,
                self.config.overlay_width if self.config else 400,
                self.config.overlay_height if self.config else 460,
                self.config.overlay_opacity if self.config else 90,
            )
            salvar_config(config)
        except (ValueError, OSError) as error:
            messagebox.showerror(
                "Não foi possível salvar",
                str(error),
                parent=self.settings_window,
            )
            return

        self.config = config
        self.settings_window.grab_release()
        self.settings_window.destroy()
        self._bind_hotkey()
        self.status_var.set("Configurações salvas. Carregando sua biblioteca Steam...")
        self.games = []
        self.games_by_id.clear()
        self.game_data_cache.clear()
        self.library_loaded = False
        self.carregar_biblioteca()

    def _bind_hotkey(self) -> None:
        if self.hotkey_handle is not None:
            keyboard.remove_hotkey(self.hotkey_handle)
            self.hotkey_handle = None
        if self.overlay_toggle_hotkey_handle is not None:
            keyboard.remove_hotkey(self.overlay_toggle_hotkey_handle)
            self.overlay_toggle_hotkey_handle = None
        if self.config is None:
            return
        try:
            self.hotkey_handle = keyboard.add_hotkey(
                self.config.atalho,
                lambda: self.events.put(("hotkey", None)),
            )
            self.overlay_toggle_hotkey_handle = keyboard.add_hotkey(
                OVERLAY_TOGGLE_HOTKEY,
                lambda: self.events.put(("toggle_overlay", None)),
            )
            self.hotkey_var.set(
                f"Atalho global: {self.config.atalho.upper()} (selecione um jogo antes) "
                f"· {OVERLAY_TOGGLE_HOTKEY.upper()} alterna o overlay"
            )
        except (ValueError, OSError) as error:
            self.status_var.set(f"Não foi possível registrar o atalho: {error}")

    def carregar_biblioteca(self) -> None:
        if self.config is None:
            self.abrir_configuracoes()
            return
        if self.busy:
            self.status_var.set("Aguarde a operação atual terminar.")
            return
        self.status_var.set("Carregando os jogos da biblioteca Steam...")
        self._start_job("library", lambda: buscar_biblioteca(self.config))

    def _start_job(self, kind: str, job: Callable[[], Any]) -> None:
        self.busy = True
        threading.Thread(
            target=self._run_job,
            args=(kind, job),
            daemon=True,
        ).start()

    def _run_job(self, kind: str, job: Callable[[], Any]) -> None:
        try:
            self.events.put((kind, job()))
        except Exception as error:
            self.events.put(("error", f"{kind}: {error}"))
        finally:
            self.events.put(("job_done", kind))

    def _poll_events(self) -> None:
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break

            if kind == "hotkey":
                self.ao_pressionar_atalho()
            elif kind == "toggle_overlay":
                self._toggle_overlay_visibility()
            elif kind == "library":
                self.games = payload["games"]
                self.games_by_id = {game["appid"]: game for game in self.games}
                self.library_loaded = True
                self._render_library()
                self._start_library_art_downloads()
                shared_count = sum(
                    game["source"] == "Compartilhado (instalado)" for game in self.games
                )
                status = (
                    f"{len(self.games)} jogos carregados; "
                    f"{shared_count} compartilhados encontrados instalados."
                )
                if payload["warnings"]:
                    status += " " + " ".join(payload["warnings"])
                self.status_var.set(status)
            elif kind == "game":
                app_id, data = payload
                self.game_data_cache[app_id] = data
                self._render_library()
                if self.selected_app_id == app_id:
                    self._render_game(data)
                self._start_artwork_download(app_id, data)
                self.status_var.set(f"Dados de {data['name']} carregados.")
            elif kind == "artwork":
                app_id, game_image_bytes, achievement_image_bytes = payload
                self.artwork_loading.discard(app_id)
                game_image = (
                    self._photo_from_bytes(
                        game_image_bytes,
                        (180, 102),
                        corner_radius=10,
                    )
                    if game_image_bytes
                    else None
                )
                achievement_images = [
                    self._photo_from_bytes(
                        image_bytes,
                        (44, 44),
                        corner_radius=8,
                    )
                    if image_bytes
                    else None
                    for image_bytes in achievement_image_bytes
                ]
                self.artwork_cache[app_id] = (game_image, achievement_images)
                if self.selected_app_id == app_id:
                    self._render_game(self.game_data_cache[app_id])
            elif kind == "library_artwork":
                app_id, image_bytes = payload
                self.library_art_loading.discard(app_id)
                if image_bytes:
                    photo = self._photo_from_bytes(
                        image_bytes,
                        (38, 38),
                        corner_radius=7,
                    )
                    self.library_photo_refs[app_id] = photo
                    if self.library_tree.exists(str(app_id)):
                        self.library_tree.item(str(app_id), image=photo)
            elif kind == "guide":
                app_id, ai_text = payload
                self._stop_overlay_animation()
                game_data = self.game_data_cache.get(app_id)
                if game_data is not None and self.selected_app_id == app_id:
                    self._show_overlay_panel(game_data, ai_text=ai_text)
                    self.status_var.set("Guia pronto.")
            elif kind == "status":
                self.status_var.set(payload)
            elif kind == "error":
                self.status_var.set(payload)
                if payload.startswith("guide:"):
                    self._stop_overlay_animation()
                    app_id = self.guiding_app_id
                    game_data = self.game_data_cache.get(app_id or -1)
                    if game_data is not None and self.selected_app_id == app_id:
                        self._show_overlay_panel(
                            game_data,
                            ai_text=payload.partition(":")[2].strip(),
                            error=True,
                        )
                if payload.startswith("game:"):
                    game = self.games_by_id.get(self.selected_app_id or -1, {})
                    self.game_title_var.set(game.get("name", "Jogo selecionado"))
                    self.game_summary_var.set(
                        "Falha ao carregar. Veja o detalhe do erro nesta janela."
                    )
                    self.progress.set(0)
                    self._clear_achievements()
                    self._set_description(payload.partition(":")[2].strip())
                messagebox.showerror("TrueConquest", payload, parent=self.root)
            elif kind == "job_done":
                self.busy = False
                if payload == "guide":
                    self.guiding_app_id = None
                if self.pending_app_id is not None:
                    app_id = self.pending_app_id
                    self.pending_app_id = None
                    self._load_selected_game(app_id)

        self.root.after(100, self._poll_events)
        self._log_overlay_diagnostic_transition()

    def _log_overlay_diagnostic_transition(self) -> None:
        """Registra snapshots somente-leitura apenas quando o estado muda."""
        if not _is_windows():
            return
        try:
            foreground_hwnd = win32_overlay.get_foreground_window()
            foreground_info = (
                win32_overlay.get_window_debug_info(foreground_hwnd)
                if foreground_hwnd is not None
                else None
            )
            overlay_hwnd = self.overlay_hwnd
            overlay_info = (
                win32_overlay.get_window_debug_info(overlay_hwnd)
                if overlay_hwnd is not None
                else None
            )
            notification_state = win32_overlay.get_notification_state()
            monitor_rect = (
                win32_overlay.get_monitor_rect_for_window(foreground_hwnd)
                if foreground_hwnd is not None
                else None
            )
            above = (
                win32_overlay.is_window_above(foreground_hwnd, overlay_hwnd)
                if foreground_hwnd is not None and overlay_hwnd is not None
                else None
            )
            overlay_topmost = (
                win32_overlay.has_topmost_style(overlay_hwnd)
                if overlay_hwnd is not None
                else None
            )
            overlay_valid = bool(overlay_info and overlay_info.get("valid"))
            overlay_visible = bool(overlay_info and overlay_info.get("visible"))
            signature = (
                (foreground_info or {}).get("root_hwnd"),
                (foreground_info or {}).get("pid"),
                notification_state,
                monitor_rect,
                above,
                overlay_topmost,
                overlay_valid,
                overlay_visible,
            )
            if signature == getattr(self, "_last_overlay_diagnostic_signature", None):
                return
            self._last_overlay_diagnostic_signature = signature

            try:
                tk_snapshot = {
                    "state": self.overlay_window.state()
                    if self.overlay_window is not None
                    else None,
                    "viewable": self.overlay_window.winfo_viewable()
                    if self.overlay_window is not None
                    else None,
                    "geometry": self.overlay_window.geometry()
                    if self.overlay_window is not None
                    else None,
                }
            except Exception as error:
                tk_snapshot = {"error": type(error).__name__}

            timestamp = time.monotonic()
            logging.getLogger("trueconquest.overlay_telemetry").info(
                "overlay_transition monotonic=%.3f signature=%r foreground=%r "
                "overlay=%r zorder_top10=%r tkinter=%r",
                timestamp,
                signature,
                foreground_info,
                overlay_info,
                win32_overlay.get_zorder_snapshot(overlay_hwnd, limit=10)
                if overlay_hwnd is not None
                else None,
                tk_snapshot,
            )
        except Exception as error:
            failure_signature = ("telemetry_error", type(error).__name__)
            if failure_signature != getattr(
                self, "_last_overlay_diagnostic_failure", None
            ):
                self._last_overlay_diagnostic_failure = failure_signature
                logging.getLogger("trueconquest.overlay_telemetry").warning(
                    "Falha ao coletar telemetria do overlay monotonic=%.3f erro=%s",
                    time.monotonic(),
                    type(error).__name__,
                )

    def _render_library(self) -> None:
        selected = self.selected_app_id
        query = self.search_var.get().casefold().strip()
        self.library_tree.delete(*self.library_tree.get_children())
        filtered_games = _filter_sort_games(
            self.games,
            query,
            self.library_scope_var.get(),
            self.library_sort_var.get(),
            self.game_data_cache,
        )
        for game in filtered_games:
            app_id = game["appid"]
            data = self.game_data_cache.get(app_id)
            completion = f"{data['completion']:.1f}%" if data else "—"
            source = "Família" if game["source"] == "Compartilhado (instalado)" else (
                "Instalado" if game["installed"] else "Steam"
            )
            photo = self.library_photo_refs.get(app_id)
            if photo is None and game.get("image_path"):
                try:
                    photo = self._photo_from_bytes(
                        Path(game["image_path"]).read_bytes(),
                        (38, 38),
                        corner_radius=7,
                    )
                except (OSError, UnidentifiedImageError):
                    photo = None
                if photo is not None:
                    self.library_photo_refs[app_id] = photo
            item_options: dict[str, Any] = {
                "text": game["name"],
                "values": (completion, source),
            }
            if photo is not None:
                item_options["image"] = photo
            self.library_tree.insert(
                "",
                "end",
                iid=str(app_id),
                **item_options,
            )
        if selected is not None and self.library_tree.exists(str(selected)):
            self.library_tree.selection_set(str(selected))
            self.library_tree.see(str(selected))

    def _start_library_art_downloads(self) -> None:
        games = [
            game
            for game in self.games
            if game["installed"]
            and game["appid"] not in self.library_photo_refs
            and game["appid"] not in self.library_art_loading
        ]
        if not games:
            return
        self.library_art_loading.update(game["appid"] for game in games)
        threading.Thread(
            target=self._download_library_artwork,
            args=(games,),
            daemon=True,
        ).start()

    def _download_library_artwork(self, games: list[dict[str, Any]]) -> None:
        urls = [
            f"https://cdn.akamai.steamstatic.com/steam/apps/{game['appid']}/header.jpg"
            for game in games
        ]
        for index, image_bytes in _download_images(urls):
            self.events.put(
                ("library_artwork", (games[index]["appid"], image_bytes))
            )

    @staticmethod
    def _photo_from_bytes(
        image_bytes: bytes,
        size: tuple[int, int],
        corner_radius: int = 0,
    ) -> ImageTk.PhotoImage:
        with Image.open(BytesIO(image_bytes)) as image:
            fitted = ImageOps.fit(
                image.convert("RGB"),
                size,
                method=Image.Resampling.LANCZOS,
            )
            if corner_radius:
                mask = Image.new("L", size, 0)
                ImageDraw.Draw(mask).rounded_rectangle(
                    (0, 0, size[0] - 1, size[1] - 1),
                    radius=min(corner_radius, min(size) // 2),
                    fill=255,
                )
                fitted.putalpha(mask)
            return ImageTk.PhotoImage(fitted)

    def _start_artwork_download(self, app_id: int, data: dict[str, Any]) -> None:
        if app_id in self.artwork_cache or app_id in self.artwork_loading:
            return
        self.artwork_loading.add(app_id)
        game = self.games_by_id.get(app_id, {})
        threading.Thread(
            target=self._download_game_artwork,
            args=(app_id, game, data),
            daemon=True,
        ).start()

    def _download_game_artwork(
        self,
        app_id: int,
        game: dict[str, Any],
        data: dict[str, Any],
    ) -> None:
        game_image = _load_image_bytes(game.get("image_path"), data["header_url"])
        achievement_bytes: list[bytes | None] = [None] * len(data["achievements"])
        icon_urls = [
            achievement["icon_url"]
            for achievement in data["achievements"]
            if achievement.get("icon_url")
        ]
        achievement_indexes = [
            index
            for index, achievement in enumerate(data["achievements"])
            if achievement.get("icon_url")
        ]
        for index, image_bytes in _download_images(icon_urls):
            achievement_bytes[achievement_indexes[index]] = image_bytes
        self.events.put(("artwork", (app_id, game_image, achievement_bytes)))

    def _on_game_selected(self, event: tk.Event) -> None:
        selection = event.widget.selection()
        if not selection:
            return
        try:
            app_id = int(selection[0])
        except ValueError:
            return
        self.selected_app_id = app_id
        self.current_game_data = None
        cached = self.game_data_cache.get(app_id)
        if cached is not None:
            self._render_game(cached)
        else:
            game = self.games_by_id.get(app_id, {})
            self.game_title_var.set(game.get("name", f"App {app_id}"))
            self.game_summary_var.set("Carregando conquistas e progresso...")
            self.progress.set(0)
            self._clear_achievements()
            self._load_selected_game(app_id)

    def _load_selected_game(self, app_id: int) -> None:
        if self.config is None:
            return
        if app_id in self.game_data_cache:
            if self.selected_app_id == app_id:
                self._render_game(self.game_data_cache[app_id])
            return
        if self.busy:
            self.pending_app_id = app_id
            return
        self.status_var.set("Consultando as conquistas deste jogo na Steam...")
        config = self.config
        game = self.games_by_id.get(app_id, {})

        def report_progress(message: str) -> None:
            self.events.put(("status", message))

        self._start_job(
            "game",
            lambda: (
                app_id,
                buscar_dados_jogo(
                    config,
                    app_id,
                    game.get("image_path"),
                    report_progress,
                ),
            ),
        )

    def _clear_achievements(self) -> None:
        self.achievement_tree.delete(*self.achievement_tree.get_children())
        self._set_description("")

    def _render_game(self, data: dict[str, Any]) -> None:
        self.game_title_var.set(data["name"])
        library_game = self.games_by_id.get(self.selected_app_id or -1, {})
        hours = library_game.get("playtime_forever", 0) / 60
        source = library_game.get("source", "Biblioteca Steam")
        self.game_summary_var.set(
            f"{data['unlocked']} de {data['total']} conquistas desbloqueadas "
            f"({data['completion']:.1f}%) · {hours:.1f} h jogadas · {source}"
        )
        self.progress.set(data["completion"])
        image = self.artwork_cache.get(self.selected_app_id or -1, (None, []))[0]
        self.game_art_photo = image
        if image is None:
            self.game_art_label.configure(text="STEAM", image="", width=23, height=7)
        else:
            self.game_art_label.configure(text="", image=image, width=0, height=0)
        self._clear_achievements()
        self.current_game_data = data
        self._render_achievements(data)
        self._show_overlay_panel(data)

    def _render_achievements(self, data: dict[str, Any]) -> None:
        icon_images = self.artwork_cache.get(self.selected_app_id or -1, (None, []))[1]
        filtered_achievements = _filter_sort_achievements(
            data["achievements"],
            self.achievement_search_var.get(),
            self.achievement_status_var.get(),
            self.achievement_sort_var.get(),
        )
        for index, achievement in filtered_achievements:
            unlocked = achievement["unlocked"]
            icon_image = icon_images[index] if index < len(icon_images) else None
            item_options = {
                "text": achievement["name"],
                "values": ("Desbloqueada" if unlocked else "Pendente",),
                "tags": ("unlocked" if unlocked else "locked",),
            }
            if icon_image is not None:
                item_options["image"] = icon_image
            self.achievement_tree.insert(
                "",
                "end",
                iid=str(index),
                **item_options,
            )

    def _on_achievement_filters_changed(self) -> None:
        data = self.current_game_data
        if data is None:
            return
        self._clear_achievements()
        self._render_achievements(data)

    def _on_achievement_selected(self, event: tk.Event) -> None:
        selection = event.widget.selection()
        if not selection or self.selected_app_id is None:
            return
        data = self.game_data_cache.get(self.selected_app_id)
        if data is None:
            return
        achievement = data["achievements"][int(selection[0])]
        self._set_description(achievement["description"])

    def _set_description(self, text: str) -> None:
        self.description_text.configure(state="normal")
        self.description_text.delete("1.0", tk.END)
        self.description_text.insert("1.0", text)
        self.description_text.configure(state="disabled")

    def ao_pressionar_atalho(self) -> None:
        if self.config is None:
            self.status_var.set("Configure suas chaves antes de pedir um guia.")
            self.abrir_configuracoes()
            return
        config = self.config
        if self.selected_app_id is None:
            self.status_var.set("Selecione um jogo da biblioteca antes de pedir um guia.")
            return
        if self.busy:
            self.status_var.set("Aguarde a operação atual terminar para pedir o guia.")
            return
        game_data = self.game_data_cache.get(self.selected_app_id)
        if game_data is None:
            self._load_selected_game(self.selected_app_id)
            self.status_var.set("Carregue as conquistas do jogo antes de pedir o guia.")
            return
        remaining = [
            achievement
            for achievement in game_data["achievements"]
            if not achievement["unlocked"]
        ]
        if not remaining:
            messagebox.showinfo(
                "TrueConquest",
                "Você já desbloqueou todas as conquistas deste jogo.",
                parent=self.root,
            )
            return
        self.status_var.set("Capturando a tela e pedindo recomendações à IA...")
        self.guiding_app_id = self.selected_app_id
        self._show_overlay_panel(game_data, thinking=True, force_visible=True)
        self._start_overlay_animation()
        try:
            screenshot = self._capture_game_screen()
        except Exception as error:
            self.guiding_app_id = None
            self._stop_overlay_animation()
            self._show_overlay_panel(
                game_data,
                ai_text=f"Não foi possível capturar a tela: {error}",
                error=True,
            )
            self.status_var.set(f"Não foi possível capturar a tela: {error}")
            messagebox.showerror(
                "TrueConquest",
                f"Não foi possível capturar a tela:\n{error}",
                parent=self.root,
            )
            return
        app_id = self.selected_app_id
        self._start_job(
            "guide",
            lambda: (
                app_id,
                consultar_ia(
                    game_data["name"],
                    remaining,
                    screenshot,
                    config,
                ),
            ),
        )

    def _capture_game_screen(self) -> Image.Image:
        window = self.overlay_window
        overlay_was_visible = (
            window is not None
            and window.winfo_exists()
            and window.state() != "withdrawn"
        )
        try:
            if overlay_was_visible:
                window.withdraw()
                self.root.update_idletasks()
            return tirar_print()
        finally:
            if overlay_was_visible and window.winfo_exists():
                window.deiconify()
                if self.overlay_hwnd is not None:
                    win32_overlay.apply_overlay_styles(self.overlay_hwnd)
                    win32_overlay.ensure_topmost(self.overlay_hwnd)
                else:
                    window.lift()

    def _create_overlay(self) -> None:
        window = self.overlay_window
        if window is not None and window.winfo_exists():
            return

        window = tk.Toplevel(self.root)
        self.overlay_window = window
        _set_window_icon(window)
        x = self.config.overlay_x if self.config else 40
        y = self.config.overlay_y if self.config else 40
        width = self.config.overlay_width if self.config else 400
        height = self.config.overlay_height if self.config else 460
        opacity = self.config.overlay_opacity if self.config else 90
        x_offset = f"+{x}" if x >= 0 else str(x)
        y_offset = f"+{y}" if y >= 0 else str(y)
        window.geometry(f"{width}x{height}{x_offset}{y_offset}")
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        window.attributes("-alpha", opacity / 100)
        window.configure(bg=OVERLAY_THEME["background"])
        window.protocol("WM_DELETE_WINDOW", self._hide_overlay)
        window.bind("<Configure>", self._schedule_overlay_position_save, add="+")
        window.bind("<Escape>", lambda _event: self._hide_overlay())
        # Aplica estilos estendidos Win32 ao overlay (sem roubar foco, sem barra de tarefas).
        overlay_hwnd = win32_overlay._get_overlay_hwnd(window)
        if overlay_hwnd is not None:
            self.overlay_hwnd = overlay_hwnd
            win32_overlay.apply_overlay_styles(overlay_hwnd)

        border_canvas = tk.Canvas(
            window,
            bg=OVERLAY_THEME["background"],
            bd=0,
            highlightthickness=0,
        )
        border_canvas.pack(fill="both", expand=True)
        panel = tk.Frame(border_canvas, bg=OVERLAY_THEME["background"])
        self.overlay_border_canvas = border_canvas
        self.overlay_panel_window_id = border_canvas.create_window(
            4,
            4,
            anchor="nw",
            window=panel,
            width=max(1, width - 8),
            height=max(1, height - 8),
        )
        border_canvas.bind("<Configure>", self._resize_overlay_panel)

        footer = tk.Frame(panel, bg=OVERLAY_THEME["header"], padx=9, pady=3)
        footer.pack(side="bottom", fill="x")
        tk.Label(
            footer,
            text=f"PRESSIONE {self.config.atalho.upper() if self.config else 'F9'} PARA ATUALIZAR",
            fg=OVERLAY_THEME["muted"],
            bg=OVERLAY_THEME["header"],
            font=("Segoe UI", 7),
        ).pack(side="left")
        resize_grip = tk.Canvas(
            footer,
            width=18,
            height=16,
            bg=OVERLAY_THEME["header"],
            highlightthickness=0,
            cursor="size_nw_se",
        )
        resize_grip.pack(side="right")
        for offset in (0, 4, 8):
            resize_grip.create_line(
                16 - offset,
                8,
                16,
                8 + offset,
                fill=OVERLAY_THEME["muted"],
                width=1,
            )
        resize_grip.bind("<ButtonPress-1>", self._start_overlay_resize)
        resize_grip.bind("<B1-Motion>", self._resize_overlay)
        resize_grip.bind("<ButtonRelease-1>", self._finish_overlay_resize)

        header = tk.Frame(panel, bg=OVERLAY_THEME["header"], padx=10, pady=7)
        self.overlay_header = header
        header.pack(fill="x")
        brand = tk.Canvas(
            header,
            width=24,
            height=24,
            bg=OVERLAY_THEME["header"],
            highlightthickness=0,
            bd=0,
        )
        brand.create_oval(2, 2, 22, 22, fill=STEAM_THEME["accent_dark"], outline="")
        brand.create_text(
            12,
            12,
            text="S",
            fill=OVERLAY_THEME["accent"],
            font=("Segoe UI", 10, "bold"),
        )
        brand.pack(side="left", padx=(0, 8))
        title = tk.Label(
            header,
            text="STEAM ACHIEVEMENT TRACKER",
            fg=OVERLAY_THEME["text"],
            bg=OVERLAY_THEME["header"],
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        )
        title.pack(side="left", fill="x", expand=True)
        controls = tk.Frame(header, bg=OVERLAY_THEME["header"])
        controls.pack(side="right")
        button_options = {
            "fg": OVERLAY_THEME["muted"],
            "bg": OVERLAY_THEME["header"],
            "activebackground": STEAM_THEME["accent_dark"],
            "activeforeground": OVERLAY_THEME["text"],
            "relief": "flat",
            "borderwidth": 0,
            "font": ("Segoe UI Symbol", 11),
            "padx": 7,
            "pady": 0,
            "cursor": "hand2",
        }
        tk.Button(
            controls,
            text="⚙",
            command=self._toggle_overlay_settings,
            **button_options,
        ).pack(side="left")
        tk.Button(
            controls,
            text="×",
            command=self._hide_overlay,
            **button_options,
        ).pack(side="left")
        for widget in (header, brand, title):
            widget.bind("<ButtonPress-1>", self._start_overlay_move)
            widget.bind("<B1-Motion>", self._move_overlay)

        self.overlay_settings_frame = tk.Frame(
            panel,
            bg=OVERLAY_THEME["card"],
            padx=10,
            pady=6,
        )
        tk.Label(
            self.overlay_settings_frame,
            text="TRANSPARÊNCIA",
            fg=OVERLAY_THEME["muted"],
            bg=OVERLAY_THEME["card"],
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left")
        self.overlay_opacity_scale = tk.Scale(
            self.overlay_settings_frame,
            from_=40,
            to=100,
            resolution=5,
            orient="horizontal",
            showvalue=False,
            length=170,
            sliderlength=14,
            width=9,
            bd=0,
            highlightthickness=0,
            bg=OVERLAY_THEME["card"],
            fg=OVERLAY_THEME["text"],
            troughcolor=OVERLAY_THEME["border"],
            activebackground=OVERLAY_THEME["accent"],
            command=self._on_overlay_opacity_changed,
        )
        self.overlay_opacity_scale.pack(side="left", fill="x", expand=True, padx=8)
        self.overlay_opacity_scale.set(opacity)
        self.overlay_opacity_scale.bind(
            "<ButtonRelease-1>",
            self._save_overlay_opacity,
        )
        self.overlay_opacity_scale.bind(
            "<KeyRelease>",
            self._save_overlay_opacity,
        )
        self.overlay_opacity_label = tk.Label(
            self.overlay_settings_frame,
            text=f"{opacity}%",
            fg=OVERLAY_THEME["text"],
            bg=OVERLAY_THEME["card"],
            width=4,
            anchor="e",
            font=("Segoe UI", 8),
        )
        self.overlay_opacity_label.pack(side="right")

        self.overlay_game_label = tk.Label(
            panel,
            text="Selecione um jogo",
            fg=OVERLAY_THEME["text"],
            bg=OVERLAY_THEME["background"],
            anchor="w",
            font=("Segoe UI", 9, "bold"),
            padx=10,
            pady=6,
        )
        self.overlay_game_label.pack(fill="x")
        self.overlay_progress = GradientProgressbar(
            panel,
            background=OVERLAY_THEME["background"],
            track_color=OVERLAY_THEME["border"],
            muted_color="#43565c",
            strong_color=OVERLAY_THEME["accent"],
            height=8,
        )
        self.overlay_progress.pack(fill="x", padx=10, pady=(0, 6))
        self.overlay_status_label = tk.Label(
            panel,
            text="",
            fg=OVERLAY_THEME["muted"],
            bg=OVERLAY_THEME["background"],
            anchor="w",
            justify="left",
            wraplength=max(240, width - 24),
            padx=10,
            font=("Segoe UI", 8),
        )
        self.overlay_status_label.pack(fill="x", pady=(0, 5))
        self.overlay_section_label = tk.Label(
            panel,
            text="CONQUISTAS PENDENTES",
            fg=OVERLAY_THEME["text"],
            bg=OVERLAY_THEME["header"],
            anchor="w",
            font=("Segoe UI", 8, "bold"),
            padx=10,
            pady=7,
        )
        self.overlay_section_label.pack(fill="x", padx=6)
        self.overlay_rows_frame = tk.Frame(panel, bg=OVERLAY_THEME["background"])
        self.overlay_rows_frame.pack(fill="x", padx=6, pady=(5, 2))
        tk.Label(
            panel,
            text="ANÁLISE E PASSOS DA IA",
            fg=OVERLAY_THEME["muted"],
            bg=OVERLAY_THEME["background"],
            anchor="w",
            font=("Segoe UI", 8, "bold"),
            padx=10,
            pady=5,
        ).pack(fill="x")
        self.overlay_text = scrolledtext.ScrolledText(
            panel,
            wrap=tk.WORD,
            bg=OVERLAY_THEME["card"],
            fg=OVERLAY_THEME["text"],
            insertbackground=OVERLAY_THEME["text"],
            font=("Segoe UI", 8),
            padx=9,
            pady=7,
            height=4,
            relief="flat",
            borderwidth=0,
        )
        self.overlay_text.pack(expand=True, fill="both", padx=8, pady=(0, 4))
        self.overlay_settings_visible = False

    def _show_overlay_panel(
        self,
        data: dict[str, Any],
        ai_text: str | None = None,
        thinking: bool = False,
        error: bool = False,
        force_visible: bool = False,
    ) -> None:
        app_id = self.selected_app_id
        if app_id != self.overlay_game_id:
            self._stop_overlay_animation()
            self.overlay_game_id = app_id
            self.overlay_ai_text = ""
            self.overlay_recommendations = []
            self.overlay_hidden = False
        if ai_text is not None:
            self.overlay_ai_text = ai_text
            self.overlay_recommendations = _rank_ai_recommendations(
                ai_text,
                data["achievements"],
            )
        if force_visible:
            self.overlay_hidden = False

        self._create_overlay()
        if (
            self.overlay_window is None
            or self.overlay_game_label is None
            or self.overlay_progress is None
            or self.overlay_status_label is None
            or self.overlay_section_label is None
            or self.overlay_rows_frame is None
            or self.overlay_text is None
        ):
            raise RuntimeError("Não foi possível criar o conteúdo do overlay.")

        self.overlay_game_label.configure(
            text=(
                f"GAME: {data['name']}  ·  "
                f"{data['unlocked']}/{data['total']} conquistas "
                f"({data['completion']:.0f}%)"
            )
        )
        self.overlay_progress.set(data["completion"])
        if thinking:
            status = "ANALISANDO A TELA COM GEMINI..."
        elif error:
            status = "A análise falhou; as conquistas pendentes continuam visíveis."
        elif self.overlay_ai_text:
            status = "Sugestões ordenadas pela IA · F9 para atualizar"
        else:
            status = (
                "A Steam não fornece progresso parcial por conquista. "
                "Pressione F9 para a IA priorizar pela tela."
            )
        self.overlay_status_label.configure(
            text=status,
            wraplength=max(200, self.overlay_window.winfo_width() - 24),
            fg=OVERLAY_THEME["accent"] if thinking else OVERLAY_THEME["muted"],
        )

        pending = [
            achievement
            for achievement in data["achievements"]
            if not achievement["unlocked"]
        ]
        recommendations = self.overlay_recommendations
        display_achievements = recommendations or pending[:3]
        self.overlay_section_label.configure(
            text=(
                "RECOMENDADAS PARA AGORA"
                if recommendations
                else "CONQUISTAS PENDENTES"
            )
        )
        self._render_overlay_rows(data, display_achievements, recommendations)

        self.overlay_text.configure(state="normal")
        self.overlay_text.delete("1.0", tk.END)
        text = self.overlay_ai_text or (
            "As conquistas pendentes aparecem acima. Pressione F9 para enviar "
            "uma captura do jogo à IA e receber sugestões ordenadas."
        )
        self.overlay_text.insert("1.0", text)
        self.overlay_text.configure(state="disabled")
        self.overlay_window.attributes("-topmost", True)
        if not self.overlay_hidden:
            self.overlay_window.deiconify()
            if self.overlay_hwnd is not None:
                win32_overlay.apply_overlay_styles(self.overlay_hwnd)
                win32_overlay.ensure_topmost(self.overlay_hwnd)
            else:
                self.overlay_window.lift()

    def _render_overlay_rows(
        self,
        data: dict[str, Any],
        achievements: list[dict[str, Any]],
        recommendations: list[dict[str, Any]],
    ) -> None:
        if self.overlay_rows_frame is None or self.overlay_window is None:
            return
        for child in self.overlay_rows_frame.winfo_children():
            child.destroy()
        self.overlay_image_refs.clear()

        app_id = self.selected_app_id or -1
        icon_images = self.artwork_cache.get(app_id, (None, []))[1]
        image_by_id = {
            achievement["id"]: icon_images[index]
            for index, achievement in enumerate(data["achievements"])
            if index < len(icon_images) and icon_images[index] is not None
        }
        recommendation_ids = {achievement["id"] for achievement in recommendations}

        for index, achievement in enumerate(achievements[:3], start=1):
            card_panel = RoundedPanel(
                self.overlay_rows_frame,
                fill=OVERLAY_THEME["card"],
                background=OVERLAY_THEME["background"],
                style="PanelContent.TFrame",
                padding=10,
                radius=10,
                content_background=OVERLAY_THEME["card"],
            )
            card_panel.pack(fill="x", pady=(0, 4))
            card = card_panel.content
            icon = image_by_id.get(achievement["id"])
            icon_label = tk.Label(
                card,
                text="" if icon is not None else "STEAM",
                image=icon if icon is not None else "",
                fg=OVERLAY_THEME["muted"],
                bg=OVERLAY_THEME["card"],
                width=0 if icon is not None else 7,
                height=0 if icon is not None else 3,
                font=("Segoe UI", 7, "bold"),
            )
            icon_label.pack(side="left", padx=(0, 10))
            if icon is not None:
                self.overlay_image_refs.append(icon)
            details = tk.Frame(card, bg=OVERLAY_THEME["card"])
            details.pack(side="left", fill="both", expand=True)
            badge = (
                f"RECOMENDAÇÃO {index}"
                if achievement["id"] in recommendation_ids
                else "PENDENTE"
            )
            tk.Label(
                details,
                text=badge,
                fg=(
                    OVERLAY_THEME["accent"]
                    if badge.startswith("RECOMENDAÇÃO")
                    else OVERLAY_THEME["muted"]
                ),
                bg=OVERLAY_THEME["card"],
                anchor="w",
                font=("Segoe UI", 7, "bold"),
            ).pack(fill="x")
            tk.Label(
                details,
                text=achievement["name"],
                fg=OVERLAY_THEME["text"],
                bg=OVERLAY_THEME["card"],
                anchor="w",
                justify="left",
                wraplength=max(180, self.overlay_window.winfo_width() - 120),
                font=("Segoe UI", 9, "bold"),
            ).pack(fill="x")
            tk.Label(
                details,
                text=achievement["description"],
                fg=OVERLAY_THEME["muted"],
                bg=OVERLAY_THEME["card"],
                anchor="w",
                justify="left",
                wraplength=max(180, self.overlay_window.winfo_width() - 120),
                font=("Segoe UI", 8),
            ).pack(fill="x")

    def _hide_overlay(self) -> None:
        if self.overlay_window is not None and self.overlay_window.winfo_exists():
            self.overlay_hidden = True
            self._stop_overlay_animation()
            self.overlay_window.withdraw()

    def _toggle_overlay_visibility(self) -> None:
        window = self.overlay_window
        if window is None or not window.winfo_exists():
            return
        if window.state() == "withdrawn":
            self.overlay_hidden = False
            window.deiconify()
            if self.overlay_hwnd is not None:
                win32_overlay.apply_overlay_styles(self.overlay_hwnd)
                win32_overlay.ensure_topmost(self.overlay_hwnd)
            else:
                window.lift()
            return
        self._hide_overlay()

    def _toggle_overlay_settings(self) -> None:
        if self.overlay_settings_frame is None or self.overlay_header is None:
            return
        if self.overlay_settings_visible:
            self.overlay_settings_frame.pack_forget()
            self.overlay_settings_visible = False
            return
        self.overlay_settings_frame.pack(fill="x", after=self.overlay_header)
        self.overlay_settings_visible = True
        if self.overlay_opacity_scale is not None and self.config is not None:
            self.overlay_opacity_scale.set(self.config.overlay_opacity)

    def _on_overlay_opacity_changed(self, value: str) -> None:
        opacity = max(40, min(100, int(round(float(value)))))
        if self.overlay_opacity_label is not None:
            self.overlay_opacity_label.configure(text=f"{opacity}%")
        if self.overlay_window is not None and self.overlay_window.winfo_exists():
            self.overlay_window.attributes("-alpha", opacity / 100)

    def _save_overlay_opacity(self, event: tk.Event | None = None) -> None:
        if self.config is None or self.overlay_opacity_scale is None:
            return
        opacity = int(round(self.overlay_opacity_scale.get()))
        if opacity == self.config.overlay_opacity:
            return
        updated_config = replace(self.config, overlay_opacity=opacity)
        try:
            salvar_config(updated_config)
        except OSError as error:
            messagebox.showerror(
                "Transparência do overlay",
                f"Não foi possível salvar a transparência:\n{error}",
                parent=self.overlay_window or self.root,
            )
            return
        self.config = updated_config

    def _start_overlay_move(self, event: tk.Event) -> None:
        window = self.overlay_window
        if window is None or not window.winfo_exists():
            return
        self.overlay_drag_offset = (
            event.x_root - window.winfo_x(),
            event.y_root - window.winfo_y(),
        )

    def _move_overlay(self, event: tk.Event) -> None:
        window = self.overlay_window
        if (
            window is None
            or not window.winfo_exists()
            or self.overlay_drag_offset is None
        ):
            return
        x = event.x_root - self.overlay_drag_offset[0]
        y = event.y_root - self.overlay_drag_offset[1]
        window.geometry(
            f"{window.winfo_width()}x{window.winfo_height()}{x:+d}{y:+d}"
        )

    def _start_overlay_resize(self, event: tk.Event) -> None:
        window = self.overlay_window
        if window is None or not window.winfo_exists():
            return
        self.overlay_resize_origin = (
            event.x_root,
            event.y_root,
            window.winfo_width(),
            window.winfo_height(),
        )

    def _resize_overlay(self, event: tk.Event) -> None:
        if self.overlay_resize_origin is None:
            return
        start_x, start_y, start_width, start_height = self.overlay_resize_origin
        self.overlay_resize_size = (
            max(360, start_width + event.x_root - start_x),
            max(340, start_height + event.y_root - start_y),
        )
        if self.overlay_resize_job is None:
            self.overlay_resize_job = self.root.after(
                16,
                self._apply_overlay_resize,
            )

    def _apply_overlay_resize(self) -> None:
        self.overlay_resize_job = None
        size = self.overlay_resize_size
        self.overlay_resize_size = None
        window = self.overlay_window
        if size is None or window is None or not window.winfo_exists():
            return
        width, height = size
        window.geometry(
            f"{width}x{height}{window.winfo_x():+d}{window.winfo_y():+d}"
        )

    def _finish_overlay_resize(self, event: tk.Event) -> None:
        if self.overlay_resize_job is not None:
            self.root.after_cancel(self.overlay_resize_job)
            self.overlay_resize_job = None
        self._apply_overlay_resize()
        self.overlay_resize_origin = None

    def _resize_overlay_panel(self, event: tk.Event) -> None:
        if (
            self.overlay_border_canvas is None
            or self.overlay_panel_window_id is None
        ):
            return
        self.overlay_border_canvas.itemconfigure(
            self.overlay_panel_window_id,
            width=max(1, event.width - 8),
            height=max(1, event.height - 8),
        )
        if self.overlay_status_label is not None:
            self.overlay_status_label.configure(
                wraplength=max(200, event.width - 24)
            )
        if self.overlay_rows_frame is not None:
            for card_panel in self.overlay_rows_frame.winfo_children():
                children = card_panel.content.winfo_children()
                if len(children) < 2:
                    continue
                for label in children[1].winfo_children():
                    if isinstance(label, tk.Label):
                        label.configure(wraplength=max(180, event.width - 120))
        self._draw_overlay_border()

    def _draw_overlay_border(self) -> None:
        canvas = self.overlay_border_canvas
        if canvas is None or not canvas.winfo_exists():
            return
        canvas.delete("overlay-border")
        width = canvas.winfo_width()
        height = canvas.winfo_height()
        if width < 10 or height < 10:
            return
        canvas.create_rectangle(
            1,
            1,
            width - 2,
            height - 2,
            outline=STEAM_THEME["border"],
            width=2,
            tags="overlay-border",
        )
        if not self.overlay_is_thinking:
            return

        points = []
        step_size = 8
        for x in range(2, width - 2, step_size):
            points.append((x, 2))
        for y in range(2, height - 2, step_size):
            points.append((width - 2, y))
        for x in range(width - 2, 2, -step_size):
            points.append((x, height - 2))
        for y in range(height - 2, 2, -step_size):
            points.append((2, y))
        if len(points) < 2:
            return

        palette = (
            "#ff334f",
            "#ff8c38",
            "#ffe14a",
            "#5cff70",
            "#36e8e8",
            "#438bff",
            "#b35cff",
            "#ff4fd8",
        )
        segment_count = max(8, len(points) // 7)
        start = (self.overlay_animation_step * 3) % len(points)
        for offset in range(segment_count):
            index = (start + offset) % len(points)
            next_index = (index + 1) % len(points)
            canvas.create_line(
                *points[index],
                *points[next_index],
                fill=palette[(offset // 2 + self.overlay_animation_step // 2) % len(palette)],
                width=3,
                tags="overlay-border",
            )

    def _start_overlay_animation(self) -> None:
        if self.overlay_border_canvas is None or self.overlay_animation_job is not None:
            return
        self.overlay_animation_step = 0
        self.overlay_is_thinking = True
        self._animate_overlay_border()

    def _animate_overlay_border(self) -> None:
        self.overlay_animation_job = None
        if (
            self.overlay_window is None
            or not self.overlay_window.winfo_exists()
            or self.overlay_hidden
        ):
            self._stop_overlay_animation()
            return
        self.overlay_animation_step += 1
        self._draw_overlay_border()
        self.overlay_animation_job = self.root.after(55, self._animate_overlay_border)

    def _stop_overlay_animation(self) -> None:
        self.overlay_is_thinking = False
        if self.overlay_animation_job is not None:
            self.root.after_cancel(self.overlay_animation_job)
            self.overlay_animation_job = None
        self._draw_overlay_border()

    def _schedule_overlay_position_save(self, event: tk.Event) -> None:
        if (
            event.widget is not self.overlay_window
            or self.overlay_window is None
            or self.config is None
        ):
            return
        if self.overlay_position_job is not None:
            self.root.after_cancel(self.overlay_position_job)
        self.overlay_position_job = self.root.after(
            350,
            self._save_overlay_position,
        )

    def _save_overlay_position(self) -> None:
        self.overlay_position_job = None
        window = self.overlay_window
        if (
            self.config is None
            or window is None
            or not window.winfo_exists()
        ):
            return
        x, y = window.winfo_x(), window.winfo_y()
        width, height = window.winfo_width(), window.winfo_height()
        if (x, y, width, height) == (
            self.config.overlay_x,
            self.config.overlay_y,
            self.config.overlay_width,
            self.config.overlay_height,
        ):
            return
        updated_config = replace(
            self.config,
            overlay_x=x,
            overlay_y=y,
            overlay_width=width,
            overlay_height=height,
        )
        try:
            salvar_config(updated_config)
        except OSError as error:
            self.status_var.set(f"Não foi possível salvar a posição do overlay: {error}")
            messagebox.showerror(
                "TrueConquest",
                f"Não foi possível salvar a posição do overlay:\n{error}",
                parent=window,
            )
            return
        self.config = updated_config

    def close(self) -> None:
        try:
            if self.overlay_position_job is not None:
                self.root.after_cancel(self.overlay_position_job)
            self._save_overlay_opacity()
            self._stop_overlay_animation()
            try:
                if self.hotkey_handle is not None:
                    keyboard.remove_hotkey(self.hotkey_handle)
                    self.hotkey_handle = None
            finally:
                if self.overlay_toggle_hotkey_handle is not None:
                    keyboard.remove_hotkey(self.overlay_toggle_hotkey_handle)
                    self.overlay_toggle_hotkey_handle = None
        finally:
            self.root.destroy()


def main() -> None:
    _configure_overlay_debug_logging()
    root = tk.Tk()
    GuiaConquistasApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
