from unittest.mock import AsyncMock, patch

import pytest

from tools.credential_evidence import literal_credential_file_path
from tools.dependency_transaction import capture_manifest, recover_uv_subset
from tools.uv_lock_repair import LockResolutionConflict


@pytest.mark.asyncio
async def test_failed_checkout_cannot_report_zero_findings(tmp_path):
    from agents.repo_mapper import agent_repo_mapper
    with patch.dict("os.environ", {"TEMP_REPO_PATH": str(tmp_path)}), patch(
        "tools.subprocess_runner.clone_github_repo", side_effect=RuntimeError("private error")
    ):
        with pytest.raises(RuntimeError, match="no repository analysis was performed") as failure:
            await agent_repo_mapper({"repo_url": "https://github.com/example/repo"})
    assert "private error" not in str(failure.value)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_missing_checkout_does_not_pass_scanners():
    from agents.static_analysis import agent_static_analysis
    from agents.dependency_analyzer import agent_dependency_analyzer
    result = await agent_static_analysis({"repo_local_path": ""})
    assert result["scanners_failed"] and result["scanner_failures"]
    with pytest.raises(RuntimeError, match="checkout unavailable"):
        await agent_dependency_analyzer({"repo_local_path": ""})


def test_credential_file_path_is_distinguished_from_literal_secret():
    source = """import os
def load():
    secret_path = '/run/secrets/key.txt'
    if os.path.exists(secret_path):
        with open(secret_path, 'r') as f:
            return f.read()
"""
    assert literal_credential_file_path(source, 3)
    assert not literal_credential_file_path(source.replace("return f.read()", "return secret_path"), 3)
    assert not literal_credential_file_path(source.replace("'/run/secrets/key.txt'", "'literal-secret'"), 3)
    assert not literal_credential_file_path(source.replace("    if os.path.exists", "    secret_path = other\n    if os.path.exists"), 3)
    assert not literal_credential_file_path(source.replace("import os", "from other import os"), 3)


@pytest.mark.asyncio
async def test_non_crypto_rng_and_protected_test_import_are_not_planned(tmp_path):
    from agents.bug_investigator import agent_bug_investigator
    findings = [
        {"file": "app.py", "line": 1, "tool": "bandit", "rule": "B311", "severity": "LOW", "category": "security", "issue": "PRNG"},
        {"file": "test_app.py", "line": 1, "tool": "pylint", "rule": "W0611", "severity": "MEDIUM", "category": "quality", "issue": "Unused import"},
    ]
    with patch("agents.bug_investigator.context_cache.get", return_value=None), patch(
        "agents.bug_investigator.invoke_llm", new=AsyncMock()
    ) as llm, patch("tools.test_evidence.collect_baseline_evidence", return_value={"static_findings": findings, "scanner_notes": []}):
        result = await agent_bug_investigator({"repo_local_path": str(tmp_path), "static_findings": findings})
    llm.assert_not_called()
    assert all(i["remediation_mode"] == "manual_review" for i in result["investigated_issues"])
    assert result["investigated_issues"][0]["review_required"]
    assert not result["investigated_issues"][1].get("review_required")


@pytest.mark.parametrize("infra_failure", [False, True])
def test_uv_conflicting_pin_does_not_discard_independent_compatible_pin(tmp_path, infra_failure):
    manifest = tmp_path / "pyproject.toml"
    lock = tmp_path / "uv.lock"
    original = '[project]\nname="demo"\nversion="0.1.0"\ndependencies=["a==1.0.0","b==1.0.0"]\n'
    baseline_lock = 'version=1\n[[package]]\nname="demo"\nversion="0.1.0"\nsource={virtual="."}\n'
    manifest.write_text(original)
    lock.write_text(baseline_lock)
    originals = {}
    capture_manifest(str(tmp_path), "pyproject.toml", originals)
    proposals = [{"patch_id": i, "file": "pyproject.toml", "applied": True,
                  "patch_text": f'<<<SEARCH>>>\n{name}==1.0.0\n<<<REPLACE>>>\n{name}==1.1.0\n'}
                 for i, name in enumerate(("a", "b"))]
    state = {"repo_local_path": str(tmp_path), "manifest_originals": originals,
             "investigated_issues": [{"id": i, "original_finding": {"ecosystem": "PyPI", "package": name, "recommended_version": "1.1.0"}} for i, name in enumerate(("a", "b"))]}
    manifest.write_text(original.replace("1.0.0", "1.1.0"))

    def resolve(repo, path):
        if "b==1.1.0" in manifest.read_text():
            if infra_failure:
                raise RuntimeError("network unavailable")
            raise LockResolutionConflict("incompatible")
        lock.write_text(baseline_lock + '\n[[package]]\nname="a"\nversion="1.1.0"\nsource={registry="https://pypi.org/simple"}\n')

    result = recover_uv_subset(state, "pyproject.toml", proposals, resolve)
    if infra_failure:
        assert result is None and manifest.read_text() == original and lock.read_text() == baseline_lock
    else:
        assert [p["applied"] for p in result] == [True, False, True]
        assert "a==1.1.0" in manifest.read_text() and "b==1.0.0" in manifest.read_text()
        assert result[1]["excluded_from_validation"]
        from tools.patch_applier import apply_patch
        final_lock = lock.read_text()
        lock.write_text(baseline_lock)
        assert apply_patch(result[-1]["patch_text"], str(tmp_path), "uv.lock")["success"]
        assert lock.read_text() == final_lock


@pytest.mark.asyncio
async def test_dependency_coverage_exposes_unresolved_range(tmp_path):
    from agents.dependency_analyzer import agent_dependency_analyzer
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies=["a>=1.0"]\n')
    with patch("tools.osv_client.batch_query_osv", new=AsyncMock()) as osv:
        result = await agent_dependency_analyzer({"repo_local_path": str(tmp_path)})
    osv.assert_not_called()
    assert any("status is unknown" in note for note in result["dependency_scan_notes"])


@pytest.mark.asyncio
async def test_sampling_context_is_rechecked_after_repair(tmp_path):
    from agents.bug_investigator import agent_bug_investigator
    from agents.security_verifier import agent_security_verifier
    from tools.pipeline_outcome import requires_manual_review

    (tmp_path / "sampler.py").write_text("import random\n\ndef sample_points():\n    return random.random(), random.random()\n")
    (tmp_path / "test_sampler.py").write_text(
        'from unittest.mock import patch\nfrom sampler import sample_points\n'
        'class TestSampling:\n    @patch("sampler.random.random", side_effect=[0.1, 0.9])\n'
        '    def test_draws(self, draw):\n        self.assertEqual(sample_points(), (0.1, 0.9))\n'
        '        self.assertEqual(draw.call_count, 2)\n'
    )
    finding = {"file": "sampler.py", "line": 4, "tool": "bandit", "rule": "B311",
               "severity": "LOW", "category": "security", "issue": "PRNG"}
    with patch("agents.bug_investigator.context_cache.get", return_value=None), patch(
        "agents.bug_investigator.invoke_llm", new=AsyncMock()
    ) as llm, patch("tools.test_evidence.collect_baseline_evidence", return_value={"static_findings": [finding], "scanner_notes": []}):
        result = await agent_bug_investigator({"repo_local_path": str(tmp_path), "static_findings": [finding]})
    llm.assert_not_called()
    issue = result["investigated_issues"][0]
    assert issue["sampling_advisory"] is True
    assert issue["remediation_mode"] == "manual_review"
    assert not requires_manual_review(issue)
    assert not result["dismissed_findings"]
    state = {"repo_local_path": str(tmp_path), "validation_results": [{"passed": True}],
             "patches": [{"file": "other.py", "applied": True}], "investigated_issues": [issue]}
    with patch("agents.security_verifier.agent_static_analysis", new=AsyncMock(return_value={"static_findings": [finding]})):
        checked = await agent_security_verifier(state)
        assert checked["security_verified"]
        assert checked["scan_cleared_issue_ids"] == []
        (tmp_path / "consumer.py").write_text("from sampler import sample_points\nvalue = sample_points()\n")
        checked = await agent_security_verifier(state)
        assert not checked["security_verified"]
        assert any(f.get("rule") == "B311" for f in checked["security_retry_context"])
