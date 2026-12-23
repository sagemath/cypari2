#*****************************************************************************
#  Distributed under the terms of the GNU General Public License (GPL)
#  as published by the Free Software Foundation; either version 2 of
#  the License, or (at your option) any later version.
#                  https://www.gnu.org/licenses/
#*****************************************************************************
"""
The first ``Pari()`` of a process starts PARI and builds the table of
primes: each case runs in a new Python process.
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


def test_raised_factorlimit_rebuilds_product_of_primes():
    # 1022117 = 1009 * 1013 is coprime to the product of the primes up
    # to 1000 and below 10000^2: PARI returns it as a prime if
    # factorlimit is raised without the product. The table of primes
    # of the first call is larger than the default maxprime of the
    # second one, which then has no other reason to rebuild it.
    assert run("""
        from cypari2 import Pari
        pari = Pari(maxprime=10**6, factorlimit=1000)
        pari = Pari(factorlimit=10000)
        print(pari.default("factorlimit"))
        print(pari(1022117).factor())
        print(pari(1022117).moebius())
    """) == ["10000", "[1009,", "1;", "1013,", "1]", "1"]


def test_first_pari_with_large_factorlimit():
    # The product of the primes up to 5*10^6 does not fit in the stack
    # PARI is started with. primelimit goes first: PARI 2.17 raises it
    # to factorlimit when the latter is read.
    assert run("""
        from cypari2 import Pari
        pari = Pari(size=10**8, factorlimit=5*10**6)
        print(pari.default("primelimit"), pari.default("factorlimit"))
        print(pari(1022117).factor())
    """) == ["500000", "5000000", "[1009,", "1;", "1013,", "1]"]


def test_failed_factorlimit_keeps_the_former_one():
    # Where the product of the primes up to 10^7 overflows the default
    # stack, factorlimit and the product stay as they were.
    assert run("""
        from cypari2 import Pari, PariError
        pari = Pari()
        expected = pari.default("factorlimit")
        try:
            Pari(factorlimit=10**7)
            expected = 10**7
        except PariError:
            pass
        print(pari.default("factorlimit") == expected)
        print(pari(1022117).factor())
    """) == ["True", "[1009,", "1;", "1013,", "1]"]


@pytest.mark.parametrize("factorlimit", [0, 1, 2, 3])
def test_first_pari_with_tiny_factorlimit(factorlimit):
    # The product of the primes starts at 3: a table built for less left
    # it empty, and factoring crashed.
    assert run(f"""
        from cypari2 import Pari
        pari = Pari(factorlimit={factorlimit})
        print(pari.default("factorlimit"))
        print(pari(1022117).factor())
        pari = Pari(factorlimit=10000)
        print(pari(1022117).factor())
    """) == [str(factorlimit)] + ["[1009,", "1;", "1013,", "1]"] * 2
