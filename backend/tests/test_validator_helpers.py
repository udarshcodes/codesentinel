import pytest
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from agents.validator import _validate_and_parse_cmd  # noqa: E402


class TestValidatorHelpers(unittest.TestCase):
    def test_validate_and_parse_cmd(self):
        self.assertEqual(_validate_and_parse_cmd("pytest"), ["python", "-m", "pytest"])
        self.assertEqual(_validate_and_parse_cmd("pytest -v"), ["python", "-m", "pytest", "-v"])
        self.assertEqual(_validate_and_parse_cmd("npm test"), ["npm", "test"])
        self.assertEqual(_validate_and_parse_cmd("go test ./..."), ["go", "test", "./..."])
        self.assertEqual(_validate_and_parse_cmd("mvn test"), ["mvn", "test"])

        # Disallowed commands should be blocked (return empty list)
        self.assertEqual(_validate_and_parse_cmd("rm -rf /"), [])
        self.assertEqual(_validate_and_parse_cmd("curl http://evil.com"), [])
        self.assertEqual(_validate_and_parse_cmd("echo pytest"), [])
        
        # Args not allowed for some commands
        self.assertEqual(_validate_and_parse_cmd("npm test -- --coverage"), [])


if __name__ == "__main__":
    unittest.main()


@pytest.mark.parametrize("label,output,status,returncode,expected", [
    ("Node.js (package.json)", "TAP version 13\n# Subtest: no tests found in empty fixture\nok 1\n1..12\n# tests 12\n# suites 0\n# pass 12\n# fail 0\n# skipped 0", "SUCCESS", 0, "SUCCESS"),
    ("Node.js (package.json)", "1..0\n# tests 0\n# suites 0\n# pass 0", "SUCCESS", 0, "NO_TESTS"),
    ("Node.js (package.json)", "# tests 12\n# pass 11\n# fail 1", "FAILED", 1, "FAILED"),
    ("Node.js (package.json)", "ℹ tests 12\nℹ pass 12", "SUCCESS", 0, "SUCCESS"),
    ("Rust", "test result: ok. 3 passed; 0 failed;\ntest result: ok. 0 passed; 0 failed;", "SUCCESS", 0, "SUCCESS"),
    ("Rust", "test result: ok. 0 passed; 0 failed;", "SUCCESS", 0, "NO_TESTS"),
    ("Go", "? example/empty [no test files]\nok example/tests 0.01s", "SUCCESS", 0, "SUCCESS"),
    ("Go", "? example/empty [no test files]", "SUCCESS", 0, "NO_TESTS"),
    ("Python", "no tests ran in 0.01s", "FAILED", 5, "NO_TESTS"),
])
def test_runner_summary_status(label, output, status, returncode, expected):
    from agents.validator import classify_test_suite_status
    assert classify_test_suite_status(label, {"stdout": output, "stderr": "", "status": status, "returncode": returncode}) == expected
