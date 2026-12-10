"""让 ``python -m ztnotify`` 可以直接运行。

真正的逻辑都在 :mod:`ztnotify.cli`，这里只做转发并把返回码交给 shell。
"""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
