"""Advisory byte locks for the room's stores, on Windows and POSIX alike.

Windows keeps the original msvcrt.locking on one byte at the current position.
POSIX (macOS, Linux) uses fcntl.flock, which locks the open file itself and
ignores the position. Callers keep the handle open across their critical
section, exactly as they did with msvcrt.

lock(fd, blocking=True) mirrors msvcrt.LK_LOCK: it retries for about ten
seconds and then raises OSError. lock(fd, blocking=False) mirrors LK_NBLCK and
raises at once when another holder has the lock.
"""
import os
import sys
import time

if sys.platform == "win32":
    import msvcrt

    def lock(fd, blocking=True):
        msvcrt.locking(fd, msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)

    def unlock(fd):
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl
    import errno

    RETRY_S = 10.0      # msvcrt.LK_LOCK's own retry window, kept so callers see the same timeout
    STEP_S = 0.05

    def lock(fd, blocking=True):
        deadline = time.monotonic() + RETRY_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EACCES):
                    raise
                if not blocking or time.monotonic() >= deadline:
                    raise
                time.sleep(STEP_S)

    def unlock(fd):
        fcntl.flock(fd, fcntl.LOCK_UN)
