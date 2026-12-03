"""软件亮度/对比度处理（PRD FR-06：预览与最终保存共用同一纯函数）。"""

from __future__ import annotations

from endoscope_console.config import (
    BRIGHTNESS_MAX,
    BRIGHTNESS_MIN,
    CONTRAST_MAX,
    CONTRAST_MIN,
)


def validate_adjustment_params(brightness: int, contrast: int) -> None:
    if not (BRIGHTNESS_MIN <= brightness <= BRIGHTNESS_MAX):
        raise ValueError(
            f"亮度超出合法范围 [{BRIGHTNESS_MIN}, {BRIGHTNESS_MAX}]: {brightness}"
        )
    if not (CONTRAST_MIN <= contrast <= CONTRAST_MAX):
        raise ValueError(
            f"对比度超出合法范围 [{CONTRAST_MIN}, {CONTRAST_MAX}]: {contrast}"
        )


def build_lut(brightness: int, contrast: int) -> bytes:
    """按 PRD 公式生成 256 级查找表：out = clip((in - 128) * (1 + c/100) + 128 + b)。"""
    validate_adjustment_params(brightness, contrast)
    factor = 1.0 + (contrast / 100.0)
    lut = bytearray(256)
    for val in range(256):
        adjusted = round((val - 128) * factor + 128 + brightness)
        lut[val] = 0 if adjusted < 0 else (255 if adjusted > 255 else adjusted)
    return bytes(lut)


def adjust_brightness_contrast_bytes(
    rgb_bytes: bytes, brightness: int, contrast: int
) -> bytes:
    """对 RGB 8-bit 字节流应用软件亮度/对比度调整（O(N) 查表，零外部依赖）。"""
    validate_adjustment_params(brightness, contrast)
    if brightness == 0 and contrast == 0:
        return rgb_bytes
    lut = build_lut(brightness, contrast)
    return rgb_bytes.translate(lut)
