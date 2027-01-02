# -*- coding: utf-8 -*-
"""容器内交互式远程浏览器登录（Xvfb + 真有头 Chromium + CDP 画面/输入中继）。

用途：
  - Linux Docker 容器没有图形界面，账号密码登录遇滑块/短信验证时无法弹窗；
  - 本模块按需拉起临时虚拟屏 Xvfb，在其中启动真实有头 Chromium（规避 headless-shell
    无头指纹被风控拦截），再通过 Playwright CDP：
      * Page.startScreencast  实时采集 JPEG 画面
      * Input.dispatchMouseEvent / Input.dispatchKeyEvent / Input.insertText
        将用户在 /login 网页里的真实鼠标拖拽与键盘输入转发给浏览器
  - 前端同时支持 WebSocket 与纯 HTTP 长轮询（适配未配置 WS 升级头的 nginx 反代），
    全程在 /login 页面内完成，不依赖外挂 VNC 端口，并复用进程内 profile_lock。
"""
from __future__ import annotations

import base64
import os
import queue
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

LIVE_WIDTH = 1280
LIVE_HEIGHT = 800
_MAX_QUEUE = 512

# 常用功能键到 CDP windowsVirtualKeyCode / code 的映射
_KEY_DEFS: dict[str, tuple[int, str, str]] = {
    "Backspace": (8, "Backspace", ""),
    "Tab": (9, "Tab", "\t"),
    "Enter": (13, "Enter", "\r"),
    "Escape": (27, "Escape", ""),
    "Space": (32, "Space", " "),
    " ": (32, "Space", " "),
    "PageUp": (33, "PageUp", ""),
    "PageDown": (34, "PageDown", ""),
    "End": (35, "End", ""),
    "Home": (36, "Home", ""),
    "ArrowLeft": (37, "ArrowLeft", ""),
    "ArrowUp": (38, "ArrowUp", ""),
    "ArrowRight": (39, "ArrowRight", ""),
    "ArrowDown": (40, "ArrowDown", ""),
    "Delete": (46, "Delete", ""),
}

_BTN_NAMES = {0: "left", 1: "middle", 2: "right", "left": "left", "middle": "middle", "right": "right"}
_BTN_MASKS = {"left": 1, "right": 2, "middle": 4, "none": 0}


class VirtualDisplay:
    """Linux 容器内按需启动独立 Xvfb 虚拟屏；无 Xvfb 时优雅回退到无头模式。"""

    def __init__(self, width: int = LIVE_WIDTH + 80, height: int = LIVE_HEIGHT + 80):
        self.width = int(width)
        self.height = int(height)
        self.display: str | None = None
        self.mode: str = "headless"   # xvfb | headed | headless
        self.headed: bool = False
        self._proc: subprocess.Popen | None = None
        self._display_num: int | None = None
        self._old_display: str | None = None
        self._changed_env = False

    def __enter__(self) -> "VirtualDisplay":
        if os.name == "nt":
            # Windows 本地直接无头即可（CDP 画面照常投到网页，无需弹外部窗口抢焦点）
            self.mode = "headless"
            self.headed = False
            return self

        existing = (os.environ.get("DISPLAY") or "").strip()
        if existing:
            self.display = existing
            self.mode = "headed"
            self.headed = True
            return self

        xvfb = shutil.which("Xvfb")
        if not xvfb:
            self.mode = "headless"
            self.headed = False
            return self

        num = self._pick_display_num()
        if num is None:
            self.mode = "headless"
            self.headed = False
            return self

        disp = f":{num}"
        sock = Path(f"/tmp/.X11-unix/X{num}")
        try:
            proc = subprocess.Popen(
                [xvfb, disp, "-screen", "0", f"{self.width}x{self.height}x24",
                 "-nolisten", "tcp", "-ac"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:  # noqa: BLE001
            self.mode = "headless"
            self.headed = False
            return self

        deadline = time.time() + 4.0
        ready = False
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            if sock.exists():
                ready = True
                break
            time.sleep(0.05)

        if not ready:
            self._kill_proc(proc)
            self._cleanup_lock(num)
            self.mode = "headless"
            self.headed = False
            return self

        self._proc = proc
        self._display_num = num
        self._old_display = os.environ.get("DISPLAY")
        os.environ["DISPLAY"] = disp
        self._changed_env = True
        self.display = disp
        self.mode = "xvfb"
        self.headed = True
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._changed_env:
            if self._old_display is None:
                os.environ.pop("DISPLAY", None)
            else:
                os.environ["DISPLAY"] = self._old_display
            self._changed_env = False
        if self._proc is not None:
            self._kill_proc(self._proc)
            self._proc = None
        if self._display_num is not None:
            self._cleanup_lock(self._display_num)
            self._display_num = None

    @staticmethod
    def _pick_display_num() -> int | None:
        for num in range(99, 200):
            if not Path(f"/tmp/.X11-unix/X{num}").exists() and not Path(f"/tmp/.X{num}-lock").exists():
                return num
        return None

    @staticmethod
    def _kill_proc(proc: subprocess.Popen) -> None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _cleanup_lock(num: int) -> None:
        for p in (Path(f"/tmp/.X{num}-lock"), Path(f"/tmp/.X11-unix/X{num}")):
            try:
                if p.exists():
                    p.unlink()
            except Exception:  # noqa: BLE001
                pass


class LiveBridge:
    """线程安全的 CDP 画面缓冲与输入事件队列，供 WebSocket / HTTP 路由共同消费。"""

    def __init__(self, width: int = LIVE_WIDTH, height: int = LIVE_HEIGHT):
        self.width = int(width)
        self.height = int(height)
        self._lock = threading.Lock()
        self._frame_cond = threading.Condition(self._lock)
        self._active = False
        self._session_id = ""
        self._mode = ""
        self._frame_bytes: bytes | None = None
        self._frame_seq = 0
        self._frame_at = 0.0
        self._input_q: queue.Queue = queue.Queue(maxsize=_MAX_QUEUE)
        self._cdp = None
        self._page = None
        self._last_input_at = 0.0
        self._needs_capture = False

    def start_session(self, mode: str = "xvfb") -> str:
        sid = secrets.token_hex(8)
        with self._lock:
            self._active = True
            self._session_id = sid
            self._mode = mode
            self._frame_bytes = None
            self._frame_seq = 0
            self._frame_at = 0.0
            self._needs_capture = False
            self._drain_queue_locked()
            self._frame_cond.notify_all()
        return sid

    def _drain_queue_locked(self) -> None:
        while True:
            try:
                self._input_q.get_nowait()
            except queue.Empty:
                break

    def attach(self, ctx, page) -> None:
        """在 Playwright 线程内绑定 CDP Screencast 到目标页面。"""
        self._detach_cdp()
        self._page = page
        try:
            page.set_viewport_size({"width": self.width, "height": self.height})
        except Exception:  # noqa: BLE001
            pass
        cdp = ctx.new_cdp_session(page)
        self._cdp = cdp

        def _on_frame(params: dict) -> None:
            raw = params.get("data")
            sid = params.get("sessionId")
            if raw:
                try:
                    data = base64.b64decode(raw)
                except Exception:  # noqa: BLE001
                    data = None
                if data:
                    self._store_frame(data)
            if sid is not None and self._cdp is cdp:
                try:
                    cdp.send("Page.screencastFrameAck", {"sessionId": sid})
                except Exception:  # noqa: BLE001
                    pass

        cdp.on("Page.screencastFrame", _on_frame)
        try:
            cdp.send("Page.startScreencast", {
                "format": "jpeg",
                "quality": 78,
                "maxWidth": self.width,
                "maxHeight": self.height,
                "everyNthFrame": 1,
            })
        except Exception:  # noqa: BLE001
            pass
        self.capture_once()

    def ensure_active_page(self, ctx, page):
        """若登录后站点弹出了新标签页，自动把 CDP 切换到最新有效页。"""
        try:
            pages = [p for p in (ctx.pages or []) if not p.is_closed()]
        except Exception:  # noqa: BLE001
            return page
        if not pages:
            return page
        latest = pages[-1]
        if latest is not page:
            try:
                self.attach(ctx, latest)
                return latest
            except Exception:  # noqa: BLE001
                return page
        return page

    def capture_once(self) -> bool:
        """主动补抓一帧 JPEG（页面静止不发 screencastFrame 时保证首帧/交互后立刻可见）。"""
        cdp = self._cdp
        if cdp is None:
            return False
        try:
            res = cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 78})
            raw = (res or {}).get("data")
            if raw:
                self._store_frame(base64.b64decode(raw))
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _store_frame(self, data: bytes) -> None:
        with self._lock:
            if not self._active:
                return
            self._frame_bytes = data
            self._frame_seq += 1
            self._frame_at = time.time()
            self._frame_cond.notify_all()

    def _detach_cdp(self) -> None:
        cdp = self._cdp
        self._cdp = None
        if cdp is not None:
            try:
                cdp.send("Page.stopScreencast")
            except Exception:  # noqa: BLE001
                pass
            try:
                cdp.detach()
            except Exception:  # noqa: BLE001
                pass

    def deactivate(self) -> None:
        """线程安全地停用实时画面与输入（不碰 Playwright/CDP，可从任意线程调用）。"""
        with self._lock:
            self._active = False
            self._frame_bytes = None
            self._mode = ""
            self._drain_queue_locked()
            self._frame_cond.notify_all()

    def close(self) -> None:
        """仅在 Playwright 线程内调用：先停用并清画面缓存，再卸载 CDP 会话。"""
        self.deactivate()
        self._detach_cdp()
        self._page = None

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "liveActive": self._active,
                "liveSessionId": self._session_id if self._active else "",
                "liveWidth": self.width,
                "liveHeight": self.height,
                "liveSeq": self._frame_seq if self._active else 0,
                "liveMode": self._mode if self._active else "",
            }

    def wait_frame(self, since_seq: int = 0, timeout: float = 1.2) -> tuple[bytes | None, int, int, int, bool]:
        """阻塞等待新帧；返回 (jpeg_bytes, seq, width, height, active)。"""
        timeout = max(0.0, min(float(timeout), 3.0))
        deadline = time.time() + timeout
        with self._lock:
            while self._active:
                if self._frame_bytes is not None and self._frame_seq > since_seq:
                    return self._frame_bytes, self._frame_seq, self.width, self.height, True
                rem = deadline - time.time()
                if rem <= 0:
                    break
                self._frame_cond.wait(timeout=rem)
            return (
                self._frame_bytes if self._active else None,
                self._frame_seq if self._active else 0,
                self.width,
                self.height,
                self._active,
            )

    def enqueue(self, events: list[dict] | dict) -> int:
        """由 HTTP / WebSocket 线程调用：将用户交互事件入队。"""
        with self._lock:
            if not self._active:
                return 0
        items = events if isinstance(events, list) else [events]
        accepted = 0
        for ev in items:
            if not isinstance(ev, dict):
                continue
            ev_type = str(ev.get("type") or "").strip()
            if not ev_type:
                continue
            try:
                self._input_q.put_nowait(ev)
                accepted += 1
            except queue.Full:
                # 队列满时只丢弃最旧的普通 mousemove，绝不丢 mousedown/mouseup/按键
                try:
                    old = self._input_q.get_nowait()
                    if old.get("type") != "mousemove":
                        self._input_q.put_nowait(old)
                        break
                    self._input_q.put_nowait(ev)
                    accepted += 1
                except Exception:  # noqa: BLE001
                    break
        return accepted

    def drain_inputs(
        self,
        page,
        *,
        on_refill: Callable[[], None] | None = None,
        on_switch_pwd: Callable[[], None] | None = None,
    ) -> int:
        """在 Playwright 线程内按序回放用户鼠标/键盘事件。返回处理条数。"""
        cdp = self._cdp
        if cdp is None:
            return 0
        batch: list[dict] = []
        while len(batch) < 128:
            try:
                batch.append(self._input_q.get_nowait())
            except queue.Empty:
                break
        if not batch:
            # 若刚有过输入且超过 0.35s 没收到新帧，补抓一次防止页面静态更新漏帧
            if self._needs_capture and (time.time() - self._frame_at) > 0.35:
                self._needs_capture = False
                self.capture_once()
            return 0

        dispatched = 0
        total_delay = 0.0
        for ev in batch:
            t = str(ev.get("type") or "")
            # HTTP 批量上报的拖拽轨迹带真实时间间隔 dt(ms)，按上限温和回放保持拖拽连贯
            dt = ev.get("dt")
            if dt is not None and total_delay < 140:
                try:
                    ms = max(0.0, min(float(dt), 25.0))
                except (TypeError, ValueError):
                    ms = 0.0
                if ms >= 1.0:
                    try:
                        page.wait_for_timeout(ms)
                    except Exception:  # noqa: BLE001
                        pass
                    total_delay += ms
            try:
                self._dispatch_one(cdp, page, ev, on_refill=on_refill, on_switch_pwd=on_switch_pwd)
                dispatched += 1
            except Exception:  # noqa: BLE001
                pass

        self._last_input_at = time.time()
        self._needs_capture = True
        return dispatched

    def _clamp_xy(self, ev: dict) -> tuple[float, float]:
        try:
            x = float(ev.get("x", 0))
            y = float(ev.get("y", 0))
        except (TypeError, ValueError):
            return 0.0, 0.0
        x = max(0.0, min(x, float(self.width - 1)))
        y = max(0.0, min(y, float(self.height - 1)))
        return x, y

    @staticmethod
    def _modifiers(ev: dict) -> int:
        mods = 0
        if ev.get("altKey"):
            mods |= 1
        if ev.get("ctrlKey"):
            mods |= 2
        if ev.get("metaKey"):
            mods |= 4
        if ev.get("shiftKey"):
            mods |= 8
        return mods

    def _dispatch_one(
        self,
        cdp,
        page,
        ev: dict,
        *,
        on_refill: Callable[[], None] | None = None,
        on_switch_pwd: Callable[[], None] | None = None,
    ) -> None:
        t = str(ev.get("type") or "")
        if t in ("mousedown", "mousemove", "mouseup"):
            x, y = self._clamp_xy(ev)
            btn = _BTN_NAMES.get(ev.get("button"), "left" if t != "mousemove" else "none")
            buttons = ev.get("buttons")
            if buttons is None:
                buttons = _BTN_MASKS.get(btn, 0) if t == "mousedown" else 0
            else:
                try:
                    buttons = int(buttons)
                except (TypeError, ValueError):
                    buttons = 0
            if t == "mousemove" and buttons == 0:
                btn = "none"
            cdp_type = {"mousedown": "mousePressed", "mousemove": "mouseMoved", "mouseup": "mouseReleased"}[t]
            payload: dict[str, Any] = {
                "type": cdp_type,
                "x": x,
                "y": y,
                "button": btn,
                "buttons": buttons,
                "modifiers": self._modifiers(ev),
            }
            if t in ("mousedown", "mouseup"):
                payload["clickCount"] = max(1, int(ev.get("clickCount") or 1))
            cdp.send("Input.dispatchMouseEvent", payload)
            return

        if t == "wheel":
            x, y = self._clamp_xy(ev)
            dx = float(ev.get("deltaX") or 0)
            dy = float(ev.get("deltaY") or 0)
            cdp.send("Input.dispatchMouseEvent", {
                "type": "mouseWheel",
                "x": x,
                "y": y,
                "deltaX": dx,
                "deltaY": dy,
                "modifiers": self._modifiers(ev),
            })
            return

        if t == "text":
            txt = str(ev.get("text") or "")
            if txt:
                cdp.send("Input.insertText", {"text": txt[:200]})
            return

        if t in ("keydown", "keyup"):
            key = str(ev.get("key") or "")
            if not key:
                return
            mods = self._modifiers(ev)
            # 带 Ctrl/Meta 的快捷键（如 Ctrl+A / Ctrl+V / Backspace）走 keyEvent
            if key in _KEY_DEFS:
                vk, code, txt = _KEY_DEFS[key]
                cdp_type = "rawKeyDown" if t == "keydown" else "keyUp"
                payload = {
                    "type": cdp_type,
                    "key": " " if key == "Space" else key,
                    "code": str(ev.get("code") or code),
                    "windowsVirtualKeyCode": vk,
                    "nativeVirtualKeyCode": vk,
                    "modifiers": mods,
                }
                if t == "keydown" and txt and not (mods & 6):
                    payload["type"] = "keyDown"
                    payload["text"] = txt
                    payload["unmodifiedText"] = txt
                cdp.send("Input.dispatchKeyEvent", payload)
            elif len(key) == 1:
                if t == "keydown" and (mods & 6):
                    # Ctrl+A 等组合键
                    vk = ord(key.upper())
                    cdp.send("Input.dispatchKeyEvent", {
                        "type": "rawKeyDown",
                        "key": key,
                        "code": str(ev.get("code") or f"Key{key.upper()}"),
                        "windowsVirtualKeyCode": vk,
                        "nativeVirtualKeyCode": vk,
                        "modifiers": mods,
                    })
                elif t == "keyup" and (mods & 6):
                    vk = ord(key.upper())
                    cdp.send("Input.dispatchKeyEvent", {
                        "type": "keyUp",
                        "key": key,
                        "code": str(ev.get("code") or f"Key{key.upper()}"),
                        "windowsVirtualKeyCode": vk,
                        "nativeVirtualKeyCode": vk,
                        "modifiers": mods,
                    })
                elif t == "keydown":
                    cdp.send("Input.insertText", {"text": key})
            return

        if t == "reload":
            page.reload(wait_until="domcontentloaded", timeout=30000)
            self.capture_once()
            return

        if t == "refill" and on_refill is not None:
            on_refill()
            self.capture_once()
            return

        if t == "switch_pwd" and on_switch_pwd is not None:
            on_switch_pwd()
            self.capture_once()
            return


# ================================================================ 跨 iframe 表单探测
PWD_TAB_TEXTS = ("账户登录", "账号登录", "密码登录", "帐号登录", "普通登录", "账号密码登录")
PWD_TAB_SELECTORS = (
    ".login-tab-r a", ".login-tab-r", ".account-login", "[class*='pwd-login']",
    "[class*='password-login']", "[class*='account-login']",
)
USER_SELECTORS = (
    "#loginname", "input[name='loginname']", "#username", "input[name='username']",
    "input[name='loginName']", "input[name='mobile']",
    "input[placeholder*='账号']", "input[placeholder*='手机']", "input[placeholder*='用户名']",
    "input[type='text']", "input[type='tel']",
)
PWD_SELECTORS = (
    "#nloginpwd", "input[name='nloginpwd']", "input[name='password']",
    "#password", "input[type='password']",
)
SUBMIT_SELECTORS = (
    "#loginsubmit", "button[type='submit']", ".login-btn a", ".login-btn",
    "a[class*='login-btn']", ".submit-btn", ".btn-login",
)
VERIFY_KEYWORDS = ("滑块", "拖动", "向右滑动", "完成拼图", "短信验证", "验证码", "安全验证", "请按住滑块")


def iter_frames(page):
    """按 main_frame 优先顺序枚举当前页面所有未销毁的 frame（兼容京东内嵌登录 iframe）。"""
    seen = set()
    try:
        main = page.main_frame
        if main and not main.is_detached():
            seen.add(main)
            yield main
    except Exception:  # noqa: BLE001
        pass
    try:
        frames = list(page.frames)
    except Exception:  # noqa: BLE001
        frames = []
    for f in frames:
        if f in seen:
            continue
        try:
            if not f.is_detached():
                seen.add(f)
                yield f
        except Exception:  # noqa: BLE001
            continue


def _visible_in_frames(page, selectors):
    for frame in iter_frames(page):
        for sel in selectors:
            try:
                el = frame.query_selector(sel)
                if el and el.is_visible():
                    box = el.bounding_box()
                    if box and box["width"] >= 8 and box["height"] >= 8:
                        return frame, el
            except Exception:  # noqa: BLE001
                continue
    return None, None


def _click_text_in_frames(page, texts) -> bool:
    js = """(texts) => {
      const els = Array.from(document.querySelectorAll('a,button,div,span,li,p'));
      for (const t of texts) {
        for (const el of els) {
          const s = (el.textContent || '').trim();
          if (s === t && el.offsetParent !== null) {
            const r = el.getBoundingClientRect();
            if (r.width >= 8 && r.height >= 8) { el.click(); return t; }
          }
        }
      }
      return null;
    }"""
    for frame in iter_frames(page):
        try:
            if frame.evaluate(js, list(texts)):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def enter_password_mode(page) -> bool:
    """跨 iframe 切换到「账号/密码登录」标签（若表单已可见则直接返回 True）。"""
    _, u = _visible_in_frames(page, USER_SELECTORS[:6])
    _, p = _visible_in_frames(page, PWD_SELECTORS)
    if u is not None and p is not None:
        return True
    if _click_text_in_frames(page, PWD_TAB_TEXTS):
        return True
    _, tab = _visible_in_frames(page, PWD_TAB_SELECTORS)
    if tab is not None:
        try:
            tab.click(timeout=2500)
            return True
        except Exception:  # noqa: BLE001
            pass
    return False


def agree_checkboxes(page) -> bool:
    """跨 iframe 勾选「同意/已阅读协议」复选框。"""
    js = """() => {
      const cbs = Array.from(document.querySelectorAll("input[type='checkbox']"));
      for (const cb of cbs) {
        const box = cb.closest('label') || cb.parentElement || {};
        const lab = (box.textContent || '');
        if (/协议|同意|已阅读/.test(lab) && !cb.checked) { cb.click(); return true; }
      }
      return false;
    }"""
    for frame in iter_frames(page):
        try:
            if frame.evaluate(js):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def submit_password_form(page) -> bool:
    """跨 iframe 点击登录按钮。"""
    _, btn = _visible_in_frames(page, SUBMIT_SELECTORS)
    if btn is not None:
        try:
            btn.click(timeout=3000)
            return True
        except Exception:  # noqa: BLE001
            pass
    return _click_text_in_frames(page, ("登 录", "登录", "立即登录", "下一步"))


def fill_credentials(page, username: str, password: str) -> bool:
    """跨 iframe 填入账号和密码（兼容一步式与两步式登录表单）。"""
    _, user = _visible_in_frames(page, USER_SELECTORS)
    if user is None:
        return False
    try:
        user.click(timeout=2500)
        user.fill(username)
    except Exception:  # noqa: BLE001
        return False
    _, pwd = _visible_in_frames(page, PWD_SELECTORS)
    if pwd is None:
        submit_password_form(page)
        try:
            page.wait_for_timeout(2000)
        except Exception:  # noqa: BLE001
            pass
        _, pwd = _visible_in_frames(page, PWD_SELECTORS)
    if pwd is None:
        return False
    try:
        pwd.click(timeout=2500)
        pwd.fill(password)
    except Exception:  # noqa: BLE001
        return False
    return True


def needs_verify(page) -> bool:
    """跨 iframe 检测页面是否弹出滑块/拼图/短信等人工验证。"""
    for frame in iter_frames(page):
        try:
            body = frame.inner_text("body") or ""
        except Exception:  # noqa: BLE001
            continue
        if any(w in body for w in VERIFY_KEYWORDS):
            return True
        try:
            # 京东 jcap 滑块 DOM 兜底
            if frame.query_selector("#JDJRV-wrap-loginsubmit, .JDJRV-slide, [class*='JDJRV'], [class*='jcap']"):
                return True
        except Exception:  # noqa: BLE001
            pass
    return False
