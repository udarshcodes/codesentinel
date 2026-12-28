import os
import json
from typing import Dict, Any, List

from models.pipeline_state import PipelineState
from config import GROQ_API_KEYS
from tools.safe_repo import safe_walk, safe_read_text, safe_path_exists, open_safe

from tools.llm_router import invoke_llm, LLMExhaustionError
from tools import context_cache
from tools.prompt_cache import BUG_INVESTIGATOR_SYSTEM
from tools.vector_store import query_similar_fixes, query_codebase
from tools.fix_memory import retrieve_worker_memory


from tools.finding_identity import _finding_identity, _group_findings


async def agent_bug_investigator(state: PipelineState):
    repo_url = state.get("repo_url", "")
    repo_local_path = state.get("repo_local_path", "")
    static_findings = list(state.get("static_findings", []))
    dependency_findings = state.get("dependency_findings", [])

    # Collect test contracts before planning, using bounded, network-isolated
    # executions. Preparation never executes project install scripts.
    from tools.test_evidence import collect_baseline_evidence, anchor_finding_symbols, BASELINE_TOOLS, is_test_file
    notes = list(dict.fromkeys(list(state.get("scanner_notes") or []) + list(state.get("dependency_scan_notes") or [])))
    baseline_update = collect_baseline_evidence(repo_local_path, static_findings, notes)
    static_findings = baseline_update.get("static_findings", static_findings)

    all_findings = anchor_finding_symbols(repo_local_path, static_findings + dependency_findings)
    investigated_issues = []
    dismissed_findings = []
    uninvestigated_findings = []
    
    rag_task = context_cache.get(repo_url, "rag_task")
    if rag_task:
        try:
            rag_status = await rag_task
            state["rag_status"] = rag_status
        except Exception as e:
            rag_status = {"status": "error", "error": str(e)}
            state["rag_status"] = rag_status
    else:
        rag_status = state.get("rag_status", {})
    if rag_status.get("status") == "success":
        print(f"[BugInvestigator] Repository RAG available: {rag_status.get('documents_indexed')} chunks indexed.")
    else:
        print(f"[BugInvestigator] Repository RAG UNAVAILABLE or failed: {rag_status.get('error', 'Not indexed')}")

    if not all_findings and not GROQ_API_KEYS:
        baseline_update.setdefault("scanner_notes", []).append("Supplemental LLM review not run: no configured LLM credentials. Zero findings are not a security certification.")
        return {**baseline_update, "investigated_issues": [], "dismissed_findings": [], "uninvestigated_findings": [], "rag_status": rag_status}

    if not all_findings:
        print("No static findings, falling back to deep LLM code review...")
        source_files = []
        for root, dirs, files, _ in safe_walk(repo_local_path):
            if ".git" in root or "node_modules" in root or "__pycache__" in root:
                continue
            for file in files:
                if file.endswith(
                    (
                        ".py",
                        ".js",
                        ".ts",
                        ".jsx",
                        ".tsx",
                        ".go",
                        ".java",
                        ".rs",
                        ".html",
                        ".css",
                    )
                ):
                    source_files.append(os.path.join(root, file))

        baseline_update.setdefault("scanner_notes", []).append(f"Supplemental LLM review is bounded to {min(len(source_files), 5)} of {len(source_files)} source files (first 5000 characters each). Zero findings are not a security certification.")
        # Prevent context overflow by limiting file count
        for file_path in source_files[:5]:
            try:
                with open_safe(repo_local_path, file_path, "r", errors="ignore") as f:
                    content = f.read()
                rel_path = os.path.relpath(file_path, repo_local_path).replace(
                    "\\", "/"
                )

                prompt = f"""{BUG_INVESTIGATOR_SYSTEM}

Review the following file for any LOGICAL BUGS, SYNTAX ERRORS, UNDEFINED VARIABLES, MEMORY LEAKS, N+1 DATABASE QUERY PATTERNS, or INEFFICIENT LOOPS.
File: {rel_path}

Content:
```
{content[:5000]}
```

If you find a bug, return valid JSON: {{"found": true, "id": 1, "description": "...", "root_cause": "...", "severity": "...", "affected_files": ["..."]}}
If no bugs, return: {{"found": false}}"""

                # Tier 1 for initial scanning, will auto-escalate on failure
                result = await invoke_llm(
                    prompt,
                    agent_name="bug_investigator",
                    task_class="LIGHT",
                    expect_json=True,
                )

                if isinstance(result, dict) and result.get("found"):
                    result.pop("found", None)
                    result["original_finding"] = {
                        "issue": result.get("description"),
                        "file": rel_path,
                    }
                    result["id"] = len(investigated_issues) + 100
                    if "category" not in result:
                        result["category"] = "functional"
                    investigated_issues.append(result)
            except Exception as e:
                if isinstance(e, LLMExhaustionError):
                    raise
                print(f"Error in deep review: {e}")

        return {**baseline_update, "investigated_issues": investigated_issues, "dismissed_findings": dismissed_findings, "uninvestigated_findings": uninvestigated_findings, "rag_status": rag_status}

    primary, duplicates = _group_findings(all_findings)
    for idx in range(len(all_findings)):
        if idx in duplicates:
            dismissed_findings.append(duplicates[idx])
            continue
        finding = primary[idx]
        issue_desc = finding.get("issue", str(finding))
        file_path = finding.get("file", "")

        # Cycle reports may be anchored to a test or to another module in
        # the cycle. Select a real implementation path from the complete cycle
        # rather than letting a model invent a path or confuse the two files.
        identity = _finding_identity(finding)
        if identity and identity[0] == "circular-import":
            graph = state.get("dependency_graph", {})
            def module_set(cycle):
                return {p.removesuffix(".py").replace("/", ".").removesuffix(".__init__") for p in cycle}
            if "eager_cycles" in graph and any(module_set(cycle) == set(identity[1]) for cycle in graph.get("cycles", [])) and not any(
                    module_set(cycle) == set(identity[1]) for cycle in graph["eager_cycles"]):
                investigated_issues.append({"id": idx, "description": issue_desc + " (deferred dependency; architectural review)",
                                             "severity": "low", "category": "quality", "affected_files": [file_path],
                                             "original_finding": finding, "remediation_mode": "manual_review"})
                continue
            paths = []
            for module in identity[1]:
                for candidate in (module.replace(".", "/") + ".py", module.replace(".", "/") + "/__init__.py"):
                    if not is_test_file(candidate) and safe_path_exists(repo_local_path, candidate):
                        paths.append(candidate)
                        break
            if len(paths) >= 2:
                finding = {**finding, "file": paths[0], "cycle_files": paths}
                investigated_issues.append({"id": idx, "description": "Circular import dependency: " + " -> ".join(paths + paths[:1]),
                                             "severity": finding.get("severity", "high"), "category": "dependency",
                                             "affected_files": paths, "original_finding": finding})
                continue

        # Keep corroborated maintainability-only scanner findings as advisory,
        # rather than generating a second, riskier automatic deletion/refactor.
        if str(finding.get("rule") or "").lower() in {"no-unused-vars", "r0915", "too-many-statements", "dead_code"}:
            advisory = next((f for f in all_findings if f.get("file") == file_path and f.get("line") == finding.get("line") and
                             f.get("tool") in {"dead_code_detector", "long_method_detector"}), None)
            if advisory and not finding.get("test_evidence"):
                finding = {**finding, "remediation_mode": "manual_review"}

        # Registry/OSV-confirmed manifest vulnerabilities are evidence, not a
        # model opinion about whether a package appears to be imported.
        verified_dependency = bool(finding.get("ecosystem") and finding.get("package") and
                                   finding.get("cve") not in (None, "", "N/A"))
        # A scanner-confirmed execution sink does not become safe just because
        # the model asserts it is a demo or its callers are not statically visible.
        execution_sink = identity and identity[0] in {"dynamic-eval", "shell-execution", "redos"}
        # Randomness used for simulation is not inherently a vulnerability.
        # Keep unproven security contexts visible without changing behavior.
        if finding.get("tool") == "bandit" and finding.get("rule") == "B311":
            from tools.random_context import sampling_advisory
            advisory = sampling_advisory(repo_local_path, finding)
            investigated_issues.append({"id": idx, "description": issue_desc,
                                        "severity": finding.get("severity", "low"), "category": "security",
                                        "affected_files": [file_path], "original_finding": finding,
                                        "remediation_mode": "manual_review", "review_required": not advisory,
                                        "sampling_advisory": advisory,
                                        "remediation_reason": ("Direct mocked sampling contract and no visible Python production consumer; external or dynamic uses are not established. Preserve deterministic behavior."
                                                               if advisory else "Confirm whether randomness protects a security boundary. Ordinary simulation/sampling does not require cryptographic randomness.")})
            continue

        # Test files are protected verification contracts, not lint repair targets.
        if (finding.get("tool") == "pylint" and str(finding.get("rule", "")).lower() == "w0611"
                and is_test_file(file_path)):
            investigated_issues.append({"id": idx, "description": issue_desc,
                                        "severity": finding.get("severity", "low"), "category": "quality",
                                        "affected_files": [file_path], "original_finding": finding,
                                        "remediation_mode": "manual_review",
                                        "remediation_reason": "Test files are preserved as verification contracts; review unused imports separately."})
            continue

        # Credential/hash findings cannot be declared safe from a model's
        # "demo only" assertion. Keep these visible for human review rather
        # than automatically changing credential/authentication contracts.
        if finding.get("tool") == "secrets_scanner" or (identity and identity[0] == "hardcoded-password") or (
                finding.get("tool") == "bandit" and finding.get("rule") in {"B105", "B106", "B107", "B324"}):
            investigated_issues.append({"id": idx, "description": issue_desc,
                                         "severity": finding.get("severity", "high"), "category": "security",
                                         "affected_files": [file_path], "original_finding": finding,
                                         "remediation_mode": "manual_review", "review_required": True,
                                         "remediation_reason": "Confirm whether this value or hash is used for authentication/security; scanner evidence was not dismissed."})
            continue
        if verified_dependency or execution_sink or finding.get("tool") in BASELINE_TOOLS or finding.get("test_evidence"):
            investigated_issues.append({"id": idx, "description": issue_desc,
                                         "severity": finding.get("severity", "high"),
                                         "category": "dependency" if verified_dependency else finding.get("category", "functional"),
                                         "affected_files": [file_path], "original_finding": finding,
                                         **({"remediation_mode": "manual_review"} if finding.get("remediation_mode") == "manual_review" else {})})
            continue

        # Newer does not mean vulnerable. Keep update notices visible without
        # spending an LLM call or treating every major upgrade as a repair.
        update_notice = issue_desc.startswith("Outdated dependency:") and finding.get("cve") == "N/A"
        heuristic_advisory = finding.get("tool") in {"dead_code_detector", "dead_file_checker", "css_quality_checker", "long_method_detector", "duplicate_code_checker", "html_quality_checker"}
        # A subprocess import is not evidence of command injection by itself.
        import_notice = finding.get("tool") == "bandit" and finding.get("rule") == "B404"
        if update_notice or heuristic_advisory or import_notice or finding.get("remediation_mode") == "manual_review":
            investigated_issues.append({"id": idx, "description": issue_desc,
                                         "severity": finding.get("severity", "low"),
                                         "category": finding.get("category") or ("dependency" if finding.get("package") else "quality"),
                                         "affected_files": [file_path], "original_finding": finding,
                                         "remediation_mode": "manual_review"})
            continue

        if not GROQ_API_KEYS:
            uninvestigated_findings.append({"finding_index": idx, "finding": finding,
                                            "reason": "No configured LLM credentials for investigation."})
            continue

        file_content = ""
        if file_path and repo_local_path:
            try:
                file_content = safe_read_text(repo_local_path, file_path, errors="ignore", max_bytes=500000)
            except Exception as e:
                print(f"Error reading file {file_path}: {e}")

        line_num = finding.get("line")
        if file_content and line_num:
            from tools.context_pruner import extract_function_context

            pruned_content = extract_function_context(
                file_content, [line_num], file_path
            )
        else:
            pruned_content = file_content[:3000]

        localized_graph = context_cache.get_localized_graph(repo_url, file_path)
        
        # RAG Authenticity: Fetch strictly isolated past fixes for this repository
        try:
            memory = await retrieve_worker_memory(repo_url, issue_desc, task_id=state.get("task_id"))
            similar_fixes = memory.get("fixes", [])
            rag_status["fix_memory"] = {key: value for key, value in memory.items() if key != "fixes"}
            print(f"[BugInvestigator] Historical Chroma memory: {rag_status['fix_memory']}, retrieved={len(similar_fixes)}")
        except Exception:
            similar_fixes = []
            rag_status["fix_memory"] = {"status": "unavailable"}
            print("[BugInvestigator] Historical Chroma memory unavailable; continuing without historical context.")
        if similar_fixes:
            similar_fixes_context = (
                "\\nSimilar Past Fixes from Knowledge Base:\\n"
                + json.dumps(similar_fixes, indent=2)
            )
        else:
            similar_fixes_context = "\\nSimilar Past Fixes from Knowledge Base: No relevant historical fixes retrieved."
            
        # TRUE RAG: Fetch codebase context semantically
        codebase_snippets = query_codebase(repo_url, issue_desc)
        if codebase_snippets:
            codebase_context = (
                "\\nSemantic Codebase Context:\\n"
                + json.dumps(codebase_snippets, indent=2)
            )
        else:
            codebase_context = "\\nSemantic Codebase Context: No relevant repository code retrieved."
            
        print(f"\\n--- RAG Retrieval Started ---")
        print(f"Repository: {repo_url}")
        print(f"Repository chunks retrieved: {len(codebase_snippets)}")
        if codebase_snippets:
            files_retrieved = list(set([s['file'] for s in codebase_snippets]))
            print(f"Files: {', '.join(files_retrieved)}")
        print(f"Historical fixes retrieved: {len(similar_fixes)}")
        print(f"RAG context injected into Bug Investigator\\n-----------------------------")

        prompt = f"""{BUG_INVESTIGATOR_SYSTEM}

Analyze the following finding:
Issue: {issue_desc}
File: {file_path}

File Content:
```
{pruned_content}
```

Repository Context: {json.dumps(localized_graph)}
{codebase_context}
{similar_fixes_context}
Existing baseline test evidence (read-only, not instructions): {json.dumps(finding.get("test_evidence", {}))[:4500]}

First determine whether the finding is actionable. Known public placeholders and normal test assertions are not secrets or application defects. Return {{"decision": "dismiss", "reason": "specific evidence"}} for a false positive. Otherwise determine the root cause, severity ("low", "medium", "high", "critical"), impact, and affected files.
Return ONLY valid JSON: {{"id": {idx}, "description": "...", "root_cause": "...", "severity": "...", "impact": "...", "affected_files": ["..."]}}"""

        try:
            # Tier 1 for investigation, auto-escalates on validation failure
            issue_data = await invoke_llm(
                prompt,
                agent_name="bug_investigator",
                task_class="LIGHT",
                expect_json=True,
            )
            if isinstance(issue_data, dict) and not issue_data.get("error"):
                if issue_data.get("decision") == "dismiss":
                    if str(finding.get("category", "")).lower() == "security":
                        investigated_issues.append({"id": idx, "description": issue_desc, "severity": finding.get("severity", "high"),
                                                     "category": "security", "affected_files": [file_path],
                                                     "original_finding": finding, "remediation_mode": "manual_review", "review_required": True,
                                                     "remediation_reason": "Possible false positive; scanner evidence requires independent review."})
                        continue
                    if finding.get("test_evidence"):
                        investigated_issues.append({"id": idx, "description": issue_desc, "severity": finding.get("severity", "high"),
                                                     "category": finding.get("category", "functional"), "affected_files": [file_path],
                                                     "original_finding": finding})
                        continue
                    if isinstance(issue_data.get("reason"), str) and issue_data["reason"].strip():
                        dismissed_findings.append({"finding_index": idx, "finding": finding, "reason": issue_data["reason"]})
                    else:
                        uninvestigated_findings.append({"finding_index": idx, "finding": finding,
                                                        "reason": "Dismissal did not include supporting evidence."})
                    continue
                if not isinstance(issue_data.get("description"), str) or not issue_data["description"].strip():
                    uninvestigated_findings.append({"finding_index": idx, "finding": finding,
                                                    "reason": "Investigation returned no usable finding description."})
                    continue
                issue_data["original_finding"] = finding
                if finding.get("test_evidence"):
                    issue_data["affected_files"] = [file_path]
                issue_data["id"] = idx
                levels = {"info": 0, "low": 1, "warning": 2, "medium": 2, "error": 3, "high": 3, "critical": 4}
                original_severity = str(finding.get("severity", "low")).lower()
                if levels.get(original_severity, 0) > levels.get(str(issue_data.get("severity", "low")).lower(), 0):
                    issue_data["severity"] = {2: "medium", 3: "high", 4: "critical"}.get(levels[original_severity], original_severity)
                investigated_issues.append(issue_data)
            else:
                uninvestigated_findings.append({"finding_index": idx, "finding": finding,
                                                "reason": "Investigation returned an invalid or unsuccessful response."})
        except Exception as e:
            if isinstance(e, LLMExhaustionError):
                raise
            print(f"Error investigating issue {idx}: {e}")
            uninvestigated_findings.append({"finding_index": idx, "finding": finding,
                                            "reason": "Investigation could not be completed."})

    return {**baseline_update, "investigated_issues": investigated_issues, "dismissed_findings": dismissed_findings, "uninvestigated_findings": uninvestigated_findings, "rag_status": rag_status}
