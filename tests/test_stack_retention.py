"""
Retention of dead stack Gens.

A stack Gen that dies while a younger one is alive cannot give its bytes
back at once: the younger one lies below it on the PARI stack. These
tests check that such a dead Gen keeps no Python object alive, that its
stack bytes are reclaimed while younger Gens stay alive, and that the
reclaiming, which moves the data of the live stack Gens, leaves their
values intact.

Each case runs in a subprocess: a PARI stack left inconsistent may crash
the process, which then fails that case only.
"""

import subprocess
import sys
import textwrap

PREAMBLE = '''
import gc, sys, tracemalloc, warnings
import cypari2
pari = cypari2.Pari()

def stack():
    gc.collect()
    return int(pari.getstack())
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


def test_int_rebind_stack_flat():
    # A global rebound to a new stack Gen: the old value and the
    # temporaries die above the new value, which is alive at every moment.
    # If their bytes waited for the death of every younger Gen, the stack
    # would grow with the number of iterations.
    out = run('''
        x = None
        def body(i):
            global x
            x = pari(1234567879012345678901234567890) + i
        for i in range(1000):
            body(i)
        s1 = stack()
        for i in range(1000, 2000):
            body(i)
        s2 = stack()
        print(s1, s2)
    ''')
    s1, s2 = map(int, out[0].split())
    assert s2 == s1 and s1 < 1000, (s1, s2)


def test_window_with_cycles_stack_bounded():
    # A sliding window of ten live stack Gens, with garbage cycles
    # collected at every allocation: a Gen of the window dies above the
    # nine younger ones, so there is a live stack Gen at every moment. The
    # values have a constant size; the stack stays within three times the
    # stack of the window alone. The bytes of dead Gens are reclaimed at
    # the creation of a Gen, hence the one made before each measure,
    # after the collection has released the last cycles.
    out = run('''
        def stack():
            gc.collect()
            t = pari(2)**70
            del t
            return int(pari.getstack())
        gc.set_threshold(1)
        keep = []
        def body(i):
            a = pari(i % 100 + 1000)**50
            l = [a]
            l.append(l)
            del a, l
            keep.append(pari(i % 100 + 1001)**60)
            if len(keep) > 10:
                keep.pop(0)
        for i in range(1000):
            body(i)
        s1 = stack()
        for i in range(1000, 2000):
            body(i)
        s2 = stack()
        keep.clear()
        s0 = stack()
        window = [pari(i % 100 + 1001)**60 for i in range(10)]
        w = stack() - s0
        print(s1, s2, w)
    ''')
    s1, s2, w = map(int, out[0].split())
    assert s1 <= 3 * w and s2 <= 3 * w, (s1, s2, w)


def test_hole_then_bottom():
    # The older Gens die first: their Python objects are freed at once (a
    # younger stack Gen holding a reference to its elder would keep them
    # all), their stack bytes stay until the younger one dies, then
    # everything comes back. tracemalloc sees only the blocks allocated
    # after its start, and the thousand Gens make the objects of the
    # measure itself negligible.
    out = run('''
        s0 = stack()
        tracemalloc.start()
        olds = [pari(2)**(1000 + i) for i in range(1000)]
        b = pari(3)**1000
        s_ab = stack()
        size = sys.getsizeof(b)
        before = tracemalloc.get_traced_memory()[0]
        del olds
        freed = before - tracemalloc.get_traced_memory()[0]
        tracemalloc.stop()
        s_b = stack()
        del b
        print(freed >= 1000 * size, s_b == s_ab, stack() == s0)
    ''')
    assert out == ['True True True'], out


def test_shared_data_survives_compaction():
    # A shallow result on the stack shares the data of its arguments:
    # mkcomplex() keeps pointers to the two parts. They die above it, then
    # many creations reclaim their bytes. Moving the result over them
    # without copying the shared data first would corrupt it.
    out = run('''
        s0 = stack()
        c = pari.complex(pari(2)**300, pari(3)**300)
        on_stack = stack() > s0
        junk = None
        for k in range(2000):
            junk = pari(k)**40 + 1
        print(on_stack, int(c.real()) == 2**300, int(c.imag()) == 3**300)
    ''')
    assert out == ['True True True'], out


def test_compaction_in_callback():
    # A Python callback whose own temporaries die above its result while
    # an older Gen, created before the callback, dies inside it. The GP
    # evaluator calling back holds raw values below that older Gen:
    # reclaiming its bytes there would move live Gens over them.
    out = run('''
        old = [pari(2)**500]
        def f(x):
            old.clear()
            t = pari(x)**20
            u = t + 1
            del t
            return u - 1
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            r = pari.apply(f, pari(list(range(200))))
        print(not caught, [int(t) for t in r] == [i**20 for i in range(200)])
    ''')
    assert out == ['True True'], out


def test_gen_not_gc():
    # A Gen holds no reference to a Python object, so its type needs no
    # support of the cyclic collector: a tracked Gen costs 16 bytes more
    # and a visit at every collection.
    out = run('''
        g = pari(5)**10
        print(gc.is_tracked(g), sys.getsizeof(g))
    ''')
    assert out == ['False 48'], out


def test_zero_integer_compaction():
    # gcopy() of a t_INT of sign 0 returns gen_0 and allocates nothing: a
    # live stack Gen holding such a zero has no copy on the stack to move
    # when the bytes of an older dead Gen are reclaimed.
    out = run('''
        m = pari('Mod(0, 7)')
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            s0 = stack()
            h = pari(2)**1000
            s1 = stack()
            z = m.lift()
            on_stack = stack() - s1
            del h
            x = None
            for i in range(1000):
                x = pari(1234567879012345678901234567890) + i
            ok = z == 0 and int(z) == 0 and str(z) == '0'
            del x, z
            end = stack()
        print(on_stack, not caught, ok, end == s0)
    ''')
    assert out == ['16 True True True'], out
