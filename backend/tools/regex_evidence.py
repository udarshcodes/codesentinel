"""Conservative evidence and repairs for literal Python regular expressions."""
import ast
import re

_NESTED = re.compile(r"\([^)]*[+*]\)[+*]")
_REGEX_APIS = {"compile", "match", "fullmatch", "search", "findall", "finditer", "sub", "subn", "split"}


def _literal_regex_calls(source):
    """Only inspect literal patterns passed to an explicitly imported re API."""
    tree = ast.parse(source)
    aliases = {a.asname or a.name for node in tree.body if isinstance(node, ast.Import)
               for a in node.names if a.name == "re"}
    # Do not assume that a rebound module reference is the standard library.
    rebound = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del))}
    rebound.update(n.arg for n in ast.walk(tree) if isinstance(n, ast.arg))
    rebound.update(n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
    rebound.update(a.asname or a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
                   for a in n.names if not (isinstance(n, ast.Import) and a.name == "re"))
    rebound.update(n.value.id for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.ctx, (ast.Store, ast.Del))
                   and isinstance(n.value, ast.Name))
    aliases -= rebound
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if not isinstance(node.func.value, ast.Name) or node.func.value.id not in aliases or node.func.attr not in _REGEX_APIS:
            continue
        pattern = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "pattern"), None)
        if isinstance(pattern, ast.Constant) and isinstance(pattern.value, str) and _NESTED.search(pattern.value):
            yield tree, node, pattern


def python_redos_lines(source):
    """Return confirmed literal calls and uncertain string-pattern candidates.

    Keep patterns stored in variables (or passed through wrappers) visible,
    without treating comments or docstrings as executable regexes.
    """
    try:
        tree = ast.parse(source)
        direct = list(_literal_regex_calls(source))
        confirmed = {node.lineno for _, node, _ in direct}
        direct_values = {(pattern.lineno, pattern.col_offset) for _, _, pattern in direct}
        docstrings = {(n.body[0].value.lineno, n.body[0].value.col_offset)
                      for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                      and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)
                      and isinstance(n.body[0].value.value, str)}
        uncertain = {n.lineno for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                     and _NESTED.search(n.value) and (n.lineno, n.col_offset) not in docstrings | direct_values}
        return sorted(confirmed), sorted(uncertain - confirmed)
    except SyntaxError:
        return [], []


def simple_redos_patch(source, symbol=None, line=None):
    """Flatten only a single repeated literal inside a boolean fullmatch.

    A match object's capture groups, or an alternation/backreference, may be
    observable. Do not transform these cases or guess about arbitrary regexes.
    """
    try:
        candidates = []
        for tree, call, pattern in _literal_regex_calls(source):
            if call.func.attr != "fullmatch" or not re.fullmatch(r"\(([a-zA-Z0-9])\+\)\+", pattern.value):
                continue
            functions = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                         and n.lineno <= call.lineno <= n.end_lineno]
            if symbol and (len(functions) != 1 or functions[0].name != symbol):
                continue
            if not symbol and line != call.lineno:
                continue
            if not any(isinstance(n, ast.Compare) and n.left is call and len(n.ops) == 1
                       and isinstance(n.ops[0], (ast.Is, ast.IsNot))
                       and isinstance(n.comparators[0], ast.Constant) and n.comparators[0].value is None
                       for n in ast.walk(tree)):
                continue
            old = ast.get_source_segment(source, pattern)
            if old and source.count(old) == 1:
                candidates.append((old, repr(pattern.value[:-1])))
        if len(candidates) == 1:
            old, new = candidates[0]
            ast.parse(source.replace(old, new, 1))
            return f"<<<SEARCH>>>\n{old}\n<<<REPLACE>>>\n{new}\n"
    except SyntaxError:
        pass
    return None
