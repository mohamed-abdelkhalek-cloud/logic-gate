"""Find one test's source in a Python file, and the lines in it that assert something."""
import ast
from dataclasses import dataclass

CHECKING_CONTEXTS = ("raises", "warns", "assertRaises", "assertRaisesRegex", "assertWarns",
                     "assertWarnsRegex", "assertLogs")

FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


@dataclass(frozen=True)
class TestSource:
    __test__ = False  # not a test class, whatever pytest makes of the name

    first: int                 # 1-based line of the first decorator, else of the def
    def_line: int              # 1-based line of the def
    lines: tuple[str, ...]     # decorators, def and body
    asserts: frozenset[int]    # 1-based lines of assertions

    @property
    def last(self) -> int:
        return self.first + len(self.lines) - 1


def split_nodeid(nodeid: str) -> tuple[str, list[str]]:
    """'a/test_x.py::TestC::test_y[p::1]' -> ('a/test_x.py', ['TestC', 'test_y'])."""
    path, _, rest = nodeid.partition("::")
    return path, rest.partition("[")[0].split("::")


def called_name(node: ast.expr) -> str:
    """Last part of a call's dotted name ('pytest.raises(...)' -> 'raises'), else ''."""
    if not isinstance(node, ast.Call):
        return ""
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else \
        func.id if isinstance(func, ast.Name) else ""


def assertion_lines(function: FunctionNode) -> frozenset[int]:
    """Lines of assert statements, assert*() calls and `with pytest.raises(...)` headers."""
    found: set[int] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Assert) or (isinstance(node, ast.Expr)
                                            and called_name(node.value).startswith("assert")):
            found.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
        elif isinstance(node, ast.With | ast.AsyncWith):
            found.update(item.context_expr.lineno for item in node.items
                         if called_name(item.context_expr) in CHECKING_CONTEXTS)
    return frozenset(found)


def find_test(text: str, names: list[str]) -> TestSource | None:
    """The test at class path + function name `names`; None when the file does not define it
    there (e.g. inherited from another file). Raises SyntaxError on unparsable text."""
    body = ast.parse(text).body
    for name in names[:-1]:
        classes = [n for n in body if isinstance(n, ast.ClassDef) and n.name == name]
        if not classes:
            return None
        body = classes[-1].body
    functions = [n for n in body if isinstance(n, FunctionNode) and n.name == names[-1]]
    if not functions:
        return None
    function = functions[-1]  # a later definition replaces an earlier one
    first = min([function.lineno, *(d.lineno for d in function.decorator_list)])
    return TestSource(first, function.lineno,
                      tuple(text.splitlines()[first - 1:function.end_lineno]),
                      assertion_lines(function))
