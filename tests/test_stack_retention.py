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


def run(code, timeout=120):
    """
    Run ``code`` after ``PREAMBLE`` in a fresh interpreter; return its
    output lines. A run longer than ``timeout`` seconds fails the test.
    """
    source = PREAMBLE + textwrap.dedent(code)
    p = subprocess.run([sys.executable, '-P', '-c', source],
                       capture_output=True, text=True, timeout=timeout)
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


def test_shared_result_bounded():
    # A result whose two parts are the same older data, nested 30 times:
    # 31 objects of 3 words and one integer on the stack, which a walk or
    # a copy of the tree would visit 2^31 times. Reclaiming the bytes of
    # dead Gens around it must neither walk that tree at a creation (the
    # run would not end) nor copy it (the stack would not hold it).
    out = run('''
        s0 = stack()
        old = pari(3)**100
        x = pari(2)**64
        c = pari.complex(x, x)
        for _ in range(30):
            c = pari.complex(c, c)
        del old, x
        built = stack() - s0
        y = None
        for i in range(1000):
            y = pari(i % 100 + 1000)**50
        s1 = stack()
        for i in range(1000, 2000):
            y = pari(i % 100 + 1000)**50
        s2 = stack()
        print(built, s1, s2)
    ''', timeout=20)
    built, s1, s2 = map(int, out[0].split())
    assert built < 4096 and s1 == s2, (built, s1, s2)


def test_shared_result_survives_compaction():
    # Two live results that do not own their data: a nested one sharing
    # its parts, and a shallow one pointing to its two live arguments.
    # Each has dead Gens older than it, and the loop makes holes younger
    # than both. Reclaiming a hole older than such a result, or moving the
    # result without its data, would corrupt it.
    out = run('''
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            h1 = pari(2)**2000
            x = pari(7)**30
            d = pari.complex(x, x + 1)
            for _ in range(8):
                d = pari.complex(d, d)
            del h1, x
            h2 = pari(3)**2000
            a = pari(5)**40
            b = pari(11)**40
            s = pari.complex(a, b)
            del h2
            expected = [str(d), str(a), str(b), str(s)]
            junk = None
            for k in range(3000):
                junk = pari(k)**40 + 1
            first = [str(d), str(a), str(b), str(s)] == expected
            del s
            for k in range(3000):
                junk = pari(k)**40 + 1
            second = [str(d), str(a), str(b)] == expected[:3]
        print(not caught, first, second, str(a) == str(5**40))
    ''', timeout=20)
    assert out == ['True True True True'], out


def test_barrier_death_reclaims():
    # A live result sharing its parts holds back the bytes of the dead
    # Gens older than it, which may be its data. Once it is dead they are
    # reclaimed like any others. The bound: at a creation the bytes of
    # dead Gens are reclaimed unless they are below the live bytes, here
    # one value, and the value rebound since then has died; with spans of
    # at most w bytes (the value with the temporaries of its
    # computation), that is 3 w, far below the 50 dead integers of about
    # 380 bytes each.
    out = run('''
        s0 = stack()
        olds = [pari(2)**(3000 + i) for i in range(50)]
        x = pari(2)**64
        c = pari.complex(x, x)
        for _ in range(12):
            c = pari.complex(c, c)
        del x, olds
        y = None
        for i in range(1000):
            y = pari(i % 100 + 1000)**50
        del c
        for i in range(1000, 2000):
            y = pari(i % 100 + 1000)**50
        s2 = stack()
        del y
        s3 = stack()
        y = pari(1000)**50
        w = stack() - s3
        print(s2 - s0, w, s3 == s0)
    ''', timeout=20)
    used, w, empty = out[0].split()
    assert int(used) <= 3 * int(w) and empty == 'True', out


def test_shallow_shared_rebind_bounded():
    # A global rebound to a shallow result: mkcomplex() leaves three words
    # on the stack, which point to two older live Gens, so a copy of the
    # value is larger than the bytes its creation took. A dead Gen older
    # than the two parts lies above them. If such a value were never
    # copied, each rebinding would leave the bytes of the previous value
    # behind and the stack would grow with the number of iterations.
    out = run('''
        h = pari(2)**3000
        a = pari(5)**40
        b = pari(11)**40
        del h
        y = None
        for i in range(1000):
            y = pari.complex(a, b)
        s1 = stack()
        for i in range(1000, 2000):
            y = pari.complex(a, b)
        s2 = stack()
        print(s1, s2)
    ''', timeout=20)
    s1, s2 = map(int, out[0].split())
    assert s1 < 4096 and s2 < 4096 and s1 == s2, (s1, s2)


def test_pair_rebind_bounded():
    # A global rebound to a pair of results created by one PARI call: the
    # first Gen takes the bytes of both and the second none, so a copy of
    # the second is larger than the bytes counted for it. If it were never
    # copied, each rebinding would leave the previous pair behind and the
    # stack would grow with the number of iterations.
    out = run('''
        a = pari(2)
        y = None
        for i in range(1000):
            y = a.sqrtn(3)
        s1 = stack()
        for i in range(1000, 2000):
            y = a.sqrtn(3)
        s2 = stack()
        print(s1, s2)
    ''', timeout=20)
    s1, s2 = map(int, out[0].split())
    assert s1 < 4096 and s2 < 4096 and s1 == s2, (s1, s2)
