from typing_extensions import TypedDict, NotRequired


class PipelineState(TypedDict, total=False):
    repo_url: str
    commit_sha: NotRequired[str]
    repo_local_path: NotRequired[str]
    knowledge_graph: dict
    dependency_findings: list
    static_findings: list
    scanners_failed: NotRequired[bool]
    dependency_scan_notes: NotRequired[list[str]]
    scanner_notes: NotRequired[list]
    baseline_test_status: NotRequired[str]
    baseline_test_suites: NotRequired[list]
    investigated_issues: list
    dismissed_findings: NotRequired[list]
    uninvestigated_findings: NotRequired[list]
    rag_confidence_score: NotRequired[float]
    repair_plan: list
    unplanned_issue_ids: NotRequired[list]
    patches: list
    code_generation_deferred: NotRequired[bool]
    manifest_originals: NotRequired[dict]
    dependency_blocked_files: NotRequired[list]
    material_files: NotRequired[list]
    validation_results: list
    security_verified: bool
    pr_url: NotRequired[str]
    retry_count: int
    security_retry_count: NotRequired[int]
    security_retryable: NotRequired[bool]
    security_retry_issue_ids: NotRequired[list]
    scan_cleared_issue_ids: NotRequired[list]
    deferred_cycle_issue_ids: NotRequired[list]
    last_completed_node: NotRequired[str]
    approval_cycle_id: NotRequired[str]
    
    # State tracking
    status: NotRequired[str]
    current_stage: NotRequired[str]
    current_agent: NotRequired[str]
    last_error: NotRequired[str]
    
    # Validation & PR states
    validation_state: NotRequired[str]
    security_state: NotRequired[str]
    pr_state: NotRequired[str]
    pr_retry_safe: NotRequired[bool]
    pr_retry_requested: NotRequired[bool]
    pr_publication_started: NotRequired[bool]
    pr_publication_id: NotRequired[str | None]
    pr_retry_in_progress: NotRequired[bool]
    publication_checkpoint_required: NotRequired[bool]
    
    # Approval fields
    awaiting_approval: bool
    approval_state: NotRequired[str]
    approval_decision: NotRequired[str]
    approval_payload: NotRequired[dict]
    current_fix: NotRequired[dict]
    resolved_approvals: NotRequired[list]
    
    # LLM Pause fields
    llm_waiting_state: NotRequired[bool]
    next_retry: NotRequired[str]
    last_llm_model: NotRequired[str]
    last_llm_error: NotRequired[str]
    last_llm_exhaustion_at: NotRequired[str]
    
    confidence_score: float
    security_verification_pending: NotRequired[bool]
    security_retry_context: NotRequired[list]
    security_infrastructure_error: NotRequired[bool]
    scanner_failures: NotRequired[list]
    unresolvable_fixes: NotRequired[list]
    pr_error: NotRequired[str]
    task_id: NotRequired[str]
    touched_symbols: NotRequired[dict]
    dependency_graph: NotRequired[dict]
    rag_status: NotRequired[dict]
    llm_telemetry: NotRequired[dict]
    worker_cache_metrics: NotRequired[dict]
