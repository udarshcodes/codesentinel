from langgraph.graph import StateGraph, END
from models.pipeline_state import PipelineState

from agents.repo_mapper import agent_repo_mapper
from agents.dependency_analyzer import agent_dependency_analyzer
from agents.static_analysis import agent_static_analysis
from agents.bug_investigator import agent_bug_investigator
from agents.repair_planner import agent_repair_planner
from agents.code_generator import agent_code_generator
from agents.validator import agent_validator
from agents.security_verifier import agent_security_verifier
from agents.pr_author import agent_pr_author


class OrchestratorAgent:
    @staticmethod
    def route_after_validator(state: PipelineState) -> str:
        """Decide whether to retry code generation or proceed to security verification."""
        if state.get("approval_decision") == "rejected":
            print("[Orchestrator] Repair plan was REJECTED — proceeding to PR author.")
            return "pr_author"

        validation_results = state.get("validation_results", [])
        retry_count = state.get("retry_count", 0)
        patches = state.get("patches", [])

        if state.get("dependency_blocked_files") and not any(p.get("applied") for p in patches):
            return "pr_author"

        if not validation_results:
            print(
                "[Orchestrator] No validation evidence — finishing without a verification claim."
            )
            return "pr_author"

        latest = validation_results[-1]

        if (
            latest.get("passed")
            and not latest.get("build_failed")
            and not latest.get("suite_failed")
        ):
            print(
                "[Orchestrator] Validation PASSED — proceeding to security verification."
            )
            return "security_verifier"

        if latest.get("infrastructure_error"):
            print("[Orchestrator] Validation infrastructure is unavailable; do not ask the LLM to repair application code.")
            return "pr_author"

        if (latest.get("workspace_validated") is True
                and not latest.get("build_failed") and not latest.get("suite_failed")
                and any(p.get("applied") and not p.get("excluded_from_validation") for p in patches)
                and (latest.get("unresolvable") or retry_count >= 3 or latest.get("retryable_failures") is False)):
            print("[Orchestrator] Applied workspace passed; incomplete repairs remain. Running security verification before draft review.")
            return "security_verifier"

        if latest.get("retryable_failures") is False:
            print("[Orchestrator] Failed tests have no attributable repair target; finishing for manual review.")
            return "pr_author"

        if latest.get("unresolvable") or retry_count >= 3:
            print(
                f"[Orchestrator] Validation FAILED after {retry_count} retries — "
                f"marking as unresolvable and finishing for review."
            )
            return "pr_author"

        applied_patches = [p for p in patches if p.get("applied")]
        if not applied_patches:
            print(
                "[Orchestrator] No patches were successfully applied — skipping retry, "
                "finishing for review."
            )
            return "pr_author"

        files_passed = latest.get("files_passed", 0)
        files_validated = latest.get("files_validated", 1)
        pass_ratio = files_passed / max(files_validated, 1)

        print(
            f"[Orchestrator] Validation FAILED (pass ratio: {pass_ratio:.0%}, "
            f"retry {retry_count}/3) — routing back to code_generator for retry."
        )
        return "code_generator"

    @staticmethod
    def route_after_security(state: PipelineState) -> str:
        """Decide whether to retry after security verification failure or proceed to PR."""
        if state.get("approval_decision") == "rejected":
            print("[Orchestrator] Repair plan was REJECTED — proceeding to PR author.")
            return "pr_author"

        security_verified = state.get("security_verified")
        security_retry_count = state.get("security_retry_count", 0)
        security_retry_context = state.get("security_retry_context", [])

        if security_verified:
            print(
                "[Orchestrator] Security verification PASSED — proceeding to PR author."
            )
            return "pr_author"

        if state.get("security_infrastructure_error"):
            print("[Orchestrator] Security scan coverage incomplete; finish with review rather than retry application-code generation.")
            return "pr_author"

        if state.get("security_retryable") is False:
            return "pr_author"

        if security_retry_count >= 3:
            remaining_vulns = len(security_retry_context)
            print(
                f"[Orchestrator] Security verification FAILED after {security_retry_count} retries "
                f"({remaining_vulns} vulnerabilities remain) — proceeding to PR author anyway."
            )
            return "pr_author"

        remaining_vulns = len(security_retry_context)
        print(
            f"[Orchestrator] Security verification FAILED ({remaining_vulns} vulnerabilities "
            f"still present, retry {security_retry_count}/3) — routing back to code_generator."
        )
        return "code_generator"


orchestrator = OrchestratorAgent()

workflow = StateGraph(PipelineState)

workflow.add_node("repo_mapper", agent_repo_mapper)
workflow.add_node("dependency_analyzer", agent_dependency_analyzer)
workflow.add_node("static_analysis", agent_static_analysis)
workflow.add_node("bug_investigator", agent_bug_investigator)
workflow.add_node("repair_planner", agent_repair_planner)
workflow.add_node("code_generator", agent_code_generator)
workflow.add_node("validator", agent_validator)
workflow.add_node("security_verifier", agent_security_verifier)
workflow.add_node("pr_author", agent_pr_author)

def get_entry_node(state: PipelineState) -> str:
    """Determine the correct starting node for a newly spun-up worker."""
    if state.get("pr_publication_started") is True:
        raise RuntimeError("Interrupted publication requires remote review; automatic replay blocked.")
    last_node = state.get("last_completed_node")
    if not last_node:
        return "repo_mapper"
    
    # After approving a second or later fix the preceding code-generator
    # checkpoint still exists. Resume generation for the newly approved repair,
    # rather than silently jumping to validation without attempting it.
    if last_node == "code_generator":
        if state.get("code_generation_deferred") or any(
            f.get("risk_level") == "high-risk" and f.get("status") == "pending"
            for f in state.get("repair_plan", [])
        ):
            return "code_generator"
        attempted = {str(p.get("patch_id")) for p in state.get("patches", []) if isinstance(p, dict)}
        if any(f.get("risk_level") == "high-risk" and f.get("status") == "approved"
               and str(f.get("issue_id")) not in attempted for f in state.get("repair_plan", [])):
            return "code_generator"

    # Map the next logical step according to the workflow graph
    next_node_map = {
        "repo_mapper": "dependency_analyzer",
        "dependency_analyzer": "static_analysis",
        "static_analysis": "bug_investigator",
        "bug_investigator": "repair_planner",
        "repair_planner": "code_generator",
        "code_generator": "validator",
    }
    
    if last_node in next_node_map:
        return next_node_map[last_node]
        
    # For conditional edges, re-evaluate the router logic using current state
    if last_node == "validator":
        return orchestrator.route_after_validator(state)
    if last_node == "security_verifier":
        return orchestrator.route_after_security(state)
    if last_node == "pr_author":
        if state.get("pr_retry_requested") is True and not state.get("pr_url"):
            return "pr_author"
        # Cannot resume if already finished
        raise RuntimeError("Cannot resume a pipeline that finished pr_author.")
        
    return "repo_mapper"

# Set edges
workflow.set_conditional_entry_point(
    get_entry_node,
    {
        "repo_mapper": "repo_mapper",
        "dependency_analyzer": "dependency_analyzer",
        "static_analysis": "static_analysis",
        "bug_investigator": "bug_investigator",
        "repair_planner": "repair_planner",
        "code_generator": "code_generator",
        "validator": "validator",
        "security_verifier": "security_verifier",
        "pr_author": "pr_author",
    }
)

workflow.add_edge("repo_mapper", "dependency_analyzer")
workflow.add_edge("dependency_analyzer", "static_analysis")
workflow.add_edge("static_analysis", "bug_investigator")
workflow.add_edge("bug_investigator", "repair_planner")
workflow.add_edge("repair_planner", "code_generator")
workflow.add_edge("code_generator", "validator")

workflow.add_conditional_edges(
    "validator",
    orchestrator.route_after_validator,
    {
        "security_verifier": "security_verifier",
        "code_generator": "code_generator",
        "pr_author": "pr_author",
    },
)

workflow.add_conditional_edges(
    "security_verifier",
    orchestrator.route_after_security,
    {"pr_author": "pr_author", "code_generator": "code_generator"},
)

workflow.add_edge("pr_author", END)

app = workflow.compile()
