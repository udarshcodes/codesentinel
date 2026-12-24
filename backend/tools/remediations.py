"""Small syntax-checked repairs for well-defined scanner findings."""
import ast
import json
import os
import re


def request_timeout_patch(source, line=None):
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    aliases = {alias.asname or alias.name for node in tree.body if isinstance(node, ast.Import)
               for alias in node.names if alias.name == "requests"}
    candidates = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                  and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                  and node.func.value.id in aliases and node.func.attr in {"get", "post", "put", "patch", "delete", "head", "options", "request"}
                  and not any(key.arg in (None, "timeout") for key in node.keywords)]
    if not candidates:
        return None
    node = min(candidates, key=lambda n: abs(n.lineno - int(line or n.lineno)))
    old = ast.get_source_segment(source, node)
    if not old or not old.endswith(")"):
        return None
    prefix = old[:-1].rstrip()
    new = prefix + (" " if prefix.endswith(("(", ",")) else ", ") + "timeout=30)"
    candidate = source.replace(old, new, 1)
    ast.parse(candidate)
    return "<<<SEARCH>>>\n" + old + "\n<<<REPLACE>>>\n" + new + "\n"


def npm_dependency_patch(source, path, finding):
    from agents.dependency_analyzer import compatible_registry_update
    if os.path.basename(path) != "package.json":
        raise ValueError("Automatic npm remediation requires a package.json declaration.")
    version = finding.get("recommended_version")
    if not compatible_registry_update(finding.get("current_version"), version):
        raise ValueError("A registry-confirmed newer same-major release is required.")
    data = json.loads(source)
    changed = False
    found = False
    for group in ("dependencies", "devDependencies", "optionalDependencies"):
        if finding["package"] in data.get(group, {}):
            found = True
            if data[group][finding['package']] == version:
                continue
            data[group][finding["package"]] = version
            changed = True
    if not found:
        raise ValueError("The dependency declaration is missing from the selected manifest.")
    if not changed:
        return None
    updated = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    return "<<<SEARCH>>>\n" + source.strip("\n") + "\n<<<REPLACE>>>\n" + updated


def python_dependency_patch(source, path, finding):
    from agents.dependency_analyzer import compatible_registry_update
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet
    from packaging.utils import canonicalize_name
    version = finding.get('recommended_version')
    if not compatible_registry_update(finding.get('current_version'), version):
        raise ValueError('A registry-confirmed newer same-major release is required.')
    if os.path.basename(path) == 'pyproject.toml':
        try:
            import tomllib
        except ImportError:
            import tomli as tomllib
        values = tomllib.loads(source).get('project', {}).get('dependencies', [])
    elif os.path.basename(path) == 'requirements.txt':
        values = [line.split(' #', 1)[0].strip() for line in source.splitlines()
                  if line.strip() and not line.lstrip().startswith('#')]
    else:
        raise ValueError('Automatic Python remediation requires a static dependency manifest.')
    matches = [(value, Requirement(value)) for value in values
               if canonicalize_name(Requirement(value).name) == canonicalize_name(finding['package'])]
    if len(matches) != 1:
        raise ValueError('The selected dependency must have one unambiguous declaration.')
    original, requirement = matches[0]
    pins = [specifier.version for specifier in requirement.specifier if specifier.operator == '==']
    if pins == [version]:
        return None
    if requirement.url or pins != [finding['current_version']]:
        raise ValueError('The selected manifest does not contain the expected pinned version.')
    remaining = [str(specifier) for specifier in requirement.specifier if specifier.operator != '==']
    if not SpecifierSet(','.join(remaining)).contains(version):
        raise ValueError('The verified update violates another declared constraint.')
    requirement.specifier = SpecifierSet(','.join(remaining + ['==' + version]))
    updated = str(requirement)
    if os.path.basename(path) == 'pyproject.toml':
        tokens = [json.dumps(original, ensure_ascii=False)]
        if "'" not in original:
            tokens.append("'" + original + "'")
        token = next((value for value in tokens if source.count(value) == 1), None)
        if not token:
            raise ValueError('Cannot safely locate the quoted dependency declaration.')
        original, updated = token, json.dumps(updated, ensure_ascii=False)
    elif source.count(original) != 1:
        raise ValueError('Cannot safely locate the requirement declaration.')
    return '<<<SEARCH>>>\n' + original + '\n<<<REPLACE>>>\n' + updated + '\n'


def deferred_effect_state_patch(source, line):
    """Preserve a boolean reset followed by early return in an effect guard."""
    if not isinstance(line, int) or line < 2:
        return None
    lines = source.splitlines(keepends=True)
    index = line - 1
    if index + 2 >= len(lines):
        return None
    call = re.fullmatch(r'(\s*)(set[A-Za-z0-9_$]+)\((true|false)\);\s*', lines[index])
    if not call or lines[index + 1].strip() != 'return;' or lines[index + 2].strip() != '}':
        return None
    if not re.search(r'\bif\s*\(.*\)\s*\{\s*$', lines[index - 1]) or 'useEffect(' not in source:
        return None
    indent, setter, value = call.groups()
    if not re.search(r'\[\s*\w+\s*,\s*' + re.escape(setter) + r'\s*\]\s*=\s*useState\(', source):
        return None
    if 'codesentinelEffectReset' in source:
        return None
    old = lines[index] + lines[index + 1]
    new = (f'{indent}const codesentinelEffectReset = setTimeout(() => {setter}({value}), 0);\n'
           f'{indent}return () => clearTimeout(codesentinelEffectReset);\n')
    return '<<<SEARCH>>>\n' + old.rstrip('\n') + '\n<<<REPLACE>>>\n' + new


def deferred_cycle_import_patch(source, path, cycle_files):
    """Narrow repair for a single explicitly aliased peer import used by one function.

    This removes an eager edge, not the underlying architectural dependency.
    Leave ambiguous name binding, module initialization, exports, and multi-file
    refactors to the normal review workflow.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    if not path.endswith(".py") or len(cycle_files) < 2 or len(source) > 6000:
        return None
    # Only declaration-only modules. Top-level calls, class construction,
    # conditional initialization, and explicit exports need human reasoning.
    if any(not isinstance(n, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef))
           and not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)
                    and isinstance(n.value.value, str)) for n in tree.body):
        return None
    modules = {p.removesuffix(".py").replace("/", ".").removesuffix(".__init__")
               for p in cycle_files if p != path}
    lines = source.splitlines(keepends=True)
    for node in tree.body:
        if not isinstance(node, ast.Import) or len(node.names) != 1 or node.lineno != node.end_lineno:
            continue
        imported = node.names[0]
        name = imported.asname
        if not name or imported.name not in modules:
            continue
        if any(isinstance(n, ast.Constant) and n.value == name for n in ast.walk(tree)):
            continue
        uses = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == name]
        if not uses or any(not isinstance(n.ctx, ast.Load) for n in uses):
            continue
        functions = [f for f in tree.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and all(any(n is child for stmt in f.body for child in ast.walk(stmt)) for n in uses)]
        if len(functions) != 1:
            continue
        function = functions[0]
        if function.decorator_list or function.lineno == function.body[0].lineno:
            continue
        if any(isinstance(n, (ast.Global, ast.Nonlocal)) and name in n.names
               or isinstance(n, ast.arg) and n.arg == name
               or isinstance(n, ast.alias) and n is not imported and (n.asname or n.name.split(".")[0]) == name
               for n in ast.walk(tree)):
            continue
        if any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)) and n is not function
               for stmt in function.body for n in ast.walk(stmt)):
            continue
        # A decorated/default-evaluated function elsewhere can invoke this
        # function during import; do not move imports in such modules.
        if any(isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and
               (f.decorator_list or f.args.defaults or any(v is not None for v in f.args.kw_defaults)
                or f.returns or any(a.annotation for a in ast.walk(f.args) if isinstance(a, ast.arg)))
               for f in tree.body):
            continue
        first = function.body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
            if len(function.body) < 2:
                continue
            first = function.body[1]
        import_text = ast.get_source_segment(source, node)
        old_line = lines[node.lineno - 1]
        if not import_text or old_line.strip() != import_text:
            continue
        indent = re.match(r"[ \t]*", lines[first.lineno - 1]).group(0)
        updated = list(lines)
        updated.insert(first.lineno - 1, indent + import_text + "\n")
        del updated[node.lineno - 1]
        candidate = "".join(updated)
        ast.parse(candidate)
        return "<<<SEARCH>>>\n" + source.strip("\n") + "\n<<<REPLACE>>>\n" + candidate.strip("\n") + "\n"
    return None


def repository_allows_cycle_deferral(repo, path, source, cycle_files):
    """Conservative repository evidence check; external consumers remain unknown."""
    from tools.safe_repo import safe_read_text, safe_walk
    aliases = {n.names[0].asname for n in ast.parse(source).body
               if isinstance(n, ast.Import) and len(n.names) == 1 and n.names[0].asname}
    module = path.removesuffix(".py").replace("/", ".").removesuffix(".__init__")
    for root, dirs, files, _ in safe_walk(repo):
        dirs[:] = [d for d in dirs if d not in {"node_modules", "venv", ".venv", "target", "__pycache__", "dist", "build"}]
        for name in files:
            peer = os.path.relpath(os.path.join(root, name), repo).replace("\\", "/")
            if peer == path or not peer.endswith(".py"):
                continue
            try:
                other = safe_read_text(repo, peer, max_bytes=500001)
                if len(other) > 500000:
                    return False
                tree = ast.parse(other)
            except (OSError, ValueError, SyntaxError):
                return False
            if peer in cycle_files and any(
                    not isinstance(n, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef))
                    and not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str))
                    for n in tree.body):
                return False
            if any(isinstance(n, ast.Attribute) and n.attr in aliases
                   or isinstance(n, ast.ImportFrom) and (n.module == module or n.level)
                   and any(a.name in aliases or a.name == "*" for a in n.names)
                   for n in ast.walk(tree)):
                return False
    return True


def introduces_legacy_ast_api(path, before, after):
    """Reject new legacy literal-node references alongside modern ast.Constant.

    Existing compatibility code is unaffected. An AI repair should not introduce
    deprecated compatibility branches when it already uses the modern AST API.
    """
    if not path.endswith(".py"):
        return False
    from collections import Counter
    try:
        def references(source):
            tree = ast.parse(source)
            aliases = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.Import)
                       for a in n.names if a.name == "ast"}
            return Counter(n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                           and isinstance(n.value, ast.Name) and n.value.id in aliases)
        original, updated = references(before), references(after)
        return bool(updated["Constant"] and any(updated[name] > original[name]
                    for name in ("Num", "Str", "Bytes", "NameConstant", "Ellipsis")))
    except SyntaxError:
        return False
