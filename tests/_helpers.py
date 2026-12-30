"""Shared setup for the unit tests: import the scripts and keep every test off the real home."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


class IsolatedHome(unittest.TestCase):
    """Each test gets its own NORTH_STAR_HOME and HERMES_HOME, and no TypeSafe key, so nothing
    reads or writes the developer's real files and nothing can reach the network with a key."""

    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp(prefix="north-star-unit-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        env = mock.patch.dict(os.environ, {"NORTH_STAR_HOME": str(self.home),
                                           "HERMES_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        for name in ("TYPESAFE_API_KEY", "TYPESAFE_BASE_URL", "JEV_MODEL", "JEV_THRESHOLD",
                     "JEV_SCORE_FLOOR", "JEV_TIMEOUT", "NORTH_STAR_JUDGE"):
            os.environ.pop(name, None)
