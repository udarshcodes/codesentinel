"""Reject newly introduced, unsupported Python import roots before writing a patch.

This is static evidence, not an installation or runtime check. Existing imports
and repository-local modules do not require a new dependency declaration.
"""
import ast
import os
import re
import sys

from tools.safe_repo import safe_path_exists, safe_read_text, safe_walk


def absolute_import_roots(tree):
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def _normalize(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def unsupported_imports(repo, path, before, after):
    """Return new roots lacking local, standard-library or manifest evidence."""
    try:
        old = absolute_import_roots(ast.parse(before))
    except SyntaxError:
        # Syntax repairs may not have an original AST. Do not silently allow
        # new dependencies: conservatively recover individually parseable imports.
        old = set()
        for line in before.splitlines():
            if re.match(r"\s*(from|import)\s+", line):
                try:
                    old.update(absolute_import_roots(ast.parse(line.strip())))
                except SyntaxError:
                    pass
    missing = absolute_import_roots(ast.parse(after)) - old - sys.stdlib_module_names - set(sys.builtin_module_names)
    if not missing:
        return []
    parents = {"", "src", os.path.dirname(path)}
    missing = {name for name in missing if not any(
        safe_path_exists(repo, os.path.join(parent, candidate))
        for parent in parents for candidate in (name, name + ".py")
    )}
    if not missing:
        return []
    from packaging.requirements import Requirement
    from tools.project_dependencies import python_requirements
    try:
        declared = {_normalize(Requirement(value).name) for value in python_requirements(repo)}
    except (OSError, ValueError, TypeError):
        declared = set()
    missing = {name for name in missing if _normalize(name) not in declared}
    # Some distribution names differ from their import roots. Existing source
    # is useful evidence of an established interface (not of installation).
    scanned = 0
    for index, (root, dirs, files, _) in enumerate(safe_walk(repo)):
        if index >= 1000 or not missing:
            break
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in
                   {"venv", "node_modules", "vendor", "build", "dist", "target", "__pycache__"}]
        for filename in files:
            if not filename.endswith(".py"):
                continue
            scanned += 1
            if scanned > 1000:
                return sorted(missing)
            relative = os.path.relpath(os.path.join(root, filename), repo)
            if relative == path:
                continue
            try:
                source = safe_read_text(repo, relative, max_bytes=256000)
                missing -= absolute_import_roots(ast.parse(source))
            except (OSError, ValueError, SyntaxError):
                continue
            if not missing:
                break
    return sorted(missing)
