"""
Python code and Gen releases inside ``sig_on()``.

Between ``sig_on()`` and the matching ``sig_off()``, an interrupt jumps
back to ``sig_on()`` across whatever runs there. Python code running at
that point (a ``__str__``, a ``sys.stdout.write``, a garbage collection)
would be abandoned halfway, and a Gen released there must not move
``avma`` below PARI code that is still running. These tests check that
no Python code runs inside a live ``sig_on()``, that the output hooks run
with interrupts blocked, and that collections there leave the PARI stack
consistent.

Each case runs in a subprocess: a PARI stack left inconsistent may crash
the process, which then fails that case only.
"""

import subprocess
import sys
import textwrap

PREAMBLE = '''
import ctypes, gc, signal, sys, warnings
import cysignals.signals
import cypari2
from cysignals.alarm import AlarmInterrupt
pari = cypari2.Pari()

get = ctypes.pythonapi.PyCapsule_GetPointer
get.restype = ctypes.c_void_p
get.argtypes = [ctypes.py_object, ctypes.c_char_p]
cysigs = get(cysignals.signals.__pyx_capi__["cysigs"], b"cysigs_t")
# Fields of cysigs_t (cysignals/struct_signals.h): sig_on_count at offset
# 0, interrupt_received at 4, block_sigint at 12.
sig_on_count = ctypes.c_int.from_address(cysigs)
interrupt_received = ctypes.c_int.from_address(cysigs + 4)
block_sigint = ctypes.c_int.from_address(cysigs + 12)

# h() is a Python callback: call_python runs it under sig_block(), so the
# signal written here is only recorded, and the sig_unblock() that follows
# the callback raises it while the GP code calling h() is live.
def trigger():
    interrupt_received.value = int(signal.SIGALRM)

pari('(f) -> h = f;')(pari(trigger))

def interrupted(code):
    try:
        pari(code)
    except AlarmInterrupt:
        return True
    return False

LOOP = "my(s=0); for(k=1, 10, s += k^2; if(k == 5, h())); s"
'''


def run(code):
    """
    Run ``code`` after ``PREAMBLE`` in a fresh interpreter; return its
    output lines.
    """
    source = PREAMBLE + textwrap.dedent(code)
    p = subprocess.run([sys.executable, '-P', '-c', source],
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, (p.returncode, p.stderr[-4000:])
    return p.stdout.splitlines()


def test_get_var_outside_sig_on():
    # A variable name given as a Python object is converted by calling its
    # __str__: Python code that an interrupt would abandon halfway if it
    # ran inside sig_on().
    out = run('''
        counts = []
        class V:
            def __str__(self):
                counts.append(sig_on_count.value)
                return 'x'
        pari('x^2+1').Ser(V())
        pari('galoisinit(polcyclo(7))').galoissubfields(0, V())
        pari.polchebyshev(3, V())
        pari.polsubcyclo(7, 3, V())
        print(counts)
    ''')
    assert out == ['[0, 0, 0, 0]']


def test_output_hooks_blocked():
    # PARI output goes through sys.stdout.write inside the sig_on() of the
    # call that prints: an interrupt there would jump out of the Python
    # code of the hook.
    out = run('''
        seen = set()
        class Out:
            def write(self, s):
                seen.add((sig_on_count.value, block_sigint.value > 0))
                return len(s)
            def flush(self):
                pass
        real = sys.stdout
        sys.stdout = Out()
        pari('print(1)')
        pari(5).debug()
        sys.stdout = real
        print(seen)
    ''')
    assert out == ['{(1, True)}']


def test_bottom_death_in_output_hook():
    # The youngest stack Gen sits in a garbage cycle, collected by an
    # output hook, which runs under sig_block() inside the sig_on() of the
    # GP evaluation. The GP loop has allocated below that Gen and still
    # runs: resetting avma to the Gen's position would free its live data
    # (and warn about leaked bytes), so the Gen must leave the stack
    # without moving avma.
    out = run('''
        import weakref
        gc.disable()
        keep = pari(7)**50
        s0 = int(pari.getstack())
        class Sentinel:
            pass
        L = [pari(3)**100, Sentinel()]
        L.append(L)
        alive = weakref.ref(L[1])
        del L
        seen = []
        written = []
        class Out:
            def write(self, s):
                n = gc.collect()
                if n and alive() is None and not seen:
                    seen.append((sig_on_count.value, block_sigint.value))
                written.append(s)
                return len(s)
            def flush(self):
                pass
        real = sys.stdout
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            sys.stdout = Out()
            pari('for(i=1, 5, print(i))')
            sys.stdout = real
        ok = keep == pari(7)**50
        gc.collect()
        print(seen, not caught, ''.join(written) == '1\\n2\\n3\\n4\\n5\\n',
              ok, int(pari.getstack()) == s0)
    ''')
    assert out == ['[(1, 1)] True True True True'], out


def test_heap_move_in_enclosing_sig_on():
    # default(parisize) called from GP moves every stack Gen to the heap
    # inside the sig_on() of the GP evaluation, whose code owns the stack
    # below them: the Gens must leave the stack without an avma reset and
    # without a warning.
    out = run('''
        keep = [pari(i)**20 for i in range(1, 50)]
        values = [int(v) for v in keep]
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            before = int(pari.stacksize())
            pari('default(parisize, 2 * default(parisize))')
        ok = [int(v) for v in keep] == values
        gc.collect()
        print(not caught, ok, int(pari.stacksize()) > before,
              int(pari.getstack()) == 0)
    ''')
    assert out == ['True True True True'], out


def test_integer_argument_conversion():
    # Converting the Gen to a C long runs Python code with its own
    # sig_on(); nested in the caller's sig_on(), its sig_error() would jump
    # to the outer one across the Python frames, skipping the TypeError.
    out = run('''
        for f in ['bernfrac', 'bernreal', 'fibonacci']:
            for a in [pari(2.5), pari('x')]:
                try:
                    print(getattr(a, f)())
                except Exception as e:
                    print(type(e).__name__)
        print(pari(18).bernfrac())
        print(pari(10).fibonacci())
    ''')
    assert out == ['TypeError'] * 6 + ['43867/798', '55']


def test_block_reset_after_error():
    # The PARI error handler runs under sig_block() and never unblocks:
    # the jump back to sig_on() must reset block_sigint, or interrupts
    # would stay blocked after the first error.
    out = run('''
        for i in range(20):
            try:
                pari('1/0')
            except cypari2.PariError:
                pass
            else:
                raise AssertionError("no PariError")
        print(sig_on_count.value, block_sigint.value, interrupted(LOOP))
    ''')
    assert out == ['0 0 True']


def test_garbage_cycle_of_stack_gens():
    # The cyclic GC releases stack Gens out of order: the older ones leave
    # the stack while a younger Gen keeps avma down, and their space has
    # come back once that one dies. The stack may end below its start,
    # which counts the dead temporary of the creation of ``keep``.
    out = run('''
        gc.disable()
        keep = pari(7)**50
        s0 = int(pari.getstack())
        for i in range(2000):
            L = [pari(i)**10]
            L.append(L)
            del L
        young = pari(3)**100
        gc.collect()
        ok = keep == pari(7)**50 and young == pari(3)**100
        del young
        gc.collect()
        ok = ok and keep == pari(7)**50
        print(ok, int(pari.getstack()) <= s0)
    ''')
    assert out == ['True True']


def test_no_collection_in_new_gen():
    # Python >= 3.13 runs a collection at the next bytecode boundary, not
    # at the allocation that triggers it: the allocation of the Gen in
    # new_gen(), inside sig_on(), never runs one.
    out = run('''
        seen = set()
        def cb(phase, info):
            if phase == "start":
                seen.add(sig_on_count.value)
        gc.callbacks.append(cb)
        gc.set_threshold(1)
        x = pari(1)
        for i in range(20000):
            x = x + i
            y = [x]
        gc.set_threshold(700)
        gc.callbacks.remove(cb)
        print(sorted(seen))
    ''')
    assert out == ['[0]']
