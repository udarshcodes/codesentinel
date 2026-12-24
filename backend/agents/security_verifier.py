from models.pipeline_state import PipelineState
from agents.static_analysis import agent_static_analysis
import os


async def agent_security_verifier(state: PipelineState):
    validation_results = state.get("validation_results", [])
    # We use a separate security_retry_count so we don't share retry limits with validation
    existing_retries = state.get("security_retry_count", state.get("retry_count", 0))
    
    if not validation_results or not validation_results[-1].get("passed"):
        # Validation failed — pass through so orchestrator can track retries
        return {
            "security_verified": False,
            "security_retry_count": existing_retries,
            "security_retry_context": [{"issue": "Security verification was not run because validation failed."}],
        }

    patches = state.get("patches", [])
    repo_local_path = state.get("repo_local_path", "")
    modified_files = {
        os.path.normpath(os.path.join(repo_local_path, p["file"]))
        for p in patches
        if p.get("file") and p.get("applied", True)
    }

    if not modified_files:
        return {"security_verified": True, "security_retry_context": [], "security_infrastructure_error": False}

    # Re-run full static analysis to get all findings
    new_analysis_state = dict(state)
    new_analysis_result = await agent_static_analysis(new_analysis_state)
    new_findings = new_analysis_result.get("static_findings", [])
    
    # Incomplete coverage must fail closed, but cannot be repaired by an
    # application-code retry without actionable source evidence.
    infrastructure_error = bool(new_analysis_result.get("scanners_failed"))
    still_vulnerable = list(new_analysis_result.get("scanner_failures", []))
    if infrastructure_error and not still_vulnerable:
        still_vulnerable.append({"kind": "scanner_failure", "issue": "Security scan coverage incomplete; inspect scanner diagnostics."})

    dependency_names = {"package.json", "package-lock.json", "requirements.txt", "pyproject.toml", "pom.xml", "go.mod", "Cargo.toml"}
    if any(os.path.basename(path) in dependency_names for path in modified_files):
        try:
            from agents.dependency_analyzer import agent_dependency_analyzer
            dependency_scan = await agent_dependency_analyzer(dict(state))
            still_vulnerable.extend(f for f in dependency_scan.get("dependency_findings", [])
                                    if f.get("cve") not in (None, "", "N/A"))
        except Exception as error:
            infrastructure_error = True
            still_vulnerable.append({"kind": "scanner_failure", "tool": "dependency audit", "issue": f"Dependency verification unavailable: {error}"})

    for finding in new_findings:
        # Bandit B404 reports the import itself, not unsafe execution. Keep
        # this advisory in the initial findings; call-level rules (B602,
        # B603, etc.) must still pass the post-repair gate.
        if finding.get("tool") == "bandit" and finding.get("rule") == "B404" and str(finding.get("severity", "")).upper() == "LOW":
            continue
        # A surviving style/maintainability notice is not a security regression.
        # Unknown categories still fail closed; scanner failures are handled above.
        if str(finding.get("category", "")).lower() in {"quality", "code quality"}:
            continue
        f_path = finding.get("file", "")
        abs_path = os.path.normpath(os.path.join(repo_local_path, f_path))

        # Only verify if the vulnerability is in a file we actually modified
        if abs_path in modified_files:
            # Rule 1: The original vulnerabilities remain in the modified files.
            # Rule 2: NEW vulnerabilities were introduced in the modified files.
            # Both cases mean the code is still vulnerable / worse.
            
            # We add all findings in modified files to the retry context
            still_vulnerable.append(finding)

    if still_vulnerable or infrastructure_error:
        return {
            "security_verified": False,
            "security_retry_context": still_vulnerable,
            "security_retry_count": existing_retries + 1,
            "security_infrastructure_error": infrastructure_error,
        }

    return {"security_verified": True, "security_retry_context": [], "security_infrastructure_error": False}
