import { useState } from 'react'
import ConfidenceScore from './ConfidenceScore'
import { hasManualSecurityReview, requiresManualReview, postRepairReviewIds } from '../../utils/findingStatus'
import { isNoRepairOutcome, isApprovalDeniedOutcome } from '../../utils/pipelineProgress'
import { credentialStore } from '../../services/credentialStore'
import { CheckCircle2, XCircle, GitPullRequest, AlertTriangle, ShieldCheck, Beaker, RefreshCw } from 'lucide-react'

export default function PRSummary({ state }) {
  const [isRetrying, setIsRetrying] = useState(false);
  const [retryError, setRetryError] = useState('');
  if (!state) return null;
  const { status, pr_url, pr_error, pipeline_error, confidence_score = state.confidence, task_id } = state;

  if (!pr_url && !['FAILED', 'COMPLETED', 'NEEDS_REVIEW'].includes(status)) {
    return null;
  }

  const totalFindings = (state.dependency_findings?.length || 0) + (state.static_findings?.length || 0);
  const remediationCandidates = state.investigated_issues?.length || 0;
  const classified = state.dismissed_findings || [];
  const duplicates = classified.filter(entry => entry.duplicate_of != null);
  const dismissed = classified.filter(entry => entry.duplicate_of == null);
  const unplanned = state.unplanned_issue_ids || [];
  const uninvestigated = state.uninvestigated_findings || [];
  const unaccounted = Math.max(0, totalFindings - remediationCandidates - classified.length - uninvestigated.length);
  const patchesGenerated = state.patches?.length || 0;
  const patchesApplied = state.patches?.filter(p => p.applied)?.length || 0;
  const patchesRejected = state.patches?.filter(p => p.applied === false)?.length || 0;
  
  const modifiedFiles = Array.isArray(state.material_files) ? state.material_files.length : new Set(
    (state.patches || []).filter(p => p.applied && p.file).map(p => p.file)
  ).size;

  const requiresNewAnalysis = /Patch re-application failed|Persisted patch is missing|Secure patch_text is missing|require synchronized lockfiles/i.test(pr_error || "");
  const validationResults = state.validation_results || [];
  const validationRan = validationResults.length > 0;
  const allTestsPassed = validationRan && validationResults.at(-1).passed === true && validationResults.at(-1).tests_executed !== false;
  
  const manualBlockers = (state.investigated_issues || []).filter(requiresManualReview);
  const advisories = (state.investigated_issues || []).filter(issue => issue.remediation_mode === 'manual_review' && !requiresManualReview(issue));
  const {deferred, fallback} = postRepairReviewIds(state);
  const manualSecurity = hasManualSecurityReview(state);
  const securityVerified = state.security_verified === true && !manualSecurity;
  const needsReview = status === 'NEEDS_REVIEW' || !allTestsPassed || !securityVerified || state.scanners_failed === true || uninvestigated.length > 0 || unaccounted > 0 || unplanned.length > 0 || manualBlockers.length > 0 || deferred.size > 0 || fallback.size > 0;
  const noAutomaticChanges = isNoRepairOutcome(state);
  const noPublishableChanges = !pr_url && /^No valid code changes/i.test(pr_error || '');
  const approvalDenied = isApprovalDeniedOutcome(state);
  const publicationNotNeeded = noAutomaticChanges || noPublishableChanges || approvalDenied;

  let title = "Analysis Complete";
  let description = "CodeSentinel has finished the analysis and remediation pipeline.";
  let isError = false;
  let isWarning = false;
  let Icon = CheckCircle2;

  if (status === 'FAILED') {
    title = "Analysis Failed";
    description = pipeline_error || "The pipeline encountered a fatal error and halted.";
    isError = true;
    Icon = XCircle;
  } else if (approvalDenied) {
    title = "Approval Denied — Remediation Stopped";
    description = "The requested approval was denied. No further patches or pull request publication will be attempted automatically. Earlier evidence, if any, is retained for review.";
    isWarning = true;
    Icon = AlertTriangle;
  } else if (noAutomaticChanges) {
    title = "Analysis complete — no automatic changes";
    description = pr_error;
    isWarning = true;
    Icon = AlertTriangle;
  } else if (noPublishableChanges) {
    title = "No publishable changes";
    description = pr_error;
    isWarning = true;
    Icon = AlertTriangle;
  } else if (pr_error) {
    title = "Pull Request Generation Failed";
    description = "Proposed changes could not be published. Review the validation results and publication error below.";
    isError = true;
    Icon = XCircle;
  } else if (status === 'NEEDS_REVIEW' || needsReview) {
    title = "Completed with Review Required";
    description = "The pipeline finished, but unresolved findings or unverified changes require manual review.";
    isWarning = true;
    Icon = AlertTriangle;
  }

  const bgColorClass = isError ? 'bg-[#EF4444]/10' : (isWarning ? 'bg-[#F59E0B]/10' : 'bg-[#22C55E]/10');
  const iconColorClass = isError ? 'text-status-error' : (isWarning ? 'text-status-warning' : 'text-status-success');
  const borderClass = isError ? 'border-[#EF4444]/30' : (isWarning ? 'border-[#F59E0B]/30' : 'border-[#22C55E]/30');

  const validationStatus = validationResults.at(-1)?.infrastructure_error ? "Environment Unavailable" : validationRan ? (allTestsPassed ? "Verified" : validationResults.at(-1)?.workspace_validated && validationResults.at(-1)?.tests_executed ? "Applied changes passed; repairs incomplete" : "Review Required") : "Not Run";
  const securityRan = securityVerified || state.completed_nodes?.includes("security_verifier") || state.last_completed_node === "security_verifier" || (state.security_retry_count || 0) > 0;
  const securityStatus = state.security_verification_pending ? "Not Run" : securityVerified ? "Verified" : state.security_infrastructure_error ? "Coverage Incomplete" : state.security_verified === true && manualSecurity ? "Scan passed; manual review required" : securityRan ? "Review Required" : "Not Run";

  const handleRetryPR = async () => {
    setIsRetrying(true);
    setRetryError('');
    try {
      // The API base URL logic
      const apiUrl = import.meta.env.VITE_API_URL || '';
      const res = await fetch(`${apiUrl}/api/v1/job/${task_id}/retry-pr`, {
        method: 'POST',
        headers: {
          'Authorization': `Bearer ${credentialStore.getViewToken(task_id)}`
        }
      });
      if (!res.ok) {
        throw new Error('Failed to retry PR creation');
      }
      window.dispatchEvent(new CustomEvent("codesentinel:publication-retry", { detail: { taskId: task_id } }));
    } catch (err) {
      setRetryError(err.message);
      setIsRetrying(false);
    }
  };

  return (
    <div id="pr-summary" className={`bg-card border p-8 mt-8 max-w-6xl w-full mx-auto rounded-[1.5rem] shadow-sm transition-colors duration-500 ${borderClass}`}>
      <div className="flex items-center gap-4 mb-8">
        <div className={`p-3 rounded-full ${bgColorClass}`}>
          <Icon className={`w-8 h-8 ${iconColorClass}`} />
        </div>
        <div>
          <h2 className="text-2xl font-bold text-foreground">{title}</h2>
          <p className="text-muted-foreground text-sm mt-1">
            {description}
          </p>
        </div>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-6 mb-8">
        {patchesGenerated === 0 ? (
          <div className="bg-card border border-border p-6 rounded-2xl flex flex-col justify-center">
            <h3 className="text-sm font-medium text-muted-foreground uppercase tracking-wider mb-2">Aggregate Fix Confidence</h3>
            <div className="text-3xl font-bold text-foreground">N/A</div>
            <p className="text-sm text-muted-foreground mt-2">No patch attempts to evaluate.</p>
          </div>
        ) : confidence_score !== undefined && confidence_score !== null && (
          <ConfidenceScore score={confidence_score} />
        )}
        
        <div className="bg-background rounded-xl p-6 border border-border flex flex-col justify-center">
          <h3 className="text-sm font-medium text-foreground mb-4">Pipeline Summary</h3>
          <div className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
            <div className="text-muted-foreground">Total Findings Detected:</div>
            <div className="font-medium text-foreground">{totalFindings}</div>

            <div className="text-muted-foreground">Investigated Findings:</div>
            <div className="font-medium text-foreground">{remediationCandidates}</div>
            <div className="text-muted-foreground">Dismissed Findings:</div>
            <div className="font-medium text-foreground">{dismissed.length}</div>
            {duplicates.length > 0 && <>
              <div className="text-muted-foreground">Grouped Duplicate Detections:</div>
              <div className="font-medium text-foreground">{duplicates.length}</div>
            </>}
            {unplanned.length > 0 && <>
              <div className="text-muted-foreground">Findings Without Repair Plan:</div>
              <div className="font-medium text-status-warning">{unplanned.length}</div>
            </>}
            <div className="text-muted-foreground">Uninvestigated Findings:</div>
            <div className="font-medium text-foreground">{uninvestigated.length}</div>
            {unaccounted > 0 && <>
              <div className="text-muted-foreground">Unaccounted Detections:</div>
              <div className="font-medium text-status-warning">{unaccounted}</div>
            </>}
            <div className="text-muted-foreground">Automatic Repair Plan:</div>
            <div className="font-medium text-foreground">{state.repair_plan?.length || 0}</div>
            <div className="text-muted-foreground">Advisory Findings:</div>
            <div className="font-medium text-foreground">{advisories.length}</div>
            {manualBlockers.length > 0 && <>
              <div className="text-muted-foreground">Blocking Manual Reviews (Plan):</div>
              <div className="font-medium text-status-warning">{manualBlockers.length}</div>
            </>}
            {deferred.size > 0 && <>
              <div className="text-muted-foreground">Deferred Cycle Findings:</div>
              <div className="font-medium text-status-warning">{deferred.size}</div>
            </>}
            {fallback.size > 0 && <>
              <div className="text-muted-foreground">Batch Fallback Findings:</div>
              <div className="font-medium text-status-warning">{fallback.size}</div>
            </>}
            
            <div className="text-muted-foreground">Patch Attempts:</div>
            <div className="font-medium text-foreground">{patchesGenerated}</div>
            
            <div className="text-muted-foreground">Applied Attempts:</div>
            <div className="font-medium text-foreground">{patchesApplied}</div>
            
            <div className="text-muted-foreground">Rejected Attempts:</div>
            <div className="font-medium text-foreground">{patchesRejected}</div>
            
            <div className="text-muted-foreground">{Array.isArray(state.material_files) ? 'Files in Git Diff:' : 'Files With Applied Attempts:'}</div>
            <div className="font-medium text-foreground">{modifiedFiles}</div>
          </div>
        </div>
      </div>

      {unaccounted > 0 && (
        <p className="text-sm text-status-warning mb-6">Some detections have no recorded investigation outcome. Rerun the analysis to reconcile them; do not treat them as dismissed.</p>
      )}
      {[['Dismissed findings', dismissed], ['Grouped duplicate scanner evidence', duplicates], ['Uninvestigated findings — manual review required', uninvestigated]].map(([label, entries]) => entries.length > 0 && (
        <details key={label} className="bg-background rounded-xl p-6 border border-border mb-6">
          <summary className="cursor-pointer font-medium">{label} ({entries.length})</summary>
          <ul className="mt-3 space-y-3">
            {entries.map((entry, index) => (
              <li key={entry.finding_index ?? index} className="text-sm border-t border-border pt-3 break-words">
                <p className="font-medium">{entry.finding?.issue || 'Reported finding'}</p>
                <p className="text-xs text-muted-foreground">{entry.finding?.file || 'Unknown file'}{entry.finding?.line ? `:${entry.finding.line}` : ''}</p>
                <p className="text-muted-foreground mt-1">{entry.reason}</p>
              </li>
            ))}
          </ul>
        </details>
      ))}
      {state.scanner_notes?.length > 0 && (
        <div className="bg-secondary/20 rounded-xl p-6 border border-border mb-6">
          <h3 className="text-sm font-medium mb-2">Scan Coverage</h3>
          {state.scanner_notes.map((note, index) => <p key={index} className="text-sm text-muted-foreground">{note}</p>)}
        </div>
      )}

      {validationResults.at(-1)?.test_suites?.length > 0 && (
        <div className="bg-background rounded-xl p-6 border border-border mb-6">
          <h3 className="text-sm font-medium mb-3">Test suite results</h3>
          {validationResults.at(-1).test_suites.map((suite, index) => (
            <details key={index} className="border-t border-border py-2">
              <summary className="cursor-pointer text-sm flex items-center justify-between gap-4">
                <span>{suite.name}</span>
                <span className={suite.status === 'SUCCESS' ? 'text-status-success' : 'text-status-warning'}>
                  {suite.status === 'SUCCESS' ? 'Passed' : suite.status === 'NO_TESTS' ? 'No tests found' : suite.status === 'SKIPPED' ? 'No tests passed (skipped)' : suite.status}
                </span>
              </summary>
              {suite.logs && <pre className="text-xs whitespace-pre-wrap break-words mt-3 max-h-64 overflow-auto">{suite.logs}</pre>}
            </details>
          ))}
        </div>
      )}
      {validationResults.at(-1)?.logs && <details className="bg-background rounded-xl p-6 border border-border mb-6">
        <summary className="cursor-pointer font-medium">Validation diagnostics</summary>
        <pre className="text-xs whitespace-pre-wrap break-words mt-3 max-h-96 overflow-auto">{validationResults.at(-1).logs}</pre>
      </details>}
      <div className="bg-background rounded-xl p-6 border border-border mb-6">
        <h3 className="text-sm font-medium text-foreground mb-4">Verification Status</h3>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <div className={`p-4 rounded-lg border flex items-start gap-3 ${validationStatus === 'Verified' ? 'bg-[#22C55E]/5 border-[#22C55E]/20 text-status-success' : validationStatus !== 'Not Run' ? 'bg-[#F59E0B]/5 border-[#F59E0B]/20 text-status-warning' : 'bg-muted border-border text-muted-foreground'}`}>
            <Beaker className="w-5 h-5 shrink-0 mt-0.5" />
            <div>
              <div className="font-semibold text-sm">Testing & Validation</div>
              <div className="text-xs opacity-80 mt-1">{validationStatus}</div>
            </div>
          </div>
          <div className={`p-4 rounded-lg border flex items-start gap-3 ${securityStatus === 'Verified' ? 'bg-[#22C55E]/5 border-[#22C55E]/20 text-status-success' : securityStatus === 'Not Run' ? 'bg-muted border-border text-muted-foreground' : 'bg-[#F59E0B]/5 border-[#F59E0B]/20 text-status-warning'}`}>
            <ShieldCheck className="w-5 h-5 shrink-0 mt-0.5" />
            <div>
              <div className="font-semibold text-sm">Security Verification</div>
              <div className="text-xs opacity-80 mt-1">{securityStatus}</div>
            </div>
          </div>
        </div>
      </div>

      {!state.security_verification_pending && state.security_retry_context?.length > 0 && (
        <details open className="bg-background rounded-xl p-6 border border-border mb-6">
          <summary className="cursor-pointer font-medium">Post-repair verification diagnostics ({state.security_retry_context.length} entries)</summary>
          <ul className="mt-3 space-y-3">
            {state.security_retry_context.map((item, index) => (
              <li key={index} className="text-sm border-t border-border pt-3 break-words">
                <p className="font-medium text-status-warning">{item.kind === 'scanner_failure' ? 'Coverage incomplete' : item.kind === 'manual_review' ? 'Manual review required' : item.kind === 'compatibility_fallback' ? 'Compatibility fallback — review required' : 'Residual finding'}</p>
                <p className="text-muted-foreground text-xs">{[item.tool, item.file && `${item.file}${item.line ? ':' + item.line : ''}`].filter(Boolean).join(' · ')}</p>
                <p className="mt-1 whitespace-pre-wrap">{item.issue || 'Verification requires review'}</p>
              </li>
            ))}
          </ul>
        </details>
      )}

      <div className="bg-background rounded-xl p-6 border border-border">
        {pr_url ? (
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-6">
            <div>
              <h3 className={`text-lg font-semibold mb-1 ${needsReview ? 'text-status-warning' : 'text-foreground'}`}>
                {needsReview ? 'Draft Pull Request Created' : 'Pull Request Ready'}
              </h3>
              <p className="text-sm text-muted-foreground">
                {needsReview 
                  ? 'CodeSentinel has created a Draft Pull Request. Review unresolved findings and validation evidence before merging.' 
                  : 'CodeSentinel has successfully pushed the verified patches and opened a Pull Request.'}
              </p>
            </div>
            <a 
              href={pr_url} 
              target="_blank" 
              rel="noreferrer"
              className="inline-flex items-center justify-center gap-2 bg-primary hover:bg-[#A855F7] text-white px-6 py-3 rounded-md font-medium transition-colors shadow-[0_4px_14px_0_rgba(139,92,246,0.25)] whitespace-nowrap"
            >
              <GitPullRequest className="w-5 h-5" />
              View Pull Request
            </a>
          </div>
        ) : (
          <div>
            <h3 className={`text-lg font-semibold mb-2 flex items-center gap-2 ${iconColorClass}`}>
              <Icon className="w-5 h-5" />
              {title}
            </h3>
            <p className="text-sm text-muted-foreground mb-4">
              {description}
            </p>
            {pr_error && !publicationNotNeeded && (
              <div className="bg-[#EF4444]/5 rounded-lg p-4 mb-4 border border-[#EF4444]/20">
                <p className="font-mono text-sm text-status-error whitespace-pre-wrap">{pr_error}</p>
              </div>
            )}
            {pipeline_error && !pr_error && (
              <div className={`${bgColorClass} rounded-lg p-4 mb-4 border ${borderClass}`}>
                <p className={`font-mono text-sm ${iconColorClass} whitespace-pre-wrap`}>{pipeline_error}</p>
              </div>
            )}
            
            {pr_error && !pr_url && !publicationNotNeeded && patchesApplied > 0 && !requiresNewAnalysis && state.pr_retry_safe !== true && (
              <p className="text-sm text-muted-foreground">Automatic retry is unavailable because publication safety could not be established. Review the remote repository before retrying.</p>
            )}
            {requiresNewAnalysis && <p className="text-sm text-muted-foreground">This saved run has invalid patch history. Use Back to Home to start a new analysis; retrying publication cannot reconstruct these changes.</p>}
            {pr_error && !pr_url && state.pr_retry_safe === true && !publicationNotNeeded && patchesApplied > 0 && !requiresNewAnalysis && (
              <div className="mt-4 flex flex-col gap-2">
                <button
                  onClick={handleRetryPR}
                  disabled={isRetrying}
                  className="inline-flex items-center justify-center gap-2 bg-background hover:bg-muted border border-border text-foreground px-4 py-2.5 rounded-md font-medium transition-colors w-fit disabled:opacity-50"
                >
                  <RefreshCw className={`w-4 h-4 ${isRetrying ? 'animate-spin' : ''}`} />
                  {isRetrying ? 'Retrying...' : 'Retry Pull Request Creation'}
                </button>
                {retryError && <p className="text-sm text-status-error mt-1">{retryError}</p>}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

