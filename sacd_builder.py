"""Compatibility shim for `sacd_studio.core.sacd_builder`."""

import sys as _sys
from sacd_studio.core import sacd_builder as _impl

_sys.modules[__name__] = _impl
