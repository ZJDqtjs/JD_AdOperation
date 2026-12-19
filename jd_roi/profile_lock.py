# -*- coding: utf-8 -*-
"""按账号（Chromium Profile 目录）粒度的并发锁 + 全局浏览器槽位控制。

设计原则：
1. **不同账号可并发**：每个账号有独立的 ``user_data_dir``，按规范化后的 Profile 标识
   （同目录共享一把锁）分别加锁，梓云茶跑团长时，ZJD 京东联盟查观察池、POP 店拉订单
   互不阻塞。
2. **同一账号严格串行**：所有打开持久化浏览器的任务（日常抓取、团长活动、观察池查价、
   商品页探寻、竞品搜索、行业大盘、花费一览、月度利润、广告费流水、POP 订单、
   扫码登录、登录检查、保活、导出状态）全部统一走本模块，彻底杜绝两套锁互不知情导致的
   Chromium Profile 撞车。
3. **全局并发浏览器上限**：通过 ``MAX_BROWSERS``（默认 3，可 ``JD_MAX_BROWSERS`` 配置）
   限制同时存活的 Chromium 实例数，防止内存 OOM 与同 IP 瞬时高并发触发风控。
4. **严格加锁顺序防死锁**：永远「先拿账号锁 → 再拿全局浏览器槽位」；若等待槽位超时，
   立刻释放已占用的账号锁；释放时反向「先放槽位 → 再放账号锁」。
5. **可观测与自动兜底**：记录持有线程/任务名/获取时间；若持有线程已异常退出（stale），
   下次申请同一账号锁或调用 ``reset()`` 时自动回收，防止卡死。
"""
from __future__ import annotations

import contextlib
import os
import threading
import time
from typing import Iterator

from . import settings


class ProfileBusyError(RuntimeError):
    """获取账号 Profile 锁或全局浏览器槽位超时。"""


class _SlotState:
    __slots__ = (
        "resource_id", "account", "label", "locked", "name",
        "acquired_at", "thread", "pid", "has_slot",
    )

    def __init__(self, resource_id: str, account: str, label: str):
        self.resource_id = resource_id
        self.account = account
        self.label = label
        self.locked = False
        self.name: str | None = None
        self.acquired_at: str | None = None
        self.thread: threading.Thread | None = None
        self.pid: int | None = None
        self.has_slot = False

    def is_alive(self) -> bool:
        return bool(self.thread is not None and self.thread.is_alive())

    def to_dict(self) -> dict:
        alive = self.is_alive() if self.locked else False
        return {
            "account": self.account,
            "label": self.label,
            "resourceId": self.resource_id,
            "locked": self.locked,
            "name": self.name,
            "acquiredAt": self.acquired_at,
            "thread": self.thread.name if self.thread is not None else None,
            "pid": self.pid,
            "hasSlot": self.has_slot,
            "alive": alive,
            "stale": bool(self.locked and not alive),
        }


class ProfileLockManager:
    """按账号 Profile 互斥 + 全局浏览器并发槽位管理器。"""

    def __init__(self, max_browsers: int | None = None):
        self._cond = threading.Condition(threading.Lock())
        self._max_browsers = max(int(max_browsers or settings.MAX_BROWSERS or 3), 1)
        self._active_slots = 0
        self._entries: dict[str, _SlotState] = {}
        self._waiters: dict[str, int] = {}
        self._slot_waiters = 0

    @property
    def max_browsers(self) -> int:
        with self._cond:
            return self._max_browsers

    def set_max_browsers(self, limit: int) -> None:
        """动态调整全局并发浏览器上限（主要供测试/运行期调优使用）。"""
        with self._cond:
            self._max_browsers = max(int(limit), 1)
            self._cond.notify_all()

    @staticmethod
    def _resolve(account: str | None) -> tuple[str, str, str]:
        """解析 (resource_id, account_key, display_label)。

        相同 ``user_data_dir`` 的账号会映射到同一个 ``resource_id``，确保不会撞同一个目录。
        """
        raw = str(account or "").strip()
        acc = None
        try:
            if not raw:
                acc = settings.get_account(None)
            else:
                for a in settings.ACCOUNTS:
                    if a.get("key") == raw:
                        acc = a
                        break
        except Exception:  # noqa: BLE001
            acc = None
        if isinstance(acc, dict):
            key = str(acc.get("key") or raw or settings.MAIN_ACCOUNT)
            label = str(acc.get("label") or key)
            udir = str(acc.get("user_data_dir") or settings.default_profile_dir(key))
            res_id = f"dir:{os.path.normpath(os.path.abspath(udir))}"
            return res_id, key, label
        key = raw or settings.MAIN_ACCOUNT or "main"
        return f"acc:{key}", key, key

    def _reap_stale_locked(self) -> int:
        """在持 ``_cond`` 锁的前提下，回收持有线程已死（stale）的锁与槽位。"""
        reaped = 0
        for st in self._entries.values():
            if st.locked and not st.is_alive():
                if st.has_slot:
                    self._active_slots = max(self._active_slots - 1, 0)
                st.locked = False
                st.has_slot = False
                st.name = None
                st.acquired_at = None
                st.thread = None
                st.pid = None
                reaped += 1
        if reaped:
            self._cond.notify_all()
        return reaped

    def acquire(
        self,
        account: str | None = None,
        timeout: float = 0.0,
        name: str = "",
        use_slot: bool = True,
    ) -> bool:
        """获取指定账号的 Profile 锁（及可选的全局浏览器并发槽位）。"""
        res_id, key, label = self._resolve(account)
        deadline = time.monotonic() + max(float(timeout), 0.0)
        cur_thread = threading.current_thread()
        owner_name = name or cur_thread.name
        with self._cond:
            st = self._entries.get(res_id)
            if st is None:
                st = _SlotState(res_id, key, label)
                self._entries[res_id] = st
            else:
                st.account = key
                st.label = label
            waiting_acc = False
            waiting_slot = False
            try:
                while True:
                    self._reap_stale_locked()
                    account_free = not st.locked
                    slot_free = (not use_slot) or (self._active_slots < self._max_browsers)
                    if account_free and slot_free:
                        st.locked = True
                        st.name = owner_name
                        st.acquired_at = settings.now_iso()
                        st.thread = cur_thread
                        st.pid = os.getpid()
                        st.has_slot = bool(use_slot)
                        if use_slot:
                            self._active_slots += 1
                        return True
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        return False
                    if not account_free and not waiting_acc:
                        self._waiters[res_id] = self._waiters.get(res_id, 0) + 1
                        waiting_acc = True
                    if account_free and not slot_free and not waiting_slot:
                        self._slot_waiters += 1
                        waiting_slot = True
                    self._cond.wait(timeout=min(rem, 0.3))
            finally:
                if waiting_acc:
                    cur_w = self._waiters.get(res_id, 0) - 1
                    if cur_w <= 0:
                        self._waiters.pop(res_id, None)
                    else:
                        self._waiters[res_id] = cur_w
                if waiting_slot:
                    self._slot_waiters = max(self._slot_waiters - 1, 0)

    def release(self, account: str | None = None) -> None:
        """释放指定账号的 Profile 锁（幂等，未持有时静默返回）。"""
        res_id, _key, _label = self._resolve(account)
        with self._cond:
            st = self._entries.get(res_id)
            if st is None or not st.locked:
                return
            if st.has_slot:
                self._active_slots = max(self._active_slots - 1, 0)
            st.locked = False
            st.has_slot = False
            st.name = None
            st.acquired_at = None
            st.thread = None
            st.pid = None
            self._cond.notify_all()

    def wait_idle(self, account: str | None = None, timeout: float = 180.0) -> bool:
        """等待指定账号的 Profile 锁变空闲（不占用全局浏览器槽位）。"""
        res_id, _key, _label = self._resolve(account)
        deadline = time.monotonic() + max(float(timeout), 0.0)
        with self._cond:
            while True:
                self._reap_stale_locked()
                st = self._entries.get(res_id)
                if st is None or not st.locked:
                    return True
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                self._cond.wait(timeout=min(rem, 0.5))

    def busy_reason(self, account: str | None = None) -> str:
        """生成面向用户的占用原因说明（区分同账号占用 vs 全局并发已满）。"""
        res_id, _key, label = self._resolve(account)
        with self._cond:
            self._reap_stale_locked()
            st = self._entries.get(res_id)
            if st is not None and st.locked:
                who = st.name or (st.thread.name if st.thread else "其他任务")
                return f"账号「{label}」的浏览器正被「{who}」占用，请稍候重试"
            if self._active_slots >= self._max_browsers:
                holders = [
                    f"{e.label}({e.name or '运行中'})"
                    for e in self._entries.values()
                    if e.locked and e.has_slot
                ]
                detail = f"：{'、'.join(holders)}" if holders else ""
                return (f"当前并发浏览器已达上限（{self._active_slots}/{self._max_browsers}"
                        f"{detail}），请稍候重试")
            return f"账号「{label}」浏览器繁忙，请稍候重试"

    @contextlib.contextmanager
    def hold(
        self,
        account: str | None = None,
        timeout: float = 180.0,
        name: str = "",
        use_slot: bool = True,
        err_prefix: str = "",
    ) -> Iterator[None]:
        """上下文管理器：进入时按账号加锁，退出（含异常）时必释放。"""
        if not self.acquire(account=account, timeout=timeout, name=name, use_slot=use_slot):
            msg = self.busy_reason(account)
            if err_prefix:
                msg = f"{err_prefix}（{msg}）"
            raise ProfileBusyError(msg)
        try:
            yield
        finally:
            self.release(account)

    def is_locked(self, account: str | None = None) -> bool:
        """检查指定账号（或 account=None 时任意账号）是否被锁。"""
        with self._cond:
            self._reap_stale_locked()
            if account is None:
                return any(st.locked for st in self._entries.values())
            res_id, _key, _label = self._resolve(account)
            st = self._entries.get(res_id)
            return bool(st is not None and st.locked)

    def should_yield(self, account: str | None = None) -> bool:
        """热保活中的空闲浏览器调用：是否有其它任务正在等待该账号锁或全局浏览器槽位。"""
        with self._cond:
            if self._slot_waiters > 0:
                return True
            if account is None:
                return bool(self._waiters)
            res_id, _key, _label = self._resolve(account)
            return self._waiters.get(res_id, 0) > 0

    def lock_info(self, account: str | None = None) -> dict:
        """查看指定账号或全部账号的 Profile 锁快照。"""
        with self._cond:
            self._reap_stale_locked()
            if account is not None:
                res_id, key, label = self._resolve(account)
                st = self._entries.get(res_id)
                if st is None:
                    return {
                        "account": key, "label": label, "resourceId": res_id,
                        "locked": False, "name": None, "acquiredAt": None,
                        "thread": None, "pid": None, "hasSlot": False,
                        "alive": False, "stale": False,
                    }
                return st.to_dict()
            return {
                "maxBrowsers": self._max_browsers,
                "activeBrowsers": self._active_slots,
                "accounts": {
                    st.account: st.to_dict()
                    for st in self._entries.values()
                    if st.locked
                },
            }

    def reset(self, account: str | None = None, force: bool = False) -> int:
        """解锁卡死的 Profile 锁；默认只清 stale，force=True 强制释放。返回释放数量。"""
        released = 0
        with self._cond:
            targets = list(self._entries.values())
            if account is not None:
                res_id, _key, _label = self._resolve(account)
                st = self._entries.get(res_id)
                targets = [st] if st is not None else []
            for st in targets:
                if not st.locked:
                    continue
                if not force and st.is_alive():
                    continue
                if st.has_slot:
                    self._active_slots = max(self._active_slots - 1, 0)
                st.locked = False
                st.has_slot = False
                st.name = None
                st.acquired_at = None
                st.thread = None
                st.pid = None
                released += 1
            if released:
                self._cond.notify_all()
        return released


# 全局单例
MANAGER = ProfileLockManager()


def acquire(
    account: str | None = None,
    timeout: float = 0.0,
    name: str = "",
    use_slot: bool = True,
) -> bool:
    return MANAGER.acquire(account=account, timeout=timeout, name=name, use_slot=use_slot)


def release(account: str | None = None) -> None:
    MANAGER.release(account=account)


def wait_idle(account: str | None = None, timeout: float = 180.0) -> bool:
    return MANAGER.wait_idle(account=account, timeout=timeout)


def hold(
    account: str | None = None,
    timeout: float = 180.0,
    name: str = "",
    use_slot: bool = True,
    err_prefix: str = "",
):
    return MANAGER.hold(
        account=account, timeout=timeout, name=name,
        use_slot=use_slot, err_prefix=err_prefix,
    )


def is_locked(account: str | None = None) -> bool:
    return MANAGER.is_locked(account=account)


def lock_info(account: str | None = None) -> dict:
    return MANAGER.lock_info(account=account)


def reset(account: str | None = None, force: bool = False) -> int:
    return MANAGER.reset(account=account, force=force)


def busy_reason(account: str | None = None) -> str:
    return MANAGER.busy_reason(account=account)


def should_yield(account: str | None = None) -> bool:
    return MANAGER.should_yield(account=account)


@contextlib.contextmanager
def hold_compat(
    lock_obj,
    account: str | None = None,
    timeout: float = 300.0,
    name: str = "",
    err_prefix: str = "",
) -> Iterator[None]:
    """兼容助手：支持新的 ProfileLockManager（默认），也兼容测试传入的旧 threading.Lock。"""
    if lock_obj is None:
        with MANAGER.hold(account=account, timeout=timeout, name=name, err_prefix=err_prefix):
            yield
        return
    if isinstance(lock_obj, ProfileLockManager):
        with lock_obj.hold(account=account, timeout=timeout, name=name, err_prefix=err_prefix):
            yield
        return
    # 兼容旧的 threading.Lock / 自定义 lock 对象
    if not lock_obj.acquire(timeout=timeout):
        msg = err_prefix or "浏览器 Profile 被占用，请稍后重试"
        raise ProfileBusyError(msg)
    try:
        yield
    finally:
        try:
            lock_obj.release()
        except Exception:  # noqa: BLE001
            pass
