"""Narrow, evidence-backed batch-loading repair for an existing Python API."""
import ast
import textwrap


def _batch_contract(evidence, function, receiver, method, keyword):
    """Find the actual fixture type passed to the function in a mapped test."""
    if not evidence or evidence.get("suite") != "Python" or evidence.get("symbol") != function.name:
        return False
    positional = [arg.arg for arg in function.args.posonlyargs + function.args.args]
    if receiver not in positional:
        return False
    index = positional.index(receiver)
    for test in evidence.get("tests", []):
        try:
            tree = ast.parse(textwrap.dedent(test.get("source", "")))
        except SyntaxError:
            continue
        nodes = list(ast.walk(tree))
        calls = [n for n in nodes if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                 and n.func.id == function.name and len(n.args) > index and isinstance(n.args[index], ast.Name)]
        for call in calls:
            name = call.args[index].id
            types = {n.value.func.id for n in nodes if isinstance(n, ast.Assign)
                     and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
                     and n.targets[0].id == name and isinstance(n.value, ast.Call)
                     and isinstance(n.value.func, ast.Name)}
            if len(types) != 1:
                continue
            classes = [n for n in nodes if isinstance(n, ast.ClassDef) and n.name in types]
            if len(classes) != 1:
                continue
            methods = [n for n in classes[0].body if isinstance(n, ast.FunctionDef) and n.name == method]
            if len(methods) != 1:
                continue
            args = methods[0].args
            defaults = dict(zip([a.arg for a in args.args][-len(args.defaults):], args.defaults)) if args.defaults else {}
            defaults.update(zip([a.arg for a in args.kwonlyargs], args.kw_defaults))
            default = defaults.get(keyword)
            if not isinstance(default, ast.Constant) or default.value is not False:
                continue
            # Merely accepting a keyword is insufficient: it must control
            # fixture behavior, and the test must verify a query counter.
            updates = {n.target.attr for n in ast.walk(methods[0]) if isinstance(n, ast.AugAssign)
                       and isinstance(n.target, ast.Attribute)
                       and any(isinstance(x, ast.Name) and x.id == keyword for x in ast.walk(n.value))}
            assertions = [n for n in nodes if isinstance(n, ast.Assert) or
                          (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                           and n.func.attr in {"assertEqual", "assertLessEqual"})]
            if updates and any(isinstance(n, ast.Attribute) and n.attr in updates
                               and isinstance(n.value, ast.Name) and n.value.id == name
                               for assertion in assertions for n in ast.walk(assertion)):
                return True
    return False


def supported_batch_loop(tree, loop, attribute, evidence):
    """Return the existing keyword when this exact loop has a verified contract."""
    if not isinstance(loop.target, ast.Name) or not isinstance(loop.iter, ast.Call):
        return None
    call = loop.iter
    if not isinstance(call.func, ast.Attribute) or not isinstance(call.func.value, ast.Name) or call.args:
        return None
    if not any(isinstance(n, ast.Attribute) and n.attr == attribute and isinstance(n.value, ast.Name)
               and n.value.id == loop.target.id for n in ast.walk(loop)):
        return None
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                 and n.lineno <= loop.lineno <= n.end_lineno]
    if len(functions) != 1:
        return None
    keyword = "include_" + attribute
    if _batch_contract(evidence, functions[0], call.func.value.id, call.func.attr, keyword):
        return keyword
    return None


def batch_loading_patch(source, finding):
    """Use a test-proven keyword; never assume an ORM or add an import."""
    if finding.get("tool") != "ast_perf_checker":
        return None
    evidence = finding.get("test_evidence") or {}
    attribute = finding.get("relationship_attribute")
    if not attribute or not evidence:
        return None
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    candidates = []
    for loop in ast.walk(tree):
        if not isinstance(loop, ast.For) or not isinstance(loop.iter, ast.Call) or loop.iter.keywords:
            continue
        keyword = supported_batch_loop(tree, loop, attribute, evidence)
        if keyword:
            old = ast.get_source_segment(source, loop.iter)
            if old and old.endswith("()") and source.count(old) == 1:
                candidates.append((old, old[:-1] + keyword + "=True)"))
    if len(candidates) != 1:
        return None
    old, new = candidates[0]
    return f"<<<SEARCH>>>\n{old}\n<<<REPLACE>>>\n{new}\n<<<END>>>"
