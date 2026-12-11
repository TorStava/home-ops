"""Check the read-only scratch volume without logging restored file names."""

import os
from pathlib import Path
import stat


def raise_error(error):
    raise error


count = 0
total = 0
for directory, subdirectories, names in os.walk("/restored", onerror=raise_error):
    subdirectories[:] = [name for name in subdirectories if name != ".zfs"]
    for name in names:
        path = Path(directory) / name
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            count += 1
            total += info.st_size

message = f"Restore contains {count} regular files totalling {total} bytes"
Path("/dev/termination-log").write_text(message + "\n")
if not count or not 1024 <= total <= 1024 ** 3:
    raise SystemExit("Restored file count or size is outside the expected range")
