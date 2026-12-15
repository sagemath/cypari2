"""
Memory management for Gens on the PARI stack or the heap
********************************************************
"""

# ****************************************************************************
#       Copyright (C) 2016 Luca De Feo <luca.defeo@polytechnique.edu>
#       Copyright (C) 2018 Jeroen Demeyer <J.Demeyer@UGent.be>
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 2 of the License, or
# (at your option) any later version.
#                  https://www.gnu.org/licenses/
# ****************************************************************************

cimport cython

from cpython.ref cimport PyObject, _Py_REFCNT

from libc.stdlib cimport realloc, free

from cysignals.signals cimport sig_on, sig_off, sig_block, sig_unblock

from .gen cimport Gen, Gen_new
from .paridecl cimport (avma, pari_mainstack, gnil, gcopy,
                        is_universal_constant, is_on_stack,
                        isclone, gclone, gclone_refc,
                        gsizeword, gerepile,
                        paristack_setsize)

from warnings import warn


cdef extern from *:
    int sig_on_count "cysigs.sig_on_count"


# The registry of the Gens on the PARI stack: one entry per Gen created
# on the stack, oldest first. Since the stack grows down, the positions
# decrease along the array.
#
# The span of entry i is [entries[i].sp, entry_top(i)): the bytes that
# its PARI call left on the stack, the GEN of the Gen among them.
#
# ``gen`` is a borrowed pointer: the registry keeps no Gen alive, and
# Gen.__dealloc__ removes the Gen from it. Only the youngest Gen can
# give its span back at once, by raising avma. A Gen that dies while a
# younger one is alive leaves a hole: an entry whose ``gen`` is NULL,
# whose span stays in use until the entries below it are popped or
# copied over it (compact_stack()).
#
# The youngest entry is never a hole: a death pops the holes that it
# leaves at the end of the array.
cdef struct StackEntry:
    pari_sp sp
    PyObject* gen

cdef enum:
    INITIAL_CAPACITY = 64

# The array holds one entry per stack Gen, dead or alive. It doubles
# when full, and is released by move_gens_to_heap() once empty if it grew
# beyond INITIAL_CAPACITY.
cdef StackEntry* entries = NULL
cdef Py_ssize_t n_entries = 0
cdef Py_ssize_t capacity = 0

# Sum of the spans of the holes, and index of the oldest hole (-1 if
# there is none).
cdef size_t dead_bytes = 0
cdef Py_ssize_t min_dead = -1

# The top of the PARI stack as after_resize() last saw it
cdef pari_sp known_top = 0


# A running GP evaluator can hold raw stack values below the last Python Gen.
# Preserve that part of the stack while it calls back into Python.
cdef pari_sp callback_stack_limit = 0

cdef inline pari_sp clamp_position(pari_sp pos) noexcept:
    if callback_stack_limit and pos > callback_stack_limit:
        return callback_stack_limit
    return pos


cdef inline pari_sp entry_top(Py_ssize_t i) noexcept:
    """
    Return the upper end of the span of entry ``i``. With ``i`` the
    number of entries, this is the position of the youngest entry.
    """
    if i > 0:
        return entries[i - 1].sp
    return known_top


cdef int grow_entries() except -1:
    global entries, capacity
    cdef Py_ssize_t new_capacity = INITIAL_CAPACITY
    if capacity:
        new_capacity = 2 * capacity
    # Blocked: a Gen may be created inside sig_on(), and a jump out of
    # realloc() would corrupt the C heap. The new array is recorded
    # before sig_unblock(), which jumps if an interrupt is pending.
    sig_block()
    cdef StackEntry* p = <StackEntry*>realloc(
        entries, new_capacity * sizeof(StackEntry))
    if p is not NULL:
        entries = p
        capacity = new_capacity
    sig_unblock()
    if p is NULL:
        raise MemoryError("cannot register a new Gen on the PARI stack")
    return 0


cdef void remove_from_pari_stack(Gen self) noexcept:
    """
    Remove ``self``, which is on the PARI stack, from the registry.

    The youngest Gen is popped with the holes above it, and ``avma`` is
    reset, unless inside ``sig_on()``. Any other Gen leaves a hole and
    ``avma`` does not move. This allocates nothing and never jumps.
    """
    global avma, n_entries, dead_bytes, min_dead
    cdef Py_ssize_t i = self.stack_slot - 1
    cdef pari_sp pos = clamp_position(entries[i].sp)
    self.stack_slot = 0
    if i != n_entries - 1:
        entries[i].gen = NULL
        dead_bytes += entry_top(i) - entries[i].sp
        if min_dead < 0 or i < min_dead:
            min_dead = i
        return
    n_entries -= 1
    while n_entries > 0 and entries[n_entries - 1].gen is NULL:
        n_entries -= 1
        dead_bytes -= entry_top(n_entries) - entries[n_entries].sp
    if min_dead >= n_entries:
        min_dead = -1
    if sig_on_count:
        # The PARI code running inside sig_on() owns the stack below this
        # Gen: avma must not move, and scratch data there is no leak. The
        # space comes back at the next reset_avma() after sig_off().
        # Blocked counts too: a collection run by Python code under
        # sig_block() (an output hook) may release a stack Gen while the
        # PARI code below it is still running.
        return
    # The registry is consistent from here on: warn() runs Python code.
    if pos != avma:
        if avma > pos:
            print("ERROR: inconsistent avma when removing Gen from PARI stack")
            print(f"Expected: 0x{pos:x}")
            print(f"Actual:   0x{avma:x}")
        else:
            warn(f"cypari2 leaked {pos - avma} bytes on the PARI stack",
                 RuntimeWarning, stacklevel=2)
    reset_avma()


cdef inline Gen Gen_stack_new(GEN x):
    """
    Allocate and initialize a new instance of ``Gen`` wrapping
    a GEN on the PARI stack.
    """
    global n_entries
    # Grown before Gen_new(): a failure then leaves no Gen to undo.
    if n_entries == capacity:
        grow_entries()
    z = Gen_new(x, <GEN>avma)
    # The registry is read after Gen_new(): Gens released by its
    # allocation have been popped or marked by then.
    cdef pari_sp sz = z.sp()
    cdef pari_sp sn = entry_top(n_entries)
    entries[n_entries].sp = sz
    entries[n_entries].gen = <PyObject*>z
    n_entries += 1
    z.stack_slot = n_entries
    if sz > sn:
        raise SystemError(f"objects on PARI stack in invalid order (first: 0x{sz:x}; next: 0x{sn:x})")
    return z


cdef void reset_avma() noexcept:
    """
    Reset PARI stack pointer to remove unused stuff from the PARI stack.

    Note that the actual data remains on the stack. Therefore, it is
    safe to use as long as no further PARI functions are called.
    """
    # NOTE: this can be called with an exception set (the error handler
    # does that)!
    global avma
    avma = clamp_position(entry_top(n_entries))


cdef void clear_stack() noexcept:
    """
    Call ``sig_off()`` and clean the PARI stack.
    """
    sig_off()
    reset_avma()


cdef void compact_stack() noexcept:
    """
    Reclaim the holes: copy the live Gens from the oldest hole on over
    the span that they and the holes occupy.

    This must be called outside ``sig_on()`` and outside a Python
    callback of the GP evaluator, with a hole of positive span and
    ``avma`` at the position of the youngest entry. It moves the data of
    the stack Gens: a ``GEN`` read from one of them before the call is
    stale after it.

    It works on the PARI stack only: no ``malloc``, no PARI error (the
    room for the copies is checked first), hence no ``sig_on()``. Outside
    ``sig_on()`` an interrupt is only recorded, so none comes between
    the move and the update of the Gens.
    """
    global n_entries, dead_bytes, min_dead
    cdef Py_ssize_t i, j
    cdef pari_sp top = entry_top(min_dead)
    cdef pari_sp tetpil = avma
    cdef size_t words = 0
    cdef size_t dec
    cdef PyObject* p
    cdef GEN g

    # gsizeword() bounds what gcopy() allocates. Without room for the
    # copies, leave the holes: a stack that full moves its Gens to the
    # heap.
    for i in range(min_dead, n_entries):
        p = entries[i].gen
        if p is not NULL:
            words += gsizeword((<Gen>p).g)
    if words * sizeof(long) > avma - pari_mainstack.bot:
        return

    # Deep copies, oldest first, below everything. The live data is not
    # moved in place: a GEN may share data with an older one, which is
    # then a hole that the move overwrites, whereas a copy points to
    # nothing outside itself. The copy also drops the scratch data that
    # the PARI call left in the span.
    #
    # The entries are rewritten in place: entries[min_dead] is a hole, so
    # the write index j stays behind the read index i.
    j = min_dead
    for i in range(min_dead, n_entries):
        p = entries[i].gen
        if p is NULL:
            continue
        g = gcopy((<Gen>p).g)
        (<Gen>p).g = g
        if avma <= <pari_sp>g < tetpil:
            entries[j].sp = avma
            entries[j].gen = p
            j += 1
        else:
            # gcopy() of a t_INT of sign 0 returns gen_0 and allocates
            # nothing: the Gen leaves the stack as a universal constant.
            (<Gen>p).address = NULL
            (<Gen>p).stack_slot = 0

    # Move the copies, which fill [avma, tetpil), up to end at ``top``,
    # and shift the pointers inside them.
    dec = top - tetpil
    gerepile(top, tetpil, NULL)
    for i in range(min_dead, j):
        entries[i].sp += dec
        (<Gen>entries[i].gen).g = <GEN>(<pari_sp>(<Gen>entries[i].gen).g + dec)
        (<Gen>entries[i].gen).address = <GEN>entries[i].sp
        (<Gen>entries[i].gen).stack_slot = i + 1
    n_entries = j
    dead_bytes = 0
    min_dead = -1


cdef int move_gen_to_heap(Gen self) except -1:
    """
    Move ``self``, which is on the PARI stack, to the PARI heap.

    The younger Gens stay on the stack: unless ``self`` is the youngest,
    its span becomes a hole.
    """
    sig_on()
    self.g = gclone(self.g)
    sig_off()
    # Removed after sig_off(), so that it resets avma unless an enclosing
    # sig_on() owns the stack below.
    remove_from_pari_stack(self)
    self.address = self.g
    return 0


cdef int move_gens_to_heap(pari_sp lim) except -1:
    """
    Move some/all Gens from the PARI stack to the heap, youngest first.

    If lim == -1, move everything. Otherwise, keep moving as long as
    avma <= lim.
    """
    global entries, capacity
    while avma <= lim and n_entries > 0:
        move_gen_to_heap(<Gen>entries[n_entries - 1].gen)
    if n_entries == 0 and capacity > INITIAL_CAPACITY:
        # Blocked: this may run inside the sig_on() of a GP evaluation
        # that resizes the stack, and a jump out of free() would corrupt
        # the C heap. The array is forgotten before sig_unblock(), which
        # jumps if an interrupt is pending.
        sig_block()
        free(entries)
        entries = NULL
        capacity = 0
        sig_unblock()


cdef int move_gens_above_to_heap(Gen boundary) except -1:
    """Move stack Gens above ``boundary`` (or all if it was cloned)."""
    # fixGEN() or an automatic heap move can already have taken the
    # boundary off the stack.  In that case, stabilize the remaining
    # stack too: the callback may have created more Gens after that move.
    # The holes above the boundary are popped along the way.
    while (n_entries > 0 and
           entries[n_entries - 1].gen is not <PyObject*>boundary):
        move_gen_to_heap(<Gen>entries[n_entries - 1].gen)


cdef int before_resize() except -1:
    """
    Prepare for resizing the PARI stack

    This must be called before reallocating the PARI stack
    """
    if callback_stack_limit:
        raise RuntimeError("cannot resize the PARI stack during a Python callback")
    move_gens_to_heap(-1)
    if known_top != pari_mainstack.top:
        raise RuntimeError("cannot resize PARI stack here")


cdef int set_pari_stack_size(size_t size, size_t sizemax) except -1:
    """
    Safely set the PARI stack size
    """
    before_resize()
    sig_on()
    paristack_setsize(size, sizemax)
    sig_off()
    after_resize()


cdef void after_resize() noexcept:
    """
    This must be called after reallocating the PARI stack
    """
    global known_top
    known_top = pari_mainstack.top


cdef Gen new_gen(GEN x):
    """
    Create a new ``Gen`` from a ``GEN``. Except if `x` is ``gnil``, then
    return ``None`` instead.

    Also call ``sig_off``() and clear the PARI stack.
    """
    sig_off()
    if x is gnil:
        reset_avma()
        return None
    return new_gen_noclear(x)


cdef new_gens2(GEN x, GEN y):
    """
    Create a 2-tuple of new ``Gen``s from 2 ``GEN``s.

    Also call ``sig_off``() and clear the PARI stack.
    """
    sig_off()
    global avma
    av = avma
    # No reclaiming at the first Gen: it would copy over y or move it to
    # the heap and free the stack under y. The second creation reclaims
    # for both.
    g1 = new_gen_impl(x, False)
    # Restore avma in case that remove_from_pari_stack() was called
    avma = av
    g2 = new_gen_impl(y, True)
    return (g1, g2)


cdef Gen new_gen_noclear(GEN x):
    """
    Create a new ``Gen`` from a ``GEN``.

    Outside ``sig_on()``, this may move the data of every Gen on the PARI
    stack, on the stack or to the heap: a ``GEN`` read from a stack Gen
    before the call is stale after it, and so is any other data on the
    stack that is not held by a Gen.
    """
    return new_gen_impl(x, True)


cdef Gen new_gen_impl(GEN x, bint reclaim):
    """
    Create a new ``Gen`` from a ``GEN``. If ``reclaim`` is false, no
    stack space is reclaimed, so that the data on the stack stays where
    it is.
    """
    if not is_on_stack(x):
        reset_avma()
        if is_universal_constant(x):
            return Gen_new(x, NULL)
        elif isclone(x):
            gclone_refc(x)
            return Gen_new(x, x)
        raise SystemError("new_gen() argument not on PARI stack, not on PARI heap and not a universal constant")

    z = Gen_stack_new(x)

    # Inside sig_on(), the running PARI code owns the stack below the
    # Gens: nothing is moved.
    if not reclaim or sig_on_count:
        return z

    # Reclaim the holes once they make half of the stack from the oldest
    # one down: the bytes copied are then at most the bytes reclaimed, so
    # the copying is amortized by the allocations that made the holes,
    # and the stack in use stays below twice the live bytes. Not inside a
    # Python callback of the GP evaluator, whose raw values may lie below
    # the oldest hole: the copies would overwrite them.
    if (dead_bytes and not callback_stack_limit and
            2 * dead_bytes >= entry_top(min_dead) - avma):
        compact_stack()

    # If we used over half of the PARI stack, move all Gens to the heap
    if (pari_mainstack.top - avma) >= pari_mainstack.size // 2:
        try:
            move_gens_to_heap(-1)
        except MemoryError:
            pass

    return z


cdef Gen clone_gen(GEN x):
    x = gclone(x)
    clear_stack()
    return Gen_new(x, x)


cdef Gen clone_gen_noclear(GEN x):
    x = gclone(x)
    return Gen_new(x, x)


@cython.no_gc
cdef class DetachGen:
    """
    Destroy a :class:`Gen` but keep the ``GEN`` which is inside it.

    The typical usage is as follows:

    1. Creates the ``DetachGen`` object from a :class`Gen`.

    2. Removes all other references to that :class:`Gen`.

    3. Call the ``detach`` method to retrieve the ``GEN`` (or a copy of
       it if the original was not on the stack).
    """
    def __init__(self, s):
        self.source = s

    cdef GEN detach(self) except NULL:
        src = <Gen?>self.source

        # Whatever happens, delete self.source
        self.source = None

        # Delete src safely, keeping it available as GEN
        cdef GEN res = src.g
        if is_on_stack(res):
            # Verify that we hold the only reference to src
            if _Py_REFCNT(<PyObject*>src) != 1:
                raise SystemError("cannot detach a Gen which is still referenced")
        elif is_universal_constant(res):
            pass
        else:
            # Make a copy to the PARI stack
            res = gcopy(res)

        # delete src but do not change avma
        global avma
        cdef pari_sp av = avma
        avma = src.sp()  # Avoid a warning when deallocating
        del src
        avma = av
        return res
