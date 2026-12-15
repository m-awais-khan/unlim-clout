"""Keep two managed launches from concurrently owning the same local catalog."""
import os
from pathlib import Path


def acquire_catalog_lock(directory):
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    stream = open(path / '.backend.lock', 'a+b')
    if stream.tell() == 0:
        stream.write(b'0')
        stream.flush()
    stream.seek(0)
    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        stream.close()
        raise RuntimeError('Unlim Clout is already running for this data folder. Close that instance or choose a separate UNLIM_CLOUT_DATA_DIR.') from None
    return stream  # Closing the handle (including process exit) releases the lock.
