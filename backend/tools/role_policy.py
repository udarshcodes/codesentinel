"""A narrow, approval-gated repair for fail-open Python role predicates.

Only literal, direct positive and negative assertions in mapped tests establish
the candidate allowlist. This is a restrictive proposal for human approval, not
an inference of the application's complete policy.
"""
import ast
import re

_ROLE_NAMES = {"role", "user_role"}
_PERMISSION_NAME = re.compile(r"^(?:can_|may_|has_|is_authorized$|is_allowed$|authorize$)")


def _role_functions(tree):
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or not _PERMISSION_NAME.match(fn.name):
            continue
        a = fn.args
        params = a.posonlyargs + a.args
        if (len(params) != 1 or params[0].arg not in _ROLE_NAMES or a.kwonlyargs
                or a.vararg or a.kwarg or a.defaults or fn.decorator_list):
            continue
        body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
        if len(body) == 1 and isinstance(body[0], ast.Return):
            yield fn, params[0].arg, body[0].value


def _denied_roles(expr, arg):
    if not isinstance(expr, ast.Compare) or len(expr.ops) != 1:
        return None
    if not isinstance(expr.left, ast.Name) or expr.left.id != arg:
        return None
    value = expr.comparators[0]
    if isinstance(expr.ops[0], ast.NotEq):
        values = [value]
    elif isinstance(expr.ops[0], ast.NotIn) and isinstance(value, (ast.Tuple, ast.List, ast.Set)):
        values = value.elts
    else:
        return None
    if not values or not all(isinstance(v, ast.Constant) and type(v.value) is str for v in values):
        return None
    return {v.value for v in values}


def _test_roles(finding, symbol):
    evidence = finding.get("test_evidence") or {}
    if evidence.get("symbol") != symbol or evidence.get("suite") != "Python":
        return None
    allowed, denied = set(), set()
    for test in evidence.get("tests", []):
        try:
            tree = ast.parse(test.get("source") or "")
        except (SyntaxError, TypeError):
            return None
        if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
            return None
        fn = tree.body[0]
        # Refuse nested, indirect or conditional authorization evidence.
        statements = fn.body
        if not statements or fn.decorator_list:
            return None
        for statement in statements:
            if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
                return None
            assertion = statement.value
            if (not isinstance(assertion.func, ast.Attribute)
                    or not isinstance(assertion.func.value, ast.Name)
                    or assertion.func.value.id != "self"
                    or assertion.func.attr not in {"assertTrue", "assertFalse"}
                    or len(assertion.args) != 1 or assertion.keywords):
                return None
            call = assertion.args[0]
            if (not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name)
                    or call.func.id != symbol or len(call.args) != 1 or call.keywords
                    or not isinstance(call.args[0], ast.Constant) or type(call.args[0].value) is not str):
                return None
            (allowed if assertion.func.attr == "assertTrue" else denied).add(call.args[0].value)
    if not allowed or not denied or allowed & denied:
        return None
    return allowed, denied


def _candidate(source, finding):
    """Return (recognized, expression, roles); recognized-but-ambiguous fails closed."""
    symbol = (finding.get("test_evidence") or {}).get("symbol") or finding.get("symbol")
    if not symbol:
        return False, None, None
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False, None, None
    for fn, arg, expr in _role_functions(tree):
        if fn.name != symbol:
            continue
        old_denied = _denied_roles(expr, arg)
        if old_denied is None:
            continue
        # Documentation can contain policy not represented in test assertions.
        roles = _test_roles(finding, symbol)
        if (ast.get_docstring(fn) is not None or roles is None or
                any(isinstance(n, ast.Name) and n.id in {"type", "str"} and isinstance(n.ctx, (ast.Store, ast.Del))
                    or isinstance(n, ast.alias) and ((n.asname or n.name.split(".")[0]) in {"type", "str", "*"})
                    or isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name in {"type", "str"}
                    for n in ast.walk(tree))):
            return True, None, None
        allowed, denied = roles
        if allowed & old_denied or not old_denied <= denied or not denied - old_denied:
            return True, None, None
        replacement = f"type({arg}) is str and {arg} in {tuple(sorted(allowed))!r}"
        old = ast.get_source_segment(source, expr)
        if not old or source.count(old) != 1:
            return True, None, None
        return True, (old, replacement), sorted(allowed)
    return False, None, None


def role_policy_candidate(source, finding):
    recognized, replacement, roles = _candidate(source, finding)
    if replacement is None:
        return recognized, None, roles
    old, new = replacement
    return recognized, f"<<<SEARCH>>>\n{old}\n<<<REPLACE>>>\n{new}\n<<<END>>>", roles


def role_policy_guard(state, path, issue_id, repo=None):
    """Protect the narrow role predicate on generation AND trusted replay."""
    if not path.endswith(".py"):
        return None
    if repo is not None:
        from tools.safe_repo import safe_path_exists, safe_read_text
        if not safe_path_exists(repo, path):
            return None  # the patch applier rejects nonexistent or unsafe files
        try:
            source = safe_read_text(repo, path, errors="ignore")
            if not list(_role_functions(ast.parse(source))):
                return None
        except FileNotFoundError:
            return None  # the patch applier rejects nonexistent files
        except (OSError, ValueError, SyntaxError):
            pass  # keep the guard when the preflight is inconclusive
    def check(before, after):
        try:
            before_tree = ast.parse(before)
        except SyntaxError:
            return None  # existing invalid source cannot be classified
        try:
            after_tree = ast.parse(after)
        except SyntaxError:
            return "Role policy scope could not be verified after patching."
        new_by_name = {}
        for node in after_tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                new_by_name.setdefault(node.name, []).append(node)
        relevant = [(issue, issue.get("original_finding") or {}) for issue in state.get("investigated_issues", [])
                    if (issue.get("original_finding") or {}).get("file") == path]
        for fn, arg, expr in _role_functions(before_tree):
            # Also protect our own generated, typed allowlist from later patches.
            generated = (isinstance(expr, ast.BoolOp) and isinstance(expr.op, ast.And) and
                         len(expr.values) == 2 and isinstance(expr.values[0], ast.Compare) and
                         ast.unparse(expr.values[0]) == f"type({arg}) is str" and
                         isinstance(expr.values[1], ast.Compare) and
                         isinstance(expr.values[1].ops[0], ast.In))
            if _denied_roles(expr, arg) is None and not generated:
                continue
            updated = new_by_name.get(fn.name, [])
            if len(updated) == 1 and ast.dump(fn) == ast.dump(updated[0]):
                continue
            match = [(issue, finding) for issue, finding in relevant
                     if str(issue.get("id")) == str(issue_id)
                     and (finding.get("test_evidence") or {}).get("symbol") == fn.name]
            approved = [plan for plan in state.get("repair_plan", [])
                        if str(plan.get("issue_id")) == str(issue_id) and
                        plan.get("risk_level") == "high-risk" and plan.get("status") == "approved"]
            if len(approved) != 1 or len(match) != 1:
                return "Role policy change requires a specific approved high-risk finding."
            recognized, replacement, roles = _candidate(before, match[0][1])
            if not recognized or replacement is None or approved[0].get("role_policy_roles") != roles:
                return "Role policy change requires explicit positive and negative test evidence and policy review."
            old, new = replacement
            expected = ast.parse(before.replace(old, new, 1))
            if ast.dump(expected) != ast.dump(after_tree):
                return "Role policy repair must match the approved, test-backed restrictive allowlist exactly."
        return None
    return check
