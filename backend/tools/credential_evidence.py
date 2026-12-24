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
