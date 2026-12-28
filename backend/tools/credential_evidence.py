"""Find literal credential fallbacks hidden behind environment lookups."""
import ast
import re


def python_credential_fallback_lines(source):
    """Recognize os.getenv/os.environ.get with nonempty literal secret defaults.

    Report locations only; never include the string value in a finding.
    This is bounded syntactic evidence, not a general dataflow analysis.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    os_names = set()
    getenv_names = set()
    environ_names = set()
    for item in tree.body:
        if isinstance(item, ast.Import):
            os_names.update(a.asname or a.name for a in item.names if a.name == "os")
        elif isinstance(item, ast.ImportFrom) and item.module == "os" and not item.level:
            getenv_names.update(a.asname or a.name for a in item.names if a.name == "getenv")
            environ_names.update(a.asname or a.name for a in item.names if a.name == "environ")

    def is_lookup(func):
        if isinstance(func, ast.Name):
            return func.id in getenv_names
        if not isinstance(func, ast.Attribute):
            return False
        receiver = func.value
        if func.attr == "getenv":
            return isinstance(receiver, ast.Name) and receiver.id in os_names
        if func.attr != "get":
            return False
        return ((isinstance(receiver, ast.Name) and receiver.id in environ_names) or
                (isinstance(receiver, ast.Attribute) and receiver.attr == "environ" and
                 isinstance(receiver.value, ast.Name) and receiver.value.id in os_names))

    def literal(node):
        return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""

    findings = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or not is_lookup(call.func):
            continue
        keywords = {kw.arg: kw.value for kw in call.keywords}
        key = literal(call.args[0] if call.args else keywords.get("key"))
        default = literal(call.args[1] if len(call.args) > 1 else keywords.get("default"))
        if not default:
            continue
        if re.search(r"(?:password|passwd|(?:^|[_-])pwd(?:$|[_-]))", key, re.I):
            findings.append((call.lineno, "Hardcoded password fallback"))
        elif re.search(r"(?:secret|token|api[_-]?key)", key, re.I):
            findings.append((call.lineno, "Hardcoded secret/token fallback"))
    return sorted(set(findings))


def literal_credential_file_path(source, line):
    """Recognize a local path literal used only as the input to exists/open."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return False
    # Refuse ambiguous standard-library bindings.
    pathlib_path = any(isinstance(item, ast.ImportFrom) and item.module == "pathlib"
                       and not item.level and any(alias.name == "Path" and not alias.asname
                                                  for alias in item.names)
                       for item in tree.body)
    path_rebound = any(
        isinstance(node, ast.Name) and node.id == "Path" and not isinstance(node.ctx, ast.Load)
        or isinstance(node, ast.arg) and node.arg == "Path"
        or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == "Path"
        or isinstance(node, ast.alias) and (node.asname or node.name) in {"Path", "*"}
           and not (node.name == "Path" and not node.asname and any(
               isinstance(item, ast.ImportFrom) and item.module == "pathlib" and node in item.names
               for item in tree.body))
        for node in ast.walk(tree)
    )
    for node in ast.walk(tree):
        if (isinstance(node, ast.Name) and node.id in {"open", "os"} and not isinstance(node.ctx, ast.Load)
                or isinstance(node, ast.arg) and node.arg in {"open", "os"}
                or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in {"open", "os"}
                or isinstance(node, ast.alias) and (node.asname or node.name.split(".")[0]) in {"open", "os"} and node.name != "os"
                or isinstance(node, ast.ImportFrom) and any((a.asname or a.name) in {"open", "os", "*"} for a in node.names)):
            return False
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for assignment in function.body:
            if (not isinstance(assignment, ast.Assign) or assignment.lineno != line
                    or len(assignment.targets) != 1 or not isinstance(assignment.targets[0], ast.Name)
                    or not isinstance(assignment.value, ast.Constant) or not isinstance(assignment.value.value, str)):
                continue
            name, value = assignment.targets[0].id, assignment.value.value
            if not name.endswith(("_path", "_file")) or not re.fullmatch(r"[A-Za-z0-9_./-]+", value) or not ("/" in value or "." in value):
                continue
            nodes = list(ast.walk(function))
            if any(isinstance(n, (ast.Global, ast.Nonlocal)) or isinstance(n, ast.arg) and n.arg == name
                   or isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)) and n is not function
                   or isinstance(n, ast.alias) and (n.asname or n.name.split(".")[0]) == name
                   for n in nodes):
                continue
            uses = [n for n in nodes if isinstance(n, ast.Name) and n.id == name and n is not assignment.targets[0]]
            allowed = set()
            opened = False
            for call in nodes:
                if not isinstance(call, ast.Call) or not call.args or not isinstance(call.args[0], ast.Name) or call.args[0].id != name:
                    continue
                if (isinstance(call.func, ast.Name) and call.func.id == "open" and len(call.args) == 2
                        and isinstance(call.args[1], ast.Constant) and call.args[1].value in ("r", "rb") and not call.keywords):
                    allowed.add(call.args[0])
                    opened = True
                elif (isinstance(call.func, ast.Attribute) and call.func.attr == "exists"
                      and isinstance(call.func.value, ast.Attribute) and call.func.value.attr == "path"
                      and isinstance(call.func.value.value, ast.Name) and call.func.value.value.id == "os"
                      and len(call.args) == 1 and not call.keywords):
                    allowed.add(call.args[0])
                elif pathlib_path and not path_rebound and isinstance(call.func, ast.Name) and call.func.id == "Path" and len(call.args) == 1 and not call.keywords:
                    # Only a direct Path(value).is_file()/exists() check; never
                    # infer that arbitrary Path usage is an authentication-safe value.
                    if any(isinstance(check, ast.Call) and not check.args and not check.keywords
                           and isinstance(check.func, ast.Attribute) and check.func.value is call
                           and check.func.attr in {"is_file", "exists"} for check in nodes):
                        allowed.add(call.args[0])
                        opened = True
            if opened and uses and set(uses) == allowed:
                return True
    return False
