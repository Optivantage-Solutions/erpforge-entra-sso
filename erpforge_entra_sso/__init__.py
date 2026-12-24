# SPDX-License-Identifier: Apache-2.0
import importlib.util

if importlib.util.find_spec("odoo") is not None:
    from . import controllers, models

    __all__ = ["controllers", "models"]
else:
    __all__ = []
