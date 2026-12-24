"""Regression coverage for mixed-language baseline and validation evidence."""
from unittest.mock import AsyncMock, patch

import pytest

from tools.test_evidence import (
    collect_baseline_evidence, enrich_findings, failed_patch_ids,
    go_failure_targets, node_failure_targets, protected_inline_tests_changed,
    rust_failure_targets,
)


NODE_TAP = """not ok 1 - uses supplied clock
  ---
  location: '/sandbox/repo/tests/runtime.test.js:3:1'
  error: 'Expected clock to be called'
  ...
not ok 2 - ambiguous
  ---
  location: '/sandbox/repo/tests/runtime.test.js:4:1'
  ...
"""
NODE_SPEC = """✖ failing tests:

test at tests/runtime.test.js:3:1
✖ uses supplied clock
  AssertionError
"""
GO_LOG = "--- FAIL: TestClamp (0.00s)\n    report_test.go:4: wrong clamp\nFAIL\n"
RUST_LOG = "test tests::empty_average ... FAILED\n"


@pytest.fixture
def polyglot(tmp_path):
    for dirname in ("js", "tests", "goexamples", "rustexamples"):
        (tmp_path / dirname).mkdir()
    (tmp_path / "package.json").write_text('{"scripts":{"test":"node --test"}}')
    (tmp_path / "go.mod").write_text("module example.invalid/sample\n")
    (tmp_path / "Cargo.toml").write_text('[package]\nname="sample"\nversion="0.1.0"\n')
    (tmp_path / "js/runtime.js").write_text(
        "export function begin(clock) {\n  return clock.start();\n}\n"
        "export function stop(clock) {\n  return clock.stop();\n}\n")
    (tmp_path / "tests/runtime.test.js").write_text(
        'import {begin, stop} from "../js/runtime.js";\nimport test from "node:test";\n'
        'test("uses supplied clock", () => begin({start() {return 1;}}));\n'
        'test("ambiguous", () => begin() === stop());\n')
    (tmp_path / "goexamples/report.go").write_text("package goexamples\nfunc Clamp(n int) int {\n return n\n}\n")
    (tmp_path / "goexamples/report_test.go").write_text(
        'package goexamples\nimport "testing"\nfunc TestClamp(t *testing.T) {\n if Clamp(-1) != 0 {t.Fatal("wrong clamp")}\n}\n')
    (tmp_path / "rustexamples/lib.rs").write_text(
        'pub fn average(values: &[u32]) -> Option<u32> {\n Some(values.iter().sum::<u32>() / values.len() as u32)\n}\n'
        '#[cfg(test)]\nmod tests {\n use super::*;\n #[test]\n fn empty_average() {\n  assert_eq!(average(&[]), None);\n }\n}\n')
    return tmp_path


@pytest.mark.parametrize("logs", [NODE_TAP, NODE_SPEC])
def test_node_failure_contract_and_ambiguous_call(polyglot, logs):
    result = node_failure_targets(str(polyglot), logs)
    assert [(x["file"], x["symbol"]) for x in result] == [("js/runtime.js", "begin")]
    assert "start()" in result[0]["tests"][0]["source"]


def test_go_and_rust_map_implementation_not_test_file(polyglot):
    go = go_failure_targets(str(polyglot), GO_LOG)
    rust = rust_failure_targets(str(polyglot), RUST_LOG)
    assert [(x["file"], x["symbol"]) for x in go] == [("goexamples/report.go", "Clamp")]
    assert [(x["file"], x["symbol"]) for x in rust] == [("rustexamples/lib.rs", "average")]
    assert "None" in rust[0]["tests"][0]["source"]
    assert not go_failure_targets(str(polyglot), "fork/exec /tmp/go-build123/a.test: permission denied")


def test_baseline_mixed_suites_uses_readonly_and_records_missing_findings(polyglot):
    def run(cmd, **kwargs):
        assert kwargs["read_only_repo"] is True
        logs = {"npm": NODE_TAP, "go": GO_LOG, "cargo": RUST_LOG}
        return {"status": "FAILED", "stdout": logs[cmd[0]], "stderr": ""}
    with patch("tools.node_dependencies.prepare_node_dependencies", return_value={"status": "ready"}), patch(
        "tools.sandbox_runner.run_sandboxed_subprocess", side_effect=run
    ) as sandbox:
        result = collect_baseline_evidence(str(polyglot), [], [])
    assert result["baseline_test_status"] == "FAILED"
    assert {f["tool"] for f in result["static_findings"]} == {"node_test_baseline", "go_test_baseline", "rust_test_baseline"}
    assert ["go", "test", "-vet=off", "./..."] in [c.args[0] for c in sandbox.call_args_list]


def test_failed_patch_ids_link_node_failure_to_correct_symbol(polyglot):
    evidence = enrich_findings(str(polyglot), [], NODE_TAP, "Node.js (package.json)")[0]
    issues = [{"id": 1, "original_finding": evidence},
              {"id": 2, "original_finding": {"test_evidence": {"symbol": "stop"}}}]
    patches = [{"patch_id": 1, "file": "js/runtime.js"}, {"patch_id": 2, "file": "js/runtime.js"},
               {"patch_id": 3, "file": "requirements.txt"}]
    assert failed_patch_ids(str(polyglot), NODE_TAP, patches, issues, "Node.js (package.json)") == [1]


def test_inline_rust_test_contract_is_immutable(polyglot):
    original = (polyglot / "rustexamples/lib.rs").read_text()
    fixed = original.replace(" Some(values", " if values.is_empty() {return None;}\n Some(values")
    assert not protected_inline_tests_changed("rustexamples/lib.rs", original, fixed)
    assert protected_inline_tests_changed("rustexamples/lib.rs", original, fixed.replace("None);", "Some(0));"))
    assert protected_inline_tests_changed("rustexamples/lib.rs", original, fixed.split("#[cfg(test)]")[0])
    assert protected_inline_tests_changed("rustexamples/lib.rs", original, fixed.replace("#[cfg(test)]", "#[cfg(any())]\n#[cfg(test)]"))


@pytest.mark.asyncio
async def test_validator_retries_node_go_and_rust_failures(polyglot):
    from agents.validator import agent_validator
    findings = []
    for label, log in [("Node.js (package.json)", NODE_TAP), ("Go", GO_LOG), ("Rust", RUST_LOG)]:
        findings = enrich_findings(str(polyglot), findings, log, label)
    def run(cmd, **kwargs):
        if cmd[:2] == ["npm", "test"]:
            return {"status": "FAILED", "stdout": NODE_TAP, "stderr": ""}
        if cmd[:2] == ["go", "test"]:
            return {"status": "FAILED", "stdout": GO_LOG, "stderr": ""}
        if cmd[:2] == ["cargo", "test"]:
            return {"status": "FAILED", "stdout": RUST_LOG, "stderr": ""}
        return {"status": "SUCCESS", "stdout": "", "stderr": ""}
    patches = [{"patch_id": i, "file": f["file"], "applied": True} for i, f in enumerate(findings)]
    with patch("agents.validator.run_sandboxed_subprocess", side_effect=run), patch(
        "tools.project_dependencies.prepare_python_dependencies", return_value={"status": "ready"}
    ), patch("tools.node_dependencies.prepare_node_dependencies", return_value={"status": "ready"}):
        result = await agent_validator({"repo_local_path": str(polyglot), "patches": patches,
                                        "investigated_issues": [{"id": i, "original_finding": f} for i, f in enumerate(findings)]})
    latest = result["validation_results"][-1]
    assert set(latest["failed_issue_ids"]) == {0, 1, 2}
    assert latest["retryable_failures"] and not latest["passed"]


@pytest.mark.asyncio
async def test_rust_generator_rejects_inline_test_rewrite(polyglot):
    from agents.code_generator import agent_code_generator
    source = polyglot / "rustexamples/lib.rs"
    original = source.read_text()
    proposal = "<<<SEARCH>>>\n  assert_eq!(average(&[]), None);\n<<<REPLACE>>>\n  assert_eq!(average(&[]), Some(0));\n"
    with patch("agents.code_generator.GROQ_API_KEYS", ["test"]), patch(
        "agents.code_generator.invoke_llm", AsyncMock(return_value=proposal)
    ):
        result = await agent_code_generator({"repo_local_path": str(polyglot),
            "investigated_issues": [{"id": 1, "affected_files": ["rustexamples/lib.rs"]}],
            "repair_plan": [{"issue_id": 1, "risk_level": "low-risk"}]})
    assert not result["patches"][0]["applied"]
    assert source.read_text() == original


def test_compiler_scratch_mount_is_bounded_and_offline(polyglot):
    import io
    from tools.sandbox_runner import run_sandboxed_subprocess
    from unittest.mock import MagicMock
    for cmd, env in ((["go", "test", "./..."], "GOTMPDIR=/sandbox/build"),
                     (["cargo", "test", "--locked"], "CARGO_TARGET_DIR=/sandbox/build/target")):
        process = MagicMock()
        process.stdout = io.BytesIO(b"")
        process.stderr = io.BytesIO(b"")
        process.wait.return_value = 0
        with patch("tools.sandbox_runner.is_docker_available", return_value=True), patch(
            "tools.sandbox_runner.subprocess.Popen", return_value=process
        ) as popen, patch("tools.sandbox_runner.subprocess.run") as cleanup:
            cleanup.return_value.returncode = 0
            result = run_sandboxed_subprocess(cmd, cwd=str(polyglot), read_only_repo=True)
        args = popen.call_args.args[0]
        assert result["status"] == "SUCCESS"
        assert "/sandbox/build:rw,exec,nosuid,nodev,size=1g,mode=1777" in args
        assert env in args and "--read-only" in args and "--cap-drop=ALL" in args
        assert args[args.index("--network") + 1] == "none"
        assert any(arg.endswith(":/sandbox/repo:ro") for arg in args)


@pytest.mark.asyncio
async def test_cycle_anchor_uses_real_modules_and_generator_has_peer_context(tmp_path):
    from agents.bug_investigator import agent_bug_investigator
    from agents.code_generator import agent_code_generator
    (tmp_path / "sample").mkdir()
    (tmp_path / "sample/a.py").write_text("import sample.b as b\n\nVALUE = b.value()\n\ndef run():\n    return VALUE\n")
    (tmp_path / "sample/b.py").write_text("import sample.a as a\n\ndef value():\n    return 1\n")
    finding = {"file": "tests/test_app.py", "rule": "R0401", "issue": "Cyclic import (sample.a -> sample.b)", "severity": "HIGH"}
    result = await agent_bug_investigator({"repo_local_path": str(tmp_path), "static_findings": [finding]})
    issue = result["investigated_issues"][0]
    assert issue["affected_files"] == ["sample/a.py", "sample/b.py"]
    with patch("agents.code_generator.GROQ_API_KEYS", ["test"]), patch(
        "agents.code_generator.invoke_llm", AsyncMock(return_value="")
    ) as model:
        await agent_code_generator({"repo_local_path": str(tmp_path), "investigated_issues": [issue],
                                    "repair_plan": [{"issue_id": issue["id"], "risk_level": "low-risk"}]})
    prompt = model.call_args.args[0]
    assert "sample/b.py" in prompt and "import sample.a as a" in prompt
    assert "File path: sample/a.py" in prompt and "SEARCH blocks from the selected target file only" in prompt


def test_diagnostics_preserve_start_and_end():
    from tools.test_evidence import bounded_diagnostics
    value = bounded_diagnostics("first failure\n" + "x" * 10000 + "\nlast failure")
    assert len(value) <= 6000 and value.startswith("first failure") and value.endswith("last failure")


def test_node_mountpoint_exists_before_readonly_docker_start_and_is_cleaned(polyglot):
    import io
    from tempfile import TemporaryDirectory
    from unittest.mock import MagicMock
    from tools.sandbox_runner import run_sandboxed_subprocess, register_node_dependencies
    import tools.sandbox_runner as runner

    repo = polyglot
    # Use a sibling of the cloned repository, not a dependency tree in it.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(runner, "_node_dependencies", {})
        with TemporaryDirectory() as dependencies:
            register_node_dependencies(str(repo), dependencies)
            target = repo / "node_modules"
            def start(args, **kwargs):
                node_command = "npm" in args
                assert target.is_dir() == node_command
                assert any(arg.endswith(":/sandbox/repo/node_modules:ro") for arg in args) == node_command
                assert any(arg.startswith("/sandbox/repo/node_modules/.vite:") for arg in args) == node_command
                proc = MagicMock()
                proc.stdout = io.BytesIO(b"")
                proc.stderr = io.BytesIO(b"")
                proc.wait.return_value = 0
                return proc
            with patch.object(runner, "is_docker_available", return_value=True), patch.object(
                runner.subprocess, "Popen", side_effect=start
            ), patch.object(runner.subprocess, "run") as cleanup:
                cleanup.return_value.returncode = 0
                for command in (["npm", "test"], ["go", "test", "./..."], ["cargo", "test", "--locked"]):
                    assert run_sandboxed_subprocess(command, cwd=str(repo), read_only_repo=True)["status"] == "SUCCESS"
                    assert not target.exists()


def test_node_mount_target_symlink_is_never_followed(polyglot):
    from tempfile import TemporaryDirectory
    import tools.sandbox_runner as runner
    with TemporaryDirectory() as dependencies, patch.object(runner, "_node_dependencies", {}):
        runner.register_node_dependencies(str(polyglot), dependencies)
        target = polyglot / "node_modules"
        target.symlink_to(dependencies, target_is_directory=True)
        with patch.object(runner, "is_docker_available", return_value=True), patch.object(
            runner.subprocess, "Popen"
        ) as start, patch.object(runner.subprocess, "run") as cleanup:
            cleanup.return_value.returncode = 0
            result = runner.run_sandboxed_subprocess(["npm", "test"], cwd=str(polyglot), read_only_repo=True)
        assert result["status"] == "ERROR"
        assert "Unsafe node_modules" in result["stderr"]
        assert not start.called and target.is_symlink()


def test_docker_startup_failure_is_unavailable_and_diagnostic_visible(polyglot):
    import io
    from unittest.mock import MagicMock
    import tools.sandbox_runner as runner
    process = MagicMock()
    process.stdout = io.BytesIO(b"")
    process.stderr = io.BytesIO(b"docker: Error response from daemon: error mounting read-only file system")
    process.wait.return_value = 125
    with patch.object(runner, "is_docker_available", return_value=True), patch.object(
        runner.subprocess, "Popen", return_value=process
    ), patch.object(runner.subprocess, "run") as cleanup, patch(
        "tools.node_dependencies.prepare_node_dependencies", return_value={"status": "ready"}
    ):
        cleanup.return_value.returncode = 0
        result = collect_baseline_evidence(str(polyglot), [], [])
    assert result["baseline_test_status"] == "UNAVAILABLE"
    assert result["static_findings"] == []
    assert any("error mounting read-only file system" in note for note in result["scanner_notes"])
    assert not any("baseline tests failed" in note for note in result["scanner_notes"])


def test_pre_edit_symbol_anchors_retry_with_multiple_patches_in_same_file(polyglot):
    from tools.test_evidence import anchor_finding_symbols
    findings = anchor_finding_symbols(str(polyglot), [
        {"file": "js/runtime.js", "line": 2}, {"file": "js/runtime.js", "line": 5}
    ])
    assert [f["symbol"] for f in findings] == ["begin", "stop"]
    implementation = polyglot / "js/runtime.js"
    implementation.write_text("// Added lines\n" + implementation.read_text())
    issues = [{"id": idx, "original_finding": f} for idx, f in enumerate(findings)]
    patches = [{"patch_id": idx, "file": f["file"]} for idx, f in enumerate(findings)]
    assert failed_patch_ids(str(polyglot), NODE_TAP, patches, issues, "Node.js (package.json)") == [0]


def test_eval_compile_replacement_is_rejected():
    from agents.code_generator import introduces_dynamic_execution_replacement
    before = "def calculate(text):\n    return eval(text)\n"
    after = "def calculate(text):\n    return eval(compile(text, '<formula>', 'eval'))\n"
    assert introduces_dynamic_execution_replacement("formula.py", before, after)
    assert not introduces_dynamic_execution_replacement("formula.py", before, before.replace("eval(text)", "int(text)"))


def test_safe_walk_honors_caller_directory_pruning(polyglot):
    from tools.safe_repo import safe_walk
    for name in ("node_modules", "target", "vendor"):
        (polyglot / name).mkdir()
    visited = []
    for root, dirs, _, _ in safe_walk(str(polyglot)):
        dirs[:] = [d for d in dirs if d not in {"node_modules", "target", "vendor"}]
        visited.append(root)
    assert all(not root.endswith(("/node_modules", "/target", "/vendor")) for root in visited)


@pytest.mark.asyncio
async def test_maintainability_findings_are_advisory_not_dismissed(polyglot):
    from agents.bug_investigator import agent_bug_investigator
    findings = [
        {"file": "js/runtime.js", "line": 1, "issue": "Duplicate function body", "tool": "duplicate_code_checker", "severity": "MEDIUM", "category": "quality"},
        {"file": "index.html", "line": 1, "issue": "Deprecated HTML tag", "tool": "html_quality_checker", "severity": "LOW", "category": "quality"},
    ]
    with patch("tools.test_evidence.collect_baseline_evidence", return_value={}):
        result = await agent_bug_investigator({"repo_local_path": str(polyglot), "static_findings": findings})
    assert len(result["investigated_issues"]) == 2
    assert all(issue["remediation_mode"] == "manual_review" for issue in result["investigated_issues"])
    assert not result["dismissed_findings"]


def test_indirect_compile_eval_is_rejected_without_blocking_unrelated_edits():
    from agents.code_generator import introduces_dynamic_execution_replacement
    before = "def calculate(text):\n    return eval(text)\n"
    after = "def calculate(text):\n    compiled = compile(text, '<formula>', 'eval')\n    return eval(compiled)\n"
    assert introduces_dynamic_execution_replacement("formula.py", before, after)
    assert not introduces_dynamic_execution_replacement("formula.py", before, before + "\nvalue = 1\n")
