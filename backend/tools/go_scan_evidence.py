"""Conservative file coverage for successful Go vet runs."""
import json
import os
from pathlib import PurePosixPath

from tools.eslint_scan import scanner_path
from tools.safe_repo import safe_path_exists


def vetted_go_files(repo, module, vet, listing):
    """Only credit files actually selected by Go, not all files in a module."""
    for result in (vet, listing):
        if (result.get("status") != "SUCCESS" or result.get("returncode") != 0
                or result.get("stdout_truncated") or result.get("stderr_truncated")):
            return set()
    # A successful vet with unexpected diagnostics is not positive evidence.
    if vet.get("stderr", "").strip() or vet.get("stdout", "").strip():
        return set()
    project = os.path.relpath(module, repo).replace(os.sep, "/")
    project = "" if project == "." else project
    decoder = json.JSONDecoder()
    source = listing.get("stdout", "")
    if "\ufffd" in source or not source.strip():
        return set()
    files = set()
    try:
        while source.strip():
            package, end = decoder.raw_decode(source.lstrip())
            source = source.lstrip()[end:]
            if not isinstance(package, dict) or any(package.get(k) for k in ("Error", "DepsErrors", "Incomplete")):
                return set()
            directory = package["Dir"]
            if not isinstance(directory, str) or not os.path.isabs(directory):
                return set()
            path = project if directory == "/sandbox/repo" else scanner_path(directory, repo, project)
            selected = package.get("GoFiles", [])
            if not isinstance(selected, list):
                return set()
            for filename in selected:
                if (not isinstance(filename, str) or PurePosixPath(filename).name != filename
                        or "\\" in filename or not filename.endswith(".go") or filename.endswith("_test.go")):
                    return set()
                relative = os.path.normpath(os.path.join(path, filename)).replace(os.sep, "/")
                if project and not relative.startswith(project + "/"):
                    return set()
                if not safe_path_exists(repo, relative) or not os.path.isfile(os.path.join(repo, relative)):
                    return set()
                files.add(relative)
    except (ValueError, KeyError, TypeError, OSError):
        return set()
    return files
