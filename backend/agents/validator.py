import os
import json
import shlex
import re
from models.pipeline_state import PipelineState
from tools.confidence_calc import calculate_pipeline_confidence
from tools.pipeline_outcome import invalidated_security_evidence
from tools.sandbox_runner import run_sandboxed_subprocess
from tools.safe_repo import safe_path_exists, safe_read_text
from tools.test_suite_status import classify_test_suite_status
from tools.test_evidence import node_manifest_paths, typescript_build_label

# Command registry to prevent arbitrary command injection.
# We map the base command to the exact allowed executable and arguments.
ALLOWED_TEST_COMMANDS = {
    "pytest": {"exec": ["python", "-m", "pytest"], "allow_args": True},
    "npm test": {"exec": ["npm", "test"], "allow_args": False},
    "npm run test": {"exec": ["npm", "run", "test"], "allow_args": False},
    "npx jest": {"exec": ["node_modules/.bin/jest"], "allow_args": True},
    "go test": {"exec": ["go", "test"], "allow_args": True},
    "mvn test": {"exec": ["mvn", "test"], "allow_args": False},
    "gradle test": {"exec": ["gradle", "test"], "allow_args": False},
    "./gradlew test": {"exec": ["./gradlew", "test"], "allow_args": False},
    "cargo test": {"exec": ["cargo", "test"], "allow_args": False},
    "dotnet test": {"exec": ["dotnet", "test"], "allow_args": False},
    "ruby -Itest": {"exec": ["ruby", "-Itest"], "allow_args": True},
    "python -m pytest": {"exec": ["python", "-m", "pytest"], "allow_args": True},
    "python -m unittest": {"exec": ["python", "-m", "unittest"], "allow_args": True},
}


def _validate_and_parse_cmd(cmd_str: str) -> list[str]:
    """Strictly validates a test command against the registry and parses it into a list."""
    cleaned = cmd_str.strip()
    
    # Check exact match first
    if cleaned in ALLOWED_TEST_COMMANDS:
        return ALLOWED_TEST_COMMANDS[cleaned]["exec"]
        
    # Check if it starts with an allowed base command that permits extra arguments
    for base, config in ALLOWED_TEST_COMMANDS.items():
        if config["allow_args"] and cleaned.startswith(base + " "):
            try:
                parsed = shlex.split(cleaned)
                base_len = len(shlex.split(base))
                return config["exec"] + parsed[base_len:]
            except ValueError:
                return []
    return []


def node_syntax_failure_ids(repo, target_file, diagnostic, applied_attempts):
    """Prefer a unique accepted diff adding the exact diagnosed source line.

    Node reports a final-workspace path/line. Earlier patches can shift line
    numbers, so only compare the actual source line, not stale diff offsets.
    If attribution is ambiguous, limit retries to the affected file.
    """
    candidates = [p for p in applied_attempts if p.get("file") == target_file
                  and p.get("patch_id") is not None]
    ids = list(dict.fromkeys(p["patch_id"] for p in candidates))
    relative = target_file.replace("\\", "/")
    paths = {relative, "./" + relative, "/sandbox/repo/" + relative,
             os.path.abspath(os.path.join(repo, target_file)).replace("\\", "/")}
    match = re.search(r"(?m)^(" + "|".join(re.escape(p) for p in sorted(paths))
                      + r"):(\d+)(?::\d+)?\s*$", diagnostic.replace("\\", "/"))
    if not match:
        return ids
    try:
        lines = safe_read_text(repo, target_file).splitlines()
        line_no = int(match[2])
        if not 1 <= line_no <= len(lines):
            return ids
        line = lines[line_no - 1]
    except (OSError, ValueError):
        return ids
    if not line.strip() or lines.count(line) != 1:
        return ids
    owners = list(dict.fromkeys(p["patch_id"] for p in candidates
                               if ("+" + line) in (p.get("diff") or "").splitlines()))
    return owners if len(owners) == 1 else ids


async def agent_validator(state: PipelineState):
    validation_results = state.get("validation_results", [])
    if state.get("approval_decision") == "rejected":
        return {"validation_results": validation_results}

    repo_local_path = state.get("repo_local_path", "")
    patches = [patch for patch in state.get("patches", []) if not patch.get("excluded_from_validation")]

    if not patches or not repo_local_path:
        retry_count = state.get("retry_count", 0)
        if state.get("repair_plan"):
            retry_count += 1
        return {"validation_results": validation_results, "retry_count": retry_count}

    from tools.project_dependencies import prepare_python_dependencies
    dependencies = prepare_python_dependencies(repo_local_path)
    if dependencies["status"] == "failed":
        conflict = any(marker in dependencies["error"] for marker in ("ResolutionImpossible", "conflicting dependencies"))
        manifests = {patch.get("file") for patch in patches if patch.get("applied") and patch.get("file") in state.get("manifest_originals", {})}
        if conflict and manifests:
            from tools.dependency_transaction import rollback_dependencies
            restored = rollback_dependencies(state, manifests, "Proposed dependency versions conflict. Original dependencies restored; compatible upgrades require manual review.")
            validation = await agent_validator({**state, **restored})
            return {**restored, **validation}
        syntax_failure = dependencies['error'].startswith('TOMLDecodeError:')
        result = {"passed": False, "infrastructure_error": not syntax_failure, "suite_failed": not syntax_failure,
                  "build_failed": syntax_failure, "files_passed": 0, "files_validated": 0,
                  "failed_issue_ids": [patch.get('patch_id') for patch in patches if syntax_failure and patch.get('file', '').endswith('pyproject.toml')],
                  "logs": "Dependency preparation failed: " + dependencies["error"]}
        return {"validation_results": list(validation_results) + [result], **invalidated_security_evidence(),
                'retry_count': state.get('retry_count', 0) + int(syntax_failure)}

    all_passed = True
    logs_list = []
    dependency_evidence = []
    python_status = dependencies["status"]
    if python_status == "ready":
        logs_list.append("[PASSED] Python dependency preparation - wheel resolution and offline installation succeeded (prepared environment may be reused)")
    elif python_status == "image_ready":
        logs_list.append("[PASSED] Python dependency preparation - installed image versions satisfy direct requirements; no new resolver/install executed")
    # A parsed TOML file is not evidence that uv accepts the final lock.
    # Independently check every changed uv-backed manifest before builds/tests.
    from tools.uv_lock_repair import verify_uv_lock
    applied_paths = {p.get("file", "").replace("\\", "/") for p in patches if p.get("applied", True)}
    uv_manifests = {
        path if os.path.basename(path) == "pyproject.toml" else
        os.path.join(os.path.dirname(path), "pyproject.toml").replace(os.sep, "/")
        for path in applied_paths if os.path.basename(path) in ("pyproject.toml", "uv.lock")
        and (os.path.basename(path) == "uv.lock" or
             safe_path_exists(repo_local_path, os.path.join(os.path.dirname(path), "uv.lock")))
    }
    for manifest in sorted(uv_manifests):
        evidence = verify_uv_lock(repo_local_path, manifest)
        dependency_evidence.append({"manifest": manifest, **evidence})
        logs_list.append(f"[{'PASSED' if evidence['status'] == 'ready' else 'FAILED'}] {manifest} - uv lock verification: "
                         + json.dumps(evidence, sort_keys=True))
        if evidence["status"] != "ready":
            result = {"passed": False, "infrastructure_error": True, "suite_failed": True,
                      "build_failed": False, "files_passed": 0, "files_validated": 0,
                      "failed_issue_ids": [], "tests_executed": False,
                      "dependency_evidence": dependency_evidence, "logs": "\n".join(logs_list)}
            return {"validation_results": list(validation_results) + [result], **invalidated_security_evidence()}
    failed_issue_ids = []
    rejected_issue_ids = []
    rejected_repairs = False
    passed_files = set()
    deferred_files = {}
    covered_projects = set()
    node_checks = {}

    # Earlier rejected attempts must not invalidate a later successful repair.
    latest_attempts = {}
    for index, patch in enumerate(patches):
        latest_attempts[patch.get("patch_id", (patch.get("file"), index))] = patch
    # A rejected retry may follow an accepted patch: the accepted content
    # is still on disk and must be checked too.
    applied_attempts = {(patch.get("patch_id"), patch.get("file")): patch
                        for patch in patches if patch.get("applied", True)}
    validation_attempts = list(applied_attempts.values()) + [
        patch for patch in latest_attempts.values() if not patch.get("applied", True)]
    for patch in validation_attempts:
        logs_len_before = len(logs_list)
        target_file = patch.get("file", "")

        if not patch.get("applied", True):
            logs_list.append(f"[REJECTED] {target_file} - patch failed to apply; proposal excluded from workspace checks")
            rejected_repairs = True
            rejected_issue_ids.append(patch.get("patch_id"))
            continue

        if not safe_path_exists(repo_local_path, target_file):
            logs_list.append(f"[FAILED] {target_file} - file not found")
            all_passed = False
            failed_issue_ids.append(patch.get("patch_id"))
            continue

        # Python files: check syntax with py_compile
        if target_file.endswith(".py"):
            res = run_sandboxed_subprocess(["python", "-m", "py_compile", target_file], cwd=repo_local_path, timeout=30)
            if res["status"] == "SUCCESS":
                logs_list.append(f"[PASSED] {target_file} - syntax OK")
            else:
                logs_list.append(f"[{res['status']}] {target_file} - {res['stderr']}")
                all_passed = False

        # Plain JS must parse in its actual Node module mode. A successful
        # unrelated build cannot establish syntax for a file Node rejected.
        elif target_file.endswith((".js", ".mjs", ".cjs")):
            if target_file not in node_checks:
                node_checks[target_file] = run_sandboxed_subprocess(["node", "--check", target_file], cwd=repo_local_path, timeout=30)
            res = node_checks[target_file]
            if res["status"] == "SUCCESS":
                logs_list.append(f"[PASSED] {target_file} - syntax OK")
            elif res["status"] == "UNAVAILABLE":
                logs_list.append(f"[UNAVAILABLE] {target_file} - node not available for syntax check")
            else:
                logs_list.append(f"[{res['status']}] {target_file} - {res['stderr']}")
                all_passed = False

        # JSX/TSX files: skip node --check (Node.js can't parse JSX)
        elif target_file.endswith((".jsx", ".tsx")):
            logs_list.append(f"[DEFERRED] {target_file} - JSX/TSX requires project build")

        # TypeScript files: syntax check with tsc --noEmit
        elif target_file.endswith(".ts"):
            if node_build_project(repo_local_path, target_file):
                logs_list.append(f"[DEFERRED] {target_file} - TypeScript requires project build")
            else:
                tsc_bin = os.path.join(repo_local_path, "node_modules", ".bin", "tsc")
                if os.name == 'nt':
                    tsc_bin += ".cmd"
                
                if not os.path.exists(tsc_bin):
                    logs_list.append(f"[UNAVAILABLE] {target_file} - local tsc not found. Avoiding dynamic npx --yes execution for security.")
                else:
                    tsconfig_path = os.path.join(repo_local_path, "tsconfig.json")
                    if os.path.exists(tsconfig_path):
                        tsc_cmd = ["./node_modules/.bin/tsc", "--noEmit", "--skipLibCheck", "--project", "tsconfig.json"]
                    else:
                        tsc_cmd = ["./node_modules/.bin/tsc", "--noEmit", "--allowJs", "--checkJs", "--skipLibCheck", target_file]

                    res = run_sandboxed_subprocess(tsc_cmd, cwd=repo_local_path, timeout=60)
                    if res["status"] == "SUCCESS":
                        logs_list.append(f"[PASSED] {target_file} - TypeScript syntax OK")
                    else:
                        logs_list.append(f"[{res['status']}] {target_file} - {res['stderr'][:300]}")
                        all_passed = False

        # Go files: syntax check with go vet
        elif target_file.endswith(".go"):
            go_dir = os.path.dirname(target_file)
            go_vet_path = "./" + go_dir + "/..." if go_dir else "./..."
            res = run_sandboxed_subprocess(["go", "vet", go_vet_path], cwd=repo_local_path, timeout=60)
            if res["status"] == "SUCCESS":
                logs_list.append(f"[PASSED] {target_file} - Go vet OK")
            elif res["status"] == "UNAVAILABLE":
                logs_list.append(f"[UNAVAILABLE] {target_file} - go vet not available")
            else:
                logs_list.append(f"[{res['status']}] {target_file} - {res['stderr'][:300]}")
                all_passed = False

        # Java files: syntax check with javac (dry run)
        elif target_file.endswith(".java"):
            if os.path.exists(os.path.join(repo_local_path, "pom.xml")) or os.path.exists(os.path.join(repo_local_path, "build.gradle")) or os.path.exists(os.path.join(repo_local_path, "build.gradle.kts")):
                logs_list.append(f"[DEFERRED] {target_file} - Java requires project build")

            else:
                import tempfile as _tmpmod
                import shutil as _shutil
                _javac_tmp = _tmpmod.mkdtemp(prefix="cs_javac_")
                try:
                    res = run_sandboxed_subprocess(["javac", "-d", _javac_tmp, target_file], cwd=repo_local_path, timeout=60)
                    if res["status"] == "SUCCESS":
                        logs_list.append(f"[PASSED] {target_file} - Java syntax OK")
                    elif res["status"] == "UNAVAILABLE":
                        logs_list.append(f"[UNAVAILABLE] {target_file} - javac not available")
                    else:
                        logs_list.append(f"[{res['status']}] {target_file} - {res['stderr'][:300]}")
                        all_passed = False
                finally:
                    _shutil.rmtree(_javac_tmp, ignore_errors=True)

        # Rust files: validated by cargo build step
        elif target_file.endswith(".rs"):
            logs_list.append(f"[DEFERRED] {target_file} - Rust requires cargo build")

        elif target_file.endswith(".toml") or os.path.basename(target_file) in ("uv.lock", "poetry.lock", "Cargo.lock"):
            try:
                import tomllib
                tomllib.loads(safe_read_text(repo_local_path, target_file))
                logs_list.append(f"[PASSED] {target_file} - TOML parsed OK")
            except (ValueError, OSError) as error:
                logs_list.append(f"[FAILED] {target_file} - TOML parse error: {error}")
                all_passed = False

        elif target_file == "requirements.txt":
            # The root manifest has already been parsed and its dependencies
            # prepared above. Do not count it as an unsupported file type.
            logs_list.append(f"[PASSED] {target_file} - requirements parsed and dependency preparation completed")

        elif target_file.endswith(".json"):
            try:
                json.loads(safe_read_text(repo_local_path, target_file))
                logs_list.append(f"[PASSED] {target_file} - JSON parsed OK")
            except (ValueError, OSError) as error:
                logs_list.append(f"[FAILED] {target_file} - JSON parse error: {error}")
                all_passed = False

        # HTML files: basic structure check
        elif target_file.endswith((".html", ".htm")):
            try:
                content = safe_read_text(repo_local_path, target_file)
                from html.parser import HTMLParser
                parser = HTMLParser()
                parser.feed(content)
                logs_list.append(f"[PASSED] {target_file} - HTML parsed OK")
            except Exception as e:
                logs_list.append(f"[FAILED] {target_file} - HTML parse error: {e}")
                all_passed = False

        # CSS files: check for balanced braces
        elif target_file.endswith(".css"):
            try:
                content = safe_read_text(repo_local_path, target_file)
                open_count = content.count("{")
                close_count = content.count("}")
                if open_count == close_count:
                    logs_list.append(f"[PASSED] {target_file} - CSS braces balanced ({open_count} blocks)")
                else:
                    logs_list.append(f"[FAILED] {target_file} - CSS braces unbalanced (opened: {open_count}, closed: {close_count})")
                    all_passed = False
            except Exception as e:
                logs_list.append(f"[ERROR] {target_file} - CSS read error: {e}")
                all_passed = False
        else:
            logs_list.append(f"[SKIPPED] {target_file} - no validator for this file type")

        file_logs = logs_list[logs_len_before:]
        if any("[DEFERRED]" in log for log in file_logs):
            language = "java" if target_file.endswith(".java") else "rust" if target_file.endswith(".rs") else "node"
            project = node_build_project(repo_local_path, target_file) if language == "node" else os.path.abspath(repo_local_path)
            entry = deferred_files.setdefault(target_file, {"project": (language, project), "ids": []})
            entry["ids"].append(patch.get("patch_id"))
        if any(any(f"[{status}]" in log for status in ("FAILED", "ERROR", "TIMEOUT", "UNAVAILABLE", "SKIPPED")) for log in file_logs):
            if target_file in node_checks and node_checks[target_file]["status"] == "FAILED":
                diagnostic = node_checks[target_file].get("stderr", "")
                failed_issue_ids.extend(node_syntax_failure_ids(repo_local_path, target_file, diagnostic, applied_attempts.values()))
            else:
                failed_issue_ids.append(patch.get("patch_id"))
            passed_files.discard(target_file)
            all_passed = False
        elif any("[PASSED]" in log for log in file_logs):
            passed_files.add(target_file)

    # Build verification stage
    build_passed = True
    compiler_suites = []
    pkg_paths = [os.path.join(repo_local_path, path) for path in node_manifest_paths(repo_local_path)]

    for pkg_path in pkg_paths:
        build_cwd = os.path.dirname(pkg_path)
        try:
            pkg = json.loads(safe_read_text(repo_local_path, os.path.relpath(pkg_path, repo_local_path)))

            from tools.node_dependencies import prepare_node_dependencies
            prepared = prepare_node_dependencies(build_cwd)
            res = {"status": "SUCCESS" if prepared["status"] == "ready" else "FAILED",
                   "stdout": "", "stderr": prepared.get("error", "")}

            if res["status"] != "SUCCESS":
                diagnostic = res.get("stdout", "") + "\n" + res.get("stderr", "")
                changed_manifests = [p for p in latest_attempts.values() if p.get("applied") and
                                     p.get("file", "").replace("\\", "/") in {
                                         os.path.relpath(pkg_path, repo_local_path).replace("\\", "/"),
                                         os.path.relpath(os.path.join(build_cwd, "package-lock.json"), repo_local_path).replace("\\", "/")}]
                repair_conflict = bool(changed_manifests) and any(code in diagnostic for code in ("ERESOLVE", "ETARGET"))
                result = {"passed": False, "infrastructure_error": not repair_conflict, "suite_failed": True,
                          "build_failed": False, "files_passed": len(passed_files), "files_validated": len({p.get("file") for p in latest_attempts.values() if p.get("file")}),
                          "failed_issue_ids": [p.get("patch_id") for p in changed_manifests] if repair_conflict else [], "tests_executed": False,
                          "dependency_evidence": dependency_evidence,
                          "logs": "\n".join(logs_list) + "\nNode dependency preparation failed. A synchronized npm lockfile with supported registry packages is required.\n" +
                                  (res.get("stdout", "") + "\n" + res.get("stderr", ""))[-6000:]}
                return {"validation_results": list(validation_results) + [result], **invalidated_security_evidence()}

            if prepared.get("evidence"):
                relative = os.path.relpath(pkg_path, repo_local_path).replace(os.sep, "/")
                evidence = prepared["evidence"]
                dependency_evidence.append({"manifest": relative, "status": "ready", **evidence})
                logs_list.append(f"[PASSED] {relative} - locked npm installation: " + json.dumps(evidence, sort_keys=True))

            project_built = False
            project_checks_passed = True
            if "scripts" in pkg and "build" in pkg["scripts"]:
                res = run_sandboxed_subprocess(
                    ["npm", "run", "build"],
                    cwd=build_cwd,
                    timeout=60
                )
                compiler_label = typescript_build_label(repo_local_path, os.path.relpath(pkg_path, repo_local_path).replace(os.sep, "/"), pkg)
                if compiler_label:
                    from tools.test_evidence import bounded_diagnostics
                    compiler_suites.append({"name": compiler_label, "status": res["status"],
                                            "logs": bounded_diagnostics(res.get("stdout", "") + "\n" + res.get("stderr", ""))})
                if res["status"] != "SUCCESS":
                    build_passed = False
                    from tools.test_evidence import bounded_diagnostics
                    output = res.get("stdout", "") + "\n" + res.get("stderr", "")
                    logs_list.append(f"[{res['status']}] Build verification failed (npm run build in {build_cwd}):\n" +
                                     (bounded_diagnostics(output.strip(), 6000) or "No subprocess output was captured."))
                    project_checks_passed = False
                    all_passed = False
                else:
                    logs_list.append(f"[PASSED] Build verification passed (npm run build in {build_cwd})")
                    project_built = True
            if "lint" in pkg.get("scripts", {}) and project_checks_passed:
                lint = run_sandboxed_subprocess(["npm", "run", "lint"], cwd=build_cwd, timeout=60)
                logs_list.append(f"[{lint['status']}] Lint verification (npm run lint in {build_cwd}):\n" +
                                 (lint.get("stdout", "") + "\n" + lint.get("stderr", ""))[-6000:])
                if lint["status"] != "SUCCESS":
                    project_checks_passed = False
                    build_passed = False
                    all_passed = False
            if project_built and project_checks_passed:
                covered_projects.add(("node", os.path.abspath(build_cwd)))
        except Exception as e:
            logs_list.append(f"[ERROR] package.json build error in {build_cwd}: {e}")
            build_passed = False
            all_passed = False

    # A dependency-only pyproject describes an app, not necessarily a package.
    python_package = safe_path_exists(repo_local_path, "setup.py")
    if safe_path_exists(repo_local_path, "pyproject.toml"):
        try:
            try:
                import tomllib
            except ImportError:
                import tomli as tomllib
            project_config = tomllib.loads(safe_read_text(repo_local_path, "pyproject.toml"))
            python_package = python_package or "build-system" in project_config
        except Exception as error:
            logs_list.append(f"[ERROR] Invalid pyproject.toml: {error}")
            build_passed = False
            all_passed = False
    if python_package:
        res = run_sandboxed_subprocess(
            ["python", "-m", "build"],
            cwd=repo_local_path,
            timeout=60
        )
        if res["status"] != "SUCCESS":
            build_passed = False
            logs_list.append(f"[{res['status']}] Build verification failed (python -m build):\n{res['stderr'][:500]}")
            all_passed = False
        else:
            logs_list.append("[PASSED] Build verification passed (python -m build)")

    if os.path.exists(os.path.join(repo_local_path, "pom.xml")):
        res = run_sandboxed_subprocess(
            ["mvn", "package", "-DskipTests"],
            cwd=repo_local_path,
            timeout=60
        )
        if res["status"] != "SUCCESS":
            build_passed = False
            logs_list.append(f"[{res['status']}] Build verification failed (mvn package):\n{res['stdout'][-500:]}")
            all_passed = False
        else:
            logs_list.append("[PASSED] Build verification passed (mvn package)")
            covered_projects.add(("java", os.path.abspath(repo_local_path)))

    if os.path.exists(os.path.join(repo_local_path, "build.gradle")) or os.path.exists(os.path.join(repo_local_path, "build.gradle.kts")):
        gradle_cmd = ["./gradlew", "assemble"] if os.path.exists(os.path.join(repo_local_path, "gradlew")) else ["gradle", "assemble"]
        res = run_sandboxed_subprocess(
            gradle_cmd,
            cwd=repo_local_path,
            timeout=60
        )
        if res["status"] != "SUCCESS":
            build_passed = False
            logs_list.append(f"[{res['status']}] Build verification failed ({' '.join(gradle_cmd)}):\n{res['stdout'][-500:]}")
            all_passed = False
        else:
            logs_list.append(f"[PASSED] Build verification passed ({' '.join(gradle_cmd)})")
            covered_projects.add(("java", os.path.abspath(repo_local_path)))

    if os.path.exists(os.path.join(repo_local_path, "go.mod")):
        res = run_sandboxed_subprocess(
            ["go", "build", "./..."],
            cwd=repo_local_path,
            timeout=120
        )
        if res["status"] != "SUCCESS":
            build_passed = False
            logs_list.append(f"[{res['status']}] Build verification failed (go build):\n{res['stderr'][:500]}")
            all_passed = False
        else:
            logs_list.append("[PASSED] Build verification passed (go build)")

    if os.path.exists(os.path.join(repo_local_path, "Cargo.toml")):
        res = run_sandboxed_subprocess(
            ["cargo", "build"],
            cwd=repo_local_path,
            timeout=120
        )
        if res["status"] != "SUCCESS":
            build_passed = False
            logs_list.append(f"[{res['status']}] Build verification failed (cargo build):\n{res['stderr'][:500]}")
            all_passed = False
        else:
            logs_list.append("[PASSED] Build verification passed (cargo build)")
            covered_projects.add(("rust", os.path.abspath(repo_local_path)))

    for file, deferred in deferred_files.items():
        if deferred["project"] in covered_projects:
            passed_files.add(file)
            logs_list.append(f"[PASSED] {file} - validated by configured project build/lint")
        else:
            all_passed = False
            failed_issue_ids.extend(deferred["ids"])
            logs_list.append(f"[UNAVAILABLE] {file} - no successful configured project build covered this file")

    test_logs = ""
    suite_failed = False
    test_suites = list(compiler_suites)
    suite_failure_logs = [(suite["name"], suite["logs"]) for suite in compiler_suites if suite["status"] != "SUCCESS"]
    if not build_passed:
        test_logs = "Build verification failed; independent test suites still run. Overall validation remains blocked.\n"
    # Discover actual project manifests and Python tests independently of
    # the model's single-framework suggestion. Every recognized project
    # gets a full test command; a hint cannot suppress another ecosystem.
    from tools.test_evidence import has_python_tests, bounded_diagnostics, standalone_java_suites
    suites = []
    if any(safe_path_exists(repo_local_path, path) for path in ("pyproject.toml", "setup.py", "requirements.txt")) or has_python_tests(repo_local_path):
        suites.append(("Python", ["python", "-m", "pytest", "--tb=short", "-q", "--color=no"], repo_local_path))
    for pkg_path in pkg_paths:
        relative = os.path.relpath(pkg_path, repo_local_path).replace(os.sep, "/")
        try:
            pkg = json.loads(safe_read_text(repo_local_path, relative))
            test = pkg.get("scripts", {}).get("test", "")
            if test and 'echo "Error: no test specified"' not in test:
                suites.append((f"Node.js ({relative})", ["npm", "test"], os.path.dirname(pkg_path)))
        except (ValueError, OSError):
            # The build phase already reports malformed manifests.
            continue
    if safe_path_exists(repo_local_path, "go.mod"):
        suites.append(("Go", ["go", "test", "./..."], repo_local_path))
    if any(safe_path_exists(repo_local_path, path) for path in ("build.gradle", "build.gradle.kts")):
        cmd = ["./gradlew", "test"] if safe_path_exists(repo_local_path, "gradlew") else ["gradle", "test"]
        suites.append(("Gradle", cmd, repo_local_path))
    elif safe_path_exists(repo_local_path, "pom.xml"):
        suites.append(("Maven", ["mvn", "test"], repo_local_path))
    if safe_path_exists(repo_local_path, "Cargo.toml"):
        suites.append(("Rust", ["cargo", "test"], repo_local_path))

    suites.extend((label, command, repo_local_path) for label, command in standalone_java_suites(repo_local_path))

    test_framework = state.get("knowledge_graph", {}).get("test_framework", "")
    if not suites and test_framework:
        cmd = _validate_and_parse_cmd(test_framework)
        if cmd:
            suites.append((test_framework, cmd, repo_local_path))
        else:
            test_logs += "\nConfigured test command was rejected by the command registry.\n"
            suite_failed = True
            all_passed = False

    for label, cmd, cwd in suites:
        if label.startswith("Java ("):
            res = run_sandboxed_subprocess(cmd, cwd=cwd, timeout=60, read_only_repo=True)
        else:
            res = run_sandboxed_subprocess(cmd, cwd=cwd, timeout=60)
        output = res.get("stdout", "") + "\n" + res.get("stderr", "")
        effective_status = classify_test_suite_status(label, res)
        test_suites.append({"name": label, "status": effective_status,
                            "logs": bounded_diagnostics(output)})
        test_logs += f"\n[{label} Test Results: {effective_status}]\n{bounded_diagnostics(output)}\n"
        if effective_status not in {"SUCCESS", "NO_TESTS"}:
            suite_failed = True
            all_passed = False
            suite_failure_logs.append(("Python" if "pytest" in cmd else label, output))
    if not suites:
        test_logs += "\nNo recognized test frameworks found to execute.\n"

    # A previously discovered test contract must be checked again. In a
    # polyglot repository, another passing suite cannot replace a missing
    # or emptied suite (e.g. removed script, filtered or skipped tests).
    expected = {suite["name"] for suite in (state.get("baseline_test_suites") or [])
                if suite.get("status") in {"SUCCESS", "FAILED", "UNAVAILABLE", "SKIPPED"}}
    # Older checkpoints may have mapped test evidence but no baseline list.
    expected.update(((issue.get("original_finding") or {}).get("test_evidence") or {}).get("suite")
                    for issue in state.get("investigated_issues", []))
    final = {suite["name"]: suite for suite in test_suites}
    for label in sorted(expected - {None, ""}):
        observed = final.get(label)
        if observed is None or observed["status"] == "NO_TESTS":
            diagnostic = (f"{label}: previously discovered test contract "
                          "was not executed during final validation; review required.")
            if observed is None:
                test_suites.append({"name": label, "status": "UNAVAILABLE", "logs": diagnostic})
            else:
                observed["logs"] += "\n" + diagnostic
                observed["status"] = "UNAVAILABLE"
            test_logs += "\n" + diagnostic + "\n"
            suite_failed = True
            all_passed = False

    investigated_issues = state.get("investigated_issues", [])
    from tools.test_evidence import collection_import_patch_ids, failed_patch_ids, suite_failure_targets, bounded_diagnostics
    issue_failure_context = {}
    for label, failure in suite_failure_logs:
        ids = failed_patch_ids(repo_local_path, failure, latest_attempts.values(), investigated_issues, suite=label)
        if label == 'Python':
            ids = list(dict.fromkeys(ids + collection_import_patch_ids(repo_local_path, failure, patches)))
        failed_issue_ids.extend(ids)
        targets = suite_failure_targets(repo_local_path, failure, suite=label)
        for issue_id in ids:
            issue = next((item for item in investigated_issues if str(item.get("id")) == str(issue_id)), {})
            finding = issue.get("original_finding", {})
            symbol = (finding.get("test_evidence") or {}).get("symbol") or finding.get("symbol")
            file = next((patch.get("file") for patch in latest_attempts.values() if patch.get("patch_id") == issue_id), None)
            relevant = [target for target in targets if target["file"] == file and (not symbol or target["symbol"] == symbol)]
            if relevant:
                issue_failure_context.setdefault(issue_id, []).append(f"[{label}] " + json.dumps(relevant)[:8000])
    # Syntax/build and test evidence can overlap. Do not attribute an unrelated
    # suite failure to whichever file happened to be the last patch.
    # Rejected proposals are not workspace failures, but are still incomplete repairs.
    workspace_validated = all_passed and build_passed and not suite_failed and bool(passed_files)
    failed_issue_ids = list(dict.fromkeys(i for i in failed_issue_ids + rejected_issue_ids if i is not None))
    all_passed = all_passed and not rejected_repairs
    retry_count = state.get("retry_count", 0)
    unresolvable = False
    unresolvable_fixes = list(state.get("unresolvable_fixes", []))
    touched_symbols = dict(state.get("touched_symbols", {}))
    if not all_passed or not build_passed or suite_failed:
        failed_test_logs = "\n".join(f"[{suite['name']}]\n{suite['logs']}" for suite in test_suites
                                     if suite["status"] not in {"SUCCESS", "NO_TESTS"})
        failure_summary = "\n".join(logs_list) + "\nFailed test results:\n" + failed_test_logs
        for issue_id in failed_issue_ids:
            key = issue_id if issue_id in touched_symbols else str(issue_id)
            if key in touched_symbols:
                details = "\n".join(issue_failure_context.get(issue_id, []))
                original_reason = touched_symbols[key].get("last_failure_reason") or ""
                if issue_id in rejected_issue_ids and original_reason:
                    continue
                touched_symbols[key] = {**touched_symbols[key], "last_failure_reason":
                                        details + "\n" + bounded_diagnostics(failure_summary, 4000) if details else bounded_diagnostics(failure_summary, 12000)}
        retry_count += 1
        unresolvable = retry_count >= 3
        if unresolvable:
            unresolvable_fixes = list(dict.fromkeys(unresolvable_fixes + failed_issue_ids))

    new_validation_results = list(validation_results)
    files_validated = len({p.get("file") for p in validation_attempts})
    files_passed = len(passed_files)

    last_patch_id = patches[-1].get("patch_id", 0) if patches else 0

    issue = next((i for i in investigated_issues if i.get("id") == last_patch_id), {})
    issue_desc = issue.get("description", str(issue))

    new_validation_results.append(
        {
            "patch_id": last_patch_id,
            "passed": all_passed,
            "workspace_validated": workspace_validated,
            "rejected_issue_ids": [i for i in rejected_issue_ids if i is not None],
            "unresolvable": unresolvable,
            "logs": "\n".join(logs_list) + "\n\nTest Results:\n" + test_logs,
            "files_validated": files_validated,
            "files_passed": files_passed,
            "failed_issue_ids": failed_issue_ids,
            "build_failed": not build_passed,
            "suite_failed": suite_failed,
            "tests_executed": any(suite["status"] == "SUCCESS" and not suite["name"].startswith("TypeScript build (") for suite in test_suites) and not suite_failed,
            "test_suites": test_suites,
            "dependency_evidence": dependency_evidence,
            "retryable_failures": bool(failed_issue_ids),
            "issue_description": issue_desc,
        }
    )

    security_clean = workspace_validated and state.get("security_verified", False)
    confidence = calculate_pipeline_confidence(
        state,
        tests_passed=files_passed,
        tests_total=files_validated,
        security_clean=security_clean,
        chroma_score=0.0,
    )

    return {
        "validation_results": new_validation_results,
        "confidence_score": confidence,
        "unresolvable_fixes": unresolvable_fixes,
        "retry_count": retry_count,
        "touched_symbols": touched_symbols,
        **(invalidated_security_evidence() if not workspace_validated else {}),
    }


def node_build_project(repo, target_file):
    current = os.path.dirname(os.path.abspath(os.path.join(repo, target_file)))
    root = os.path.abspath(repo)
    while os.path.commonpath([root, current]) == root:
        relative = os.path.relpath(os.path.join(current, "package.json"), root)
        if safe_path_exists(root, relative):
            try:
                pkg = json.loads(safe_read_text(root, relative))
                return current if pkg.get("scripts", {}).get("build") else None
            except (ValueError, OSError):
                return None
        if current == root:
            break
        current = os.path.dirname(current)
    return None
