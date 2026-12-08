"""Small exclusive file lock surface shared by POSIX and Windows runtimes."""

import os

if os.name == "nt":
    import msvcrt

    LOCK_EX = 2
    LOCK_NB = 4
    LOCK_UN = 8

    def flock(file, operation):
        fd = file if isinstance(file, int) else file.fileno()
        position = os.lseek(fd, 0, os.SEEK_CUR)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            if operation & LOCK_UN:
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                mode = msvcrt.LK_NBLCK if operation & LOCK_NB else msvcrt.LK_LOCK
                try:
                    msvcrt.locking(fd, mode, 1)
                except OSError as exc:
                    if operation & LOCK_NB:
                        raise BlockingIOError("File is already locked") from exc
                    raise
        finally:
            os.lseek(fd, position, os.SEEK_SET)

else:
    from fcntl import LOCK_EX, LOCK_NB, LOCK_UN, flock
