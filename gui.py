"""Compatibility entrypoint & module shim for `sacd_studio.ui.main_window`."""

import sys as _sys

from sacd_studio.ui import main_window as _impl

if __name__ == "__main__":
    _impl.launch_gui()
else:
    _sys.modules[__name__] = _impl
