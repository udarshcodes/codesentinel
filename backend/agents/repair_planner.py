import json
from models.pipeline_state import PipelineState
from config import GROQ_API_KEYS
from tools.llm_router import invoke_llm
from tools.prompt_cache import REPAIR_PLANNER_SYSTEM
from tools.test_evidence import BASELINE_TOOLS


async def agent_repair_planner(state: PipelineState):
    import copy
    investigated_issues = copy.deepcopy(state.get("investigated_issues", []))
    advisory_only = {"dead_code_detector", "dead_file_checker", "css_quality_checker", "long_method_detector"}
    investigated_issues = [issue for issue in investigated_issues if issue.get("remediation_mode") != "manual_review" and issue.get("original_finding", {}).get("tool") not in advisory_only]

    if not investigated_issues:
        if state.get("uninvestigated_findings"):
            reason = "No automatic repairs selected; some findings could not be investigated and require manual review."
        elif state.get("investigated_issues"):
            reason = "No automatic repairs selected; advisory findings require manual review."
        else:
            reason = "No automatic repairs selected; no actionable findings were identified."
        return {"repair_plan": [], "awaiting_approval": False, "pr_error": reason}
    if not GROQ_API_KEYS:
        return {"repair_plan": [], "awaiting_approval": False, "pr_error": "No configured LLM credentials are available for repair planning.", "unplanned_issue_ids": [i["id"] for i in investigated_issues if "id" in i]}

    # Check if all issues are just dependency updates
    all_dependency = all(
        str(issue.get("description") or issue.get("issue", "")).lower().startswith(("outdated dependency", "vulnerable dependency")) or bool(issue.get("original_finding", {}).get("ecosystem"))
        for issue in investigated_issues
    )
    
    if all_dependency:
        repair_plan = [{
            "issue_id": issue["id"],
            "proposed_action": "Repair this dependency finding using a compatible supported version; synchronize the lockfile and validate the resulting build/tests.",
            "risk_level": "low-risk",
            "reasoning": "Dependency changes require compatibility and vulnerability checks, not just a latest-version substitution.",
            "issue_summary": issue.get("description") or issue.get("issue", "Dependency finding")
        } for issue in investigated_issues if "id" in issue]
    else:
        # Bounded batches preserve every finding rather than dropping the tail
        # when a large repository exceeds the planner prompt budget.
        repair_plan = []
        for offset in range(0, len(investigated_issues), 6):
            batch = investigated_issues[offset:offset + 6]
            compact = [{"id": issue.get("id"), "severity": issue.get("severity"),
                        "description": str(issue.get("description") or issue.get("issue", ""))[:500],
                        "root_cause": str(issue.get("root_cause", ""))[:400],
                        "affected_files": issue.get("affected_files", [])[:5],
                        "test_evidence": [{"node": test.get("node"), "diagnostic": str(test.get("diagnostic", ""))[:180]}
                                          for test in issue.get("original_finding", {}).get("test_evidence", {}).get("tests", [])[:2]],
                        "original_finding": {k: v for k, v in issue.get("original_finding", {}).items()
                                             if k in {"file", "line", "rule", "tool", "package", "ecosystem", "recommended_version"}}}
                       for issue in batch]
            prompt = f"""{REPAIR_PLANNER_SYSTEM}

Given these investigated issues:
{json.dumps(compact)}

Propose only actionable repairs with a concrete behavior or security benefit. Do not change tests to silence scanners, replace pytest asserts, or add comment-only fixes. Report cosmetic findings for manual review. Create an ordered repair plan. Order matters (e.g. fix auth bypass before fixing API routes).
Classify each fix as "low-risk" or "high-risk". High-risk categories: authentication changes, database schema changes, cryptographic changes.

Return ONLY valid JSON array:
[
  {{"issue_id": 1, "issue_summary": "...", "proposed_action": "...", "risk_level": "low-risk" | "high-risk", "reasoning": "..."}}
]"""

            try:
                plans = await invoke_llm(
                    prompt, agent_name="repair_planner", task_class="DEEP",
                    expect_json=True, json_array=True,
                )
                batch_ids = {str(issue.get("id")) for issue in batch if "id" in issue}
                if isinstance(plans, list):
                    repair_plan.extend(f for f in plans if isinstance(f, dict)
                                       and str(f.get("issue_id")) in batch_ids)
            except Exception as e:
                from tools.llm_router import LLMExhaustionError
                if isinstance(e, LLMExhaustionError):
                    raise
                print(f"Error planning repair batch: {e}")

    # Never let model-generated identifiers select unrelated or nonexistent issues.
    issues_by_id = {str(issue.get("id")): issue for issue in investigated_issues if "id" in issue}
    repair_plan = [fix for fix in repair_plan if isinstance(fix, dict) and str(fix.get("issue_id")) in issues_by_id]
    advisory_only = {"dead_code_detector", "dead_file_checker", "css_quality_checker", "long_method_detector"}
    repair_plan = [fix for fix in repair_plan if issues_by_id[str(fix["issue_id"])].get("original_finding", {}).get("tool") not in advisory_only]
    for fix in repair_plan:
        fix["issue_id"] = issues_by_id[str(fix["issue_id"])]["id"]
        finding = issues_by_id[str(fix["issue_id"])].get("original_finding", {})
        if finding.get("ecosystem") in {"npm", "PyPI"} and finding.get("recommended_version"):
            fix["proposed_action"] = (f"Update {finding['package']} from {finding.get('current_version')} to the registry-confirmed "
                                      f"same-major release {finding['recommended_version']}; its OSV candidate scan found no advisories. "
                                      "Synchronize applicable lockfiles, verify compatibility, build, test and rescan. Do not downgrade or invent versions.")
    planned = {str(fix["issue_id"]) for fix in repair_plan}
    # The verified OSV candidate is already a concrete repair plan. Keep it
    # even when a mixed-language model planning batch omits the dependency.
    for issue in investigated_issues:
        finding = issue.get("original_finding", {})
        if ("id" in issue and str(issue["id"]) not in planned and
                finding.get("ecosystem") in {"npm", "PyPI"} and finding.get("recommended_version")):
            repair_plan.append({"issue_id": issue["id"], "issue_summary": issue.get("description", "Vulnerable dependency"),
                                "proposed_action": f"Update {finding['package']} to verified compatible release {finding['recommended_version']}; synchronize lockfiles and validate.",
                                "risk_level": "low-risk", "reasoning": "Registry and OSV evidence establish a candidate, not a compatibility guarantee."})
    from tools.finding_identity import _finding_identity
    for issue in investigated_issues:
        finding = issue.get("original_finding", {})
        identity = _finding_identity(finding)
        if ("id" in issue and str(issue["id"]) not in planned and identity
                and identity[0] in {"dynamic-eval", "shell-execution", "redos"}):
            repair_plan.append({"issue_id": issue["id"], "issue_summary": issue.get("description", "Unsafe execution"),
                                "proposed_action": ("Eliminate nested regex quantifiers while preserving matching behavior and capture semantics." if identity[0] == "redos" else "Replace unsafe dynamic execution with a constrained implementation using the existing API and tests."),
                                "risk_level": "low-risk", "reasoning": "Concrete scanner evidence requires repair or review."})
            planned.add(str(issue["id"]))
        if "id" in issue and str(issue["id"]) not in planned and (finding.get("tool") in BASELINE_TOOLS or finding.get("test_evidence")):
            repair_plan.append({"issue_id": issue["id"], "issue_summary": issue.get("description", "Existing test failure"),
                                "proposed_action": "Repair the identified implementation symbol to satisfy its existing test contract without modifying tests.",
                                "risk_level": "low-risk", "reasoning": "An existing test failed and directly calls this implementation."})
        if "id" in issue and issue.get("original_finding", {}).get("rule") == "B113" and str(issue.get("id")) not in planned:
            repair_plan.insert(0, {"issue_id": issue["id"], "issue_summary": "HTTP request has no finite timeout",
                                   "proposed_action": "Add a finite request timeout while preserving other request arguments.",
                                   "risk_level": "low-risk", "reasoning": "Bounded request waiting; no credential or schema change."})

    HIGH_RISK_KEYWORDS = [
        "jwt",
        "token",
        "auth",
        "password",
        "secret",
        "crypto",
        "encrypt",
        "schema",
        "migration",
        "database",
        "drop table",
        "alter table",
        "permission",
        "access control",
        "role",
        "can_edit",
        "can_delete",
    ]

    def classify_risk(fix: dict) -> str:
        description = (
            str(fix.get("issue_summary", ""))
            + str(fix.get("reasoning", ""))
            + str(fix.get("proposed_action", ""))
            + str(issues_by_id.get(str(fix.get("issue_id")), {}).get("description", ""))
            + str(issues_by_id.get(str(fix.get("issue_id")), {}).get("issue", ""))
            + str(issues_by_id.get(str(fix.get("issue_id")), {}).get("original_finding", {}).get("test_evidence", {}).get("tests", []))
        ).lower()
        for kw in HIGH_RISK_KEYWORDS:
            if kw in description:
                return "high-risk"
        return "low-risk"

    import hashlib
    unique = {}
    for fix in repair_plan:
        issue_id = str(fix["issue_id"])
        if issue_id in unique or not isinstance(fix.get("proposed_action"), str) or not fix["proposed_action"].strip():
            continue
        risk_level = "high-risk" if fix.get("risk_level") == "high-risk" else classify_risk(fix)
        # Never trust model-supplied approval status or identities.
        canonical = {"issue_id": fix["issue_id"], "issue_summary": fix.get("issue_summary", ""),
                     "proposed_action": fix["proposed_action"], "reasoning": fix.get("reasoning", ""),
                     "risk_level": risk_level, "status": "pending"}
        # Show the actual restrictive candidate before the reviewer approves it;
        # the model cannot choose roles that are absent from the mapped evidence.
        original = issues_by_id.get(issue_id, {}).get("original_finding") or {}
        if original.get("file", "").endswith(".py") and original.get("test_evidence"):
            from tools.role_policy import role_policy_candidate
            from tools.safe_repo import safe_read_text
            try:
                source = safe_read_text(state.get("repo_local_path", ""), original["file"], max_bytes=256000)
                recognized, _, roles = role_policy_candidate(source, original)
                if recognized:
                    canonical["risk_level"] = "high-risk"
                    canonical["role_policy_roles"] = roles
                    canonical["proposed_action"] = (
                        "Restrict access to the roles explicitly permitted by existing tests: "
                        + json.dumps(roles) + ". Deny all other roles. Confirm this restrictive policy before approving."
                        if roles else "Role policy is ambiguous; manual review is required before changing authorization."
                    )
                    canonical["reasoning"] = "Positive and negative assertions constrain the candidate; tests do not establish the complete policy."
            except (OSError, ValueError, TypeError):
                pass
        canonical["fix_id"] = hashlib.sha256(issue_id.encode()).hexdigest()[:16]
        unique[issue_id] = canonical
    repair_plan = list(unique.values())
    unplanned = [issue["id"] for issue in investigated_issues if "id" in issue and str(issue["id"]) not in unique]

    # Check if any fix is high-risk to pause pipeline
    awaiting_approval = any(item.get("risk_level") == "high-risk" for item in repair_plan)
    task_id = state.get("task_id", "")

    if awaiting_approval and task_id:
        # The state persistence and waiting_for_approval event is now handled atomically by worker.py
        # We just need to return the state telling the worker to wait.
        return {
            "repair_plan": repair_plan,
            "awaiting_approval": True,
            "approval_decision": None,
            "unplanned_issue_ids": unplanned
        }

    result = {"repair_plan": repair_plan, "awaiting_approval": False, "unplanned_issue_ids": unplanned}

    if not repair_plan and investigated_issues:
        result["pr_error"] = (
            "No actionable repair plan was produced; the findings require manual review."
        )

    return result
