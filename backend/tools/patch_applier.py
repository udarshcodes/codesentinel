import os
import re
import ast
from tools.safe_path import resolve_safe_path

def strip_markdown(text: str, target_file: str) -> str:
    """Removes markdown code fences if present, unless targeting a markdown file."""
    if target_file.endswith(".md"):
        return text.strip("\n")

    lines = text.splitlines()
    cleaned = [line for line in lines if not re.match(r"^\s*```.*$", line)]
    return "\n".join(cleaned).strip("\n")


def strip_conversational_comments(text: str) -> str:
    """Removes common LLM conversational phrasing masquerading as comments."""
    lines = text.splitlines()
    cleaned = [
        line
        for line in lines
        if not re.match(
            r"^\s*#\s*(However|Here is|The above|Note that|To fix)", line, re.IGNORECASE
        )
    ]
    return "\n".join(cleaned)


_MARKERS = {"<<<SEARCH>>>", "<<<REPLACE>>>", "<<<END>>>"}
_ORPHAN = re.compile(r"^(?:<{3,}|>{3,}|<{2,}\s*(?:SEARCH|REPLACE|END)\b.*|(?:SEARCH|REPLACE|END)\s*>{2,})$")


def parse_patch_blocks(proposal: str):
    """Parse line-delimited proposals completely before applying any block.

    END is optional for older journal entries. Only standalone marker lines
    are reserved; inline source operators and quoted strings are not delimiters.
    """
    lines = proposal.strip("\n\r").splitlines()
    # A single complete Markdown wrapper is compatible with older proposals.
    if lines and re.fullmatch(r"```[\w+-]*", lines[0].strip()):
        if len(lines) < 2 or lines[-1].strip() != "```":
            raise ValueError("Unclosed patch wrapper.")
        lines = lines[1:-1]
    blocks = []
    search, replacement = [], []
    state = "outside"
    for line in lines:
        marker = line.strip()
        if marker == "<<<SEARCH>>>":
            if state == "search":
                raise ValueError("Malformed SEARCH/REPLACE block: missing REPLACE.")
            if state == "replace":
                blocks.append(("\n".join(search), "\n".join(replacement)))
            search, replacement = [], []
            state = "search"
        elif marker == "<<<REPLACE>>>":
            if state != "search":
                raise ValueError("Malformed SEARCH/REPLACE block: unexpected REPLACE.")
            state = "replace"
        elif marker == "<<<END>>>":
            if state != "replace":
                raise ValueError("Malformed SEARCH/REPLACE block: unexpected END.")
            blocks.append(("\n".join(search), "\n".join(replacement)))
            state = "outside"
        elif state == "outside":
            if marker:
                raise ValueError("Unexpected text outside SEARCH/REPLACE blocks.")
        elif marker not in _MARKERS and _ORPHAN.fullmatch(marker):
            # A SEARCH may name an existing orphan token so it can be removed.
            # Never accept protocol residue in a replacement.
            if state == "search" and marker in {"<<<", ">>>"}:
                search.append(line)
            else:
                raise ValueError("Malformed patch delimiter: orphan marker.")
        elif state == "search":
            search.append(line)
        else:
            replacement.append(line)
    if state == "search":
        raise ValueError("Malformed SEARCH/REPLACE block: missing REPLACE.")
    if state == "replace":
        blocks.append(("\n".join(search), "\n".join(replacement)))
    if not blocks:
        raise ValueError("No <<<SEARCH>>> blocks found in output.")
    return blocks


def apply_patch(diff_content: str, repo_local_path: str, target_file: str, *, change_guard=None) -> dict:
    """
    Parses <<<SEARCH>>> and <<<REPLACE>>> blocks from diff_content and applies
    them to target_file in repo_local_path.
    Returns: {"success": bool, "stderr": str}
    """
    if not diff_content:
        return {"success": False, "stderr": "Diff content is empty."}

    try:
        full_path = resolve_safe_path(repo_local_path, target_file)
    except ValueError as e:
        return {"success": False, "stderr": f"Path traversal attack detected: {e}"}

    if not os.path.exists(full_path):
        return {"success": False, "stderr": f"File not found: {target_file}"}

    original_text = None
    write_started = False
    try:
        from tools.safe_path import open_safe
        with open_safe(repo_local_path, target_file, "r", encoding="utf-8", errors="ignore", newline="") as f:
            content = f.read()
            original_text = content
            original_newlines = f.newlines

        content = content.replace("\r\n", "\n")
        original_content = content

        # Keep rollback data in memory; a repository-controlled .bak path may be a symlink.

        # Parse the entire proposal before making any in-memory edits. Preserve
        # legitimate inline operators (e.g. JavaScript >>> and shell <<<).
        try:
            blocks = parse_patch_blocks(diff_content)
        except ValueError as error:
            return {"success": False, "stderr": str(error)}

        modifications = 0
        for search, replacement in blocks:
            search_str = strip_markdown(search, target_file)
            replace_str = strip_markdown(replacement, target_file)

            replace_str = strip_conversational_comments(replace_str)

            # An empty or repeated anchor does not authorize an arbitrary edit.
            if not search_str.strip():
                return {"success": False, "stderr": "Empty SEARCH block is not allowed."}
            first_match = content.find(search_str)
            if first_match >= 0 and content.find(search_str, first_match + 1) >= 0:
                return {"success": False, "stderr": "Ambiguous SEARCH block; include unique source context."}

            # --- Attempt 1: Exact match ---
            if search_str in content:
                content = content.replace(search_str, replace_str, 1)
                modifications += 1
                continue

            # --- Attempt 2: Strip trailing whitespace per line and retry ---
            search_lines = [line.rstrip() for line in search_str.splitlines()]
            original_lines = content.splitlines(keepends=True)
            normalized = [line.rstrip() for line in original_lines]
            width = len(search_lines)
            # The fallback replaces whole lines only. A substring match could
            # otherwise discard an unrelated prefix or suffix on the same line.
            matches = [i for i in range(len(normalized) - width + 1)
                       if normalized[i:i + width] == search_lines]
            if len(matches) > 1:
                return {"success": False, "stderr": "Ambiguous whitespace-normalized SEARCH block."}
            if matches:
                start = matches[0]
                end = start + width
                replacement = replace_str
                if replacement and original_lines[end - 1].endswith("\n"):
                    replacement += "\n"
                content = "".join(original_lines[:start]) + replacement + "".join(original_lines[end:])
                modifications += 1
                continue

            # Attempt 3 (Fuzzy matching) has been removed for strict security constraints.
            # If Exact (Attempt 1) and Whitespace-normalized (Attempt 2) fail, we reject the patch
            # to prevent malicious hallucinated patch modifications and force deterministic retries.

            return {
                "success": False,
                "stderr": f"Search block not found in {target_file}:\n{search_str[:100]}...",
            }

        if modifications == 0 or content == original_content:
            return {"success": False, "stderr": "No replacements were made."}

        # Pass 2: AST syntax verification for Python files on FULL content
        if target_file.endswith(".py"):
            try:
                ast.parse(content)
            except SyntaxError as e:
                return {
                    "success": False,
                    "stderr": f"SyntaxError after patch application: {e}",
                }

            from tools.python_import_guard import unsupported_imports
            missing = unsupported_imports(repo_local_path, target_file, original_content, content)
            if missing:
                return {"success": False, "stderr": "Rejected newly introduced Python imports without repository or dependency evidence: " + ", ".join(missing) + ". Use the existing project API; do not add an unrelated dependency."}

        try:
            if target_file.endswith('.json'):
                import json
                json.loads(content)
            elif target_file.endswith('.toml') or os.path.basename(target_file) in {'uv.lock', 'poetry.lock', 'Cargo.lock'}:
                try:
                    import tomllib
                except ImportError:
                    import tomli as tomllib
                tomllib.loads(content)
        except ValueError as error:
            return {'success': False, 'stderr': f'Structured file syntax error after patch application: {error}'}

        if change_guard is not None:
            rejection = change_guard(original_content, content)
            if rejection:
                return {"success": False, "stderr": rejection}

        write_newline = "\n"
        if isinstance(original_newlines, tuple):
            write_newline = original_newlines[0]
        elif isinstance(original_newlines, str):
            write_newline = original_newlines

        write_started = True
        with open_safe(repo_local_path, target_file, "w", encoding="utf-8", newline=write_newline) as f:
            f.write(content)

        return {"success": True, "stderr": ""}

    except Exception as e:
        if write_started and original_text is not None:
            try:
                with open_safe(repo_local_path, target_file, "w", encoding="utf-8", newline="") as original:
                    original.write(original_text)
            except Exception:
                return {"success": False, "stderr": f"Patch write failed and original could not be restored: {e}"}
        return {"success": False, "stderr": str(e)}
