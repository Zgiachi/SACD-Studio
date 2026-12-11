"""Compatibility shim for `sacd_studio.core.dsd_reader`."""

import sys as _sys
from sacd_studio.core import dsd_reader as _impl

_sys.modules[__name__] = _impl
