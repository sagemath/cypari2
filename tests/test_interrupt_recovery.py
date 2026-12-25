"""Regression tests for recovering the GP evaluator after an interrupt."""

import subprocess
import sys
import tempfile
import unittest

from cysignals.alarm import AlarmInterrupt, alarm, cancel_alarm

from cypari2 import Pari


class TestJumpBeforePariInit(unittest.TestCase):
    def test_jump_before_pari_init(self):
        # cypari2 registers its cysignals hook on import, before Pari()
        # creates the PARI stack; a jump in that window must not crash.
        try:
            import cysignals.tests  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("cysignals.tests is not installed")
        code = (
            "import cypari2\n"
            "from cysignals.tests import test_sig_error\n"
            "try:\n"
            "    test_sig_error()\n"
            "except ValueError:\n"
            "    print('ok')\n"
        )
        with tempfile.TemporaryDirectory() as cwd:
            result = subprocess.run([sys.executable, "-c", code], cwd=cwd,
                                    capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")


class TestInterruptedWorker(unittest.TestCase):
    # With nbthreads=1, PARI runs parallel workers in-process; an interrupt
    # inside one must not leave the evaluator flagged as running a worker.
    @classmethod
    def setUpClass(cls):
        cls.pari = Pari()

    def setUp(self):
        self.nbthreads = self.pari.default("nbthreads")
        self.pari.default("nbthreads", 1)

    def tearDown(self):
        cancel_alarm()
        self.pari.default("nbthreads", self.nbthreads)

    def interrupt_worker(self):
        alarm(0.1)
        self.pari("parapply(t -> while(1,), [1])")

    def test_gp_after_interrupted_worker(self):
        with self.assertRaises(AlarmInterrupt):
            self.interrupt_worker()
        self.assertEqual(str(self.pari("x + 1")), "x + 1")

    def test_gp_in_callback_after_interrupted_worker(self):
        def callback(n):
            with self.assertRaises(AlarmInterrupt):
                self.interrupt_worker()
            return self.pari("x + %s" % n)

        self.assertEqual(str(self.pari.apply(callback, [1, 2])), "[x + 1, x + 2]")


if __name__ == "__main__":
    unittest.main()
