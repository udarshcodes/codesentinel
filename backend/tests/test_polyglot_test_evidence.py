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
    (tmp_path / "sample/a.py").write_text("import sample.b as b\n\ndef run():\n    return b.value()\n")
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
