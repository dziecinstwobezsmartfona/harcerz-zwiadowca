import logging
import sys

import pytest

from harcerz_zwiadowca import setup_logging


@pytest.fixture(autouse=True)
def restore_logging():
    root, ours = logging.getLogger(), logging.getLogger("harcerz_zwiadowca")
    saved = (root.level, list(root.handlers), ours.level)
    yield
    root.setLevel(saved[0])
    root.handlers[:] = saved[1]
    ours.setLevel(saved[2])


@pytest.mark.parametrize(("verbosity", "root", "ours"), [
    (0, logging.WARNING, logging.WARNING),  # default: warnings and errors only
    (1, logging.WARNING, logging.INFO),  # -v: the agent's progress, libraries stay quiet
    (2, logging.INFO, logging.DEBUG),  # -vv: everything
])
def test_verbosity_levels(verbosity, root, ours):
    setup_logging(verbosity)
    assert logging.getLogger().level == root
    assert logging.getLogger("harcerz_zwiadowca").level == ours
    assert logging.getLogger().handlers[0].stream is sys.stdout
