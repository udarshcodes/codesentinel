"""Bounded, read-only mapping from pytest failures to local implementation symbols.

Test output is untrusted diagnostic evidence, not a command, a file-write
instruction, or proof of root cause. Only direct, unambiguous local imports
are mapped; unresolved/ambiguous test failures remain validation diagnostics.
"""
import ast
import os
import re

from tools.safe_repo import safe_read_text, safe_walk

_MAX_FAILURES = 50
_IGNORED = {"node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", "vendor", "dist", "build", "target"}


def is_test_file(path):
    parts = path.replace("\\", "/").split("/")
    name = parts[-1]
    return any(part in {"test", "tests", "__tests__"} for part in parts[:-1]) or (
        name.startswith("test_") or name.endswith(("_test.py", ".test.js", ".spec.js", ".test.ts", ".spec.ts", ".test.mjs", ".spec.mjs", ".test.cjs", ".spec.cjs", "_test.go", "Test.java", "Tests.java"))
    )


def has_python_tests(repo):
    if not repo or not os.path.isdir(repo):
        return False
    for count, (root, dirs, files, _) in enumerate(safe_walk(repo)):
        if count >= 5000:
            return False
        dirs[:] = [d for d in dirs if d not in _IGNORED and not d.startswith(".")]
        if any(f.endswith(".py") and (f.startswith("test_") or f.endswith("_test.py")) for f in files):
            return True
    return False


def node_manifest_paths(repo):
    """Discover standalone Node projects consistently, including nested apps.

    Ignore dependency caches, generated output and test fixture directories.
    Retain the historical root/frontend/backend ordering for existing reports.
    Other manifests are considered when they configure checks or have a lock.
    """
    import json
    from tools.safe_repo import safe_path_exists
    conventional = ("frontend/package.json", "backend/package.json", "package.json")
    found = [path for path in conventional if safe_path_exists(repo, path)]
    additional = []
    for index, (root, dirs, files, _) in enumerate(safe_walk(repo)):
        if index >= 5000:
            break
        dirs[:] = sorted(d for d in dirs if d not in _IGNORED | {"fixtures", "__fixtures__", "testdata"} and not d.startswith("."))
        if "package.json" not in files:
            continue
        path = os.path.relpath(os.path.join(root, "package.json"), repo).replace(os.sep, "/")
        if path in found:
            continue
        if "package-lock.json" in files:
            additional.append(path)
            continue
        try:
            scripts = json.loads(safe_read_text(repo, path, max_bytes=256_000)).get("scripts", {})
            if isinstance(scripts, dict) and any(scripts.get(name) for name in ("test", "build", "lint")):
                additional.append(path)
        except (ValueError, OSError, AttributeError):
            continue
    return found + sorted(additional)


def _parse(repo, path):
    try:
        text = safe_read_text(repo, path, max_bytes=256_000)
        return text, ast.parse(text)
    except (OSError, ValueError, SyntaxError):
        return "", None


def pytest_failure_targets(repo, logs):
    """Return conservative evidence for direct imported function calls in failed tests."""
    targets = {}
    lines = [line for line in logs.splitlines() if line.startswith("FAILED ")][:_MAX_FAILURES]
    for line in lines:
        match = re.match(r"FAILED ([\w./-]+\.py)::([\w:]+)(?:\[[^\]]*\])?(?:\s|$)", line)
        if not match:
            continue
        test_file, node = match.groups()
        if any(part in {"", ".", ".."} for part in test_file.split("/")) or not is_test_file(test_file):
            continue
        test_text, test_tree = _parse(repo, test_file)
        if test_tree is None:
            continue
        # Match the complete class/function node path, avoiding duplicate test names.
        body = test_tree.body
        test = None
        for part in node.split("::"):
            matches = [item for item in body if isinstance(item, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == part]
            if len(matches) != 1:
                test = None
                break
            test = matches[0]
            body = test.body
        if not isinstance(test, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        imported = {}
        for item in test_tree.body:
            if not isinstance(item, ast.ImportFrom) or item.level or not item.module:
                continue
            for alias in item.names:
                if alias.name != "*":
                    imported[alias.asname or alias.name] = (item.module, alias.name)
        calls = {n.func.id for n in ast.walk(test) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        candidates = []
        for name in sorted(calls & imported.keys()):
            module, symbol = imported[name]
            for prefix in ("", "src/"):
                path = prefix + module.replace(".", "/") + ".py"
                if is_test_file(path):
                    continue
                _, tree = _parse(repo, path)
                if tree is None:
                    continue
                for item in tree.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == symbol:
                        candidates.append((path, symbol, item.lineno, item.end_lineno))
        if len(candidates) != 1:
            continue
        path, symbol, start, end = candidates[0]
        key = (path, symbol)
        target = targets.setdefault(key, {"file": path, "symbol": symbol, "line": start, "end_line": end, "tests": []})
        # Preserve actual assertions and test fixture contracts for code generation,
        # but limit context and never select a test as the repair destination.
        snippet = ast.get_source_segment(test_text, test) or ""
        if len(target["tests"]) < 3:
            target["tests"].append({"node": f"{test_file}::{node}", "diagnostic": line[:500], "source": snippet[:2600]})
    return list(targets.values())


def enrich_findings(repo, findings, logs, suite="Python"):
    """Attach test evidence to scanner findings, or add a new functional finding."""
    updated = [dict(finding) for finding in findings]
    for target in suite_failure_targets(repo, logs, suite):
        target = {**target, "suite": suite}
        existing = [finding for finding in updated if finding.get("file") == target["file"] and
                    isinstance(finding.get("line"), int) and target["line"] <= finding["line"] <= target["end_line"] and
                    finding.get("remediation_mode") != "manual_review" and finding.get("tool") not in
                    {"dead_code_detector", "dead_file_checker", "long_method_detector", "css_quality_checker"}]
        if existing:
            for finding in existing:
                finding["test_evidence"] = target
            continue
        updated.append({"file": target["file"], "line": target["line"], "symbol": target["symbol"],
                        "tool": ("typescript_build_baseline" if suite.startswith("TypeScript build (") else "java_test_baseline" if suite.startswith("Java (") else {"Python": "pytest_baseline", "Go": "go_test_baseline", "Rust": "rust_test_baseline"}.get(suite, "node_test_baseline")), "category": "functional", "severity": "HIGH",
                        "issue": (f"Existing TypeScript compiler error in {target['symbol']}; inspect the compiler diagnostic and declared type contract."
                                  if suite.startswith("TypeScript build (") else
                                  f"Existing test failure involving {target['symbol']}; inspect the test contract and implementation."),
                        "test_evidence": target})
    return updated


def collection_import_patch_ids(repo, logs, patches):
    """Attribute missing-import collection errors only to diffs adding that root.

    Require a traceback location in implementation source, verify the current
    import, and inspect the actual accepted unified diff (not model text).
    """
    from tools.python_import_guard import absolute_import_roots

    matched = []
    frames = set()
    for line in logs.splitlines():
        frame = re.match(r'^(?:File ")?(?:/sandbox/repo/)?([\w./-]+\.py)(?::\d+:|", line \d+)', line.strip())
        if frame:
            path = frame[1]
            if not path.startswith("/") and not is_test_file(path) and not any(part in {"", ".", ".."} for part in path.split("/")):
                frames.add(path)
        missing = re.search(r"ModuleNotFoundError: No module named ['\"]([\w.]+)['\"]", line)
        if not missing:
            continue
        root = missing[1].split(".")[0]
        for path in frames:
            _, tree = _parse(repo, path)
            if tree is None or root not in absolute_import_roots(tree):
                continue
            for patch in patches:
                if patch.get("file") != path or not patch.get("applied") or patch.get("excluded_from_validation") or patch.get("patch_id") is None:
                    continue
                added = set()
                removed = set()
                for diff_line in patch.get("diff", "").splitlines():
                    if not diff_line.startswith(("+", "-")) or diff_line.startswith(("+++", "---")):
                        continue
                    try:
                        roots = absolute_import_roots(ast.parse(diff_line[1:].strip()))
                    except SyntaxError:
                        continue
                    (added if diff_line.startswith("+") else removed).update(roots)
                if root in added - removed:
                    matched.append(patch["patch_id"])
        frames.clear()
    return list(dict.fromkeys(matched))


def failed_patch_ids(repo, logs, patches, issues, suite="Python"):
    """Associate failures with actual planned implementation symbols/files, not the last patch."""
    targets = suite_failure_targets(repo, logs, suite)
    by_id = {str(issue.get("id")): issue for issue in issues}
    matched = []
    patches = list(patches)
    for target in targets:
        candidates = [patch for patch in patches if patch.get("file") == target["file"] and patch.get("patch_id") is not None]
        evidence_matches = []
        unknown = []
        for patch in candidates:
            issue_id = patch["patch_id"]
            finding = by_id.get(str(issue_id), {}).get("original_finding", {})
            symbol = (finding.get("test_evidence") or {}).get("symbol") or finding.get("symbol")
            if symbol == target["symbol"]:
                evidence_matches.append(issue_id)
            elif not symbol:
                unknown.append(issue_id)
        matched.extend(evidence_matches or (unknown if len(unknown) == 1 and len(candidates) == 1 else []))
    return list(dict.fromkeys(matched))

# Native Node TAP, Go's test runner and Rust's test harness all report failed
# test identities. Restrict mapping to straightforward, local source contracts;
# avoid guessing when a test exercises several implementation functions.
BASELINE_TOOLS = {"typescript_build_baseline", "pytest_baseline", "node_test_baseline", "go_test_baseline", "rust_test_baseline", "java_test_baseline"}


def _read(repo, path):
    try:
        return safe_read_text(repo, path, max_bytes=256_000)
    except (OSError, ValueError):
        return ""


def _files(repo, suffix):
    count = 0
    for index, (root, dirs, files, _) in enumerate(safe_walk(repo)):
        if index >= 5000:
            break
        dirs[:] = [d for d in dirs if d not in _IGNORED and not d.startswith(".")]
        for name in files:
            if name.endswith(suffix):
                count += 1
                if count > 5000:
                    return
                yield os.path.relpath(os.path.join(root, name), repo).replace(os.sep, "/")


def _definitions(source, pattern):
    matches = list(re.finditer(pattern, source, re.M))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(source)
        yield match.group(1), source.count("\n", 0, match.start()) + 1, source.count("\n", 0, end) + (1 if index + 1 == len(matches) else 0)


def anchor_finding_symbols(repo, findings):
    """Record pre-edit function identities for later test-driven retries.

    Use only unambiguous local function declarations. Original line numbers
    cannot reliably be used after an earlier repair inserts/removes lines.
    """
    definitions_by_file = {}
    anchored = []
    patterns = {
        ".js": r"^(?:export\s+)?(?:async\s+)?function\s+([\w$]+)\s*\(",
        ".mjs": r"^(?:export\s+)?(?:async\s+)?function\s+([\w$]+)\s*\(",
        ".cjs": r"^(?:async\s+)?function\s+([\w$]+)\s*\(",
        ".ts": r"^(?:export\s+)?(?:async\s+)?function\s+([\w$]+)\s*\(",
        ".go": r"^func\s+(\w+)\s*\(",
        ".java": r"^[ \t]*(?:public|private|protected)[ \t]+static[ \t]+[\w.<>\[\]]+[ \t]+(\w+)\s*\(",
        ".rs": r"^(?:pub\s+)?(?:async\s+)?fn\s+(\w+)\s*\(",
    }
    for finding in findings:
        path, line = finding.get("file"), finding.get("line")
        if not path or not isinstance(line, int) or line < 1 or finding.get("symbol") or is_test_file(path):
            anchored.append(finding)
            continue
        if path not in definitions_by_file:
            suffix = os.path.splitext(path)[1]
            if suffix == ".py":
                _, tree = _parse(repo, path)
                definitions_by_file[path] = [(node.name, node.lineno, node.end_lineno)
                    for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))] if tree else []
            elif suffix in patterns:
                source = _read(repo, path)
                if suffix == ".rs":
                    source = re.split(r"(?m)^\s*#\[cfg\(test\)\]", source, maxsplit=1)[0]
                definitions_by_file[path] = list(_definitions(source, patterns[suffix]))
            else:
                definitions_by_file[path] = []
        candidates = [name for name, start, end in definitions_by_file[path] if start <= line <= end]
        anchored.append({**finding, "symbol": candidates[0]} if len(candidates) == 1 else finding)
    return anchored


def _target(path, symbol, line, end_line, node, diagnostic, source):
    return {"file": path, "symbol": symbol, "line": line, "end_line": end_line,
            "tests": [{"node": node, "diagnostic": diagnostic[:700], "source": source[:2600]}]}


def _combine(targets):
    result = {}
    for target in targets:
        key = target["file"], target["symbol"]
        if key not in result:
            result[key] = target
        elif len(result[key]["tests"]) < 3:
            result[key]["tests"].extend(target["tests"])
    return list(result.values())


def node_failure_targets(repo, logs, project_dir=""):
    import posixpath
    result = []
    # TAP location belongs to the failing test, rather than a stack frame
    # in a runtime library. Docker mounts the selected project at /sandbox/repo.
    blocks = re.split(r"(?m)^not ok \d+ - ", logs)[1:_MAX_FAILURES + 1]
    # Node versions/reporters may emit the spec reporter's "test at" instead.
    if not blocks:
        blocks = re.split(r"(?m)(?=^test at )", logs)[1:_MAX_FAILURES + 1]
    for block in blocks:
        location = re.search(r"(?m)^\s*(?:location:\s*['\"]?|test at )(?:/sandbox/repo/)?([\w./-]+\.(?:js|mjs|ts|cjs)):(\d+):\d+", block)
        if not location:
            continue
        path = posixpath.normpath(posixpath.join(project_dir, location[1]))
        if path.startswith("../") or not is_test_file(path):
            continue
        test_source = _read(repo, path)
        lines = test_source.splitlines()
        start = int(location[2]) - 1
        if not 0 <= start < len(lines) or not re.match(r"\s*(?:test|it)\s*\(", lines[start]):
            continue
        end = next((i for i in range(start + 1, len(lines)) if re.match(r"\s*(?:test|it)\s*\(", lines[i])), len(lines))
        snippet = "\n".join(lines[start:end])[:2600]
        called = set(re.findall(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*\(", snippet))
        candidates = []
        for imports, module in re.findall(r"\bimport\s*\{([^}]+)\}\s*from\s*['\"]([^'\"]+)['\"]", test_source):
            if not module.startswith("."):
                continue
            source_path = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
            if source_path.startswith("../") or is_test_file(source_path):
                continue
            source = _read(repo, source_path)
            definitions = list(_definitions(source, r"^[ \t]*(?:export\s+)?(?:async\s+)?function\s+([\w$]+)\s*\("))
            for item in imports.split(","):
                alias = re.fullmatch(r"\s*([\w$]+)(?:\s+as\s+([\w$]+))?\s*", item)
                if alias and (alias[2] or alias[1]) in called:
                    candidates.extend((source_path, *definition) for definition in definitions if definition[0] == alias[1])
        if len(candidates) == 1:
            result.append(_target(*candidates[0], f"{path}:{start + 1}", block.split("\n  ...", 1)[0], snippet))
    return _combine(result)


def go_failure_targets(repo, logs):
    result = []
    failed = set(re.findall(r"(?m)^--- FAIL: (Test\w+)\s", logs)[:_MAX_FAILURES])
    if not failed:
        return []
    files = list(_files(repo, ".go"))
    for name in sorted(failed):
        tests = []
        for path in files:
            if not path.endswith("_test.go"):
                continue
            source = _read(repo, path)
            for symbol, line, end in _definitions(source, r"^func\s+(\w+)\s*\("):
                if name == symbol:
                    tests.append((path, "\n".join(source.splitlines()[line-1:end-1]), re.search(r"(?m)^package\s+(\w+)", source)))
        if len(tests) != 1:
            continue
        path, snippet, package = tests[0]
        if not package:
            continue
        candidates = []
        called = set(re.findall(r"(?<![\w.])(\w+)\s*\(", snippet))
        for implementation in files:
            if implementation.endswith("_test.go") or os.path.dirname(implementation) != os.path.dirname(path):
                continue
            source = _read(repo, implementation)
            implementation_package = re.search(r"(?m)^package\s+(\w+)", source)
            if not implementation_package or implementation_package[1] != package[1]:
                continue
            candidates.extend((implementation, *definition) for definition in _definitions(source, r"^func\s+(\w+)\s*\(") if definition[0] in called)
        if len(candidates) == 1:
            diagnostic = next((line for line in logs.splitlines() if line.startswith("--- FAIL: " + name)), name)
            result.append(_target(*candidates[0], f"{path}::{name}", diagnostic, snippet))
    return _combine(result)


def rust_failure_targets(repo, logs):
    result = []
    failed = set(re.findall(r"(?m)^test (?:[\w:]+::)?(\w+) \.\.\. FAILED\s*$", logs)[:_MAX_FAILURES])
    if not failed:
        return []
    files = list(_files(repo, ".rs"))
    for name in sorted(failed):
        tests = []
        for path in files:
            source = _read(repo, path)
            for match in re.finditer(r"(?m)^\s*#\[test\]\s*\n\s*fn\s+(\w+)\s*\(", source):
                if match[1] == name:
                    tail = source[match.start():]
                    next_fn = re.search(r"(?m)^\s*(?:#\[test\]|(?:pub\s+)?fn\s+\w+\s*\()", tail[match.end()-match.start():])
                    end = match.end()-match.start() + next_fn.start() if next_fn else len(tail)
                    tests.append((path, tail[:end][:2600]))
        if len(tests) != 1:
            continue
        path, snippet = tests[0]
        source = _read(repo, path)
        called = set(re.findall(r"(?<![\w.:])(\w+)\s*\(", snippet)) - {name}
        # Only map directly to functions in this same module, before inline tests.
        production = re.split(r"(?m)^\s*#\[cfg\(test\)\]", source, maxsplit=1)[0]
        candidates = [(path, *definition) for definition in _definitions(production, r"^[ \t]*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)\s*\(") if definition[0] in called]
        if len(candidates) == 1:
            result.append(_target(*candidates[0], f"{path}::{name}", f"Rust test {name} failed", snippet))
    return _combine(result)


# Standalone Java test mains with an adjacent, same-named implementation.
# Build and run within ONE isolated container: separate invocations lose /tmp.
# The script is constant, and all repository-controlled paths are positional
# arguments, never shell code. Disable annotation processing and ambient classpaths.
_JAVA_MAIN_COMMAND = """set -eu
command -v javac >/dev/null && command -v java >/dev/null || exit 127
out=$(mktemp -d /tmp/cs-java.XXXXXX)
javac -proc:none -classpath "$out" -sourcepath "$out" -d "$out" "$1" "$2"
exec java -ea -cp "$out" "$3"
"""
_JAVA_PACKAGE = r"(?m)^\s*package\s+([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*;"
_JAVA_METHOD = r"^[ \t]*(?:public|private|protected)[ \t]+static[ \t]+[\w.<>\[\]]+[ \t]+(\w+)\s*\("


def _standalone_java_pair(repo, test):
    from tools.safe_repo import safe_path_exists
    # Restrict to ordinary Java paths and matching source/test pairs. Do not
    # pass paths beginning with '-' or '@' as javac arguments.
    if not re.fullmatch(r"(?:[A-Za-z0-9_.-]+/)*[A-Za-z_]\w*Test\.java", test):
        return None
    if any(part in {".", ".."} for part in test.split("/")):
        return None
    directory, name = os.path.split(test)
    implementation = os.path.join(directory, name[:-9] + ".java").replace(os.sep, "/")
    # Maven/Gradle projects are handled by their configured framework.
    ancestor = directory
    while True:
        if any(safe_path_exists(repo, os.path.join(ancestor, manifest))
               for manifest in ("pom.xml", "build.gradle", "build.gradle.kts")):
            return None
        if not ancestor:
            break
        ancestor = os.path.dirname(ancestor)
    test_source, source = _read(repo, test), _read(repo, implementation)
    if not source or not re.search(r"\bpublic\s+static\s+void\s+main\s*\(\s*String\s*\[\s*\]\s+\w+\s*\)", test_source):
        return None
    test_class = name[:-5]
    if not re.search(r"\bclass\s+" + re.escape(test_class) + r"\b", test_source):
        return None
    package = re.search(_JAVA_PACKAGE, test_source)
    source_package = re.search(_JAVA_PACKAGE, source)
    if (package[1] if package else "") != (source_package[1] if source_package else ""):
        return None
    qualified = (package[1] + "." if package else "") + test_class
    return implementation, qualified, test_source, source


def standalone_java_suites(repo):
    """Identify standalone, explicitly executable paired Java test classes."""
    suites = []
    for test in sorted(_files(repo, "Test.java")):
        pair = _standalone_java_pair(repo, test)
        if pair:
            implementation, qualified, _, _ = pair
            suites.append((f"Java ({test})", ["sh", "-c", _JAVA_MAIN_COMMAND, "cs-java",
                           "./" + implementation, "./" + test, qualified]))
    return suites


def java_failure_targets(repo, logs, suite):
    """Map only a Java assertion's direct, unique local static method call."""
    test = suite[6:-1]
    pair = _standalone_java_pair(repo, test)
    if not pair or not re.search(r"(?m)^Exception in thread \"main\" java\.lang\.AssertionError\b", logs):
        return []
    implementation, qualified, test_source, source = pair
    frame = re.search(r"(?m)^\s*at " + re.escape(qualified) + r"\.main\("
                      + re.escape(os.path.basename(test)) + r":(\d+)\)\s*$", logs)
    lines = test_source.splitlines()
    if not frame or not 1 <= int(frame[1]) <= len(lines):
        return []
    index = int(frame[1]) - 1
    snippet = lines[index]
    # Explicit assertion throw on the following line of a simple if guard.
    if re.fullmatch(r"\s*throw new AssertionError\(.*\);\s*", snippet) and index:
        if re.match(r"\s*if\s*\(", lines[index - 1]):
            snippet = lines[index - 1] + "\n" + snippet
    cls = os.path.basename(implementation)[:-5]
    calls = set(re.findall(r"\b" + re.escape(cls) + r"\.(\w+)\s*\(", snippet))
    candidates = [item for item in _definitions(source, _JAVA_METHOD) if item[0] in calls]
    if len(calls) != 1 or len(candidates) != 1:
        return []
    return [_target(implementation, *candidates[0], f"{test}::main:{index + 1}", frame[0].strip(), snippet)]


def typescript_build_label(repo, manifest, package):
    """Recognize explicit standalone no-emit compiler builds, not arbitrary scripts."""
    from tools.safe_repo import safe_path_exists
    scripts = package.get("scripts", {})
    dependencies = {**package.get("dependencies", {}), **package.get("devDependencies", {})}
    config = os.path.join(os.path.dirname(manifest), "tsconfig.json")
    if ("typescript" in dependencies and scripts.get("build", "").strip() in
            {"tsc --noEmit", "tsc --noEmit --pretty false"} and
            safe_path_exists(repo, config)):
        return f"TypeScript build ({manifest})"
    return None


def typescript_failure_targets(repo, logs, manifest):
    """Map ordinary tsc diagnostics to actual local implementation functions only."""
    import posixpath
    result = []
    pattern = r"(?m)^([^\r\n():]+\.(?:ts|tsx))\((\d+),(\d+)\): error (TS\d+): ([^\r\n]+)"
    for match in list(re.finditer(pattern, logs))[:_MAX_FAILURES]:
        raw, line, _, code, message = match.groups()
        raw = raw.replace("\\", "/")
        if raw.startswith("/sandbox/repo/"):
            path = raw.removeprefix("/sandbox/repo/")
        elif raw.startswith("/") or ".." in raw.split("/"):
            continue
        else:
            path = posixpath.normpath(posixpath.join(posixpath.dirname(manifest), raw))
        if is_test_file(path) or path.endswith(".d.ts") or set(path.split("/")) & _IGNORED:
            continue
        source = _read(repo, path)
        line = int(line)
        if not source or not 1 <= line <= len(source.splitlines()):
            continue
        defs = list(_definitions(source, r"^(?:export\s+)?(?:async\s+)?function\s+([\w$]+)\s*\("))
        candidates = [(name, start, end) for name, start, end in defs if start <= line <= end]
        if len(candidates) != 1:
            continue
        name, start, end = candidates[0]
        result.append(_target(path, name, start, end, f"{path}:{line}", f"{code}: {message}",
                              "\n".join(source.splitlines()[start-1:end])))
    return _combine(result)


def suite_failure_targets(repo, logs, suite="Python"):
    if suite.startswith("TypeScript build (") and suite.endswith(")"):
        return typescript_failure_targets(repo, logs, suite[len("TypeScript build ("):-1])
    if suite == "Python":
        return pytest_failure_targets(repo, logs)
    if suite.startswith("Node.js (") and suite.endswith(")"):
        return node_failure_targets(repo, logs, os.path.dirname(suite[9:-1]))
    if suite == "Go":
        return go_failure_targets(repo, logs)
    if suite == "Rust":
        return rust_failure_targets(repo, logs)
    if suite.startswith("Java (") and suite.endswith(")"):
        return java_failure_targets(repo, logs, suite)
    return []


def protected_inline_tests_changed(path, before, after):
    """Fail closed on edits to inline Rust test modules/functions, including
    deleting their attributes. Preserve the original suffix verbatim when tests
    are mixed in a source file; complex layouts require manual review."""
    if not path.endswith(".rs"):
        return False
    marker = re.compile(r"(?m)^\s*#\[\s*(?:cfg\s*\(\s*test\s*\)|test)\s*\]")
    match = marker.search(before)
    if not match:
        return False
    modified = marker.search(after)
    if not modified or before[match.start():].strip() != after[modified.start():].strip():
        return True
    # A new attribute directly before a protected module can disable its tests.
    return (before[:match.start()].rstrip().splitlines()[-1:] !=
            after[:modified.start()].rstrip().splitlines()[-1:]) and after[:modified.start()].rstrip().endswith("]")


def collect_baseline_evidence(repo, findings, notes):
    """Run each supported, detected baseline without permitting repository edits.
    New findings never target test files, and setup failure isn't a test failure.
    """
    import json
    from tools.safe_repo import safe_path_exists
    from tools.project_dependencies import prepare_python_dependencies
    from tools.node_dependencies import prepare_node_dependencies
    from tools.sandbox_runner import run_sandboxed_subprocess
    from tools.test_suite_status import classify_test_suite_status

    if not repo or not os.path.isdir(repo):
        return {}
    suites = []
    if has_python_tests(repo):
        suites.append(("Python", ["python", "-m", "pytest", "--tb=short", "-q", "--color=no", "-p", "no:cacheprovider"], repo, prepare_python_dependencies))
    for path in node_manifest_paths(repo):
        try:
            package = json.loads(_read(repo, path))
            script = package.get("scripts", {}).get("test", "")
            compiler_label = typescript_build_label(repo, path, package)
            if compiler_label:
                suites.append((compiler_label, ["node", "node_modules/typescript/bin/tsc", "--noEmit", "--pretty", "false"], os.path.dirname(os.path.join(repo, path)), prepare_node_dependencies))
            if script and 'echo "Error: no test specified"' not in script:
                suites.append((f"Node.js ({path})", ["npm", "test"], os.path.dirname(os.path.join(repo, path)), prepare_node_dependencies))
        except (ValueError, AttributeError, TypeError):
            continue
    if safe_path_exists(repo, "go.mod"):
        suites.append(("Go", ["go", "test", "-vet=off", "./..."], repo, None))
    if safe_path_exists(repo, "Cargo.toml"):
        suites.append(("Rust", ["cargo", "test", "--locked"], repo, None))
    suites.extend((label, command, repo, None) for label, command in standalone_java_suites(repo))
    if not suites:
        return {}
    updated = list(findings)
    notes = list(notes)
    statuses = []
    suite_statuses = []
    for label, command, cwd, prepare in suites:
        status = "UNAVAILABLE"
        try:
            preparation = prepare(cwd) if prepare else {}
            if preparation.get("status") == "failed":
                notes.append(f"{label} baseline tests were not run: dependency preparation failed.")
                notes.append(f"{label} baseline diagnostic: {bounded_diagnostics(str(preparation.get('error', 'No preparation details available.')), 1200)}")
            else:
                result = run_sandboxed_subprocess(command, cwd=cwd, timeout=90, read_only_repo=True, max_output_bytes=1_000_000)
                logs = result.get("stdout", "") + "\n" + result.get("stderr", "")
                status = classify_test_suite_status(label, result)
                if status == "FAILED":
                    updated = enrich_findings(repo, updated, logs, suite=label)
                    mapped = len(suite_failure_targets(repo, logs, suite=label))
                    notes.append(f"{label} baseline {'compiler check' if label.startswith('TypeScript build (') else 'tests'} failed; {mapped} implementation symbols have mapped {'compiler' if label.startswith('TypeScript build (') else 'test'} evidence. Unmapped failures require validation review.")
                    if not mapped:
                        notes.append(f"{label} baseline diagnostic: {bounded_diagnostics(logs.strip(), 1200) or 'No test output was captured.'}")
                if status == "SUCCESS":
                    notes.append(f"{label} baseline {'compiler check' if label.startswith('TypeScript build (') else 'test command'} succeeded; final validation still runs all recognized suites.")
                elif status in {"NO_TESTS", "SKIPPED"}:
                    notes.append(f"{label} baseline runner reported no executed passing tests ({status}); no baseline pass is claimed.")
                elif status != "FAILED":
                    status = "UNAVAILABLE"
                    notes.append(f"{label} baseline test execution was unavailable or timed out; no baseline pass is claimed.")
                    notes.append(f"{label} baseline diagnostic: {bounded_diagnostics(logs.strip(), 1200) or 'No subprocess output was captured.'}")
        except Exception:
            status = "UNAVAILABLE"
            notes.append(f"{label} baseline test execution could not be completed.")
        statuses.append(status)
        suite_statuses.append({"name": label, "status": status})
    return {"static_findings": updated, "scanner_notes": notes, "baseline_test_suites": suite_statuses,
            "baseline_test_status": ("FAILED" if "FAILED" in statuses else "UNAVAILABLE" if "UNAVAILABLE" in statuses
                                     else "SKIPPED" if "SKIPPED" in statuses else "SUCCESS" if "SUCCESS" in statuses else "NO_TESTS")}


def bounded_diagnostics(logs, limit=6000):
    if len(logs) <= limit:
        return logs
    marker = "\n[Middle diagnostics omitted]\n"
    first = (limit - len(marker)) // 2
    return logs[:first] + marker + logs[-(limit-len(marker)-first):]
