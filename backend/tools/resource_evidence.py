"""Bounded resource-leak heuristics: match ownership, not file-wide keywords.

These are syntactic checks, not control-flow or alias analysis.
"""
import re

_IDENT = r"[A-Za-z_$][\w$]*"
# Preserve offsets and line numbers while excluding comments and literal text.
_TOKEN = re.compile(r"""//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`""")


def _masked(source, strings=True):
    return _TOKEN.sub(lambda m: "".join("\n" if c == "\n" else " " for c in m[0])
                      if strings or m[0].startswith(("//", "/*")) else m[0], source)


def _end(code, start, opening="{", closing="}"):
    level = 0
    for i in range(start, len(code)):
        if code[i] == opening:
            level += 1
        elif code[i] == closing:
            level -= 1
            if level == 0:
                return i
    return None


def _function_scopes(code):
    # Narrow named function declarations only; never borrow a cleanup from a
    # different named function. For other syntax report uncertain registrations.
    pattern = r"(?m)^[ \t]*(?:export[ \t]+)?(?:async[ \t]+)?function[ \t]+" + _IDENT + r"\s*\([^{}]*?\)\s*\{"
    for m in re.finditer(pattern, code):
        start = m.end() - 1
        end = _end(code, start)
        if end is not None:
            yield start, end


def _js_cleanup_on_known_path(tail, call):
    """Recognize immediate cleanup or a directly returned single-call disposer.

    A textual match inside a conditional, string, nested uncalled function,
    or unreachable statement is not evidence of cleanup. More complex
    lifecycle patterns remain findings for review.
    """
    statement = r"\s*;?\s*"
    if re.match(r"\s*;\s*" + call + r"\s*;", tail):
        return True
    return bool(re.fullmatch(
        r"\s*;?\s*return[ \t]+\(\s*\)[ \t]*=>\s*(?:"
        + call + r"|\{\s*" + call + statement + r"\})" + statement,
        tail,
    ))


def js_resource_findings(source):
    code, literals = _masked(source), _masked(source, strings=False)
    scopes = list(_function_scopes(code))
    pairs = {"addEventListener": "removeEventListener", "setInterval": "clearInterval",
             "setTimeout": "clearTimeout", "on": "off"}
    calls = re.compile(r"(?<![\w$])(?:(?P<receiver>" + _IDENT + r")\s*\.\s*)?"
                       r"(?P<method>addEventListener|setInterval|setTimeout|on)\s*\(")
    events = r"""(?P<event>"[A-Za-z0-9_:. -]+"|'[A-Za-z0-9_:. -]+')\s*,\s*(?P<callback>""" + _IDENT + r")(?P<capture>\s*,\s*(?:true|false))?\s*\)"
    for m in calls.finditer(code):
        method, receiver = m["method"], m["receiver"]
        if method == "on" and not receiver:
            continue
        # Skip method declarations in object fixtures.
        end = _end(code, m.end() - 1, "(", ")")
        if end is None or re.match(r"\s*\{", code[end+1:]):
            continue
        scope = next(((a, b) for a, b in reversed(scopes) if a < m.start() < b), None)
        cleaned = False
        if scope:
            a, b = scope
            prefix = r"(?<![\w$.])" + (re.escape(receiver) + r"\s*\.\s*" if receiver else "")
            cleanup = pairs[method]
            if method in {"addEventListener", "on"}:
                registration = re.match(events, literals[m.end():end+1].lstrip())
                if registration and re.search(r"(?:^|[;{}])\s*$", code[a:m.start()]):
                    event = registration["event"][1:-1]
                    callback = registration["callback"]
                    capture = (registration["capture"] or "").strip()
                    capture = r"\s*,\s*true" if capture.endswith("true") else r"(?:\s*,\s*false)?"
                    pattern = (prefix + cleanup + r"\s*\(\s*[\"']" + re.escape(event) + r"[\"']\s*,\s*" +
                               re.escape(callback) + capture + r"\s*\)")
                    cleaned = _js_cleanup_on_known_path(literals[end+1:b], pattern)
            elif method in {"setInterval", "setTimeout"}:
                declaration = re.search(r"\b(?:const|let|var)\s+(" + _IDENT + r")\s*=\s*$", code[a:m.start()])
                if declaration:
                    pattern = prefix + cleanup + r"\s*\(\s*" + re.escape(declaration[1]) + r"\s*\)"
                    cleaned = _js_cleanup_on_known_path(literals[end+1:b], pattern)
        if not cleaned:
            yield {"line": source.count("\n", 0, m.start()) + 1,
                   "column": m.start() - source.rfind("\n", 0, m.start()),
                   "rule": "js-lifecycle-" + method,
                   "issue": f"Potential memory leak: '{method}' found without matching '{pairs[method]}'. This can cause memory leaks if listeners/timers are not cleaned up."}


_JAVA_TYPES = ("FileInputStream|FileOutputStream|BufferedReader|BufferedWriter|"
               "InputStreamReader|OutputStreamWriter|FileReader|FileWriter|PrintWriter|"
               "Scanner|Socket|ServerSocket|Connection|PreparedStatement|ResultSet")
_JAVA_NEW = re.compile(r"\bnew\s+(" + _JAVA_TYPES + r")\s*\(")
# These specific standard-library wrappers close the directly owned reader.
_JAVA_OWNED = {"BufferedReader": {"FileReader", "InputStreamReader"},
               "BufferedWriter": {"FileWriter", "OutputStreamWriter"}}


def java_resource_findings(source):
    code = _masked(source)
    constructors = list(_JAVA_NEW.finditer(code))
    # Only infer wrapper ownership from explicit java.io imports.
    imported = set(re.findall(r"\bimport\s+java\.io\.(\w+|\*)\s*;", code))
    owned = set()
    for outer in constructors:
        accepted = _JAVA_OWNED.get(outer[1], set())
        inner = next((m for m in constructors if m.start() >= outer.end() and
                      not code[outer.end():m.start()].strip()), None)
        if inner and inner[1] in accepted and {outer[1], inner[1]} <= imported:
            end = _end(code, inner.end()-1, "(", ")")
            if end is not None and re.match(r"\s*\)", code[end+1:]):
                owned.add(inner.start())
    try_headers = []
    for m in re.finditer(r"\btry\s*\(", code):
        end = _end(code, m.end()-1, "(", ")")
        if end is not None:
            try_headers.append((m.end(), end))
    for m in constructors:
        if m.start() in owned:
            continue
        # Only credit a directly declared try resource, not arbitrary
        # constructors appearing in the initializer of some other resource.
        declaration = re.search(r"\b(" + _JAVA_TYPES + r")\s+(" + _IDENT + r")\s*=\s*$", code[:m.start()])
        if declaration and declaration[1] == m[1]:
            if any(a <= declaration.start() < m.start() < b for a, b in try_headers):
                continue
            # Use the innermost lexical block; never match a later sibling
            # method's close, or a different resource's close.
            stack = []
            for brace in re.finditer(r"[{}]", code[:m.start()]):
                if brace[0] == "{":
                    stack.append(brace.start())
                elif stack:
                    stack.pop()
            block_end = _end(code, stack[-1]) if stack else None
            call_end = _end(code, m.end()-1, "(", ")")
            if block_end is not None and call_end is not None:
                tail = code[call_end+1:block_end]
                close = re.escape(declaration[2]) + r"\s*\.\s*close\s*\(\s*\)\s*;"
                # Only credit immediate close or an immediately following try
                # with unconditional finally cleanup. Other closes may sit
                # behind branches/returns or be skipped by exceptions.
                if re.match(r"\s*;\s*" + close, tail):
                    continue
                attempt = re.match(r"\s*;\s*try\s*\{", tail)
                if attempt:
                    try_end = _end(tail, attempt.end()-1)
                    if try_end is not None and re.match(
                        r"\s*finally\s*\{\s*" + close + r"\s*\}", tail[try_end+1:]
                    ):
                        continue
        yield {"line": source.count("\n", 0, m.start()) + 1,
                   "column": m.start() - source.rfind("\n", 0, m.start()),
               "rule": "java-resource-" + m[1],
               "issue": f"Potential resource leak: '{m[1]}' opened without try-with-resources or explicit close(). This can leak file handles or connections."}


# Go raw strings do not support escape sequences. Mask them separately from
# Java/JS template literals, while retaining offsets and newlines.
_GO_TOKEN = re.compile(r"""//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`[^`]*`""")
_GO_IDENT = r"[A-Za-z_]\w*"
_GO_OPEN = re.compile(
    r"(?<![\w.])(?P<handle>" + _GO_IDENT + r")"
    r"\s*(?:,\s*(?P<error>" + _GO_IDENT + r"))?\s*(?::=|=)\s*"
    r"(?P<api>os\.(?:OpenFile|Open|Create)|net\.(?:Dial|Listen)|http\.(?:Get|Post|Do))\s*\("
)


def go_resource_findings(source):
    """Credit only immediate cleanup on the successful acquisition path.

    This is a bounded lexical heuristic, not complete Go control-flow analysis.
    Conditional, sibling-scope, or delayed closes remain findings for review.
    """
    code = _GO_TOKEN.sub(lambda m: "".join("\n" if c == "\n" else " " for c in m[0]), source)
    for m in _GO_OPEN.finditer(code):
        handle, error, api = m["handle"], m["error"], m["api"]
        call_end = _end(code, m.end() - 1, "(", ")")
        cleaned = False
        if call_end is not None and handle != "_":
            close = (r"defer[ \t]+" + re.escape(handle) + r"\s*\.\s*" +
                     (r"Body\s*\.\s*" if api.startswith("http.") else "") +
                     r"Close\s*\(\s*\)[ \t]*(?=;|\r?\n|\}|$)")
            # A statement boundary is required after the acquisition. The
            # optional checked-error branch must return immediately and have
            # no else branch before the unconditional defer.
            boundary = r"(?:[ \t]*;\s*|[ \t]*\r?\n\s*)"
            tail = code[call_end + 1:]
            cleaned = bool(re.match(boundary + close, tail))
            if not cleaned and error and error != "_":
                guard = (r"if[ \t]+" + re.escape(error) +
                         r"\s*!=\s*nil\s*\{\s*return\b[^{};\n]*"
                         r"(?:;[ \t]*)?\s*\}")
                cleaned = bool(re.match(boundary + guard + boundary + close, tail))
        if not cleaned:
            desc = {"os": "os.Open/Create", "net": "net.Dial/Listen",
                    "http": "http.Get/Post"}[api.split(".")[0]]
            target = handle + (".Body" if api.startswith("http.") else "")
            yield {"line": source.count("\n", 0, m.start()) + 1,
                   "column": m.start() - source.rfind("\n", 0, m.start()),
                   "issue": f"Potential resource leak (Go): {desc} result '{handle}' opened without a subsequent 'defer {target}.Close()'."}
