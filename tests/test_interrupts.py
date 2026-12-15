"""
State of the GP evaluator after an interrupt.

An interrupt jumps back to the ``sig_on()`` of the PARI call, abandoning
the GP frames above it. These tests check that the evaluator is unwound
afterwards: the clones of ``my()`` variables and the lock on a user
function's closure are released (heap compared exactly with
``pari.getheap()``), an interrupt of a nested evaluation inside a Python
callback leaves the enclosing one intact, and an interrupt inside
``iferr`` leaves no handler pointing at an abandoned C frame.

Each case runs in a subprocess: an evaluator left inconsistent may crash
the process, which then fails that case only.

The interrupt is deterministic: the GP global ``h()`` is a Python callback
that records ``SIGALRM`` as received by cysignals, without raising it; the
``sig_unblock()`` that follows the callback raises it while the GP code
that called ``h()`` is live.
"""

import subprocess
import sys
import textwrap

PREAMBLE = '''
import ctypes, gc, signal
import cysignals.signals
import cypari2
from cysignals.alarm import AlarmInterrupt
pari = cypari2.Pari()

get = ctypes.pythonapi.PyCapsule_GetPointer
get.restype = ctypes.c_void_p
get.argtypes = [ctypes.py_object, ctypes.c_char_p]
cysigs = get(cysignals.signals.__pyx_capi__["cysigs"], b"cysigs_t")
# interrupt_received is the second int of cysigs_t, after sig_on_count
# (cysignals/struct_signals.h).
interrupt_received = ctypes.c_int.from_address(cysigs + 4)

# h() is a Python callback: call_python runs it under sig_block(), so the
# signal written here is only recorded, and the sig_unblock() that follows
# the callback raises it while the GP code calling h() is live.
def trigger():
    interrupt_received.value = int(signal.SIGALRM)

pari('(f) -> h = f;')(pari(trigger))

def heap():
    gc.collect()
    return [int(a) for a in pari.getheap()]

def interrupted(code):
    try:
        pari(code)
    except AlarmInterrupt:
        return True
    return False

N = 20
# s += k^2 has released its pointer to s before h() runs, so the PARI
# pointer lock on the clone of s is not involved.
LOOP = "my(s=0); for(k=1, 10, s += k^2; if(k == 5, h())); s"
'''


def run(code):
    """
    Run ``code`` after ``PREAMBLE`` in a fresh interpreter; return its
    output lines.
    """
    source = PREAMBLE + textwrap.dedent(code)
    p = subprocess.run([sys.executable, '-c', source], capture_output=True,
                       text=True, timeout=120)
    assert p.returncode == 0, (p.returncode, p.stderr[-4000:])
    return p.stdout.splitlines()


def test_interrupt_my_toplevel():
    out = run('''
        h0 = heap()
        for i in range(N):
            assert interrupted(LOOP)
        h1 = heap()
        for i in range(N):
            assert interrupted(LOOP)
        h2 = heap()
        print(h1 == h2, h1 == h0, pari("my(a=1, b=2); a + b") == 3)
    ''')
    assert out == ['True True True']


def test_interrupt_user_function():
    out = run('''
        h0 = heap()
        pari("f() = my(s=0); for(k=1, 10, s += k^2; if(k == 5, h())); s")
        for i in range(N):
            assert interrupted("f()")
        h1 = heap()
        for i in range(N):
            assert interrupted("f()")
        h2 = heap()
        pari("kill(f)")
        h3 = heap()
        print(h1 == h2, h3 == h0)
    ''')
    assert out == ['True True']


def test_interrupt_in_callback():
    out = run('''
        hits = 0
        def g(i):
            global hits
            if interrupted(LOOP):
                hits += 1
            return i
        outer = pari("(g, n) -> my(t = 0); for(i = 1, n, t += g(i)); t")
        G = pari(g)
        heap()
        r1 = int(outer(G, N))
        h1 = heap()
        r2 = int(outer(G, N))
        h2 = heap()
        print(r1, r2, h1 == h2, hits)
    ''')
    assert out == ['210 210 True 40']


def test_interrupt_in_iferr():
    out = run('''
        print(interrupted("iferr(h(); 1, E, 0)"))
        try:
            pari("1/0")
        except cypari2.PariError:
            print("PariError")
        print(pari("2+2"))
    ''')
    assert out == ['True', 'PariError', '4']


def test_interrupt_after_error():
    out = run('''
        ERR = "my(s=0); for(k=1, 10, s += k^2; if(k == 5, error(\\"e\\"))); s"
        # A PARI error goes through err_recover, whose evalstate_reset()
        # frees what an earlier interrupt leaked: the round ends on the
        # interrupt so that its leak shows.
        def one_round():
            try:
                pari(ERR)
            except cypari2.PariError:
                pass
            else:
                raise AssertionError("no PariError")
            assert interrupted(LOOP)
        h0 = heap()
        for i in range(N):
            one_round()
        h1 = heap()
        for i in range(N):
            one_round()
        h2 = heap()
        print(h1 == h2, h1 == h0, pari("my(a=1, b=2); a + b") == 3)
    ''')
    assert out == ['True True True']
