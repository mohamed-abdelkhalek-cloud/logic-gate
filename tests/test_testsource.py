"""Unit tests for core/testsource.py."""
import sys

from helpers import CORE

sys.path.insert(0, str(CORE))
import testsource  # noqa: E402

TEXT = '''\
import pytest

class TestA:
    @pytest.mark.criterion("ac1")
    async def test_x(self):
        mock = make()
        with pytest.raises(ValueError):
            go()
        assert (1 ==
                1)
        mock.assert_called_once()

def test_x():
    pass
'''


def test_split_nodeid_keeps_separators_inside_parameters() -> None:
    assert testsource.split_nodeid("a/t.py::TestA::test_x[p::1[2]]") == \
        ("a/t.py", ["TestA", "test_x"])


def test_find_test_in_a_class() -> None:
    found = testsource.find_test(TEXT, ["TestA", "test_x"])
    assert found is not None
    assert (found.first, found.def_line, found.last) == (4, 5, 11)
    assert found.asserts == {7, 9, 10, 11}


def test_module_function_and_missing_names() -> None:
    found = testsource.find_test(TEXT, ["test_x"])
    assert found is not None and found.def_line == 13 and not found.asserts
    assert testsource.find_test(TEXT, ["TestB", "test_x"]) is None
    assert testsource.find_test(TEXT, ["test_y"]) is None
