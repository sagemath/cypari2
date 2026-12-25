# Save and restore the enclosing cysignals frame across Python callbacks.
from cysignals.signals cimport cysigs

cdef extern from *:
    """
    #include <stdlib.h>
    #include <string.h>
    #include "struct_signals.h"

    typedef struct
    {
        cyjmp_buf env;
        int sig_on_count;
        int block_sigint;
        const char *message;
    } cypari2_callback_signal_frame;

    static void *
    cypari2_callback_signal_push(void *opaque)
    {
        cysigs_t *state = (cysigs_t *)opaque;
        cypari2_callback_signal_frame *frame =
            (cypari2_callback_signal_frame *)malloc(sizeof(*frame));
        if (frame == NULL)
            return NULL;
        memcpy(frame->env, state->env, sizeof(frame->env));
        frame->sig_on_count = state->sig_on_count;
        frame->block_sigint = state->block_sigint;
        frame->message = state->s;

        /* A PARI call made by the Python callback must establish its own
         * jump target.  Otherwise nested sig_on() merely increments the
         * outer counter and an error jumps across live Python frames. */
        state->sig_on_count = 0;
        /* call_python() blocks interrupts around arbitrary Python code.  A
         * deliberate nested PARI call needs a complete inner signal frame,
         * though, otherwise SIGINT/SIGALRM remain deferred forever while the
         * nested computation runs.  With count == 0, signals received by
         * ordinary Python code are still recorded rather than long-jumping. */
        state->block_sigint = 0;
        return frame;
    }

    static void
    cypari2_callback_signal_pop(void *opaque, void *saved)
    {
        cysigs_t *state = (cysigs_t *)opaque;
        cypari2_callback_signal_frame *frame =
            (cypari2_callback_signal_frame *)saved;
        if (frame == NULL)
            return;
        memcpy(state->env, frame->env, sizeof(frame->env));
        state->block_sigint = frame->block_sigint;
        state->sig_on_count = frame->sig_on_count;
        state->s = frame->message;
        free(frame);
    }

    /* Recover from a long jump back to sig_on() as from a PARI error: on an
     * interrupt, cysignals jumps without calling pari_err().  rec is the
     * context saved on entry to the innermost Python callback, or NULL. */
    static void
    cypari2_recover(struct gp_context *rec)
    {
        struct pari_evalstate state;
        /* skip if PARI is not initialized on this thread */
        if (!pari_mainstack) return;
        if (!rec)
        { /* as err_recover() */
            evalstate_reset();
            killallfiles();
            iferr_env = NULL;
            return;
        }
        /* after a PARI error, err_recover() already reset the evaluator */
        if (evalstate_get_trace() < rec->eval.trace) return;
        /* as iferrpari(), but leave avma to reset_avma() */
        state = rec->eval; state.avma = avma;
        evalstate_restore(&state);
        parsestate_restore(&rec->parse);
        iferr_env = NULL; /* as set by call_python_with_context() */
    }
    """
    void *cypari2_callback_signal_push(void *state) noexcept
    void cypari2_callback_signal_pop(void *state, void *saved) noexcept
    void cypari2_recover(gp_context *rec) noexcept


cdef void *callback_signal_push() except NULL:
    """Allow PARI calls in a Python callback to use a nested jump target."""
    cdef void *saved = cypari2_callback_signal_push(<void *>&cysigs)
    if saved is NULL:
        raise MemoryError
    return saved


cdef void callback_signal_pop(void *saved) noexcept:
    """Restore the PARI caller's cysignals jump target."""
    cypari2_callback_signal_pop(<void *>&cysigs, saved)

cdef void recover_evaluator() noexcept:
    """
    Recover the GP evaluator after a long jump back to ``sig_on()``.
    """
    cypari2_recover(enclosing_callback)
