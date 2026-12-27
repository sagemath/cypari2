"""Check that an installed extension's traceback points to packaged source."""

from importlib.resources import files
from pathlib import PurePosixPath

from cypari2 import Pari


def test_traceback_source_is_installed():
    # cibuildwheel runs these tests outside the source checkout.  Read through
    # the installed package, so a source tree on sys.path cannot hide an
    # incomplete wheel.  This does not depend on CPython's linecache fix.
    try:
        Pari().matrix(1, 1, [1, 2])
    except IndexError as error:
        tb = error.__traceback__
        while tb.tb_next is not None:
            tb = tb.tb_next
        filename = PurePosixPath(tb.tb_frame.f_code.co_filename.replace('\\', '/'))
        assert filename.parts[0] == 'cypari2'
        assert filename.suffix == '.pyx'
        source = files('cypari2').joinpath(*filename.parts[1:])
        assert source.is_file(), f'Cython source missing from package: {filename}'
        line = source.read_text(encoding='utf-8').splitlines()[tb.tb_lineno - 1]
        assert 'raise IndexError' in line
    else:
        raise AssertionError('Expected an invalid matrix length to raise IndexError')
