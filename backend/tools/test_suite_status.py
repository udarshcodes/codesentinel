"""Recognize runner summaries consistently during baseline and final validation."""
import re


def classify_test_suite_status(label, result):
    """Prefer runner summary counts to incidental zero-test text."""
    status = result.get("status", "ERROR")
    output = result.get("stdout", "") + "\n" + result.get("stderr", "")
    if label.startswith("Java (") and result.get("returncode") == 127:
        return "UNAVAILABLE"
    if label == "Go" and re.search(r"fork/exec .*go-build[^\n]*: permission denied", output):
        return "UNAVAILABLE"
    # Preserve actual execution errors; pytest's exit 5 specifically means no tests.
    if status != "SUCCESS":
        if label == "Python" and result.get("returncode") == 5:
            return "NO_TESTS"
        return status
    clean = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", output)
    if label.startswith("Node.js"):
        counts = re.findall(r"(?m)^(?:#|ℹ)[ \t]+tests[ \t]+(\d+)[ \t]*$", clean)
        if counts:
            # TAP/spec summary counts include skipped and todo tests.
            passed = re.findall(r"(?m)^(?:#|ℹ)[ \t]+pass[ \t]+(\d+)[ \t]*$", clean)
            failed = re.findall(r"(?m)^(?:#|ℹ)[ \t]+fail[ \t]+(\d+)[ \t]*$", clean)
            if any(int(n) > 0 for n in failed):
                return "FAILED"
            if not any(int(n) > 0 for n in counts):
                return "NO_TESTS"
            if passed and not any(int(n) > 0 for n in passed):
                return "SKIPPED"
            return "SUCCESS"
        # Jest/Vitest summaries; skipped tests count toward the total.
        summaries = re.findall(r"(?mi)^[ \t]*Tests[ \t]*:?[ \t]+([^\n]+)$", clean)
        if summaries:
            counts = [(int(n), kind.lower()) for summary in summaries
                      for n, kind in re.findall(r"(\d+)\s+(passed|failed|skipped|todo|total)", summary, re.I)]
            if any(n > 0 and kind == "failed" for n, kind in counts):
                return "FAILED"
            if any(n > 0 and kind == "passed" for n, kind in counts):
                return "SUCCESS"
            if any(n > 0 and kind in {"skipped", "todo"} for n, kind in counts):
                return "SKIPPED"
            if any(kind == "total" for _, kind in counts) and not any(n > 0 for n, _ in counts):
                return "NO_TESTS"
    elif label == "Python":
        # pytest -q summaries may start with skipped/xfailed before passed.
        summaries = re.findall(r"(?m)^=*[ \t]*((?:\d+ (?:passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)(?:, )?)+) in \d+(?:\.\d+)?s", clean)
        statuses = [(int(n), kind) for summary in summaries
                    for n, kind in re.findall(r"(\d+) (\w+)", summary)]
        if any(n > 0 and kind in {"failed", "error", "errors"} for n, kind in statuses):
            return "FAILED"
        if any(n > 0 and kind == "passed" for n, kind in statuses):
            return "SUCCESS"
        if any(n > 0 and kind in {"skipped", "xfailed", "xpassed", "deselected"} for n, kind in statuses):
            return "SKIPPED"
        if re.search(r"(?m)^=*[ \t]*[1-9]\d* passed\b", clean):
            return "SUCCESS"
    elif label == "Rust":
        counts = re.findall(r"(?m)^test result: .*?\b(\d+) passed;[ \t]*(\d+) failed;", clean)
        if counts:
            if any(int(f) > 0 for _, f in counts):
                return "FAILED"
            if any(int(p) > 0 for p, _ in counts):
                return "SUCCESS"
            ignored = re.findall(r"(?m)^test result: .*?\b(\d+) ignored;", clean)
            return "SKIPPED" if any(int(n) > 0 for n in ignored) else "NO_TESTS"
    elif label == "Go":
        ok = re.findall(r"(?m)^ok[ \t]+[^\n]+$", clean)
        if any("[no tests to run]" not in line for line in ok):
            return "SUCCESS"
        if ok or re.search(r"(?m)^\?[ \t]+.*\[no test files\]", clean):
            return "NO_TESTS"
    # Anchored runner messages only: never match test names or unrelated text.
    if re.search(r"(?mi)^[ \t]*(?:ran[ \t]+0 tests?\b|no tests ran\b|no tests found\b|0 tests?\b|=+[ \t]*no tests ran\b)", clean):
        return "NO_TESTS"
    return status
