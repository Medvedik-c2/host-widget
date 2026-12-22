"""Тесты виджета: парсинг nvidia-smi, расчёт VRAM, цвета уровней, живой замер (если есть GPU)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gpu  # noqa: E402
import widget  # noqa: E402


SMI_LINE = "NVIDIA GeForce RTX 5050 Laptop GPU, 0, 315, 8151, 48.44\n"


def test_parse_smi_output_full():
    s = gpu.parse_smi_output(SMI_LINE)
    assert s is not None
    assert s.name == "NVIDIA GeForce RTX 5050 Laptop GPU"
    assert s.util == 0.0
    assert s.mem_used_mb == 315.0
    assert s.mem_total_mb == 8151.0
    assert s.temp == pytest.approx(48.44)
    assert s.mem_percent == pytest.approx(315 / 8151 * 100, rel=1e-3)


def test_parse_smi_output_handles_na():
    s = gpu.parse_smi_output("NVIDIA L40S, [N/A], 1000, 46068, [N/A]")
    assert s is not None
    assert s.util is None
    assert s.temp is None
    assert s.mem_used_mb == 1000.0


def test_parse_smi_output_empty():
    assert gpu.parse_smi_output("") is None
    assert gpu.parse_smi_output("   \n") is None
    assert gpu.parse_smi_output("garbage") is None


def test_mem_percent_zero_total():
    s = gpu.GpuSample(name="x", util=0, temp=0, mem_used_mb=0, mem_total_mb=0)
    assert s.mem_percent == 0.0


def test_level_color_thresholds():
    assert widget.level_color(10) == widget.GREEN
    assert widget.level_color(60) == widget.YELLOW
    assert widget.level_color(90) == widget.RED
    # температурный режим: порог жёлтого 75, красного 85
    assert widget.level_color(70, temp_mode=True) == widget.GREEN
    assert widget.level_color(80, temp_mode=True) == widget.YELLOW
    assert widget.level_color(90, temp_mode=True) == widget.RED


@pytest.mark.skipif(not gpu.GpuReader().available, reason="GPU/NVML/nvidia-smi недоступны")
def test_live_gpu_read():
    reader = gpu.GpuReader()
    try:
        sample = reader.read()
    finally:
        reader.close()
    assert sample is not None
    assert sample.mem_total_mb > 0
    assert 0 <= sample.mem_percent <= 100
    assert sample.temp is None or 0 < sample.temp < 120
