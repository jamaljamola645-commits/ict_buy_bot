"""
neon_utils.py
=============
أدوات مشتركة لتقليل استهلاك Neon (CU-hours) دون تغيير منطق البوت:

  - FLUSH_INTERVAL / current_slot(): نافذة زمنية موحّدة (افتراضيًا 30 دقيقة، قابلة للضبط عبر
    متغير البيئة DB_FLUSH_INTERVAL_SECONDS). كل الكتابات غير الحرجة تتجمّع عند بداية النافذة،
    فيستيقظ الـcompute مرة واحدة لكل نافذة ثم ينام (Neon المجاني ينام بعد 5 دقائق بلا اتصال).
  - count_connection(tag): عدّاد اتصالات يُطبع في اللوج كل ساعة، لتعرف بالضبط مَن يوقظ القاعدة.
  - register_flush(fn): دوال تُنفَّذ عند إيقاف البوت (atexit + SIGTERM من Render) حتى لا تضيع
    البيانات المخزّنة مؤقتًا في الذاكرة.
"""

from __future__ import annotations
import atexit
import logging
import os
import signal
import threading
import time

log = logging.getLogger("ICT-Buy-Bot.neon_utils")

FLUSH_INTERVAL = max(60, int(os.getenv("DB_FLUSH_INTERVAL_SECONDS", "1800")))


def current_slot() -> int:
    """رقم النافذة الزمنية الحالية (ثابت لكل الملفات لأنه مبني على الساعة الجدارية)."""
    return int(time.time() // FLUSH_INTERVAL)


# ---------------------------------------------------------------- عدّاد الاتصالات
_count_lock = threading.Lock()
_counts: dict = {}
_last_report = time.time()
_REPORT_EVERY = 3600


def count_connection(tag: str) -> None:
    global _last_report
    with _count_lock:
        _counts[tag] = _counts.get(tag, 0) + 1
        now = time.time()
        if now - _last_report < _REPORT_EVERY:
            return
        snapshot = dict(_counts)
        _counts.clear()
        _last_report = now
    total = sum(snapshot.values())
    detail = ", ".join(f"{k}={v}" for k, v in sorted(snapshot.items(), key=lambda kv: -kv[1]))
    log.info(f"📊 اتصالات Neon خلال آخر ساعة: {total} ({detail})")


# ---------------------------------------------------------------- تفريغ عند الإيقاف
_flushers: list = []
_hooks_installed = False


def _run_flushers() -> None:
    for fn in list(_flushers):
        try:
            fn()
        except Exception as e:
            log.warning(f"⚠️ فشل تفريغ البيانات المؤقتة عند الإيقاف: {e}")


def register_flush(fn) -> None:
    global _hooks_installed
    _flushers.append(fn)
    if _hooks_installed:
        return
    _hooks_installed = True
    atexit.register(_run_flushers)
    try:
        prev = signal.getsignal(signal.SIGTERM)

        def _on_sigterm(signum, frame):
            _run_flushers()
            if callable(prev):
                prev(signum, frame)
            else:
                # نفس السلوك الافتراضي السابق: إنهاء فوري
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                os.kill(os.getpid(), signal.SIGTERM)

        signal.signal(signal.SIGTERM, _on_sigterm)
    except (ValueError, OSError):
        pass   # ليس الخيط الرئيسي: يكفي atexit
