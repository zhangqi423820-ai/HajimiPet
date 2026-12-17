"""轻量级全局键鼠实时动作感知器（Windows ctypes，零第三方依赖）。

隐私与安全原则：
- 所有键位与鼠标信号仅在本地内存中实时透传给本机 127.0.0.1 前端用于驱动 Live2D BongoCat 模型，
  绝不写日志、绝不落盘、绝不入库、绝不上传网络。
"""

import asyncio
import sys
from typing import Awaitable, Callable, Dict, Any, List, Optional, Tuple

if sys.platform == "win32":
    import ctypes

    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    _USER32 = ctypes.windll.user32
else:
    _POINT = None
    _USER32 = None

# 常用 Windows 虚拟键码（覆盖 BongoCat config.json 与 Live2D 按键参数）
_WATCH_VKS: Tuple[int, ...] = (
    8, 9, 13, 16, 17, 18, 20, 27, 32,
    37, 38, 39, 40,
    *range(48, 58),   # 0-9
    *range(65, 91),   # A-Z
    91,               # Win
    *range(96, 112),  # Numpad 0-9, *, +, -, ., /
    *range(112, 124), # F1-F12
    144,              # NumLock
    160, 161, 162, 163, 164, 165,  # L/R Shift, Ctrl, Alt
    186, 187, 188, 189, 190, 191, 192,
    219, 220, 221, 222,
)


def poll_input_snapshot(scan_keyboard: bool = True) -> Tuple[List[int], bool, bool, bool, float, float]:
    """返回 (pressed_vks, ml, mr, mm, mx, my)。当 scan_keyboard=False 时跳过全部虚拟键码扫描。"""
    if _USER32 is None:
        return [], False, False, False, 0.5, 0.5

    if scan_keyboard:
        get_state = _USER32.GetAsyncKeyState
        ml = (get_state(0x01) & 0x8000) != 0
        mr = (get_state(0x02) & 0x8000) != 0
        mm = (get_state(0x04) & 0x8000) != 0
        pressed = [vk for vk in _WATCH_VKS if (get_state(vk) & 0x8000) != 0]
    else:
        ml = mr = mm = False
        pressed = []

    mx, my = 0.5, 0.5
    try:
        pt = _POINT()
        if _USER32.GetCursorPos(ctypes.byref(pt)):
            vx = _USER32.GetSystemMetrics(76)
            vy = _USER32.GetSystemMetrics(77)
            vw = _USER32.GetSystemMetrics(78) or _USER32.GetSystemMetrics(0) or 1920
            vh = _USER32.GetSystemMetrics(79) or _USER32.GetSystemMetrics(1) or 1080
            mx = max(0.0, min(1.0, (pt.x - vx) / float(vw)))
            my = max(0.0, min(1.0, (pt.y - vy) / float(vh)))
    except Exception:
        pass

    return pressed, ml, mr, mm, round(mx, 3), round(my, 3)


async def run_input_watcher(
    has_clients_fn: Callable[[], bool],
    broadcast_fn: Callable[[Dict[str, Any]], Awaitable[None]],
    get_mode_fn: Optional[Callable[[], str]] = None,
) -> None:
    """后台协程：按模型能力分档采样。
    - full（BongoCat 键鼠模型）：约 30Hz 扫描键盘 + 鼠标；
    - cursor_only（通用 Live2D 模型）：关闭虚拟键码扫描，约 18Hz 仅采样鼠标位置。
    """
    last_vks: Tuple[int, ...] = ()
    last_ml = False
    last_mr = False
    last_mm = False
    last_mx = 0.5
    last_my = 0.5

    while True:
        try:
            if not has_clients_fn():
                if last_vks or last_ml or last_mr or last_mm:
                    last_vks = ()
                    last_ml = last_mr = last_mm = False
                await asyncio.sleep(0.35)
                continue

            mode = get_mode_fn() if get_mode_fn else "cursor_only"
            scan_kb = mode == "full"
            vks, ml, mr, mm, mx, my = poll_input_snapshot(scan_keyboard=scan_kb)
            vks_tuple = tuple(vks)
            move_thresh = 0.01 if scan_kb else 0.012
            moved = abs(mx - last_mx) >= move_thresh or abs(my - last_my) >= move_thresh
            changed = (
                vks_tuple != last_vks
                or ml != last_ml
                or mr != last_mr
                or mm != last_mm
                or moved
            )

            if changed:
                last_vks = vks_tuple
                last_ml, last_mr, last_mm = ml, mr, mm
                if moved:
                    last_mx, last_my = mx, my
                await broadcast_fn(
                    {
                        "type": "input_activity",
                        "vks": vks,
                        "key_down": len(vks) > 0,
                        "mouse_down": ml or mr or mm,
                        "ml": ml,
                        "mr": mr,
                        "mm": mm,
                        "mx": mx,
                        "my": my,
                    }
                )
            await asyncio.sleep(0.033 if scan_kb else 0.055)
        except asyncio.CancelledError:
            break
        except Exception:
            await asyncio.sleep(0.5)
