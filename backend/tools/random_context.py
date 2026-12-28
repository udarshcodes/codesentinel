"""Conservative evidence for a narrow deterministic sampling contract.

A passing test or a function name alone never establishes non-security use.
The finding remains visible as an advisory, not a scan-cleared result.
"""
import ast
import os
import re

from tools.safe_repo import safe_read_text, safe_walk
from tools.test_evidence import is_test_file

_LIMIT = 200_000
_SENSITIVE = re.compile(r"token|secret|password|passwd|auth|session|nonce|key|crypto|salt|otp|reset|credential", re.I)
_SAMPLING = re.compile(r"sample|sampling|simulat|angle|jitter|monte_carlo", re.I)
_IGNORED = {"node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", "vendor", "dist", "build", "target"}


def _read(repo, path):
    source = safe_read_text(repo, path, max_bytes=_LIMIT + 1)
    if len(source) > _LIMIT:
        raise ValueError("sampling evidence exceeds bound")
    return source


def _random_draw(node):
    return (isinstance(node, ast.Call) and not node.args and not node.keywords
            and isinstance(node.func, ast.Attribute) and node.func.attr == "random"
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "random")


def _numeric_tuple(node, kind):
    if not isinstance(node, kind):
        return None
    values = []
    for item in node.elts:
        if not isinstance(item, ast.Constant) or type(item.value) is not float or not 0 <= item.value < 1:
            return None
        values.append(item.value)
    return values


def _test_contract(tree, module, symbol, draws):
    # Require direct import of the implementation, unittest.mock.patch,
    # exact mocked draw values, an equality assertion and call count.
    if not any(isinstance(n, ast.ImportFrom) and n.level == 0 and n.module == module
               and any(a.name == symbol and not a.asname for a in n.names) for n in tree.body):
        return False
    if not any(isinstance(n, ast.ImportFrom) and n.level == 0 and n.module == "unittest.mock"
               and any(a.name == "patch" and not a.asname for a in n.names) for n in tree.body):
        return False
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef) or not fn.name.startswith("test_"):
            continue
        if len(fn.decorator_list) != 1:
            continue
        dec = fn.decorator_list[0]
        if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Name) and dec.func.id == "patch"
                and len(dec.args) == 1 and isinstance(dec.args[0], ast.Constant)
                and dec.args[0].value == module + ".random.random" and len(dec.keywords) == 1
                and dec.keywords[0].arg == "side_effect"):
            continue
        values = _numeric_tuple(dec.keywords[0].value, ast.List)
        args = fn.args.posonlyargs + fn.args.args
        if values is None or len(values) != draws or len(set(values)) < 2 or len(args) != 2 or len(fn.body) != 2:
            continue
        expected, count = False, False
        for stmt in fn.body:
            call = stmt.value if isinstance(stmt, ast.Expr) else None
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and isinstance(call.func.value, ast.Name) and call.func.value.id == args[0].arg
                    and call.func.attr == "assertEqual" and len(call.args) == 2 and not call.keywords):
                break
            first, second = call.args
            if (isinstance(first, ast.Call) and isinstance(first.func, ast.Name) and first.func.id == symbol
                    and not first.args and not first.keywords and _numeric_tuple(second, ast.Tuple) == values):
                expected = True
            if (isinstance(first, ast.Attribute) and first.attr == "call_count"
                    and isinstance(first.value, ast.Name) and first.value.id == args[1].arg
                    and isinstance(second, ast.Constant) and type(second.value) is int and second.value == draws):
                count = True
        if expected and count:
            return True
    return False


def sampling_advisory(repo, finding):
    """Return true only for a narrow, locally evidenced sampling function."""
    if (finding.get("tool") != "bandit" or finding.get("rule") != "B311"
            or str(finding.get("severity", "")).lower() != "low" or not repo):
        return False
    path = finding.get("file")
    line = finding.get("line")
    if not isinstance(path, str) or not path.endswith(".py") or not isinstance(line, int):
        return False
    module = path[:-3].replace("/", ".")
    if not all(part.isidentifier() for part in module.split(".")) or is_test_file(path):
        return False
    try:
        source = _read(repo, path)
        tree = ast.parse(source)
        bindings = [n for n in tree.body if isinstance(n, ast.Import)
                    and any(a.name == "random" and not a.asname for a in n.names)]
        if len(bindings) != 1:
            return False
        # Only the canonical import may bind random; reject rebinding and
        # attributes assigned anywhere, even in another function.
        for node in ast.walk(tree):
            if (isinstance(node, ast.Name) and node.id == "random" and not isinstance(node.ctx, ast.Load)
                    or isinstance(node, ast.arg) and node.arg == "random"
                    or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == "random"
                    or isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                    and node.value.id == "random" and not isinstance(node.ctx, ast.Load)
                    or isinstance(node, ast.alias) and (node.asname or node.name.split(".")[0]) == "random"
                    and node not in bindings[0].names):
                return False
        candidates = []
        for fn in tree.body:
            if not isinstance(fn, ast.FunctionDef) or not fn.lineno <= line <= fn.end_lineno:
                continue
            if (finding.get("symbol") not in (None, "", fn.name) or _SENSITIVE.search(fn.name)
                    or not _SAMPLING.search(fn.name) or fn.decorator_list or fn.args.posonlyargs or fn.args.args
                    or fn.args.kwonlyargs or fn.args.vararg or fn.args.kwarg):
                continue
            body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
            if len(body) != 1 or not isinstance(body[0], ast.Return) or not isinstance(body[0].value, ast.Tuple):
                continue
            values = body[0].value.elts
            if 2 <= len(values) <= 8 and all(_random_draw(n) for n in values) and any(n.lineno <= line <= n.end_lineno for n in values):
                candidates.append((fn.name, len(values)))
        if len(candidates) != 1:
            return False
        symbol, draws = candidates[0]
        references = re.compile(r"\b" + re.escape(symbol) + r"\b")
        if len(references.findall(source)) != 1:
            return False  # no same-module consumers or re-exports
        observed_test = False
        count = 0

        def walk_error(error):
            raise error

        for index, (root, dirs, files, symlinks) in enumerate(safe_walk(repo, onerror=walk_error)):
            if index >= 500:
                return False
            dirs[:] = [d for d in dirs if d not in _IGNORED and not d.startswith(".")]
            # Python links may hide callers. Other skipped files remain a
            # documented limitation, as do external/dynamic callers.
            if any(p.endswith(".py") or not os.path.splitext(p)[1] for p in symlinks):
                return False
            if "random" in dirs or "random.py" in files:
                return False  # local standard-library shadowing
            for name in files:
                if not name.endswith(".py"):
                    continue
                count += 1
                if count > 500 or len(os.path.relpath(root, repo).split(os.sep)) > 30:
                    return False
                rel = os.path.relpath(os.path.join(root, name), repo).replace(os.sep, "/")
                if rel == path:
                    continue
                other = _read(repo, rel)
                if not references.search(other):
                    continue
                if not is_test_file(rel):
                    return False  # unknown production consumer
                if len(references.findall(other)) != 2 or not _test_contract(ast.parse(other), module, symbol, draws):
                    return False  # extra or ambiguous test consumer
                observed_test = True
        return observed_test
    except (OSError, ValueError, SyntaxError, RecursionError, UnicodeError):
        return False
