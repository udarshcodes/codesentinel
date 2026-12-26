"""Evidence-bound batch optimizations that retain the original adapter contract.

The legacy/missing-record path may still perform individual queries. It must
remain visible to verification; it is not proof that N+1 is eliminated.
"""
import re

from tools.python_batch_evidence import batch_loading_patch


_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"


def _js_batch_contract(evidence, symbol, method_key):
    if not str(evidence.get("suite", "")).startswith("Node.js ("):
        return False
    # Require a concrete, mapped test that calls this function with a fixture
    # implementing both APIs, verifies the result, and asserts one query.
    for test in evidence.get("tests", []):
        snippet = test.get("source", "")
        fixture = re.search(r"\bconst\s+(" + _IDENT + r")\s*=\s*\{\s*"
                            r"async\s+findUnique\(\s*\{\s*" + method_key + r"\s*\}\s*\)\s*\{\s*"
                            r"(" + _IDENT + r")\+\+;\s*return\s*\{\s*" + method_key + r"\s*\};\s*\}\s*,\s*"
                            r"async\s+findMany\(\s*\{\s*(" + _IDENT + r")\s*\}\s*\)\s*\{\s*\2\+\+;\s*"
                            r"return\s+\3\.map\(\s*" + method_key + r"\s*=>\s*\(\s*\{\s*" + method_key +
                            r"\s*\}\s*\)\s*\)(?:\.reverse\(\))?;\s*\}\s*\};", snippet)
        if not fixture:
            continue
        receiver, counter, key = fixture.groups()
        if (re.search(r"\bassert\.deepEqual\(\s*await\s+" + re.escape(symbol) + r"\(\s*"
                      + re.escape(receiver) + r"\s*,\s*\[[^\]]+\]\s*\)\s*,\s*\[", snippet)
                and re.search(r"\bassert\.equal\(\s*" + re.escape(counter) + r"\s*,\s*1\s*\)", snippet)):
            return key
    return None


def js_batch_loading_patch(source, finding):
    """Handle a simple direct sequential lookup loop, not arbitrary ORM code."""
    if finding.get("tool") != "js_perf_checker":
        return None
    evidence = finding.get("test_evidence") or {}
    symbol = evidence.get("symbol") or ""
    if not re.fullmatch(_IDENT, symbol):
        return None
    pattern = (r"(?m)^(?:export )?async function " + re.escape(symbol) +
               r"\((" + _IDENT + r"), (" + _IDENT + r")\) \{\n"
               r"  const (" + _IDENT + r") = \[\];\n"
               r"  for \(const (" + _IDENT + r") of \2\) \{\n"
               r"    \3\.push\(await \1\.findUnique\(\{ ("
               + _IDENT + r") \}\)\);\n  \}\n  return \3;\n\}")
    matches = list(re.finditer(pattern, source))
    if len(matches) != 1:
        return None
    match = matches[0]
    receiver, ids, results, item, key = match.groups()
    if item != key or len({receiver, ids, results, item}) != 4:
        return None
    if {receiver, ids, results, item} & {"Array", "Map", "_csRows", "_csById", "_csRow"}:
        return None
    batch_key = _js_batch_contract(evidence, symbol, re.escape(key))
    if not batch_key:
        return None
    old = match[0]
    if source.count(old) != 1:
        return None
    # Non-array iterables and legacy adapters retain the original loop. Missing
    # rows are looked up with the original API, preserving its null/error contract.
    insertion = f"""
  if (Array.isArray({ids}) && {ids}.length === 0) return [];
  if (Array.isArray({ids}) && typeof {receiver}.findMany === "function") {{
    const _csRows = await {receiver}.findMany({{ {batch_key}: {ids} }});
    const _csById = new Map(_csRows.map(_csRow => [_csRow.{key}, _csRow]));
    const {results} = [];
    for (const {item} of {ids}) {{
      if (_csById.has({item})) {{
        {results}.push(_csById.get({item}));
      }} else {{
        {results}.push(await {receiver}.findUnique({{ {key} }}));
      }}
    }}
    return {results};
  }}"""
    # Shorthand is equivalent but use the fixture's parameter name explicitly.
    new = old.replace("{\n", "{" + insertion + "\n", 1)
    return f"<<<SEARCH>>>\n{old}\n<<<REPLACE>>>\n{new}\n<<<END>>>"


def compatibility_patch(source, finding):
    return js_batch_loading_patch(source, finding) or batch_loading_patch(source, finding)


def _blocks(patch):
    if not isinstance(patch, str):
        return None
    match = re.fullmatch(r"<<<SEARCH>>>\n(.+?)\n<<<REPLACE>>>\n(.+?)\n<<<END>>>", patch, re.S)
    if not match or any("<<<" in block for block in match.groups()):
        return None
    return match.groups()


def verified_scope(source, finding, patch):
    """Only recognize our actual replacement, not model text or a marker comment."""
    blocks = _blocks(patch)
    if not blocks:
        return None
    old, new = blocks
    if source.count(new) != 1:
        return None
    baseline = source.replace(new, old, 1)
    if compatibility_patch(baseline, finding) != patch:
        return None
    start = source[:source.index(new)].count("\n") + 1
    return start, start + new.count("\n")


def batch_compatibility_guard(state, path, issue_id):
    """Enforce the contract in initial application, later edits and trusted replay."""
    issues = [(str(issue.get("id")), issue.get("original_finding") or {})
              for issue in state.get("investigated_issues", [])]
    issues = [(identifier, finding) for identifier, finding in issues
              if finding.get("file") == path and finding.get("tool") in {"js_perf_checker", "ast_perf_checker"}
              and finding.get("test_evidence")]
    if not issues:
        return None

    def check(before, after):
        for identifier, finding in issues:
            candidate = compatibility_patch(before, finding)
            if candidate:
                old, new = _blocks(candidate)
                if after.count(old) == 1:
                    continue  # unrelated repair did not change the original function
                if identifier != str(issue_id) or before.replace(old, new, 1) != after:
                    return "Batch repair must retain the verified original adapter fallback."
            for record in state.get("patches", []):
                if (str(record.get("patch_id")) != identifier or record.get("file") != path
                        or not record.get("applied") or record.get("excluded_from_validation")):
                    continue
                patch = record.get("patch_text")
                if verified_scope(before, finding, patch) and not verified_scope(after, finding, patch):
                    return "Batch compatibility fallback must remain intact during later repairs."
        return None

    return check


def compatibility_residual_issue_id(state, residual):
    """Return the unique original issue ID for an evidenced fallback, or None."""
    if residual.get("tool") not in {"js_perf_checker", "ast_perf_checker"}:
        return None
    path = residual.get("file")
    line = residual.get("line")
    if not path or not isinstance(line, int):
        return None
    latest = (state.get("validation_results") or [{}])[-1]
    if (latest.get("passed") is not True or latest.get("tests_executed") is not True
            or latest.get("suite_failed") or latest.get("build_failed") or latest.get("infrastructure_error")
            or state.get("scanners_failed")):
        return None
    suites = {s.get("name") for s in latest.get("test_suites", []) if s.get("status") == "SUCCESS"}
    from tools.safe_repo import safe_read_text
    try:
        source = safe_read_text(state["repo_local_path"], path, max_bytes=500001)
    except (KeyError, ValueError, OSError):
        return None
    if len(source) > 500000:
        return None
    excluded = {str(i) for key in ("unplanned_issue_ids", "unresolvable_fixes")
                for i in state.get(key, [])}
    excluded.update(str(i) for i in latest.get("failed_issue_ids", []))
    matches = {}
    for issue in state.get("investigated_issues", []):
        identifier = issue.get("id")
        if identifier is None or str(identifier) in excluded:
            continue
        finding = issue.get("original_finding") or {}
        evidence = finding.get("test_evidence") or {}
        if (finding.get("file") != path or finding.get("tool") != residual.get("tool")
                or evidence.get("suite") not in suites or evidence.get("symbol") != residual.get("symbol")):
            continue
        for record in state.get("patches", []):
            if (record.get("file") != path or str(record.get("patch_id")) != str(issue.get("id"))
                    or not record.get("applied") or record.get("excluded_from_validation")):
                continue
            scope = verified_scope(source, finding, record.get("patch_text"))
            if scope and scope[0] <= line <= scope[1]:
                matches[str(identifier)] = identifier
    return next(iter(matches.values())) if len(matches) == 1 else None


def compatibility_residual(state, residual):
    """Compatibility predicate retained for callers that need only a boolean."""
    return compatibility_residual_issue_id(state, residual) is not None
