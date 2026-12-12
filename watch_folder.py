"""Compatibility shim for `sacd_studio.services.watch_folder`."""

import sys as _sys
from sacd_studio.services import watch_folder as _impl

_sys.modules[__name__] = _impl
