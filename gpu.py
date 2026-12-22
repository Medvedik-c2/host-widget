"""Чтение метрик NVIDIA GPU: загрузка, VRAM, температура.

Основной путь — NVML через ctypes (без зависимостей и без спавна процессов).
Fallback — nvidia-smi, если NVML недоступен. Если GPU нет — GpuReader.read() -> None.
"""
from __future__ import annotations

import ctypes
import subprocess
from ctypes import Structure, byref, c_char_p, c_uint, c_ulonglong, c_void_p
from dataclasses import dataclass

NVML_SUCCESS = 0
NVML_TEMPERATURE_GPU = 0
MB = 1024 * 1024


@dataclass
class GpuSample:
    name: str
    util: float | None          # % загрузки GPU
    temp: float | None          # °C
    mem_used_mb: float
    mem_total_mb: float

    @property
    def mem_percent(self) -> float:
        return (self.mem_used_mb / self.mem_total_mb * 100.0) if self.mem_total_mb else 0.0


class _NvmlUtilization(Structure):
    _fields_ = [("gpu", c_uint), ("memory", c_uint)]


class _NvmlMemory(Structure):
    _fields_ = [("total", c_ulonglong), ("free", c_ulonglong), ("used", c_ulonglong)]


def parse_smi_output(text: str) -> GpuSample | None:
    """Разобрать вывод `nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu --format=csv,noheader,nounits`."""
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    if not line:
        return None
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 5:
        return None

    def num(value: str) -> float | None:
        try:
            return float(value)
        except ValueError:
            return None

    util = num(parts[-4])
    used = num(parts[-3]) or 0.0
    total = num(parts[-2]) or 0.0
    temp = num(parts[-1])
    name = ", ".join(parts[:-4]) or "GPU"
    return GpuSample(name=name, util=util, temp=temp, mem_used_mb=used, mem_total_mb=total)


class NvmlSource:
    """NVML через ctypes: util/VRAM/температура без subprocess."""

    def __init__(self) -> None:
        self.lib = ctypes.WinDLL("nvml.dll")
        self.lib.nvmlErrorString.restype = c_char_p
        self._check(self.lib.nvmlInit_v2(), "nvmlInit_v2")
        count = c_uint(0)
        self._check(self.lib.nvmlDeviceGetCount_v2(byref(count)), "nvmlDeviceGetCount_v2")
        if count.value < 1:
            raise RuntimeError("NVML: no devices")
        self._handle = c_void_p()
        self._check(
            self.lib.nvmlDeviceGetHandleByIndex_v2(0, byref(self._handle)),
            "nvmlDeviceGetHandleByIndex_v2",
        )
        buf = ctypes.create_string_buffer(96)
        rc = self.lib.nvmlDeviceGetName(self._handle, buf, 96)
        self.name = buf.value.decode("utf-8", "replace") if rc == NVML_SUCCESS else "GPU"

    def _check(self, rc: int, what: str) -> None:
        if rc != NVML_SUCCESS:
            msg = self.lib.nvmlErrorString(rc)
            raise RuntimeError(f"NVML {what} failed: {rc} {msg.decode() if msg else ''}")

    def read(self) -> GpuSample | None:
        util = _NvmlUtilization()
        mem = _NvmlMemory()
        temp = c_uint(0)

        util_rc = self.lib.nvmlDeviceGetUtilizationRates(self._handle, byref(util))
        mem_rc = self.lib.nvmlDeviceGetMemoryInfo(self._handle, byref(mem))
        temp_rc = self.lib.nvmlDeviceGetTemperature(self._handle, NVML_TEMPERATURE_GPU, byref(temp))
        if mem_rc != NVML_SUCCESS:
            return None

        return GpuSample(
            name=self.name,
            util=float(util.gpu) if util_rc == NVML_SUCCESS else None,
            temp=float(temp.value) if temp_rc == NVML_SUCCESS else None,
            mem_used_mb=mem.used / MB,
            mem_total_mb=mem.total / MB,
        )

    def close(self) -> None:
        try:
            self.lib.nvmlShutdown()
        except Exception:  # noqa: BLE001
            pass


class SmiSource:
    """Fallback: nvidia-smi через subprocess."""

    QUERY = (
        "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu"
    )

    def __init__(self) -> None:
        sample = self.read()
        if sample is None:
            raise RuntimeError("nvidia-smi unavailable or returned nothing")
        self.name = sample.name

    def read(self) -> GpuSample | None:
        try:
            proc = subprocess.run(
                ["nvidia-smi", self.QUERY, "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=10, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return parse_smi_output(proc.stdout)

    def close(self) -> None:
        pass


class GpuReader:
    """Выбирает рабочий источник метрик: NVML -> nvidia-smi -> None (нет GPU)."""

    def __init__(self) -> None:
        self.source = None
        for factory in (NvmlSource, SmiSource):
            try:
                self.source = factory()
                break
            except Exception:  # noqa: BLE001
                continue

    @property
    def available(self) -> bool:
        return self.source is not None

    def read(self) -> GpuSample | None:
        if self.source is None:
            return None
        try:
            return self.source.read()
        except Exception:  # noqa: BLE001
            return None

    def close(self) -> None:
        if self.source is not None:
            self.source.close()
