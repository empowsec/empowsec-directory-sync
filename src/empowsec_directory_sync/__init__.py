"""Keep EmpowSec users in sync with Microsoft Entra ID or Google Workspace.

Copyright (c) 2026 EmpowSec Corporation. MIT License.

The tool reads the people in scope from the directory, compares them with the members of your
EmpowSec company (Company API) and plans creates, updates and removals. ``plan`` (the default) only
prints that plan; ``apply`` carries it out. Removals need ``--allow-removals`` and stay within the
safety limits of the configuration.
"""

from __future__ import annotations

__version__ = "0.1.0"

__all__ = ["__version__"]
