import codecs
import os
import json
import shutil
import subprocess
import ast
import re
from config import IGNORED_DIRS
from models.pipeline_state import PipelineState
from tools.sandbox_runner import run_sandboxed_subprocess
from tools.safe_repo import safe_walk, safe_read_text, safe_path_exists
from tools.eslint_scan import scanner_path, scan_eslint_projects
from tools.go_scan_evidence import vetted_go_files
from tools.css_analysis import analyze_css, css_dead_class_check_available


def _scanner_execution_failed(result):
    # A scanner's nonzero exit may mean findings, but failure without a report
    # must never be interpreted as an empty, clean scan.
    return result.get("status") in ("ERROR", "TIMEOUT", "UNAVAILABLE") or (
        result.get("status") == "FAILED" and not result.get("stdout", "").strip()
    )


async def agent_static_analysis(state: PipelineState):
    repo_local_path = state.get("repo_local_path", "")
    findings = []
    scanners_failed = False
    scanner_failures = []
    coverage = {}
    collect_coverage = state.get("_collect_scan_coverage") is True

    def covered(tool, path, source=None):
        # A truncated heuristic read is not evidence that a finding disappeared.
        if collect_coverage and path and (source is None or len(source) < 500000 and "\ufffd" not in source):
            coverage.setdefault(tool, set()).add(path)

    def record_failure(tool, diagnostic):
        detail = str(diagnostic or "No scanner report was returned.")[:2000]
        scanner_failures.append({"tool": tool, "issue": f"{tool} verification incomplete: {detail}", "kind": "scanner_failure"})
        scanner_notes.append(f"{tool} coverage incomplete: {detail}")

    scanner_notes = ["Semgrep uses the bundled baseline rules; this is not exhaustive security coverage."]

    if not repo_local_path or not os.path.exists(repo_local_path):
        return {"static_findings": findings, "scanners_failed": scanners_failed}

    has_python = any(file.endswith(".py") for _, _, files, _ in safe_walk(repo_local_path) for file in files)
    if not has_python:
        scanner_notes.append("Python scanners were not run: no Python source files were found.")

    # 1. Semgrep
    try:
        result = run_sandboxed_subprocess(
            ["semgrep", "--config=/opt/codesentinel/rules", "--metrics=off", "--disable-version-check", "--json", "."],
            repo_path=repo_local_path,
            timeout=120,
        )
        if _scanner_execution_failed(result):
            scanners_failed = True
            print(f"Semgrep execution failed: {result.get('stderr')}")
            record_failure('Semgrep', result.get('stderr') or result.get('status'))
        elif result.get("stdout"):
            data = json.loads(result["stdout"])
            if data.get("errors"):
                scanners_failed = True
                record_failure("Semgrep", json.dumps(data["errors"]))
            for path in data.get("paths", {}).get("scanned", []):
                covered("semgrep", scanner_path(path, repo_local_path))
            for hit in data.get("results", []):
                findings.append(
                    {
                        "file": scanner_path(hit.get("path", ""), repo_local_path),
                        "issue": hit.get("extra", {}).get(
                            "message", "Semgrep issue"
                        ),
                        "rule": hit.get("check_id", ""),
                        "tool": "semgrep",
                        "severity": hit.get("extra", {}).get("severity", "WARNING"),
                        "line": hit.get("start", {}).get("line", 1),
                        "category": "security",
                    }
                )
    except Exception as e:
        scanners_failed = True
        print(f"Semgrep execution skipped or failed: {e}")
        record_failure('Semgrep', str(e))

    if has_python:
        # 2. Bandit
        try:
            result = run_sandboxed_subprocess(
                ["bandit", "-r", ".", "-f", "json"],
                repo_path=repo_local_path,
                timeout=120,
            )
            if _scanner_execution_failed(result):
                scanners_failed = True
                print(f"Bandit execution failed: {result.get('stderr')}")
                record_failure('Bandit', result.get('stderr') or result.get('status'))
            elif result.get("stdout"):
                data = json.loads(result["stdout"])
                if data.get("errors"):
                    scanners_failed = True
                    record_failure("Bandit", "One or more files could not be scanned.")
                for path in data.get("metrics", {}):
                    if path != "_totals":
                        covered("bandit", scanner_path(path, repo_local_path))
                for hit in data.get("results", []):
                    file_path = hit.get("filename", "")
                    file_path = scanner_path(file_path, repo_local_path)

                    # Assertions are the pytest contract, not production validation.
                    is_test = any(part in ("tests", "test") for part in file_path.replace("\\", "/").split("/")) or os.path.basename(file_path).startswith("test_") or os.path.basename(file_path).endswith("_test.py")
                    if hit.get("test_id") == "B101" and is_test:
                        continue
                    findings.append(
                        {
                            "file": file_path,
                            "issue": ("Possible hardcoded password (value redacted)." if hit.get("test_id") in {"B105", "B106", "B107"}
                                      else hit.get("issue_text", "Bandit issue")),
                            "rule": hit.get("test_id", ""),
                            "tool": "bandit",
                            "severity": hit.get("issue_severity", "MEDIUM"),
                            "line": hit.get("line_number", 1),
                            "category": "security",
                        }
                    )
        except Exception as e:
            scanners_failed = True
            print(f"Bandit execution skipped or failed: {e}")
            record_failure('Bandit', str(e))

    # Use project tooling/configuration, not an incompatible global ESLint.
    eslint_findings, eslint_notes, eslint_failed = scan_eslint_projects(repo_local_path, run_sandboxed_subprocess, coverage=coverage if collect_coverage else None)
    findings.extend(eslint_findings)
    scanner_notes.extend(eslint_notes)
    scanners_failed = scanners_failed or eslint_failed
    if eslint_failed:
        record_failure("ESLint", "; ".join(eslint_notes) or "No usable scanner report.")

    if has_python:
        # 4. Pylint
        try:
            result = run_sandboxed_subprocess(
                [
                    "pylint",
                    "--recursive=y",
                    "--disable=all",
                    "--enable=W0611,W0612,R0801,R0401,R0915",
                    "-f",
                    "json",
                    ".",
                ],
                repo_path=repo_local_path,
                timeout=120,
            )
            if _scanner_execution_failed(result):
                scanners_failed = True
                print(f"Pylint execution failed: {result.get('stderr')}")
                record_failure('Pylint', result.get('stderr') or result.get('status'))
            elif result.get("stdout"):
                try:
                    start_idx = result["stdout"].find("[")
                    json_str = (
                        result["stdout"][start_idx:] if start_idx != -1 else result["stdout"]
                    )
                    data = json.loads(json_str)
                    for hit in data:
                        file_path = scanner_path(hit.get("path", ""), repo_local_path)
                        findings.append(
                            {
                                "file": file_path,
                                "issue": hit.get("message", "Pylint issue"),
                                "tool": "pylint",
                                "rule": hit.get("message-id", ""),
                                "severity": "MEDIUM",
                                "line": hit.get("line", 1),
                                "category": "quality",
                            }
                        )
                except json.JSONDecodeError as error:
                    scanners_failed = True
                    record_failure("Pylint", str(error))
        except Exception as e:
            scanners_failed = True
            print(f"Pylint execution skipped or failed: {e}")
            record_failure('Pylint', str(e))

        # 5. Flake8
        try:
            result = run_sandboxed_subprocess(
                ["flake8", "--select=E9,F63,F7,F82", "."],
                repo_path=repo_local_path,
                timeout=120,
            )
            if _scanner_execution_failed(result):
                scanners_failed = True
                print(f"Flake8 execution failed: {result.get('stderr')}")
                record_failure('Flake8', result.get('stderr') or result.get('status'))
            elif result.get("stdout"):
                for line in result["stdout"].splitlines():
                    parts = line.split(":", 3)
                    if len(parts) >= 4:
                        findings.append(
                            {
                                "file": parts[0],
                                "issue": parts[3].strip(),
                                "tool": "flake8",
                                "severity": "LOW",
                                "line": int(parts[1]),
                                "category": "quality",
                            }
                        )
        except Exception as e:
            scanners_failed = True
            print(f"Flake8 execution skipped or failed: {e}")
            record_failure('Flake8', str(e))

    # SonarQube needs an operator-provided server and cannot run in the default offline sandbox.
    if os.getenv("ENABLE_SONAR_SCAN") == "1":
        # 6. SonarQube
        try:
            result = run_sandboxed_subprocess(
                ["sonar-scanner"],
                repo_path=repo_local_path,
                timeout=300,
            )
            if result.get("status") != "SUCCESS":
                scanners_failed = True
                print(f"SonarQube execution failed: {result.get('stderr')}")
                record_failure('SonarQube', result.get('stderr') or result.get('status'))
            else:
                # Attempt to parse the SonarQube issues report if available
                issues_report_rel = os.path.join(".scannerwork", "scanner-report", "issues-report.json")
                if result.get("returncode") == 0 and safe_path_exists(repo_local_path, issues_report_rel):
                    try:
                        sonar_data = json.loads(safe_read_text(repo_local_path, issues_report_rel))
                        for issue in (
                            sonar_data
                            if isinstance(sonar_data, list)
                            else sonar_data.get("issues", [])
                        ):
                            findings.append(
                                {
                                    "file": (
                                        issue.get("component", "").split(":")[-1]
                                        if ":" in issue.get("component", "")
                                        else issue.get("component", "")
                                    ),
                                    "issue": issue.get("message", "SonarQube issue"),
                                    "rule": issue.get("rule", ""),
                                    "tool": "sonarqube",
                                    "severity": issue.get("severity", "MEDIUM"),
                                    "line": issue.get("line", 1),
                                    "category": "quality",
                                }
                            )
                    except Exception as parse_err:
                        print(f"[StaticAnalysis] SonarQube report parse error: {parse_err}")
                elif result.get("returncode") == 0:
                    print(
                        "[StaticAnalysis] SonarQube analysis completed but no local report found."
                    )
        except Exception as e:
            scanners_failed = True
            print(f"SonarQube execution skipped or failed: {e}")
            record_failure('SonarQube', str(e))

    else:
        scanner_notes.append("SonarQube was not run: no server is configured for the offline sandbox.")

    # 6b. Go Vet
    gomod_paths = []
    for root_dir, dirs, files, _ in safe_walk(repo_local_path):
        if "node_modules" in dirs:
            dirs.remove("node_modules")
        if "go.mod" in files:
            gomod_paths.append(root_dir)

    for gmdir in gomod_paths:
        try:
            result = run_sandboxed_subprocess(
                ["go", "vet", "./..."],
                cwd=gmdir,
                timeout=120,
            )
            diagnostics = []
            unparsed = []
            for line in result.get("stderr", "").splitlines():
                if not line.strip() or line.startswith("# "):
                    continue
                match = re.match(r"^(.+?\.go):(\d+):(\d+):\s*(.+)$", line)
                if not match:
                    unparsed.append(line)
                    continue
                file, line_no, _, issue = match.groups()
                absolute = os.path.abspath(os.path.join(gmdir, file))
                if file.startswith("/sandbox/repo/"):
                    absolute = os.path.abspath(os.path.join(gmdir, file.removeprefix("/sandbox/repo/")))
                if os.path.commonpath([os.path.abspath(repo_local_path), absolute]) != os.path.abspath(repo_local_path):
                    unparsed.append(line)
                    continue
                diagnostics.append({
                    "file": os.path.relpath(absolute, repo_local_path).replace(os.sep, "/"),
                    "issue": issue, "tool": "go_vet", "severity": "MEDIUM",
                    "line": int(line_no), "category": "quality",
                })
            findings.extend(diagnostics)
            if collect_coverage and result.get("status") == "SUCCESS":
                listing = run_sandboxed_subprocess(
                    ["go", "list", "-json", "./..."], cwd=gmdir, timeout=120,
                )
                for path in vetted_go_files(repo_local_path, gmdir, result, listing):
                    covered("go_vet", path)
            reported_findings = result.get("status") == "FAILED" and result.get("returncode") == 1 and diagnostics and not unparsed
            if not reported_findings and (_scanner_execution_failed(result) or result.get("status") == "FAILED"):
                scanners_failed = True
                record_failure("Go vet", result.get("stderr") or result.get("status"))
        except Exception as e:
            scanners_failed = True
            print(f"go vet execution skipped or failed in {gmdir}: {e}")
            record_failure('go vet', str(e))

    # 6c. Cargo Clippy (Rust static analysis)
    cargo_paths = []
    for root_dir, dirs, files, _ in safe_walk(repo_local_path):
        if "node_modules" in dirs:
            dirs.remove("node_modules")
        if "Cargo.toml" in files:
            cargo_paths.append(root_dir)

    for cdir in cargo_paths:
        try:
            result = run_sandboxed_subprocess(
                ["cargo", "clippy", "--message-format=json", "--", "-W", "clippy::all"],
                cwd=cdir,
                timeout=180,
            )
            if _scanner_execution_failed(result):
                scanners_failed = True
                diagnostic = result.get("stderr") or result.get("status") or ""
                if "cargo-clippy" in diagnostic and "not installed" in diagnostic:
                    diagnostic = "Clippy is missing from the sandbox toolchain; rebuild and promote a sandbox image with the Clippy component."
                record_failure("Cargo clippy", diagnostic)
            elif result.get("stdout"):
                for json_line in result["stdout"].splitlines():
                    try:
                        msg = json.loads(json_line)
                        if msg.get("reason") == "compiler-message":
                            cm = msg.get("message", {})
                            spans = cm.get("spans", [])
                            primary = next((s for s in spans if s.get("is_primary") and s.get("file_name")), None)
                            if cm.get("level") not in {"warning", "error"}:
                                continue
                            if not primary:
                                # Cargo emits aggregate "N warnings emitted" messages
                                # without source spans. Unlocated compiler errors
                                # are coverage failures, not invented file findings.
                                if cm.get("level") == "error":
                                    scanners_failed = True
                                    record_failure("Cargo clippy", cm.get("message", "Unlocated compiler error"))
                                continue
                            rel_file = os.path.relpath(
                                os.path.join(cdir, primary.get("file_name", "")),
                                repo_local_path,
                            ).replace("\\", "/")
                            findings.append(
                                {
                                    "file": rel_file,
                                    "issue": cm.get("message", "Clippy warning"),
                                    "tool": "cargo_clippy",
                                    "rule": (cm.get("code") or {}).get("code"),
                                    "severity": (
                                        "MEDIUM"
                                        if cm.get("level") == "warning"
                                        else "HIGH"
                                    ),
                                    "line": primary.get("line_start", 1),
                                    "category": "quality",
                                }
                            )
                    except json.JSONDecodeError:
                        pass
        except Exception as e:
            scanners_failed = True
            print(f"Cargo clippy skipped or failed in {cdir}: {e}")
            record_failure('Cargo clippy', str(e))

    # 7. Performance AST Checker (SQLAlchemy / ORM N+1)

    # ORM-related attribute patterns that suggest lazy-loaded relationships
    _ORM_ATTR_HINTS = {
        "query",
        "all",
        "filter",
        "first",
        "one",
        "children",
        "parent",
        "relationship",
        "related",
        "objects",
        "select",
    }
    for root, dirs, files, _ in safe_walk(repo_local_path):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for file in files:
            if file.endswith(".py"):
                file_path = os.path.join(root, file)
                try:
                    source = safe_read_text(repo_local_path, os.path.relpath(file_path, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='ignore', max_bytes=500000)
                    tree = ast.parse(source, filename=file)
                    covered("ast_perf_checker", os.path.relpath(file_path, repo_local_path).replace(os.sep, "/"), source)

                    # Quick check: skip files with no ORM indicators
                    has_orm_indicators = any(
                        kw in source
                        for kw in [
                            "SQLAlchemy",
                            "session",
                            "db.",
                            "Model",
                            "Base.",
                            "relationship",
                            "Column(",
                            "ForeignKey",
                            "backref",
                            "orm",
                        ]
                    )
                    if not has_orm_indicators:
                        continue

                    for node in ast.walk(tree):
                        if isinstance(node, ast.For):
                            loop_vars = []
                            for target_node in ast.walk(node.target):
                                if isinstance(target_node, ast.Name):
                                    loop_vars.append(target_node.id)

                            for child in ast.walk(node):
                                if isinstance(child, ast.Attribute) and isinstance(
                                    child.value, ast.Name
                                ):
                                    if (
                                        child.value.id in loop_vars
                                        and child.attr.lower() in _ORM_ATTR_HINTS
                                    ):
                                        rel_path = os.path.relpath(
                                            file_path, repo_local_path
                                        ).replace("\\", "/")
                                        # A passing, mapped test that checks the query-count
                                        # contract can establish existing eager loading without an ORM.
                                        from tools.python_batch_evidence import supported_batch_loop
                                        latest = (state.get("validation_results") or [{}])[-1]
                                        if any(s.get("name") == "Python" and s.get("status") == "SUCCESS"
                                               for s in latest.get("test_suites", [])):
                                            evidence = [i.get("original_finding", {}).get("test_evidence")
                                                        for i in state.get("investigated_issues", [])
                                                        if i.get("original_finding", {}).get("file") == rel_path]
                                            if isinstance(node.iter, ast.Call) and any(
                                                kw.arg and isinstance(kw.value, ast.Constant) and kw.value.value is True
                                                and any(supported_batch_loop(tree, node, child.attr, e) == kw.arg
                                                        for e in evidence if e)
                                                for kw in node.iter.keywords
                                            ):
                                                continue
                                        findings.append(
                                            {
                                                "file": rel_path,
                                                "rule": "python-loop-lazy-attribute",
                                                "relationship_attribute": child.attr,
                                                "issue": f"Potential N+1 query: Accessing '{child.attr}' on '{child.value.id}' inside a loop. Inspect the existing query API and batch-loading contract; use ORM-specific APIs only when supported by the project.",
                                                "tool": "ast_perf_checker",
                                                "severity": "HIGH",
                                                "line": child.lineno,
                                                "category": "performance",
                                            }
                                        )
                except Exception as e:
                    scanners_failed = True
                    print(f"Error parsing {file_path} for AST perf check: {e}")
                    record_failure('Error parsing source file', str(e))

    # 8. JS/TS Performance Checker (Prisma / Mongoose N+1)

    loop_pattern = re.compile(r"\b(for|while)\s*\(|\.forEach\s*\(")
    db_query_pattern = re.compile(
        r"await\s+[a-zA-Z0-9_.]+\.(findMany|findUnique|findOne|find|query)\s*\("
    )

    for root, dirs, files, _ in safe_walk(repo_local_path):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for file in files:
            if file.endswith((".js", ".ts", ".jsx", ".tsx")):
                file_path = os.path.join(root, file)
                try:
                    lines = safe_read_text(repo_local_path, os.path.relpath(file_path, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='ignore', max_bytes=500000).splitlines(True)

                    covered("js_perf_checker", os.path.relpath(file_path, repo_local_path).replace(os.sep, "/"), "".join(lines))
                    in_loop = False
                    brace_count = 0

                    for i, line in enumerate(lines):
                        if not in_loop and loop_pattern.search(line):
                            in_loop = True
                            brace_count = line.count("{") - line.count("}")
                        elif in_loop:
                            brace_count += line.count("{") - line.count("}")
                            if brace_count <= 0 and "}" in line:
                                in_loop = False

                        if in_loop and db_query_pattern.search(line):
                            rel_path = os.path.relpath(
                                file_path, repo_local_path
                            ).replace("\\", "/")
                            findings.append(
                                {
                                    "file": rel_path,
                                    "issue": "Potential N+1 query (JS/TS): DB query inside a loop. Use a supported batch or aggregate API; parallel calls do not reduce query count.",
                                    "tool": "js_perf_checker",
                                    "severity": "HIGH",
                                    "line": i + 1,
                                    "category": "performance",
                                }
                            )
                except Exception as e:
                    scanners_failed = True
                    print(f"Error parsing {file_path} for JS perf check: {e}")
                    record_failure('Error parsing source file', str(e))

    # 9. Memory Leak Detection — Python (open() without 'with')
    for root, dirs, files, _ in safe_walk(repo_local_path):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for file in files:
            if file.endswith(".py"):
                file_path = os.path.join(root, file)
                try:
                    source = safe_read_text(repo_local_path, os.path.relpath(file_path, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='ignore', max_bytes=500000)
                    tree = ast.parse(source, filename=file)
                    covered("memory_leak_checker", os.path.relpath(file_path, repo_local_path).replace(os.sep, "/"), source)
                    for node in ast.walk(tree):
                        if isinstance(node, ast.Assign):
                            # Look for: var = open(...)  (not inside a with block)
                            if isinstance(node.value, ast.Call):
                                func = node.value.func
                                func_name = ""
                                if isinstance(func, ast.Name):
                                    func_name = func.id
                                elif isinstance(func, ast.Attribute):
                                    func_name = func.attr
                                if func_name == "open":
                                    # Check if this assignment is inside a with statement
                                    is_in_with = _is_inside_with(tree, node.lineno)
                                    if not is_in_with:
                                        rel_path = os.path.relpath(
                                            file_path, repo_local_path
                                        ).replace("\\", "/")
                                        findings.append(
                                            {
                                                "file": rel_path,
                                                "issue": f"Potential memory leak: file opened with open() without a 'with' statement (line {node.lineno}). Use 'with open(...) as f:' to ensure the file handle is closed.",
                                                "tool": "memory_leak_checker",
                                                "severity": "MEDIUM",
                                                "line": node.lineno,
                                                "category": "performance",
                                            }
                                        )
                except Exception:
                    pass

    # 10. Memory Leak Detection — JS/TS (addEventListener without removeEventListener,
    #     setInterval without clearInterval)
    _LEAK_PAIRS = [
        ("addEventListener", "removeEventListener"),
        ("setInterval", "clearInterval"),
        ("setTimeout", "clearTimeout"),
        (".on(", ".off("),
    ]
    for root, dirs, files, _ in safe_walk(repo_local_path):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for file in files:
            if file.endswith((".js", ".ts", ".jsx", ".tsx")):
                file_path = os.path.join(root, file)
                try:
                    content = safe_read_text(repo_local_path, os.path.relpath(file_path, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='ignore', max_bytes=500000)
                    covered("memory_leak_checker", os.path.relpath(file_path, repo_local_path).replace(os.sep, "/"), content)
                    for add_call, remove_call in _LEAK_PAIRS:
                        if add_call in content and remove_call not in content:
                            # Find the line number of the first occurrence
                            for i, line in enumerate(content.splitlines()):
                                if add_call in line:
                                    rel_path = os.path.relpath(
                                        file_path, repo_local_path
                                    ).replace("\\", "/")
                                    findings.append(
                                        {
                                            "file": rel_path,
                                            "issue": f"Potential memory leak: '{add_call}' found without matching '{remove_call}'. This can cause memory leaks if listeners/timers are not cleaned up.",
                                            "tool": "memory_leak_checker",
                                            "severity": "MEDIUM",
                                            "line": i + 1,
                                            "category": "performance",
                                        }
                                    )
                                    break  # One finding per pair per file
                except Exception:
                    pass

    # 10b. ReDoS: Python reports actual literal re calls rather than
    # matching comments/docstrings. Other languages retain a review heuristic.
    from tools.regex_evidence import python_redos_lines
    nested_quantifier = re.compile(r"\([^)]*[+*]\)[+*]")
    for root, dirs, files, _ in safe_walk(repo_local_path):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for file in files:
            if file.endswith((".js", ".ts", ".jsx", ".tsx", ".py")):
                rel_path = os.path.relpath(os.path.join(root, file), repo_local_path).replace("\\", "/")
                try:
                    source = safe_read_text(repo_local_path, rel_path, encoding="utf-8", errors="ignore", max_bytes=500000)
                    confirmed, uncertain = python_redos_lines(source) if file.endswith(".py") else (
                        [], [i for i, line in enumerate(source.splitlines(), 1) if nested_quantifier.search(line)])
                    if file.endswith(".py") and collect_coverage:
                        try:
                            ast.parse(source)
                            covered("redos_checker", rel_path, source)
                        except SyntaxError:
                            pass
                    for line in confirmed + uncertain:
                        findings.append({
                            "file": rel_path, "issue": "Potential ReDoS: nested quantifiers found in regex.",
                            "tool": "redos_checker", "rule": "nested-quantifiers", "severity": "HIGH",
                            "line": line, "category": "security",
                            **({"remediation_mode": "manual_review"} if line in uncertain else {}),
                        })
                except (OSError, ValueError):
                    pass

    # 11. Circular Dependency Detection (from repo_mapper's knowledge graph — avoids redundant rebuild)
    try:
        dep_graph = state.get("dependency_graph", {})
        cycles = dep_graph.get("eager_cycles", dep_graph.get("cycles", []))
        for cycle in cycles:
            cycle_str = " → ".join(cycle)
            findings.append(
                {
                    "file": cycle[0],
                    "issue": f"Circular dependency detected: {cycle_str}. Circular imports can cause ImportError at runtime and indicate tight coupling.",
                    "tool": "circular_dep_checker",
                    "severity": "HIGH",
                    "line": 1,
                    "category": "quality",
                }
            )
        eager_sets = {frozenset(cycle) for cycle in cycles}
        for cycle in dep_graph.get("cycles", []):
            if frozenset(cycle) not in eager_sets:
                findings.append({"file": cycle[0], "line": 1, "tool": "deferred_cycle_checker",
                                 "issue": "Deferred dependency cycle: " + " → ".join(cycle) +
                                          ". No direct eager-import cycle found; dynamic initialization and architectural coupling still require review.",
                                 "category": "quality", "severity": "LOW", "remediation_mode": "manual_review"})
    except Exception as e:
        scanners_failed = True
        print(f"[StaticAnalysis] Circular dependency check failed: {e}")
        record_failure('[StaticAnalysis] Circular dependency', str(e))

    # 12. Duplicate Code Detection (function body hashing)
    import hashlib

    function_hashes: dict[
        str, list[tuple[str, str, int]]
    ] = {}  # hash -> [(file, name, line)]

    for root, dirs, files, _ in safe_walk(repo_local_path):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for file in files:
            if file.endswith(".py"):
                file_path = os.path.join(root, file)
                try:
                    source = safe_read_text(repo_local_path, os.path.relpath(file_path, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='ignore', max_bytes=500000)
                    tree = ast.parse(source, filename=file)
                    lines = source.splitlines()
                    for node in ast.walk(tree):
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            if (
                                not hasattr(node, "end_lineno")
                                or node.end_lineno is None
                            ):
                                continue
                            body_lines = lines[
                                node.lineno : node.end_lineno
                            ]  # Skip signature
                            if len(body_lines) < 5:
                                continue  # Skip trivial functions
                            normalized = "\n".join(
                                line.strip() for line in body_lines if line.strip()
                            )
                            h = hashlib.sha256(normalized.encode()).hexdigest()
                            rel_path = os.path.relpath(
                                file_path, repo_local_path
                            ).replace("\\", "/")
                            if h not in function_hashes:
                                function_hashes[h] = []
                            function_hashes[h].append(
                                (rel_path, node.name, node.lineno)
                            )
                except Exception:
                    pass
            elif file.endswith((".js", ".ts", ".jsx", ".tsx")):
                file_path = os.path.join(root, file)
                try:
                    content = safe_read_text(repo_local_path, os.path.relpath(file_path, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='ignore', max_bytes=500000)
                    _extract_and_hash_js_functions(
                        content, file_path, repo_local_path, function_hashes
                    )
                except Exception:
                    pass
            elif file.endswith((".go", ".java", ".rs")):
                file_path = os.path.join(root, file)
                try:
                    content = safe_read_text(repo_local_path, os.path.relpath(file_path, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='ignore', max_bytes=500000)
                    _extract_and_hash_brace_functions(
                        content, file_path, repo_local_path, function_hashes
                    )
                except Exception:
                    pass

    for _, locations in function_hashes.items():
        if len(locations) >= 2:
            for loc in locations:
                other_locs = [loc_item for loc_item in locations if loc_item != loc]
                if not other_locs:
                    continue
                files_str = ", ".join(
                    f"{loc_item[0]}:{loc_item[1]}(L{loc_item[2]})"
                    for loc_item in other_locs
                )
                findings.append(
                    {
                        "file": loc[0],
                        "issue": f"Duplicate code: Function '{loc[1]}' has an identical body to functions in: {files_str}. Consider extracting to a shared utility.",
                        "tool": "duplicate_code_checker",
                        "severity": "MEDIUM",
                        "line": loc[2],
                        "category": "quality",
                    }
                )

    # 13. Memory Leak Detection — Java (unclosed streams, connections, readers)
    _JAVA_CLOSEABLE_PATTERN = re.compile(
        r"new\s+(FileInputStream|FileOutputStream|BufferedReader|BufferedWriter|"
        r"InputStreamReader|OutputStreamWriter|FileReader|FileWriter|PrintWriter|"
        r"Scanner|Socket|ServerSocket|Connection|PreparedStatement|ResultSet)\s*\("
    )
    for root, dirs, files, _ in safe_walk(repo_local_path):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for file in files:
            if file.endswith(".java"):
                file_path = os.path.join(root, file)
                try:
                    content = safe_read_text(repo_local_path, os.path.relpath(file_path, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='ignore', max_bytes=500000)
                    rel_path = os.path.relpath(file_path, repo_local_path).replace(
                        "\\", "/"
                    )
                    covered("memory_leak_checker", os.path.relpath(file_path, repo_local_path).replace(os.sep, "/"), content)
                    has_try_with = "try (" in content or "try(" in content
                    for match in _JAVA_CLOSEABLE_PATTERN.finditer(content):
                        match_line = content[: match.start()].count("\n") + 1
                        all_lines = content.splitlines()
                        line_content = (
                            all_lines[match_line - 1]
                            if match_line <= len(all_lines)
                            else ""
                        )
                        if has_try_with and "try" in line_content:
                            continue
                        lines_after = all_lines[match_line : match_line + 50]
                        if not any("close()" in line for line in lines_after):
                            resource_type = match.group(1)
                            findings.append(
                                {
                                    "file": rel_path,
                                    "issue": f"Potential resource leak: '{resource_type}' opened without try-with-resources or explicit close(). This can leak file handles or connections.",
                                    "tool": "memory_leak_checker",
                                    "severity": "MEDIUM",
                                    "line": match_line,
                                    "category": "performance",
                                }
                            )
                except Exception:
                    pass

    # 14. Go/Rust/Java N+1 and Performance Detection
    _GO_QUERY_PATTERN = re.compile(
        r"\.(Query|QueryRow|Exec|Find|First|Where|Select)\s*\("
    )
    _RUST_QUERY_PATTERN = re.compile(
        r"\.(load|execute|filter|find|get_result|select)\s*\("
    )
    _JAVA_QUERY_PATTERN = re.compile(
        r"\.(executeQuery|executeUpdate|createQuery|createNativeQuery|find|persist|merge|getResultList|getSingleResult)\s*\("
    )
    _GO_LOOP_PATTERN = re.compile(r"^\s*for\s+")
    _JAVA_LOOP_PATTERN = re.compile(r"^\s*(?:for|while)\s*\(")
    for root, dirs, files, _ in safe_walk(repo_local_path):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for file in files:
            if file.endswith(".go"):
                file_path = os.path.join(root, file)
                try:
                    lines = safe_read_text(repo_local_path, os.path.relpath(file_path, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='ignore', max_bytes=500000).splitlines(True)
                    in_loop = False
                    brace_count = 0
                    for i, line in enumerate(lines):
                        if not in_loop and _GO_LOOP_PATTERN.search(line):
                            in_loop = True
                            brace_count = line.count("{") - line.count("}")
                        elif in_loop:
                            brace_count += line.count("{") - line.count("}")
                            if brace_count <= 0 and "}" in line:
                                in_loop = False
                        if in_loop and _GO_QUERY_PATTERN.search(line):
                            rel_path = os.path.relpath(
                                file_path, repo_local_path
                            ).replace("\\", "/")
                            findings.append(
                                {
                                    "file": rel_path,
                                    "issue": "Potential N+1 query (Go): Database query inside a loop. Consider batch fetching or JOIN.",
                                    "tool": "go_perf_checker",
                                    "severity": "HIGH",
                                    "line": i + 1,
                                    "category": "performance",
                                }
                            )
                except Exception:
                    pass
            elif file.endswith(".rs"):
                file_path = os.path.join(root, file)
                try:
                    lines = safe_read_text(repo_local_path, os.path.relpath(file_path, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='ignore', max_bytes=500000).splitlines(True)
                    in_loop = False
                    brace_count = 0
                    for i, line in enumerate(lines):
                        if not in_loop and (
                            "for " in line or "while " in line or "loop {" in line
                        ):
                            in_loop = True
                            brace_count = line.count("{") - line.count("}")
                        elif in_loop:
                            brace_count += line.count("{") - line.count("}")
                            if brace_count <= 0 and "}" in line:
                                in_loop = False
                        if in_loop and _RUST_QUERY_PATTERN.search(line):
                            rel_path = os.path.relpath(
                                file_path, repo_local_path
                            ).replace("\\", "/")
                            findings.append(
                                {
                                    "file": rel_path,
                                    "issue": "Potential N+1 query (Rust): Database query inside a loop. Consider batch loading.",
                                    "tool": "rust_perf_checker",
                                    "severity": "HIGH",
                                    "line": i + 1,
                                    "category": "performance",
                                }
                            )
                except Exception:
                    pass
            elif file.endswith(".java"):
                file_path = os.path.join(root, file)
                try:
                    lines = safe_read_text(repo_local_path, os.path.relpath(file_path, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='ignore', max_bytes=500000).splitlines(True)
                    in_loop = False
                    brace_count = 0
                    for i, line in enumerate(lines):
                        if not in_loop and _JAVA_LOOP_PATTERN.search(line):
                            in_loop = True
                            brace_count = line.count("{") - line.count("}")
                        elif in_loop:
                            brace_count += line.count("{") - line.count("}")
                            if brace_count <= 0 and "}" in line:
                                in_loop = False
                        if in_loop and _JAVA_QUERY_PATTERN.search(line):
                            rel_path = os.path.relpath(
                                file_path, repo_local_path
                            ).replace("\\", "/")
                            findings.append(
                                {
                                    "file": rel_path,
                                    "issue": "Potential N+1 query (Java): JPA/JDBC query inside a loop. Consider batch fetching, @BatchSize, or JOIN FETCH.",
                                    "tool": "java_perf_checker",
                                    "severity": "HIGH",
                                    "line": i + 1,
                                    "category": "performance",
                                }
                            )
                except Exception:
                    pass

    # 15. HTML/CSS Quality Checks
    _DEPRECATED_TAGS = [
        "<center",
        "<font",
        "<marquee",
        "<blink",
        "<big",
        "<strike",
        "<tt",
    ]
    for root, dirs, files, _ in safe_walk(repo_local_path):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for file in files:
            if file.endswith(".html"):
                file_path = os.path.join(root, file)
                try:
                    content = safe_read_text(repo_local_path, os.path.relpath(file_path, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='ignore', max_bytes=500000)
                    rel_path = os.path.relpath(file_path, repo_local_path).replace(
                        "\\", "/"
                    )
                    for i, line in enumerate(content.splitlines()):
                        if 'style="' in line or "style='" in line:
                            findings.append(
                                {
                                    "file": rel_path,
                                    "issue": "Inline style detected. Consider moving styles to a CSS file for maintainability.",
                                    "tool": "html_quality_checker",
                                    "severity": "LOW",
                                    "line": i + 1,
                                    "category": "quality",
                                }
                            )
                            break
                    for i, line in enumerate(content.splitlines()):
                        lower_line = line.lower()
                        for tag in _DEPRECATED_TAGS:
                            if tag in lower_line:
                                findings.append(
                                    {
                                        "file": rel_path,
                                        "issue": f"Deprecated HTML tag '{tag.lstrip('<')}' found. Use CSS for styling instead.",
                                        "tool": "html_quality_checker",
                                        "severity": "MEDIUM",
                                        "line": i + 1,
                                        "category": "quality",
                                    }
                                )
                                break
                except Exception:
                    pass

    # ── 16. Dead Code Detection (unused functions / classes / files) ──────
    all_repo_sources: dict[str, str] = {}
    css_source_paths = []
    css_sources_incomplete = False
    for root_dir, dirs, fnames, symlinks in safe_walk(repo_local_path):
        if symlinks:
            css_sources_incomplete = True
        dirs[:] = [
            d
            for d in dirs
            if d
            not in (
                ".git",
                "node_modules",
                "venv",
                ".venv",
                "__pycache__",
                "dist",
                "build",
                ".next",
                "target",
                "vendor",
            )
        ]
        for fname in fnames:
            css_source_paths.append(os.path.relpath(os.path.join(root_dir, fname), repo_local_path))
            if fname.endswith(
                (
                    ".py",
                    ".js",
                    ".jsx",
                    ".ts",
                    ".tsx",
                    ".go",
                    ".java",
                    ".rs",
                    ".html",
                    ".htm",
                    ".css",
                )
            ):
                fpath = os.path.join(root_dir, fname)
                rel_path = os.path.relpath(fpath, repo_local_path).replace("\\", "/")
                try:
                    all_repo_sources[rel_path] = safe_read_text(repo_local_path, os.path.relpath(fpath, repo_local_path).replace("\\", "/"), encoding="utf-8", errors="ignore", max_bytes=500000)
                    if len(all_repo_sources[rel_path]) >= 500000:
                        css_sources_incomplete = True
                except Exception:
                    css_sources_incomplete = True

    # A function imported by another module, accessed as module.function, or
    # registered as a callback is not dead merely because its own file never
    # calls it. Be conservative when static references cannot prove non-use.
    python_references = set()
    python_wildcard_import = False
    for source_path, source_text in all_repo_sources.items():
        if not source_path.endswith(".py"):
            continue
        try:
            for node in ast.walk(ast.parse(source_text)):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    python_references.add(node.id)
                elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                    python_references.add(node.attr)
                elif isinstance(node, ast.ImportFrom):
                    python_references.update(alias.name for alias in node.names)
                    python_wildcard_import |= any(alias.name == "*" for alias in node.names)
                elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.isidentifier():
                    # __all__, getattr, and string-based callback registries.
                    python_references.add(node.value)
        except (SyntaxError, ValueError):
            continue

    for rel_path, source in all_repo_sources.items():
        fname = os.path.basename(rel_path)

        if fname.endswith(".py"):
            try:
                tree = ast.parse(source, filename=rel_path)
                defined_funcs: dict[str, int] = {}
                for node in tree.body:
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if not node.name.startswith(("_", "test_")) and not node.decorator_list:
                            defined_funcs[node.name] = node.lineno

                for func_name, lineno in defined_funcs.items():
                    if not python_wildcard_import and func_name not in python_references:
                        findings.append(
                            {
                                "file": rel_path,
                                "issue": f"Function '{func_name}' has no static references in the analyzed repository. External or dynamic uses may exist; review before removal.",
                                "tool": "dead_code_detector",
                                "severity": "LOW",
                                "line": lineno,
                                "category": "quality",
                            }
                        )
            except Exception:
                pass

        elif fname.endswith((".js", ".jsx", ".ts", ".tsx")):
            try:
                lines = source.splitlines()
                _js_func_def = re.compile(r"^\s*(?:async\s+)?function\s+(\w+)")
                _js_const_def = re.compile(
                    r"^\s*(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s+)?(?:\([^)]*\)|[a-zA-Z_]\w*)\s*=>"
                )
                defined_funcs = {}
                for i, line in enumerate(lines):
                    if line.strip().startswith("export"):
                        continue
                    m = _js_func_def.match(line) or _js_const_def.match(line)
                    if m:
                        defined_funcs[m.group(1)] = i + 1

                for func_name, lineno in defined_funcs.items():
                    ref_count = sum(
                        1
                        for i, line in enumerate(lines, 1)
                        if i != lineno
                        and re.search(r"\b" + re.escape(func_name) + r"\b", line)
                    )
                    if ref_count == 0:
                        findings.append(
                            {
                                "file": rel_path,
                                "issue": f"Function '{func_name}' appears to be unused (dead code). Consider removing it.",
                                "tool": "dead_code_detector",
                                "severity": "LOW",
                                "line": lineno,
                                "category": "quality",
                            }
                        )
            except Exception:
                pass

        elif fname.endswith(".go") and not fname.endswith("_test.go"):
            try:
                lines = source.splitlines()
                _go_func = re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([a-z]\w*)\s*\(")
                defined_funcs = {}
                for i, line in enumerate(lines):
                    m = _go_func.match(line)
                    if m and m.group(1) not in ("main", "init"):
                        defined_funcs[m.group(1)] = i + 1
                for func_name, lineno in defined_funcs.items():
                    ref_count = sum(
                        1
                        for i, line in enumerate(lines, 1)
                        if i != lineno
                        and re.search(r"\b" + re.escape(func_name) + r"\b", line)
                    )
                    if ref_count == 0:
                        findings.append(
                            {
                                "file": rel_path,
                                "issue": f"Function '{func_name}' appears to be unused (dead code). Consider removing it.",
                                "tool": "dead_code_detector",
                                "severity": "LOW",
                                "line": lineno,
                                "category": "quality",
                            }
                        )
            except Exception:
                pass

        elif fname.endswith(".java"):
            try:
                lines = source.splitlines()
                _java_func = re.compile(
                    r"^\s*private\s+(?:static\s+)?(?:final\s+)?[\w<>\[\]]+\s+(\w+)\s*\("
                )
                defined_funcs = {}
                for i, line in enumerate(lines):
                    m = _java_func.match(line)
                    if m:
                        defined_funcs[m.group(1)] = i + 1
                for func_name, lineno in defined_funcs.items():
                    ref_count = sum(
                        1
                        for i, line in enumerate(lines, 1)
                        if i != lineno
                        and re.search(r"\b" + re.escape(func_name) + r"\b", line)
                    )
                    if ref_count == 0:
                        findings.append(
                            {
                                "file": rel_path,
                                "issue": f"Method '{func_name}' appears to be unused (dead code). Consider removing it.",
                                "tool": "dead_code_detector",
                                "severity": "LOW",
                                "line": lineno,
                                "category": "quality",
                            }
                        )
            except Exception:
                pass

        elif fname.endswith(".rs"):
            try:
                lines = source.splitlines()
                _rs_func = re.compile(r"^\s*(?:async\s+)?fn\s+([a-z_]\w*)\s*\(")
                defined_funcs = {}
                for i, line in enumerate(lines):
                    m = _rs_func.match(line)
                    if m and m.group(1) != "main":
                        # Rust test functions are discovered by the test harness,
                        # not called by name. Walk preceding attribute lines.
                        attributes = []
                        j = i - 1
                        while j >= 0 and (not lines[j].strip() or lines[j].strip().startswith("#[")):
                            attributes.append(lines[j].strip())
                            j -= 1
                        if any(re.search(r"#\[\s*(?:[\w]+::)*test\s*(?:\]|\()", attr) for attr in attributes):
                            continue
                        defined_funcs[m.group(1)] = i + 1
                for func_name, lineno in defined_funcs.items():
                    ref_count = sum(
                        1
                        for i, line in enumerate(lines, 1)
                        if i != lineno
                        and re.search(r"\b" + re.escape(func_name) + r"\b", line)
                    )
                    if ref_count == 0:
                        findings.append(
                            {
                                "file": rel_path,
                                "issue": f"Function '{func_name}' appears to be unused (dead code). Consider removing it.",
                                "tool": "dead_code_detector",
                                "severity": "LOW",
                                "line": lineno,
                                "category": "quality",
                            }
                        )
            except Exception:
                pass

    # CSS parsing and static-only unused class advisories. Runtime-generated
    # markup (including Dash Python components) cannot be proven unused.
    css_sources = {path: source for path, source in all_repo_sources.items() if path.endswith(".css")}
    if css_sources:
        can_check_unused = css_dead_class_check_available(all_repo_sources, css_source_paths, css_sources_incomplete)
        references = None
        if can_check_unused:
            references = set()
            for path, source in all_repo_sources.items():
                if not path.endswith(".css"):
                    references.update(re.findall(r"[-\w]+", source))
        else:
            scanner_notes.append("Unused CSS class checks were skipped: runtime-generated markup or incomplete static HTML coverage makes non-use uncertain.")
        for path, source in css_sources.items():
            try:
                findings.extend(analyze_css(path, source, references=references))
            except (ValueError, RecursionError):
                scanner_notes.append(f"CSS quality checks could not parse {path}; review manually.")

    # Whole-Repository Dead File Detection
    entrypoint_names = {
        "main.py",
        "app.py",
        "index.js",
        "index.ts",
        "index.html",
        "main.go",
        "main.java",
        "lib.rs",
        "mod.rs",
        "__init__.py",
        "routes.py",
        "server.py",
        "manage.py",
        "setup.py",
    }
    if len(all_repo_sources) > 1:
        for rel_path, _ in all_repo_sources.items():
            fname = os.path.basename(rel_path)
            if (
                fname.lower() in entrypoint_names
                or fname.startswith("test_")
                or fname.endswith(
                    ("_test.go", ".test.js", ".test.ts", "Test.java", "_test.py")
                )
                or "tests/" in rel_path.replace("\\", "/")
                or "test/" in rel_path.replace("\\", "/")
            ):
                continue
            if ".config." in fname or rel_path.replace("\\", "/").startswith(("public/", "static/", "assets/")):
                continue
            stem = os.path.splitext(fname)[0]
            is_referenced = False
            for other_path, other_content in all_repo_sources.items():
                if other_path == rel_path:
                    continue
                if fname in other_content or stem in other_content:
                    is_referenced = True
                    break
            if not is_referenced:
                findings.append(
                    {
                        "file": rel_path,
                        "issue": f"File '{rel_path}' appears to be unreferenced across the repository (dead file). Consider removing it.",
                        "tool": "dead_file_checker",
                        "severity": "LOW",
                        "line": 1,
                        "category": "quality",
                    }
                )

    # ── 16b. Go Resource Leak Detection ───────────────────────────────────
    _GO_OPEN_PATTERNS = [
        (
            re.compile(
                r"(\w+)\s*(?:,\s*\w+)?\s*(?::=|=)\s*os\.(?:Open|Create|OpenFile)\s*\("
            ),
            "os.Open/Create",
        ),
        (
            re.compile(r"(\w+)\s*(?:,\s*\w+)?\s*(?::=|=)\s*net\.(?:Dial|Listen)\s*\("),
            "net.Dial/Listen",
        ),
        (
            re.compile(r"(\w+)\s*(?:,\s*\w+)?\s*(?::=|=)\s*http\.(?:Get|Post|Do)\s*\("),
            "http.Get/Post",
        ),
    ]
    for root_dir, dirs, fnames, _ in safe_walk(repo_local_path):
        dirs[:] = [
            d for d in dirs if d not in (".git", "node_modules", "vendor", "target")
        ]
        for fname in fnames:
            if not fname.endswith(".go"):
                continue
            fpath = os.path.join(root_dir, fname)
            rel_path = os.path.relpath(fpath, repo_local_path).replace("\\", "/")
            try:
                content = safe_read_text(repo_local_path, os.path.relpath(fpath, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='strict', max_bytes=500000)
                lines = content.splitlines()
                for i, line in enumerate(lines):
                    for pattern, desc in _GO_OPEN_PATTERNS:
                        m = pattern.search(line)
                        if m:
                            var_name = m.group(1)
                            # Check if a defer <var>.Close() exists in the next 5 lines
                            # Match actual defer statements, not mentions in comments.
                            lookahead = []
                            for following in lines[i + 1 : i + 6]:
                                if re.match(r"^\s*func\b", following):
                                    break
                                lookahead.append(following)
                            close = re.compile(r"^\s*defer\s+" + re.escape(var_name) +
                                               (r"\.Body\.Close\(\)" if desc == "http.Get/Post" else r"\.Close\(\)") +
                                               r"\s*;?\s*(?://.*)?$")
                            if (
                                not any(close.match(line) for line in lookahead)
                            ):
                                findings.append(
                                    {
                                        "file": rel_path,
                                        "issue": f"Potential resource leak (Go): {desc} result '{var_name}' opened without a subsequent 'defer {var_name}.Close()'.",
                                        "tool": "go_leak_detector",
                                        "severity": "MEDIUM",
                                        "line": i + 1,
                                        "category": "performance",
                                    }
                                )
                            break
                # Do not credit partial or invalid UTF-8 reads.
                if "/*" not in content and "`" not in content:
                    covered("go_leak_detector", rel_path, content)
            except Exception:
                pass

    # ── 17. Long Methods Detection ────────────────────────────────────────
    LONG_METHOD_THRESHOLD = 50  # lines
    for root_dir, dirs, fnames, _ in safe_walk(repo_local_path):
        dirs[:] = [
            d
            for d in dirs
            if d
            not in (
                ".git",
                "node_modules",
                "venv",
                ".venv",
                "__pycache__",
                "dist",
                "build",
                ".next",
                "target",
            )
        ]
        for fname in fnames:
            fpath = os.path.join(root_dir, fname)
            rel_path = os.path.relpath(fpath, repo_local_path).replace("\\", "/")
            ext = os.path.splitext(fname)[1]

            if ext == ".py":
                try:
                    source = safe_read_text(repo_local_path, os.path.relpath(fpath, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='ignore', max_bytes=500000)
                    tree = ast.parse(source)
                    for node in ast.walk(tree):
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            if hasattr(node, "end_lineno") and node.end_lineno:
                                length = node.end_lineno - node.lineno + 1
                                if length > LONG_METHOD_THRESHOLD:
                                    findings.append(
                                        {
                                            "file": rel_path,
                                            "issue": f"Function '{node.name}' is {length} lines long (>{LONG_METHOD_THRESHOLD}). Consider refactoring.",
                                            "tool": "long_method_detector",
                                            "severity": "LOW",
                                            "line": node.lineno,
                                            "category": "quality",
                                        }
                                    )
                except (SyntaxError, Exception):
                    pass

            elif ext in (".js", ".jsx", ".ts", ".tsx", ".java", ".go", ".rs"):
                # Brace-matched function length check
                try:
                    lines = safe_read_text(repo_local_path, os.path.relpath(fpath, repo_local_path).replace('\\', '/'), encoding='utf-8', errors='ignore', max_bytes=500000).splitlines(True)

                    func_pattern = None
                    if ext in (".js", ".jsx", ".ts", ".tsx"):
                        func_pattern = re.compile(
                            r"^\s*(?:export\s+)?(?:async\s+)?function\s+(\w+)"
                        )
                    elif ext == ".java":
                        func_pattern = re.compile(
                            r"^\s*(?:public|private|protected)?\s*(?:static\s+)?(?:final\s+)?[\w<>\[\]]+\s+(\w+)\s*\("
                        )
                    elif ext == ".go":
                        func_pattern = re.compile(
                            r"^\s*func\s+(?:\([^)]*\)\s*)?(\w+)\s*\("
                        )
                    elif ext == ".rs":
                        func_pattern = re.compile(
                            r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)"
                        )

                    if func_pattern:
                        i = 0
                        while i < len(lines):
                            m = func_pattern.match(lines[i])
                            if m and "{" in lines[i]:
                                func_name = m.group(1)
                                start = i
                                brace_depth = 0
                                for j in range(i, len(lines)):
                                    brace_depth += lines[j].count("{") - lines[j].count(
                                        "}"
                                    )
                                    if brace_depth <= 0 and j > i:
                                        length = j - start + 1
                                        if length > LONG_METHOD_THRESHOLD:
                                            findings.append(
                                                {
                                                    "file": rel_path,
                                                    "issue": f"Function '{func_name}' is {length} lines long (>{LONG_METHOD_THRESHOLD}). Consider refactoring.",
                                                    "tool": "long_method_detector",
                                                    "severity": "LOW",
                                                    "line": start + 1,
                                                    "category": "quality",
                                                }
                                            )
                                        i = j + 1
                                        break
                                else:
                                    i += 1
                            else:
                                i += 1
                except Exception:
                    pass

    # ── 18. Built-in Hardcoded Secrets Scanner ────────────────────────────
    _SECRET_PATTERNS = [
        (
            re.compile(
                r"""(?:password|passwd|pwd)\s*[:=]\s*['"][^'"]{4,}['"]""", re.IGNORECASE
            ),
            "Hardcoded password",
        ),
        (
            re.compile(
                r"""(?:secret|token|api_key|apikey|api[-_]?secret)\s*[:=]\s*['"][^'"]{8,}['"]""",
                re.IGNORECASE,
            ),
            "Hardcoded secret/token",
        ),
        (re.compile(r"""AKIA[0-9A-Z]{16}"""), "AWS Access Key ID"),
        (
            re.compile(r"""-----BEGIN (?:RSA |EC |DSA )?PRIVATE KEY-----"""),
            "Private key in source",
        ),
        (re.compile(r"""ghp_[A-Za-z0-9]{36}"""), "GitHub personal access token"),
        (re.compile(r"""gsk_[A-Za-z0-9]{20,}"""), "Groq API key"),
        (re.compile(r"""sk-[A-Za-z0-9]{20,}"""), "OpenAI-style API key"),
        (re.compile(r"""xox[bprs]-[A-Za-z0-9\-]{10,}"""), "Slack token"),
    ]
    _SECRET_EXTENSIONS = {
        ".py",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".java",
        ".go",
        ".rs",
        ".yml",
        ".yaml",
        ".json",
        ".env",
        ".cfg",
        ".ini",
        ".toml",
    }
    _SECRET_SKIP_DIRS = {
        ".git",
        "node_modules",
        "venv",
        ".venv",
        "__pycache__",
        "dist",
        "build",
        ".next",
        "target",
    }

    for root_dir, dirs, fnames, _ in safe_walk(repo_local_path):
        dirs[:] = [d for d in dirs if d not in _SECRET_SKIP_DIRS]
        for fname in fnames:
            ext = os.path.splitext(fname)[1]
            if ext not in _SECRET_EXTENSIONS:
                continue
            # Skip example/template env files
            if fname in (".env.example", ".env.sample", ".env.template"):
                continue
            fpath = os.path.join(root_dir, fname)
            rel_path = os.path.relpath(fpath, repo_local_path).replace("\\", "/")
            try:
                content = safe_read_text(repo_local_path, os.path.relpath(fpath, repo_local_path).replace("\\", "/"), encoding="utf-8", errors="ignore", max_bytes=500000)
                if content:
                    for lineno, line in enumerate(content.splitlines(), 1):
                        for pattern, description in _SECRET_PATTERNS:
                            if pattern.search(line):
                                literal = re.search(r"[=:]\s*['\"]([^'\"]+)['\"]", line)
                                if description == "Hardcoded secret/token" and literal and literal.group(1).lower() in {"lm-studio", "not-needed", "not-a-real-key", "your-api-key", "your_api_key"}:
                                    continue
                                findings.append(
                                    {
                                        "file": rel_path,
                                        "issue": f"{description} detected on line {lineno}. Avoid hardcoding credentials in source code.",
                                        "tool": "secrets_scanner",
                                        "severity": "HIGH",
                                        "line": lineno,
                                        "category": "security",
                                    }
                                )
                                break  # One finding per line is enough
                    if ext == ".py":
                        from tools.credential_evidence import python_credential_fallback_lines
                        for lineno, description in python_credential_fallback_lines(content):
                            findings.append({
                                "file": rel_path,
                                "issue": f"{description} detected on line {lineno}. Avoid literal credential defaults.",
                                "tool": "secrets_scanner",
                                "rule": "credential-environment-fallback",
                                "severity": "HIGH",
                                "line": lineno,
                                "category": "security",
                            })
            except Exception:
                pass

    # Symlink Checker
    for root_dir, dirs, files, symlinks in safe_walk(repo_local_path):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for fpath in symlinks:
            rel_path = os.path.relpath(fpath, repo_local_path).replace("\\", "/")
            # Never dereference a repository-controlled symlink. Its lexical
            # target can identify an obvious escape, but cannot establish safety
            # through a chain of links. Report it as a review-only scan limit.
            try:
                target = os.readlink(fpath)
                candidate = os.path.abspath(os.path.join(os.path.dirname(fpath), target))
                escapes = os.path.isabs(target) or os.path.commonpath([os.path.abspath(repo_local_path), candidate]) != os.path.abspath(repo_local_path)
            except (OSError, ValueError):
                escapes = True
            findings.append(
                {
                    "file": rel_path,
                    "issue": (f"Symlink '{rel_path}' has an absolute or potentially escaping target; not followed. Review before use."
                              if escapes else f"Symlink '{rel_path}' was not followed during analysis. Lexical target is within the repository; link chains are not verified."),
                    "tool": "symlink_checker",
                    "severity": "HIGH" if escapes else "LOW",
                    "line": 1,
                    "category": "security",
                    "remediation_mode": "manual_review",
                }
            )

    # Deduplicate findings by file and line
    deduped_findings = []
    seen = set()
    for f in findings:
        key = (f["file"], f["line"], f["tool"], f.get("rule") or f.get("issue"))
        if key not in seen:
            seen.add(key)
            deduped_findings.append(f)

    return {"static_findings": deduped_findings, "scanners_failed": scanners_failed, "scanner_notes": scanner_notes, "scanner_failures": scanner_failures, "scan_file_coverage": {tool: sorted(paths) for tool, paths in coverage.items()}}


def _is_inside_with(tree, target_lineno: int) -> bool:
    """Check if a given line number is inside a 'with' statement in the AST."""
    for node in ast.walk(tree):
        if isinstance(node, ast.With):
            if hasattr(node, "end_lineno") and node.end_lineno is not None:
                if node.lineno <= target_lineno <= node.end_lineno:
                    return True
    return False


def _extract_and_hash_js_functions(
    content: str, file_path: str, repo_local_path: str, function_hashes: dict
):
    """Extract JS/TS function bodies using regex and add their hashes."""
    import hashlib

    lines = content.splitlines()
    func_pattern = re.compile(
        r"(?:export\s+)?(?:async\s+)?function\s+(\w+)|"
        r"(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s+)?"
    )
    i = 0
    while i < len(lines):
        m = func_pattern.match(lines[i].strip())
        if m and "{" in lines[i]:
            name = m.group(1) or m.group(2) or f"anon_L{i + 1}"
            start = i
            brace_depth = 0
            for j in range(i, len(lines)):
                brace_depth += lines[j].count("{") - lines[j].count("}")
                if brace_depth <= 0 and j > i:
                    body_lines = lines[start + 1 : j]
                    if len(body_lines) >= 5:
                        normalized = "\n".join(
                            line.strip() for line in body_lines if line.strip()
                        )
                        h = hashlib.sha256(normalized.encode()).hexdigest()
                        rel_path = os.path.relpath(file_path, repo_local_path).replace(
                            "\\", "/"
                        )
                        if h not in function_hashes:
                            function_hashes[h] = []
                        function_hashes[h].append((rel_path, name, start + 1))
                    i = j + 1
                    break
            else:
                i += 1
        else:
            i += 1


def _extract_and_hash_brace_functions(
    content: str, file_path: str, repo_local_path: str, function_hashes: dict
):
    """Extract Go/Java/Rust function bodies using regex + brace matching and hash them for duplicate detection."""
    import hashlib

    lines = content.splitlines()
    ext = os.path.splitext(file_path)[1]

    if ext == ".go":
        func_pattern = re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?\w+\s*\(")
    elif ext == ".java":
        func_pattern = re.compile(
            r"^\s*(?:public|private|protected)?\s*(?:static\s+)?(?:final\s+)?(?:synchronized\s+)?[\w<>\[\]]+\s+\w+\s*\("
        )
    elif ext == ".rs":
        func_pattern = re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+\w+")
    else:
        return

    i = 0
    while i < len(lines):
        m = func_pattern.match(lines[i].strip())
        if m and "{" in lines[i]:
            name_match = re.search(r"(?:func|fn)\s+(\w+)", lines[i])
            if not name_match:
                name_match = re.search(r"(\w+)\s*\(", lines[i])
            name = name_match.group(1) if name_match else f"block_L{i + 1}"
            start = i
            brace_depth = 0
            for j in range(i, len(lines)):
                brace_depth += lines[j].count("{") - lines[j].count("}")
                if brace_depth <= 0 and j > i:
                    body_lines = lines[start + 1 : j]
                    if len(body_lines) >= 5:
                        normalized = "\n".join(
                            line.strip() for line in body_lines if line.strip()
                        )
                        h = hashlib.sha256(normalized.encode()).hexdigest()
                        rel_path = os.path.relpath(file_path, repo_local_path).replace(
                            "\\", "/"
                        )
                        if h not in function_hashes:
                            function_hashes[h] = []
                        function_hashes[h].append((rel_path, name, start + 1))
                    i = j + 1
                    break
            else:
                i += 1
        else:
            i += 1
