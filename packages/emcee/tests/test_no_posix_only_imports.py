"""The CLI must import where fcntl does not exist (Windows).

v2.25.0's Windows build failed its `emcee --help` smoke on an unguarded
`import fcntl` in pieces.py. Run the import in a subprocess with fcntl blocked.
"""
import subprocess
import sys

import pytest


@pytest.mark.parametrize("module", ["emcee.cli", "emcee.pieces", "emcee.mlx_lock", "emcee.mlx_session"])
def test_imports_without_fcntl(module):
    code = (
        "import sys; sys.modules['fcntl'] = None\n"
        f"import {module}\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
