"""Crash points: a crash run kills its own process with SIGKILL at one chosen place."""

import os
import signal

POINTS = ("before_llm", "after_llm", "after_refund", "after_save")

# (step, point) where this run should crash, or None if it shouldn't.
_crash_at = None


def set_crash_at(step, point):
    global _crash_at
    check_point(point)
    _crash_at = (step, point)


def crash_point(point, step):
    check_point(point)
    if _crash_at == (step, point):
        os.kill(os.getpid(), signal.SIGKILL)


def check_point(point):
    # A misspelled point would never match, so the crash would silently not happen.
    if point not in POINTS:
        raise ValueError(f"Unknown crash point {point!r}. Known points: {', '.join(POINTS)}.")
