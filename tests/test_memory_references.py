"""
Ownership of the references stored into containers by ``Gen.__setitem__``.

Each case runs in a subprocess: a Gen pointing to freed memory may crash
the process, which then fails that case only. The PARI heap is measured
with ``pari.getheap()`` (blocks and words), compared exactly.
The file also covers the removal of a stack ``Gen`` from the PARI stack.
"""

import subprocess
import sys
import textwrap

PREAMBLE = '''
import gc
import cypari2
pari = cypari2.Pari()

def heap():
    gc.collect()
    return [int(a) for a in pari.getheap()]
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


def test_vector_read_survives_overwrite():
    out = run('''
        start = heap()
        v = pari([0, 0])
        v[0] = pari(2)**100
        t = next(iter(v))
        v[0] = 1
        print(t == 2**100)
        print(v)
        del t, v
        print(heap() == start)
    ''')
    assert out == ['True', '[1, 0]', 'True']


def test_matrix_entry_survives_column_overwrite():
    out = run('''
        start = heap()
        M = pari.matrix(2, 2)
        c = pari('[5,6]~') * pari(10)**30
        M[0] = c
        del c
        e = M[0, 0]
        M[0] = pari('[1,2]~')
        print(e == 5 * 10**30)
        print(M)
        del e, M
        print(heap() == start)
    ''')
    assert out == ['True', '[1, 0; 2, 0]', 'True']


def test_overwrite_loops():
    # The heap is measured after the same last value in both rounds, so
    # that the size of the value held by the slot does not depend on i.
    out = run('''
        v = pari.vector(3)
        M = pari.matrix(2, 2, [1, 2, 3, 4])
        L = pari.List([1, 2, 3])

        def loop(r):
            for i in r:
                v[0] = pari(i)**100
                M[0, 0] = pari(i)**100
                L[0] = pari(i)**100
            v[0] = M[0, 0] = L[0] = pari(7)**100
            return heap()

        h1 = loop(range(1000))
        h2 = loop(range(1000, 2000))
        print(h1 == h2)
        print(v[0] == M[0, 0] == L[0] == 7**100)
    ''')
    assert out == ['True', 'True']


def test_self_assignment():
    out = run('''
        v = pari([0])
        v[0] = pari(2)**100
        for i in range(100):
            v[0] = v[0]
        h1 = heap()
        for i in range(100):
            v[0] = v[0]
        print(heap() == h1)
        print(v[0] == 2**100)
    ''')
    assert out == ['True', 'True']


def test_shared_value():
    out = run('''
        start = heap()
        v = pari([0, 0])
        w = pari([1, 2])
        v[0] = w
        v[1] = w
        v[0] = 0
        w[0] = 7
        print(v[1])
        del v, w
        print(heap() == start)
    ''')
    assert out == ['[7, 2]', 'True']


def test_matrix_entry_after_write_through_column():
    out = run('''
        M = pari.matrix(2, 2, [1, 2, 3, 4])
        M[0, 0] = 7
        M[0][0] = 8
        print(M[0, 0])
        print(M)
    ''')
    assert out == ['8', '[8, 2; 3, 4]']


def test_vector_entry_after_write_through_iterated_entry():
    out = run('''
        v = pari([[1, 2], [3, 4]])
        v[0][0]
        r = list(v)[0]
        r[0] = 9
        print(v[0][0])
        print(v)
    ''')
    assert out == ['9', '[[9, 2], [3, 4]]']


def test_matrix_entry_after_write_through_column_read():
    out = run('''
        M = pari.matrix(2, 2, [1, 2, 3, 4])
        M[0, 0]
        c = M[0]
        c[0] = 5
        print(M[0, 0])
        print(M)
    ''')
    assert out == ['5', '[5, 2; 3, 4]']


def test_listput_leak():
    out = run('''
        def f(i):
            L = pari.List()
            L.listput(pari(i)**100)
        f(0)
        start = heap()
        for i in range(100):
            f(i)
        print(heap() == start)
    ''')
    assert out == ['True']


def test_listinsert_leak():
    out = run('''
        def f(i):
            L = pari.List()
            L.listinsert(pari(i)**100, 1)
        f(0)
        start = heap()
        for i in range(100):
            f(i)
        print(heap() == start)
    ''')
    assert out == ['True']


def test_mapput_leak():
    out = run('''
        def f(i):
            M = pari('Map()')
            M.mapput(i, pari(i)**100)
        f(0)
        start = heap()
        for i in range(100):
            f(i)
        print(heap() == start)
    ''')
    assert out == ['True']


def test_list_setitem_constant_leak():
    out = run('''
        def f():
            L = pari.List([1, 2, 3])
            L[0] = 0
        f()
        start = heap()
        for i in range(100):
            f()
        print(heap() == start)
    ''')
    assert out == ['True']


def test_listput_on_list_with_stack_data():
    out = run('''
        start = heap()
        L = pari.List([1, 2, 3])
        L.listput(5)
        print(L)
        del L
        print(heap() == start)
    ''')
    assert out == ['List([1, 2, 3, 5])', 'True']


def test_stack_gen_dies_inside_sig_on():
    # No path of cypari2 frees a stack Gen inside an unblocked sig_on(),
    # while a Cython caller can. The case raises sig_on_count by hand;
    # it is the first field of cysigs_t (cysignals/struct_signals.h).
    out = run('''
        import ctypes
        import cysignals.signals
        get = ctypes.pythonapi.PyCapsule_GetPointer
        get.restype = ctypes.c_void_p
        get.argtypes = [ctypes.py_object, ctypes.c_char_p]
        capsule = cysignals.signals.__pyx_capi__["cysigs"]
        count = ctypes.c_int.from_address(get(capsule, b"cysigs_t"))

        keep = pari(7)**50
        before = pari.getstack()
        x = pari(3)**100
        count.value += 1
        try:
            del x
        finally:
            count.value -= 1
        print(pari.getstack() > before)
        y = pari(5)**10
        del y
        print(pari.getstack() == before)
        print(keep == pari(7)**50)
    ''')
    assert out == ['True', 'True', 'True']
