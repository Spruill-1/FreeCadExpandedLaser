#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
"""
run_tests.py — Run LaserLap test suite inside FreeCADCmd.

Usage:
    /path/to/FreeCADCmd run_tests.py [pytest-args...]

Or from the build directory:
    cd /path/to/FreeCADNesting/build
    bin/FreeCADCmd /path/to/LaserLap/run_tests.py -v
"""

import os
import sys

# Ensure LaserLap root is on path
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

# Verify FreeCAD is available
try:
    import FreeCAD
    import Part
except ImportError:
    print("ERROR: FreeCAD/Part not importable. Run this via FreeCADCmd:")
    print(f"  /path/to/FreeCADCmd {__file__}")
    sys.exit(1)

# Run pytest
try:
    import pytest
except ImportError:
    print("ERROR: pytest not installed. Installing...")
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "pytest"])
    import pytest

test_dir = os.path.join(ROOT, "tests")
exit_code = pytest.main([test_dir] + sys.argv[1:])
sys.exit(exit_code)
