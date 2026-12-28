from models.pipeline_state import PipelineState
from agents.static_analysis import agent_static_analysis
import os
from tools.pipeline_outcome import requires_manual_review, invalidated_security_evidence
from tools.finding_verification import scan_cleared_issues, deferred_cycle_issues


def _manual_security_diagnostics(state, residuals):
    """Disappearance from a scanner is not approval for a manual-only finding."""
    from tools.finding_identity import _finding_identity

    result = []
    for issue in state.get("investigated_issues", []):
        finding = issue.get("original_finding") or {}
        if not requires_manual_review(issue) or str(issue.get("category") or finding.get("category") or "").lower() != "security":
            continue
        file = finding.get("file") or (issue.get("affected_files") or [""])[0]
        identity = _finding_identity(finding)
        def same_evidence(residual):
            if not file or residual.get("file") != file:
                return False
            symbol = finding.get("symbol")
            if symbol and residual.get("symbol"):
                if symbol != residual["symbol"]:
                    return False
            elif finding.get("line") != residual.get("line"):
                return False
            other = _finding_identity(residual)
            return (bool(finding.get("rule") and finding["rule"] == residual.get("rule")) or
                    bool(identity and other and identity[0] == other[0]) or
                    bool(finding.get("issue") and finding["issue"] == residual.get("issue")))

        if any(same_evidence(residual) for residual in residuals):
            continue  # Already visible as a concrete residual finding.
        result.append({
            "kind": "manual_review", "file": file, "line": finding.get("line"),
            "tool": finding.get("tool"), "severity": issue.get("severity") or finding.get("severity"),
            "issue": str(issue.get("description") or finding.get("issue") or "Security finding") +
                     " — requires human review; absence from a scan does not verify this finding.",
        })
    return result


async def agent_security_verifier(state: PipelineState):
    validation_results = state.get("validation_results", [])
    # We use a separate security_retry_count so we don't share retry limits with validation
    existing_retries = state.get("security_retry_count", 0)
    
    latest = validation_results[-1] if validation_results else {}
    if (not (latest.get("passed") or latest.get("workspace_validated") is True)
            or latest.get("build_failed") or latest.get("suite_failed") or latest.get("infrastructure_error")):
        # Validation failed — pass through so orchestrator can track retries
        return {
            **invalidated_security_evidence(),
            "security_retry_count": existing_retries,
        }

    patches = state.get("patches", [])
    repo_local_path = state.get("repo_local_path", "")
    modified_files = {
        os.path.normpath(os.path.join(repo_local_path, p["file"]))
        for p in patches
        if p.get("file") and p.get("applied", True) and not p.get("excluded_from_validation")
    }

    if not modified_files:
        manual = _manual_security_diagnostics(state, [])
        return {"security_verification_pending": False, "security_verified": not manual, "security_retry_context": manual, "security_retryable": False,
                "security_retry_issue_ids": [], "scan_cleared_issue_ids": [], "deferred_cycle_issue_ids": [], "security_infrastructure_error": False}

    # Re-run full static analysis to get all findings
    new_analysis_state = {**state, "_collect_scan_coverage": True}
    # The initial graph represents the baseline, not the repaired workspace.
    from tools.knowledge_graph import build_knowledge_graph
    if repo_local_path and os.path.isdir(repo_local_path):
        new_analysis_state["dependency_graph"] = build_knowledge_graph(repo_local_path).to_dict()
    new_analysis_result = await agent_static_analysis(new_analysis_state)
    from tools.finding_identity import _group_findings, _finding_identity
    from tools.test_evidence import anchor_finding_symbols
    # Same deduplication as initial investigation; retain the contributing
    # scanner records but do not count one credential twice.
    grouped, _ = _group_findings(anchor_finding_symbols(repo_local_path, new_analysis_result.get("static_findings", [])))
    new_findings = list(grouped.values())
    
    # Incomplete coverage must fail closed, but cannot be repaired by an
    # application-code retry without actionable source evidence.
    infrastructure_error = bool(new_analysis_result.get("scanners_failed"))
    still_vulnerable = list(new_analysis_result.get("scanner_failures", []))
    if infrastructure_error and not still_vulnerable:
        still_vulnerable.append({"kind": "scanner_failure", "issue": "Security scan coverage incomplete; inspect scanner diagnostics."})

    clean_dependencies = []
    dependency_names = {"package.json", "package-lock.json", "requirements.txt", "pyproject.toml", "pom.xml", "go.mod", "Cargo.toml"}
    if any(os.path.basename(path) in dependency_names for path in modified_files) or any(
            f.get("cve") not in (None, "", "N/A") for f in state.get("dependency_findings", [])):
        try:
            from agents.dependency_analyzer import agent_dependency_analyzer
            dependency_scan = await agent_dependency_analyzer(new_analysis_state)
            if dependency_scan.get("osv_failed"):
                raise RuntimeError("Dependency audit returned incomplete coverage.")
            clean_dependencies = dependency_scan.get("clean_dependency_pins", [])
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
        if finding.get("tool") == "bandit" and finding.get("rule") == "B311":
            from tools.random_context import sampling_advisory
            if any(issue.get("sampling_advisory") is True
                   and issue.get("original_finding", {}).get("file") == finding.get("file")
                   and issue.get("original_finding", {}).get("symbol") == finding.get("symbol")
                   and finding.get("symbol") for issue in state.get("investigated_issues", [])) and sampling_advisory(repo_local_path, finding):
                continue  # retain original advisory; current evidence independently rechecked
        if (finding.get("tool") == "symlink_checker" and finding.get("remediation_mode") == "manual_review"
                and str(finding.get("severity", "")).upper() == "LOW"):
            continue  # lexical non-escaping symlink remains a displayed coverage advisory
        # A surviving style/maintainability notice is not a security regression.
        # Unknown categories still fail closed; scanner failures are handled above.
        if finding.get("tool") == "circular_dep_checker":
            still_vulnerable.append(finding)
            continue
        if str(finding.get("category", "")).lower() in {"quality", "code quality"}:
            continue
        f_path = finding.get("file", "")
        abs_path = os.path.normpath(os.path.join(repo_local_path, f_path))

        # Review security findings throughout the repository; other categories
        # are evaluated against the modified files.
        if (abs_path in modified_files or str(finding.get("category", "")).lower() == "security"):
            # A skipped or dismissed security finding in an unchanged file is
            # still residual evidence. Do not allow an unrelated fix to hide it.
            from tools.batch_compatibility import compatibility_residual_issue_id
            fallback_id = None if infrastructure_error else compatibility_residual_issue_id(state, finding)
            if fallback_id is not None:
                finding = {**finding, "kind": "compatibility_fallback", "issue_id": fallback_id,
                           "issue": finding["issue"] + " Verified batch fast path retains the original adapter or missing-record fallback; residual query cost requires review."}
            still_vulnerable.append(finding)

    still_vulnerable.extend(_manual_security_diagnostics(state, still_vulnerable))
    cleared_ids = [] if infrastructure_error else scan_cleared_issues(
        state, new_findings + still_vulnerable,
        new_analysis_result.get("scan_file_coverage", {}), clean_dependencies)
    deferred_ids = [] if infrastructure_error else deferred_cycle_issues(state, new_findings)
    if still_vulnerable or infrastructure_error:
        # Retry only an eligible, concrete issue (same rule and path, or
        # same package). Unplanned or ambiguous residuals remain for review.
        eligible = {p.get("issue_id") for p in state.get("repair_plan", [])
                    if p.get("status") != "rejected" and
                    (p.get("risk_level") != "high-risk" or p.get("status") == "approved")}
        retry_ids = []
        for issue in state.get("investigated_issues", []):
            original = issue.get("original_finding", {})
            if (issue.get("remediation_mode") == "manual_review" or issue.get("id") not in eligible
                    or issue.get("id") in state.get("unresolvable_fixes", [])):
                continue
            for residual in still_vulnerable:
                if residual.get("kind") in {"manual_review", "compatibility_fallback"}:
                    continue  # No retry may remove required compatibility or human review.
                same_path = original.get("file") == residual.get("file") and bool(original.get("file"))
                original_symbol = (original.get("test_evidence") or {}).get("symbol") or original.get("symbol")
                residual_symbol = residual.get("symbol")
                same_symbol = bool(original_symbol and original_symbol == residual_symbol)
                compatible_symbol = not (original_symbol and residual_symbol) or same_symbol
                same_rule = original.get("rule") and original.get("rule") == residual.get("rule")
                same_package = original.get("package") and original.get("package") == residual.get("package")
                original_identity = _finding_identity(original)
                residual_identity = _finding_identity(residual)
                same_family = (original_identity and residual_identity and original_identity[0] == residual_identity[0]
                               and original_identity[0] in {"dynamic-eval", "shell-execution", "redos"})
                same_cycle = original_identity and original_identity == residual_identity and original_identity[0] == "circular-import"
                # Shell execution can become a different unsafe subprocess
                # call after a patch. Retry the original repair only when the
                # new diagnostic is in the same implementation symbol.
                unsafe_subprocess_replacement = (original_identity and original_identity[0] == "shell-execution"
                                                and residual.get("tool") == "bandit"
                                                and residual.get("rule") in {"B603", "B607"}
                                                and same_symbol)
                same_description = bool(original.get("issue") and original.get("issue") == residual.get("issue"))
                if (same_path and compatible_symbol and (same_rule or same_family or same_description or unsafe_subprocess_replacement)) or same_package or same_cycle:
                    retry_ids.append(issue["id"])
                    break
        return {
            "security_verification_pending": False,
            "security_verified": False,
            "scan_cleared_issue_ids": cleared_ids, "deferred_cycle_issue_ids": deferred_ids,
            "security_retryable": bool(retry_ids),
            "security_retry_issue_ids": retry_ids,
            "security_retry_context": still_vulnerable,
            "security_retry_count": existing_retries + 1,
            "security_infrastructure_error": infrastructure_error,
        }

    return {"security_verification_pending": False, "security_verified": True, "scan_cleared_issue_ids": cleared_ids, "deferred_cycle_issue_ids": deferred_ids, "security_retry_context": [], "security_retryable": False,
                "security_retry_issue_ids": [], "security_infrastructure_error": False}
