"""Мини-виджет для Windows: CPU, RAM, GPU (загрузка/VRAM/температура) в реальном времени.

Окно без рамки, поверх всех окон, перетаскивается мышью, позиция запоминается.
Запуск:  pythonw widget.py   (или run_widget.bat — без консоли)
"""
from __future__ import annotations

import argparse
import ctypes
import json
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

import psutil

from gpu import GpuReader, GpuSample

BASE_DIR = Path(__file__).resolve().parent
POS_PATH = BASE_DIR / "pos.json"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# --- геометрия и палитра ---------------------------------------------------- #
W, H = 280, 188
PAD = 12
ROW_Y0 = 34
ROW_STEP = 36
BAR_H = 6

BG = "#1b1b1f"
BAR_BG = "#33333a"
FG = "#e8e8ea"
MUTED = "#9aa0a6"
GREEN = "#43a047"
YELLOW = "#f9a825"
RED = "#e53935"

FONT_TITLE = ("Segoe UI", -12)
FONT_LABEL = ("Segoe UI", -13, "bold")
FONT_VALUE = ("Segoe UI", -13)
FONT_CLOSE = ("Segoe UI", -15)


def enable_dpi_awareness() -> None:
    """Чтобы окно было чётким на HiDPI-мониторах."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:  # noqa: BLE001
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass


def level_color(percent: float, *, temp_mode: bool = False) -> str:
    """Цвет бара/значения по уровню: зелёный -> жёлтый -> красный."""
    if temp_mode:
        if percent >= 85.0:
            return RED
        if percent >= 75.0:
            return YELLOW
        return GREEN
    if percent >= 85.0:
        return RED
    if percent >= 60.0:
        return YELLOW
    return GREEN


# --- фоновые источники ------------------------------------------------------ #
def read_cpu_temp() -> float | None:
    """Температура CPU (°C).

    Windows: ACPI thermal zones через CIM (PowerShell). Linux: psutil sensors.
    Это температура зоны материнской платы/CPU, доступная без доп. софта.
    """
    if sys.platform != "win32":
        sensors_fn = getattr(psutil, "sensors_temperatures", None)
        if sensors_fn is None:
            return None
        try:
            vals = [e.current for entries in sensors_fn().values() for e in entries if e.current]
            return round(max(vals), 1) if vals else None
        except Exception:  # noqa: BLE001
            return None

    cmd = (
        "Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature "
        "| Select-Object -ExpandProperty CurrentTemperature"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            capture_output=True, text=True, timeout=20, check=False,
            creationflags=CREATE_NO_WINDOW,
        )
        temps = []
        for token in proc.stdout.split():
            token = token.strip()
            if token.isdigit():
                # децикельвины -> °C
                temps.append(int(token) / 10.0 - 273.15)
        return round(max(temps), 1) if temps else None
    except Exception:  # noqa: BLE001
        return None


class TempPoller(threading.Thread):
    """Опрашивает температуру CPU в фоне (PowerShell небыстрый — раз в 10 сек)."""

    def __init__(self, interval: float = 10.0) -> None:
        super().__init__(daemon=True)
        self.interval = interval
        self.value: float | None = None

    def run(self) -> None:
        while True:
            self.value = read_cpu_temp()
            time.sleep(self.interval)


class GpuPoller(threading.Thread):
    """Опрашивает GPU в фоне, чтобы UI не подвисал (особенно на nvidia-smi fallback)."""

    def __init__(self, interval: float = 1.0) -> None:
        super().__init__(daemon=True)
        self.interval = interval
        self.value: GpuSample | None = None
        self.reader = GpuReader()

    def run(self) -> None:
        while True:
            sample = self.reader.read()
            if sample is not None:
                self.value = sample
            time.sleep(self.interval)


# --- виджет ------------------------------------------------------------------ #
class Widget:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self._drag = {"x": 0, "y": 0, "moved": False}
        self.topmost = True

        self.gpu_poller = GpuPoller(interval=1.0)
        self.temp_poller = TempPoller(interval=10.0)
        self.gpu_poller.start()
        self.temp_poller.start()

        self._setup_window()
        self._build_canvas()
        self._bind_events()
        psutil.cpu_percent(interval=None)  # прогрев счётчика CPU
        self.tick()

    # -- окно ---------------------------------------------------------------- #
    def _setup_window(self) -> None:
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.93)
        self.root.configure(bg=BG)

        pos = self._load_pos()
        self.root.geometry(f"{W}x{H}+{pos[0]}+{pos[1]}")

    def _load_pos(self) -> tuple[int, int]:
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        default = (sw - W - 24, 24)
        try:
            data = json.loads(POS_PATH.read_text(encoding="utf-8"))
            x, y = int(data["x"]), int(data["y"])
            if 0 <= x <= sw - 40 and 0 <= y <= sh - 40:
                return x, y
        except Exception:  # noqa: BLE001
            pass
        return default

    def _save_pos(self) -> None:
        try:
            self.root.update_idletasks()
            POS_PATH.write_text(
                json.dumps({"x": self.root.winfo_x(), "y": self.root.winfo_y()}),
                encoding="utf-8",
            )
        except Exception:  # noqa: BLE001
            pass

    # -- отрисовка ----------------------------------------------------------- #
    def _build_canvas(self) -> None:
        self.canvas = tk.Canvas(
            self.root, width=W, height=H, bg=BG, highlightthickness=0, bd=0,
        )
        self.canvas.pack(fill="both", expand=True)

        host = socket.gethostname()
        self.canvas.create_text(
            PAD, 11, text=host, anchor="w", fill=MUTED, font=FONT_TITLE,
        )
        self.canvas.create_text(
            W - PAD, 11, text="\u2715", anchor="e", fill=MUTED, font=FONT_CLOSE,
        )

        self.rows: dict[str, dict] = {}
        for i, key in enumerate(("CPU", "RAM", "GPU", "VRAM")):
            y = ROW_Y0 + i * ROW_STEP
            self.canvas.create_text(
                PAD, y, text=key, anchor="w", fill=FG, font=FONT_LABEL,
            )
            value = self.canvas.create_text(
                W - PAD, y, text="...", anchor="e", fill=FG, font=FONT_VALUE,
            )
            y0, y1 = y + 13, y + 13 + BAR_H
            self.canvas.create_rectangle(
                PAD, y0, W - PAD, y1, fill=BAR_BG, outline="",
            )
            fill = self.canvas.create_rectangle(PAD, y0, PAD, y1, fill=GREEN, outline="")
            self.rows[key] = {"value": value, "fill": fill, "y0": y0, "y1": y1}

    def _set_row(self, key: str, text: str, percent: float, color: str) -> None:
        row = self.rows[key]
        self.canvas.itemconfigure(row["value"], text=text, fill=color)
        pct = max(0.0, min(100.0, percent))
        width = (W - 2 * PAD) * pct / 100.0
        self.canvas.coords(row["fill"], PAD, row["y0"], PAD + width, row["y1"])

    # -- события ------------------------------------------------------------- #
    def _bind_events(self) -> None:
        c = self.canvas
        c.bind("<Button-1>", self._on_press)
        c.bind("<B1-Motion>", self._on_drag)
        c.bind("<ButtonRelease-1>", self._on_release)
        c.bind("<Button-3>", self._on_right_click)

    def _on_press(self, event: tk.Event) -> None:
        # клик по крестику
        if event.x >= W - 26 and event.y <= 26:
            self.close()
            return
        self._drag = {"x": event.x, "y": event.y, "moved": False}

    def _on_drag(self, event: tk.Event) -> None:
        x = self.root.winfo_x() + event.x - self._drag["x"]
        y = self.root.winfo_y() + event.y - self._drag["y"]
        self.root.geometry(f"+{x}+{y}")
        self._drag["moved"] = True

    def _on_release(self, _event: tk.Event) -> None:
        if self._drag["moved"]:
            self._save_pos()

    def _on_right_click(self, event: tk.Event) -> None:
        menu = tk.Menu(self.root, tearoff=0)
        self.topmost_var = tk.BooleanVar(value=self.topmost)
        menu.add_checkbutton(
            label="Поверх всех окон", variable=self.topmost_var,
            command=self._toggle_topmost,
        )
        menu.add_separator()
        menu.add_command(label="Выход", command=self.close)
        menu.tk_popup(event.x_root, event.y_root)

    def _toggle_topmost(self) -> None:
        self.topmost = bool(self.topmost_var.get())
        self.root.attributes("-topmost", self.topmost)

    def close(self) -> None:
        self._save_pos()
        try:
            self.gpu_poller.reader.close()
        finally:
            self.root.destroy()

    # -- обновление ---------------------------------------------------------- #
    def tick(self) -> None:
        try:
            self._refresh()
        except Exception:  # noqa: BLE001 — не роняем виджет из-за одного сбоя
            pass
        self.root.after(1000, self.tick)

    def _refresh(self) -> None:
        cpu = psutil.cpu_percent(interval=None)
        vm = psutil.virtual_memory()
        gpu: GpuSample | None = self.gpu_poller.value
        cpu_temp = self.temp_poller.value

        # CPU: загрузка + температура (ACPI); цвет — по температуре, если она есть
        temp_txt = f"{cpu_temp:.0f}\u00b0C" if cpu_temp is not None else "\u2014"
        cpu_color = level_color(cpu_temp, temp_mode=True) if cpu_temp is not None else level_color(cpu)
        self._set_row("CPU", f"{cpu:.0f}% \u00b7 {temp_txt}", cpu, cpu_color)

        # RAM: процент + заполнение в GB
        used_gb = vm.used / 1024 ** 3
        total_gb = vm.total / 1024 ** 3
        self._set_row(
            "RAM", f"{vm.percent:.0f}% \u00b7 {used_gb:.1f}/{total_gb:.1f} GB",
            vm.percent, level_color(vm.percent),
        )

        # GPU / VRAM
        if gpu is None:
            self._set_row("GPU", "n/a", 0.0, MUTED)
            self._set_row("VRAM", "n/a", 0.0, MUTED)
            return

        util = gpu.util if gpu.util is not None else 0.0
        if gpu.temp is not None:
            self._set_row(
                "GPU", f"{util:.0f}% \u00b7 {gpu.temp:.0f}\u00b0C", util,
                level_color(gpu.temp, temp_mode=True),
            )
        else:
            self._set_row("GPU", f"{util:.0f}%", util, level_color(util))

        mem_pct = gpu.mem_percent
        self._set_row(
            "VRAM", f"{gpu.mem_used_mb / 1024:.1f}/{gpu.mem_total_mb / 1024:.1f} GB",
            mem_pct, level_color(mem_pct),
        )


# --- CLI ---------------------------------------------------------------------- #
def print_snapshot() -> int:
    """Один замер в консоль (для проверки без GUI)."""
    reader = GpuReader()
    try:
        cpu = psutil.cpu_percent(interval=1.0)
        vm = psutil.virtual_memory()
        gpu = reader.read()
        cpu_temp = read_cpu_temp()
        print(f"CPU   {cpu:.1f}%   temp={cpu_temp if cpu_temp is not None else 'n/a'}")
        print(f"RAM   {vm.percent:.1f}%   {vm.used / 1024**3:.1f}/{vm.total / 1024**3:.1f} GB")
        if gpu is None:
            print("GPU   n/a (NVML/nvidia-smi не найдены)")
        else:
            print(
                f"GPU   {gpu.name}: util={gpu.util if gpu.util is not None else 'n/a'}%   "
                f"temp={gpu.temp if gpu.temp is not None else 'n/a'}\u00b0C   "
                f"VRAM {gpu.mem_used_mb:.0f}/{gpu.mem_total_mb:.0f} MB ({gpu.mem_percent:.1f}%)"
            )
    finally:
        reader.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Виджет CPU/RAM/GPU для Windows")
    parser.add_argument("--snapshot", action="store_true", help="напечатать один замер и выйти")
    args = parser.parse_args(argv)

    if args.snapshot:
        return print_snapshot()

    enable_dpi_awareness()
    root = tk.Tk()
    Widget(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
