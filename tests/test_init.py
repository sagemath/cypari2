#*****************************************************************************
#  Distributed under the terms of the GNU General Public License (GPL)
#  as published by the Free Software Foundation; either version 2 of
#  the License, or (at your option) any later version.
#                  https://www.gnu.org/licenses/
#*****************************************************************************
"""
The first ``Pari()`` of a process builds the table of primes in
``__cinit__``: each case runs in a new Python process.
"""

import subprocess
import sys
import textwrap

import pytest


def run(code):
    """Run ``code`` in a new Python process and return its output."""
    out = subprocess.run(
        [sys.executable, "-P", "-c", textwrap.dedent(code)],
        capture_output=True, text=True, check=True, timeout=120,
    )
    return out.stdout.split()


@pytest.mark.parametrize("call", [
    "Pari(factorlimit=65536)",
    "Pari(8000000, 0, 500000, 65536)",
])
def test_first_pari_with_factorlimit(call):
    assert run(f"""
        from cypari2 import Pari
        pari = {call}
        print(pari.default("factorlimit"), pari.default("primelimit"))
    """) == ["65536", "500000"]


@pytest.mark.parametrize("call, error", [
    ("Pari(maxprime=-1)", "OverflowError"),
    ("Pari(factorlimit='x')", "TypeError"),
    ("Pari(maxprime=2**30)", "ValueError"),
])
def test_wrong_first_pari_leaves_pari_usable(call, error):
    assert run(f"""
        from cypari2 import Pari
        try:
            {call}
        except {error}:
            print("raised")
        pari = Pari()
        print(pari("2 + 2"), pari.default("primelimit"))
    """) == ["raised", "4", "500000"]
