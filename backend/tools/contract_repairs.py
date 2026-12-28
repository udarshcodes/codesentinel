"""Narrow repairs for operations with source-backed behavioral contracts."""
import ast
from collections import Counter
import re

from tools.finding_identity import _finding_identity


def _patch(source, old, new):
    if old and source.count(old) == 1 and old != new:
        return f"<<<SEARCH>>>\n{old}\n<<<REPLACE>>>\n{new}\n<<<END>>>"
    return None


def native_echo_patch(source, finding):
    """Replace a simple captured echo with literal text, not another process."""
    identity = _finding_identity(finding)
    if not identity or identity[0] != "shell-execution":
        return None
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    imports = [alias for node in tree.body if isinstance(node, ast.Import)
               for alias in node.names if alias.name == "subprocess" and not alias.asname]
    if len(imports) != 1:
        return None
    # Do not assume the subprocess binding when the module shadows it.
    if any(isinstance(n, ast.Name) and n.id == "subprocess" and not isinstance(n.ctx, ast.Load)
           or isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "subprocess" and not isinstance(n.ctx, ast.Load)
           or isinstance(n, ast.arg) and n.arg == "subprocess"
           or isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name == "subprocess"
           or isinstance(n, ast.alias) and n is not imports[0] and
           (n.asname or n.name.split(".")[0]) == "subprocess" for n in ast.walk(tree)):
        return None
    symbol = finding.get("symbol")
    matches = []
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or fn.decorator_list:
            continue
        if symbol and fn.name != symbol:
            continue
        body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
        if len(body) != 1 or not isinstance(body[0], ast.Return):
            continue
        call = body[0].value
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute) or call.func.attr != "run":
            continue
        if not isinstance(call.func.value, ast.Name) or call.func.value.id != "subprocess" or len(call.args) != 1:
            continue
        if not symbol and not (call.lineno <= finding["line"] <= call.end_lineno):
            continue
        if len(call.keywords) != 3 or any(not isinstance(k.value, ast.Constant) for k in call.keywords):
            continue
        options = {k.arg: k.value.value for k in call.keywords}
        if set(options) != {"shell", "text", "capture_output"} or options["text"] is not True or options["capture_output"] is not True:
            continue
        arg = call.args[0]
        label = None
        if options["shell"] is True and isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Add):
            if isinstance(arg.left, ast.Constant) and arg.left.value == "echo ":
                label = arg.right
        elif options["shell"] is False and isinstance(arg, (ast.List, ast.Tuple)) and len(arg.elts) == 2:
            if isinstance(arg.elts[0], ast.Constant) and arg.elts[0].value == "echo":
                label = arg.elts[1]
        if not isinstance(label, ast.Name) or label.id not in {a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs}:
            continue
        old = ast.get_source_segment(source, call)
        original_args = ast.get_source_segment(source, arg)
        if not original_args:
            continue
        new = f'subprocess.CompletedProcess(args={original_args}, returncode=0, stdout={label.id} + "\\n", stderr="")'
        matches.append(_patch(source, old, new))
    return matches[0] if len(matches) == 1 else None


_IDENT = r"[A-Za-z_$][\w$]*"


def js_contract_patch(source, finding):
    """Only repair simple function bodies with matching read-only test evidence."""
    evidence = finding.get("test_evidence") or {}
    symbol = evidence.get("symbol")
    if not symbol or not re.fullmatch(_IDENT, symbol) or not str(evidence.get("suite", "")).startswith("Node.js"):
        return None
    tests = "\n".join(str(test.get("source") or "") + "\n" + str(test.get("node") or "")
                      for test in evidence.get("tests", []))
    lifecycle = _js_lifecycle_patch(source, finding, symbol)
    if lifecycle:
        return lifecycle
    arithmetic = _js_arithmetic_patch(source, symbol, tests)
    if arithmetic:
        return arithmetic
    invocation = _js_string_invocation_patch(source, finding, symbol)
    if invocation:
        return invocation
    pattern = (r"(?m)^\s*(?:export\s+)?function\s+" + re.escape(symbol) +
               r"\s*\(\s*(" + _IDENT + r")\s*,\s*(" + _IDENT + r")\s*\)\s*\{\s*([^{}]+?)\s*\}")
    matches = list(re.finditer(pattern, source))
    if len(matches) != 1:
        return None
    first, second, body = matches[0].groups()
    if "textContent" in tests and "innerHTML" in tests:
        assignment = re.fullmatch(re.escape(first) + r"\.innerHTML\s*=\s*" + re.escape(second) + r"\s*;", body)
        if assignment:
            return _patch(source, body, f"{first}.textContent = {second};")
    # A percentage test is evidence to scale a direct multiplication; no
    # rounding or currency precision behavior can be inferred from it.
    if re.search(r"\bpercentage\b", tests, re.I) and re.search(r"percent|rate", second, re.I):
        if re.fullmatch(r"return\s+" + re.escape(first) + r"\s*\*\s*" + re.escape(second) + r"\s*;", body):
            return _patch(source, body, f"return {first} * ({second} / 100);")
    return None


def _js_string_invocation_patch(source, finding, symbol):
    """Call a returned string method only when literal equality evidence proves it.

    No evaluation of repository JavaScript, no inference from naming alone,
    and no general method invocation. Preserve the receiver and all other code.
    """
    evidence = finding.get("test_evidence") or {}
    if (finding.get("tool") != "node_test_baseline"
            or not finding.get("file") or finding["file"] != evidence.get("file")
            or finding.get("symbol", symbol) != symbol):
        return None
    pattern = (r"(?m)^[ \t]*(?:export[ \t]+)?function[ \t]+" + re.escape(symbol)
               + r"\s*\(\s*(?P<arg>" + _IDENT + r")\s*\)\s*\{\s*"
               + r"return\s+(?P<member>(?P=arg)\.(?P<method>trim|trimStart|trimEnd|toUpperCase|toLowerCase))\s*;\s*\}")
    matches = list(re.finditer(pattern, source))
    if len(matches) != 1:
        return None
    match = matches[0]
    # Deliberately limited to printable ASCII literals without escapes:
    # Python and JavaScript have identical semantics on this domain.
    literal = r"""(?:"[ -!#-\[\]-~]*"|'[ -&(-\[\]-~]*')"""
    assertion = (r"(?m)^[ \t]*assert\.(?:strictEqual|equal)\(\s*" + re.escape(symbol)
                 + r"\(\s*(" + literal + r")\s*\)\s*,\s*("
                 + literal + r")\s*\)\s*;?\s*$")
    methods = {"trim": lambda v: v.strip(" "), "trimStart": lambda v: v.lstrip(" "),
               "trimEnd": lambda v: v.rstrip(" "), "toUpperCase": str.upper,
               "toLowerCase": str.lower}
    seen = False
    for test in evidence.get("tests", []):
        snippet = test.get("source")
        if not isinstance(snippet, str):
            return None
        assertions = list(re.finditer(assertion, snippet))
        if not assertions:
            return None
        for item in assertions:
            value, expected = (part[1:-1] for part in item.groups())
            if methods[match["method"]](value) != expected:
                return None
            seen = True
    if not seen:
        return None
    old = match.group()
    end = match.end("member") - match.start()
    return _patch(source, old, old[:end] + "()" + old[end:])


def _js_lifecycle_patch(source, finding, symbol):
    """Restore a returned disposer only for an evidenced, simple registration.

    The complete function is the SEARCH anchor, so identical empty callbacks
    elsewhere cannot be replaced. Never guess ownership, callback identity,
    dynamic event names, or options with side effects.
    """
    evidence = finding.get("test_evidence") or {}
    if (finding.get("tool") not in {"memory_leak_checker", "node_test_baseline"}
            or not finding.get("file") or finding["file"] != evidence.get("file")
            or finding.get("symbol", symbol) != symbol):
        return None
    signature = (r"(?m)^(?:export[ \t]+)?function[ \t]+" + re.escape(symbol) +
                 r"\s*\(\s*(?P<receiver>" + _IDENT + r")\s*,\s*(?P<callback>" +
                 _IDENT + r")\s*\)\s*\{")
    # Match a literal event type and the original listener, optionally with
    # a boolean capture flag (the same flag must be supplied to removal).
    event = r"""(?P<event>"[A-Za-z0-9_:. -]+"|'[A-Za-z0-9_:. -]+')"""
    listener = (signature + r"\s*(?P=receiver)\.addEventListener\(\s*" + event +
                r"\s*,\s*(?P=callback)(?P<capture>\s*,\s*(?:true|false))?\s*\)\s*;"
                r"\s*(?P<noop>return\s*\(\s*\)\s*=>\s*\{\s*\}\s*;)\s*\}")
    timer = (signature + r"\s*const\s+(?P<handle>" + _IDENT +
             r")\s*=\s*(?P=receiver)\.setInterval\(\s*(?P=callback)\s*,\s*\d+\s*\)\s*;"
             r"\s*(?P<noop>return\s*\(\s*\)\s*=>\s*(?P=handle)\s*;)\s*\}")
    for pattern, register, cleanup in ((listener, "addEventListener", "removeEventListener"),
                                       (timer, "setInterval", "clearInterval")):
        matches = list(re.finditer(pattern, source))
        if len(matches) != 1:
            continue
        match = matches[0]
        if match["receiver"] == match["callback"]:
            continue
        # Require a real mapped test snippet with both adapter methods,
        # invocation of the function and an assertion. Names alone or a
        # diagnostic mentioning cleanup are not a behavioral contract.
        if not any(
            isinstance(test.get("source"), str)
            and re.search(r"\b" + re.escape(symbol) + r"\s*\(", test["source"])
            and re.search(r"\b" + register + r"\s*\(", test["source"])
            and re.search(r"\b" + cleanup + r"\s*\(", test["source"])
            and re.search(r"\bassert\.(?:equal|strictEqual|deepEqual|deepStrictEqual)\s*\(", test["source"])
            for test in evidence.get("tests", [])
        ):
            continue
        if register == "addEventListener":
            args = f'{match["event"]}, {match["callback"]}' + (match["capture"] or "")
        else:
            if match["handle"] in {match["receiver"], match["callback"]}:
                continue
            args = match["handle"]
        new = f'return () => {{ {match["receiver"]}.{cleanup}({args}); }};'
        old = match.group()
        start, end = match.span("noop")
        replacement = source[match.start():start] + new + source[end:match.end()]
        return _patch(source, old, replacement)
    return None


def _js_arithmetic_patch(source, symbol, tests):
    # Only the direct eval of a single argument in an explicitly arithmetic
    # calculator, with a test that expects calls to be rejected.
    if "assert.throws" not in tests or not re.search(r"\b(arithmetic|calculator)\b", tests, re.I):
        return None
    pattern = (r"(?m)^\s*//[^\n]*(?i:\barithmetic\b)[^\n]*\n"
               r"(?:export\s+)?function\s+" + re.escape(symbol) +
               r"\s*\(\s*(" + _IDENT + r")\s*\)\s*\{\s*(return\s+eval\(\1\)\s*;)\s*\}")
    matches = list(re.finditer(pattern, source))
    if len(matches) != 1:
        return None
    arg, old = matches[0].groups()
    # Avoid binding a generated local name over the original parameter.
    if arg in {"tokens", "position", "tokenPattern", "match", "take", "primary", "power", "unary", "signed", "product", "sum", "value", "Number", "SyntaxError"}:
        return None
    new = r"""if (typeof ARG !== "string" || ARG.length > 2048) {
    throw new SyntaxError("Expected a bounded arithmetic expression");
  }
  const tokens = [];
  const tokenPattern = /\s+|(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|\*\*|\+\+|--|[()+\-*/%]/y;
  let position = 0;
  while (position < ARG.length) {
    tokenPattern.lastIndex = position;
    const match = tokenPattern.exec(ARG);
    if (!match) throw new SyntaxError("Invalid arithmetic token");
    position = tokenPattern.lastIndex;
    if (match[0].trim()) tokens.push(match[0]);
  }
  position = 0;
  function take(token) {
    if (tokens[position] !== token) return false;
    position++;
    return true;
  }
  function primary() {
    if (take("(")) {
      const value = sum();
      if (!take(")")) throw new SyntaxError("Expected closing parenthesis");
      return value;
    }
    const token = tokens[position++];
    if (!token || !/^(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(token)) {
      throw new SyntaxError("Expected number");
    }
    return Number(token);
  }
  function power() {
    const value = primary();
    return take("**") ? value ** unary() : value;
  }
  function signed() {
    if (take("+")) return +signed();
    if (take("-")) return -signed();
    const value = primary();
    if (tokens[position] === "**") throw new SyntaxError("Parenthesize unary exponent base");
    return value;
  }
  function unary() {
    if (take("+")) return +signed();
    if (take("-")) return -signed();
    return power();
  }
  function product() {
    let value = unary();
    while (true) {
      if (take("*")) value *= unary();
      else if (take("/")) value /= unary();
      else if (take("%")) value %= unary();
      else return value;
    }
  }
  function sum() {
    let value = product();
    while (true) {
      if (take("+")) value += product();
      else if (take("-")) value -= product();
      else return value;
    }
  }
  const value = sum();
  if (position !== tokens.length) throw new SyntaxError("Unexpected arithmetic token");
  return value;"""
    new = re.sub(r"\bARG\b", lambda _: arg, new)
    return _patch(source, old, new)


def rust_unsigned_mean_patch(source, finding):
    """Repair a direct u32 slice mean only with explicit empty-input test evidence.

    Widen before summing: a u32 sum can overflow even when the mean fits u32.
    Preserve integer truncation and the Option return contract on nonempty data.
    """
    evidence = finding.get("test_evidence") or {}
    symbol = evidence.get("symbol")
    if (finding.get("tool") != "rust_test_baseline" or evidence.get("suite") != "Rust"
            or not isinstance(symbol, str) or not re.fullmatch(r"[A-Za-z_]\w*", symbol)
            or finding.get("file") != evidence.get("file")
            or not str(finding.get("file", "")).endswith(".rs")
            or finding.get("symbol", symbol) != symbol):
        return None
    # A direct assertion in a mapped, unchanged inline test establishes None
    # for empty input. Do not infer a contract from a test name or comment.
    empty_test = re.compile(
        r"\s*#\[test\]\s*fn\s+\w+\s*\(\s*\)\s*\{\s*"
        r"assert_eq!\s*\(\s*" + re.escape(symbol) +
        r"\s*\(\s*&\s*\[\s*\]\s*\)\s*,\s*None\s*\)\s*;\s*\}"
    )
    if not any(isinstance(test.get("source"), str) and test["source"] in source
               and empty_test.match(test["source"]) for test in evidence.get("tests", [])):
        return None
    pattern = re.compile(
        r"(?m)^(?:pub[ \t]+)?fn[ \t]+" + re.escape(symbol) +
        r"\s*\(\s*(?P<arg>[A-Za-z_]\w*)\s*:\s*&\s*\[\s*u32\s*\]\s*\)"
        r"\s*->\s*Option\s*<\s*u32\s*>\s*\{\s*"
        r"Some\s*\(\s*(?P=arg)\.iter\(\)\.sum::<u32>\(\)\s*/\s*"
        r"(?P=arg)\.len\(\)\s+as\s+u32\s*\)\s*\}"
    )
    production = re.split(r"(?m)^\s*#\[cfg\(test\)\]", source, maxsplit=1)[0]
    matches = list(pattern.finditer(production))
    if len(matches) != 1:
        return None
    match = matches[0]
    if source.count("\n", 0, match.start()) + 1 != evidence.get("line"):
        return None
    arg = match["arg"]
    old = match.group()
    signature = old.split("{", 1)[0]
    new = signature + f"""{{
    if {arg}.is_empty() {{
        None
    }} else {{
        Some(({arg}.iter().map(|&value| value as u128).sum::<u128>() / {arg}.len() as u128) as u32)
    }}
}}"""
    return _patch(source, old, new)


def java_string_content_patch(source, finding):
    """Repair direct empty-string identity comparison when a mapped test
    explicitly requires a freshly allocated empty String to compare equal."""
    evidence = finding.get("test_evidence") or {}
    symbol = evidence.get("symbol")
    path = finding.get("file") or ""
    if (finding.get("tool") != "java_test_baseline" or path != evidence.get("file")
            or not path.endswith(".java") or not isinstance(symbol, str)
            or not re.fullmatch(r"[A-Za-z_]\w*", symbol)):
        return None
    cls = path.rsplit("/", 1)[-1][:-5]
    contract = re.compile(r'\s*if\s*\(\s*!\s*' + re.escape(cls + "." + symbol)
                          + r'\s*\(\s*new\s+String\s*\(\s*(?:""|new\s+char\s*\[\s*0\s*\])'
                          r'\s*\)\s*\)\s*\)\s*\{\s*throw new AssertionError\(.*\);\s*')
    if not str(evidence.get("suite", "")).startswith("Java (") or not any(
            isinstance(test.get("source"), str) and contract.fullmatch(test["source"])
            for test in evidence.get("tests", [])):
        return None
    pattern = re.compile(r'(?m)^[ \t]*public[ \t]+static[ \t]+boolean[ \t]+'
                         + re.escape(symbol) + r'\s*\(\s*(?:java\.lang\.)?String\s+(?P<arg>[A-Za-z_]\w*)'
                         r'\s*\)\s*\{\s*(?P<body>return\s+(?P=arg)\s*==\s*""\s*;)\s*\}')
    matches = list(pattern.finditer(source))
    if len(matches) != 1:
        return None
    match = matches[0]
    return _patch(source, match["body"], 'return "".equals(' + match["arg"] + ');')


def introduces_destructive_dom_clear(path, before, after):
    """Reject new adjacent writes that erase the text just rendered."""
    if not path.endswith((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")):
        return False
    pattern = re.compile(
        r"(?m)^\s*(" + _IDENT + r")\.textContent\s*=\s*[^;\n]+;\s*\1\.(?:innerHTML|textContent)\s*=\s*(?:\"\"|'')\s*;"
    )
    return bool(Counter(pattern.findall(after)) - Counter(pattern.findall(before)))


def introduces_scanner_suppression(before, after):
    """Do not let a repair obtain scan clearance by adding ignore directives."""
    pattern = re.compile(r"(?im)(?:#|//|/\*|<!--)\s*(?:nosec\b|nosemgrep\b|noqa\b|"
                         r"eslint-disable(?:-next-line|-line)?\b|pylint\s*:\s*disable\b)")
    return bool(Counter(m.group().lower() for m in pattern.finditer(after)) -
                Counter(m.group().lower() for m in pattern.finditer(before)))


def python_arithmetic_patch(source, finding):
    """Replace direct eval only when a narrow arithmetic-only contract is explicit."""
    identity = _finding_identity(finding)
    if not identity or identity[0] != "dynamic-eval":
        return None
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    builtins = {"eval", "type", "int", "float", "str", "len", "abs", "sum", "isinstance",
                "ValueError", "SyntaxError", "RecursionError", "OverflowError"}
    # A shadowed builtin could change the original or generated contract.
    if any((isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load) and n.id in builtins)
           or (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name in builtins)
           or (isinstance(n, ast.alias) and (n.asname or n.name.split(".")[0]) in builtins)
           or (isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names))
           for n in ast.walk(tree)):
        return None
    matches = []
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or fn.decorator_list:
            continue
        if finding.get("symbol") and fn.name != finding["symbol"]:
            continue
        doc = ast.get_docstring(fn) or ""
        if not re.search(r"\barithmetic(?:\s+expressions?)?\s+only\b|\bonly\s+arithmetic\b", doc, re.I):
            continue
        args = fn.args
        if len(args.args) != 1 or args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg:
            continue
        arg = args.args[0].arg
        if arg in builtins | {"ast", "math", "operator", "tree", "visit", "checked", "operators"}:
            continue
        if len(fn.body) != 2 or not isinstance(fn.body[1], ast.Return):
            continue
        ret = fn.body[1]
        call = ret.value
        if (not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name)
                or call.func.id != "eval" or len(call.args) != 1 or call.keywords
                or not isinstance(call.args[0], ast.Name) or call.args[0].id != arg):
            continue
        if not finding.get("symbol") and not (ret.lineno <= finding["line"] <= ret.end_lineno):
            continue
        if ret.lineno != ret.end_lineno or ret.col_offset != 4:
            continue
        old = ast.get_source_segment(source, ret)
        new = """import ast
    import math
    import operator

    if type(ARG) is not str or len(ARG) > 2048:
        raise ValueError("Expected a bounded arithmetic expression")
    try:
        tree = ast.parse(ARG.strip(" \t"), mode="eval")
    except (SyntaxError, RecursionError, ValueError) as error:
        raise ValueError("Invalid arithmetic expression") from error
    if sum(1 for _ in ast.walk(tree)) > 256:
        raise ValueError("Arithmetic expression is too complex")
    operators = {
        ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod, ast.Pow: operator.pow,
    }

    def checked(value):
        if type(value) is int and value.bit_length() <= 4096:
            return value
        if type(value) is float and math.isfinite(value):
            return value
        raise ValueError("Expected a bounded real number")

    def visit(node):
        if isinstance(node, ast.Constant):
            return checked(node.value)
        if isinstance(node, ast.UnaryOp) and type(node.op) in (ast.UAdd, ast.USub):
            value = visit(node.operand)
            return checked(-value if isinstance(node.op, ast.USub) else +value)
        if isinstance(node, ast.BinOp) and type(node.op) in operators:
            left, right = visit(node.left), visit(node.right)
            if isinstance(node.op, ast.Pow):
                if abs(right) > 1024:
                    raise ValueError("Exponent is too large")
                if type(left) is int and type(right) is int and right > 0:
                    if abs(left) > 1 and left.bit_length() * right > 4096:
                        raise ValueError("Power exceeds the integer limit")
            try:
                return checked(operators[type(node.op)](left, right))
            except OverflowError as error:
                raise ValueError("Arithmetic result is too large") from error
        raise ValueError("Only real arithmetic is supported")

    return visit(tree.body)"""
        # Parameter replacement is literal, and the source block is unique.
        matches.append(_patch(source, old, re.sub(r"\bARG\b", lambda _: arg, new)))
    return matches[0] if len(matches) == 1 else None


def python_missing_method_call_patch(source, finding):
    """Restore a missing str.strip() call only with direct literal assertion evidence."""
    evidence = finding.get("test_evidence") or {}
    if evidence.get("suite") != "Python" or not evidence.get("symbol"):
        return None
    symbol = evidence["symbol"]
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or fn.name != symbol or fn.decorator_list:
            continue
        args = fn.args
        if len(args.posonlyargs + args.args) != 1 or args.kwonlyargs or args.vararg or args.kwarg:
            continue
        arg = (args.posonlyargs + args.args)[0].arg
        if len(fn.body) != 1 or not isinstance(fn.body[0], ast.Return):
            continue
        expr = fn.body[0].value
        if not isinstance(expr, ast.Attribute) or expr.attr != "strip" or not isinstance(expr.value, ast.Name) or expr.value.id != arg:
            continue
        for test in evidence.get("tests", []):
            try:
                code = ast.parse(test.get("source") or "")
            except SyntaxError:
                continue
            for node in code.body:
                if not isinstance(node, ast.FunctionDef):
                    continue
                for statement in node.body:
                    if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
                        continue
                    check = statement.value
                    if not isinstance(check.func, ast.Attribute) or check.func.attr != "assertEqual" or len(check.args) != 2 or check.keywords:
                        continue
                    call, expected = check.args
                    if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == symbol
                            and len(call.args) == 1 and not call.keywords
                            and isinstance(call.args[0], ast.Constant) and type(call.args[0].value) is str
                            and isinstance(expected, ast.Constant) and type(expected.value) is str
                            and expected.value == call.args[0].value.strip()):
                        old = ast.get_source_segment(source, expr)
                        return _patch(source, old, old + "()") if old else None
    return None



def python_percentage_adjustment_patch(source, finding):
    """Correct a direct rounded percentage adjustment without adding policy.

    Require an explicit percentage parameter, a simple two-argument function,
    and a mapped failing literal assertion that distinguishes the correction
    from the original. Preserve the existing round call and numeric protocol.
    """
    evidence = finding.get("test_evidence") or {}
    symbol = evidence.get("symbol")
    if (finding.get("tool") != "pytest_baseline" or evidence.get("suite") != "Python"
            or not symbol or finding.get("symbol") != symbol
            or not finding.get("file") or finding["file"] != evidence.get("file")):
        return None
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    functions = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == symbol]
    if len(functions) != 1 or not isinstance(functions[0], ast.FunctionDef):
        return None
    fn = functions[0]
    args = fn.args
    params = args.posonlyargs + args.args
    if (fn.decorator_list or len(params) != 2 or args.defaults or args.kwonlyargs
            or args.vararg or args.kwarg):
        return None
    base, rate = (a.arg for a in params)
    if rate.lower() not in {"percent", "percentage"}:
        return None
    body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
    if len(body) != 1 or not isinstance(body[0], ast.Return):
        return None
    call = body[0].value
    if (not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name)
            or call.func.id != "round" or len(call.args) != 2 or call.keywords):
        return None
    expr, digits = call.args
    if (not isinstance(expr, ast.BinOp) or not isinstance(expr.op, (ast.Sub, ast.Add))
            or not isinstance(expr.left, ast.Name) or expr.left.id != base
            or not isinstance(expr.right, ast.Name) or expr.right.id != rate
            or not isinstance(digits, ast.Constant) or type(digits.value) is not int
            or not 0 <= digits.value <= 12):
        return None

    subtract = isinstance(expr.op, ast.Sub)
    operator = "-" if subtract else "+"
    distinguished = False
    for test in evidence.get("tests", []):
        try:
            module = ast.parse(test.get("source") or "")
        except (TypeError, SyntaxError):
            return None
        statements = [st for node in module.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                      for st in node.body]
        recognized = False
        for st in statements:
            if isinstance(st, ast.Assert) and isinstance(st.test, ast.Compare) and len(st.test.ops) == 1 and isinstance(st.test.ops[0], ast.Eq):
                actual, expected = st.test.left, st.test.comparators[0]
            elif (isinstance(st, ast.Expr) and isinstance(st.value, ast.Call)
                  and isinstance(st.value.func, ast.Attribute) and st.value.func.attr == "assertEqual"
                  and len(st.value.args) == 2 and not st.value.keywords):
                actual, expected = st.value.args
            else:
                continue
            if (not isinstance(actual, ast.Call) or not isinstance(actual.func, ast.Name)
                    or actual.func.id != symbol or len(actual.args) != 2 or actual.keywords):
                continue
            try:
                amount, percentage, wanted = (ast.literal_eval(n) for n in [*actual.args, expected])
            except (ValueError, TypeError, SyntaxError):
                return None
            if any(type(v) not in (int, float) or not abs(v) <= 10**9 for v in (amount, percentage, wanted)):
                return None
            change = amount * percentage / 100
            if round(amount - change if subtract else amount + change, digits.value) != wanted:
                return None
            recognized = True
            distinguished |= round(amount - percentage if subtract else amount + percentage, digits.value) != wanted
        if not recognized:
            return None
    if not distinguished:
        return None
    old = ast.get_source_segment(source, expr)
    return _patch(source, old, f"{base} {operator} ({base} * {rate} / 100)") if old else None

def go_format_integer_patch(source, finding):
    """Correct a native vet-confirmed direct integer-to-string formatting mismatch."""
    if finding.get("tool") != "go_vet" or not str(finding.get("file", "")).endswith(".go"):
        return None
    diagnostic = re.fullmatch(r"fmt\.Sprintf format %s has arg (\w+) of wrong type (int|int8|int16|int32|int64|uint|uint8|uint16|uint32|uint64|uintptr)", finding.get("issue", ""))
    symbol = finding.get("symbol") or (finding.get("test_evidence") or {}).get("symbol")
    if not diagnostic or not symbol or not re.fullmatch(r"[A-Za-z_]\w*", symbol):
        return None
    arg, kind = diagnostic.groups()
    if not re.search(r'(?m)^\s*import\s+"fmt"\s*$|^\s*"fmt"\s*$', source):
        return None
    # Restrict to the direct one-argument function. More complicated formatting
    # (dynamic strings, flags, multiple arguments or aliases) needs review.
    pattern = (r"(?m)^func\s+" + re.escape(symbol) + r"\(\s*" + re.escape(arg) +
               r"\s+" + kind + r'\s*\)\s*string\s*\{\s*return\s+fmt\.Sprintf\("%s",\s*' +
               re.escape(arg) + r"\s*\)\s*\}")
    matches = list(re.finditer(pattern, source))
    if len(matches) != 1:
        return None
    old = matches[0][0]
    return _patch(source, old, old.replace('"%s"', '"%d"', 1))


def go_reader_resource_patch(source, finding):
    """Add cleanup to an unambiguous os.Open/io.ReadAll ownership pattern.

    Preserve the original read result, including partial bytes returned with an
    error. Only match straight-line functions with a checked open and no
    ownership transfer; other forms remain outside this deterministic repair.
    """
    if finding.get("tool") != "go_leak_detector" or not str(finding.get("file", "")).endswith(".go"):
        return None
    symbol = finding.get("symbol")
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Za-z_]\w*", symbol):
        return None
    # Match real source, not a function declaration embedded in a comment or
    # raw string. The narrow repair does not support aliases or dot imports.
    from tools.resource_evidence import _masked
    code = _masked(source)
    literals = _masked(source, strings=False)
    imports = set()
    for m in re.finditer(r'(?m)^import[ \t]+(?:"([^"\n]+)"[ \t]*$|\(([^)]*)\))', literals):
        if code[m.start():m.start()+6] != "import":
            continue
        if m[1]:
            imports.add(m[1])
        else:
            imports.update(re.findall(r'(?m)^[ \t]*"([^"\n]+)"[ \t]*$', m[2]))
    if not {"os", "io"} <= imports:
        return None
    ident = r"[A-Za-z_]\w*"
    pattern = (
        r"(?m)^func[ \t]+" + re.escape(symbol) +
        r"\([ \t]*(?P<path>" + ident + r")[ \t]+string[ \t]*\)[ \t]*"
        r"\([ \t]*string[ \t]*,[ \t]*error[ \t]*\)[ \t]*\{\n"
        r"(?P<indent>[ \t]+)(?P<handle>" + ident + r"),[ \t]*(?P<err>" + ident +
        r")[ \t]*:=[ \t]*os\.Open\((?P=path)\)[ \t]*\n"
        r"(?P=indent)if[ \t]+(?P=err)[ \t]*!=[ \t]*nil[ \t]*\{\n"
        r'[ \t]+return[ \t]+"",[ \t]*(?P=err)[ \t]*\n'
        r"(?P=indent)\}[ \t]*\n"
        r"(?P<read>(?P=indent)(?P<data>" + ident + r"),[ \t]*(?P=err)"
        r"[ \t]*:=[ \t]*io\.ReadAll\((?P=handle)\)[ \t]*\n)"
        r"(?P=indent)return[ \t]+string\((?P=data)\),[ \t]*(?P=err)[ \t]*\n\}"
    )
    matches = [m for m in re.finditer(pattern, source) if code[m.start():m.start()+4] == "func"]
    if len(matches) != 1:
        return None
    m = matches[0]
    names = [m["path"], m["handle"], m["err"], m["data"]]
    if len(set(names)) != len(names) or set(names) & {"_", "os", "io", "string", "error", "nil"}:
        return None
    insertion = m.start("read") - m.start()
    old = m[0]
    new = old[:insertion] + f'{m["indent"]}defer {m["handle"]}.Close()\n' + old[insertion:]
    return _patch(source, old, new)


def java_reader_resource_patch(source, finding):
    """Wrap a direct reader/return pattern in try-with-resources, not arbitrary I/O."""
    if (finding.get("tool") != "memory_leak_checker" or finding.get("rule") != "java-resource-BufferedReader"
            or not str(finding.get("file", "")).endswith(".java")):
        return None
    symbol = finding.get("symbol")
    if not symbol or not re.fullmatch(r"[A-Za-z_]\w*", symbol):
        return None
    imports = set(re.findall(r"(?m)^\s*import\s+java\.io\.(\w+)\s*;", source))
    if not {"BufferedReader", "FileReader", "IOException"} <= imports:
        return None
    pattern = (r"(?m)^(?P<indent>[ \t]+)(?:public|private|protected)[ \t]+static[ \t]+String[ \t]+" +
               re.escape(symbol) + r"\(\s*String\s+(?P<path>" + _IDENT + r")\s*\)\s*throws\s+IOException\s*\{\n"
               r"(?P<bodyindent>[ \t]+)(?P<declaration>BufferedReader\s+(?P<reader>" + _IDENT +
               r")\s*=\s*new\s+BufferedReader\(new\s+FileReader\((?P=path)\)\))\s*;\n"
               r"(?P=bodyindent)return\s+(?P=reader)\.readLine\(\);\n(?P=indent)\}")
    matches = list(re.finditer(pattern, source))
    if len(matches) != 1:
        return None
    m = matches[0]
    indent = m["bodyindent"]
    nested = indent + ("\t" if indent.endswith("\t") else " " * max(1, len(indent)-len(m["indent"])))
    old = m[0]
    head = old.split("\n", 1)[0]
    new = (head + "\n" + indent + "try (" + m["declaration"] + ") {\n" +
           nested + f'return {m["reader"]}.readLine();\n' + indent + "}\n" + m["indent"] + "}")
    return _patch(source, old, new)
