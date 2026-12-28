import os
import asyncio
from tools.safe_repo import safe_walk, safe_read_text, safe_path_exists, open_safe
import json
import re
import httpx
from models.pipeline_state import PipelineState
from tools.subprocess_runner import run_isolated_subprocess
from tools.sandbox_runner import run_sandboxed_subprocess


async def agent_dependency_analyzer(state: PipelineState):
    repo_local_path = state.get("repo_local_path", "")
    findings = []

    if not repo_local_path or not os.path.isdir(repo_local_path):
        raise RuntimeError("Repository checkout unavailable; dependency analysis was not performed.")

    dependencies = []

    req_paths = []
    pkg_paths = []
    pom_paths = []
    gradle_paths = []
    gradle_kts_paths = []
    gomod_paths = []
    cargo_paths = []
    pyproject_paths = []

    for root_dir, dirs, fnames, _ in safe_walk(repo_local_path):
        dirs[:] = [
            d
            for d in dirs
            if d
            not in (
                ".git",
                "node_modules",
                "dist",
                "build",
                "venv",
                ".venv",
                "__pycache__",
                "target",
            )
        ]
        if "requirements.txt" in fnames:
            req_paths.append(os.path.join(root_dir, "requirements.txt"))
        if "pyproject.toml" in fnames:
            pyproject_paths.append(os.path.join(root_dir, "pyproject.toml"))
        if "package.json" in fnames:
            pkg_paths.append(os.path.join(root_dir, "package.json"))
        if "pom.xml" in fnames:
            pom_paths.append(os.path.join(root_dir, "pom.xml"))
        if "build.gradle" in fnames:
            gradle_paths.append(os.path.join(root_dir, "build.gradle"))
        if "build.gradle.kts" in fnames:
            gradle_kts_paths.append(os.path.join(root_dir, "build.gradle.kts"))
        if "go.mod" in fnames:
            gomod_paths.append(os.path.join(root_dir, "go.mod"))
        if "Cargo.toml" in fnames:
            cargo_paths.append(os.path.join(root_dir, "Cargo.toml"))

    # PEP 621 manifests are common in uv projects, including the Setu test target.
    # Query OSV only for exact pins: a range is not an installed version.
    for manifest in pyproject_paths:
        try:
            try:
                import tomllib
            except ImportError:
                import tomli as tomllib
            from packaging.requirements import Requirement, InvalidRequirement
            with open_safe(repo_local_path, manifest, "r", encoding="utf-8") as f:
                project = tomllib.loads(f.read()).get("project", {})
            for raw in project.get("dependencies", []):
                try:
                    requirement = Requirement(raw)
                except InvalidRequirement:
                    continue
                pins = [s.version for s in requirement.specifier
                        if s.operator == "==" and "*" not in s.version]
                dependencies.append({
                    "name": requirement.name,
                    "version": pins[0] if len(pins) == 1 else "unknown",
                    "ecosystem": "PyPI",
                    "file": os.path.relpath(manifest, repo_local_path).replace("\\", "/"),
                })
        except (OSError, ValueError, TypeError) as e:
            print(f"[DependencyAnalyzer] Failed to parse pyproject.toml: {e}")

    for req_path in req_paths:
        with open_safe(repo_local_path, req_path, "r") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                try:
                    from packaging.requirements import Requirement
                    requirement = Requirement(line)
                    pkg = requirement.name
                    pins = [pin.version for pin in requirement.specifier if pin.operator == "==" and "*" not in pin.version]
                    ver = pins[0] if len(pins) == 1 else "unknown"
                    if pkg:
                        dependencies.append(
                            {"name": pkg, "version": ver, "ecosystem": "PyPI",
                             "file": os.path.relpath(req_path, repo_local_path).replace("\\", "/")}
                        )
                except (ValueError, IndexError) as e:
                    print(
                        f"[DependencyAnalyzer] Skipping malformed line: {line!r} ({e})"
                    )

    for pkg_path in pkg_paths:
        with open_safe(repo_local_path, pkg_path, "r") as f:
            try:
                data = json.load(f)
                lock = {}
                lock_path = os.path.join(os.path.dirname(pkg_path), "package-lock.json")
                try:
                    with open_safe(repo_local_path, lock_path, "r", encoding="utf-8") as locked:
                        lock = json.load(locked)
                except (OSError, ValueError):
                    pass
                for dep_section in ("dependencies", "devDependencies"):
                    deps = data.get(dep_section, {})
                    for pkg, ver in deps.items():
                        ver = resolved_npm_version(pkg, ver, data, lock, dep_section)
                        dependencies.append(
                            {"name": pkg, "version": ver, "ecosystem": "npm",
                             "file": os.path.relpath(pkg_path, repo_local_path).replace("\\", "/")}
                        )
            except Exception as e:
                print(f"[DependencyAnalyzer] Failed to parse package.json: {e}")

    for pom_path in pom_paths:
        import xml.etree.ElementTree as ET

        try:
            with open_safe(repo_local_path, pom_path, "r", encoding="utf-8") as manifest:
                tree = ET.parse(manifest)
            root = tree.getroot()
            ns = ""
            if "}" in root.tag:
                ns = root.tag.split("}")[0] + "}"

            deps_node = root.find(f"{ns}dependencies")
            if deps_node is not None:
                for dep_node in deps_node.findall(f"{ns}dependency"):
                    grp = dep_node.find(f"{ns}groupId")
                    art = dep_node.find(f"{ns}artifactId")
                    ver = dep_node.find(f"{ns}version")

                    if grp is not None and art is not None and ver is not None:
                        version_text = ver.text
                        if version_text and not version_text.startswith("${"):
                            dependencies.append(
                                {
                                    "name": f"{grp.text}:{art.text}",
                                    "version": version_text,
                                    "ecosystem": "Maven",
                                    "file": os.path.relpath(pom_path, repo_local_path).replace("\\", "/"),
                                }
                            )
        except Exception as e:
            print(f"[DependencyAnalyzer] Failed to parse pom.xml: {e}")

    for gpath in gradle_paths + gradle_kts_paths:
        try:
            with open_safe(repo_local_path, gpath, "r", encoding="utf-8") as f:
                gcontent = f.read()
            for match in re.finditer(
                r"""(?:implementation|api|compileOnly|runtimeOnly|testImplementation)\s*(?:\(\s*)?["']([^:"']+):([^:"']+):([^:"']+)["']""",
                gcontent,
            ):
                grp, art, ver = match.groups()
                if not ver.startswith("$"):
                    dependencies.append(
                        {
                            "name": f"{grp}:{art}",
                            "version": ver,
                            "ecosystem": "Maven",
                            "file": os.path.relpath(gpath, repo_local_path).replace("\\", "/"),
                        }
                    )
        except Exception as e:
            print(f"[DependencyAnalyzer] Failed to parse Gradle file: {e}")

    # Parse go.mod for Go dependencies
    for gomod_path in gomod_paths:
        try:
            with open_safe(repo_local_path, gomod_path, "r") as f:
                in_require_block = False
                for line in f:
                    line = line.strip()
                    if line.startswith("require ("):
                        in_require_block = True
                        continue
                    if in_require_block and line == ")":
                        in_require_block = False
                        continue
                    # Handle single-line require: require github.com/pkg v1.2.3
                    if line.startswith("require ") and "(" not in line:
                        parts = line.replace("require ", "").strip().split()
                        if len(parts) >= 2:
                            dependencies.append(
                                {
                                    "name": parts[0],
                                    "version": parts[1].lstrip("v"),
                                    "ecosystem": "Go",
                                    "file": os.path.relpath(gomod_path, repo_local_path).replace("\\", "/"),
                                }
                            )
                    elif in_require_block and line and not line.startswith("//"):
                        # Inside require block: github.com/pkg v1.2.3
                        parts = line.split()
                        if len(parts) >= 2 and not parts[0].startswith("//"):
                            dependencies.append(
                                {
                                    "name": parts[0],
                                    "version": parts[1].lstrip("v"),
                                    "ecosystem": "Go",
                                    "file": os.path.relpath(gomod_path, repo_local_path).replace("\\", "/"),
                                }
                            )
        except Exception as e:
            print(f"[DependencyAnalyzer] Failed to parse go.mod: {e}")

    # Parse Cargo.toml for Rust dependencies
    for cargo_path in cargo_paths:
        try:
            with open_safe(repo_local_path, cargo_path, "r") as f:
                in_deps = False
                for line in f:
                    line = line.strip()
                    if line in (
                        "[dependencies]",
                        "[dev-dependencies]",
                        "[build-dependencies]",
                    ):
                        in_deps = True
                        continue
                    if line.startswith("[") and in_deps:
                        in_deps = False
                        continue
                    if in_deps and "=" in line and not line.startswith("#"):
                        parts = line.split("=", 1)
                        pkg = parts[0].strip()
                        ver_raw = parts[1].strip().strip('"').strip("'")
                        # Handle inline table: { version = "1.0", features = [...] }
                        if ver_raw.startswith("{"):
                            ver_match = re.search(
                                r'version\s*=\s*["\']([^"\']+)["\']', ver_raw
                            )
                            ver = ver_match.group(1) if ver_match else "latest"
                        else:
                            ver = ver_raw.lstrip("^~>=")
                        if pkg:
                            dependencies.append(
                                {"name": pkg, "version": ver, "ecosystem": "crates.io",
                                 "file": os.path.relpath(cargo_path, repo_local_path).replace("\\", "/")}
                            )
        except Exception as e:
            print(f"[DependencyAnalyzer] Failed to parse Cargo.toml: {e}")

    # Parse HTML files for CDN libraries (e.g. unpkg.com, cdn.jsdelivr.net)
    for root_dir, dirs, fnames, _ in safe_walk(repo_local_path):
        dirs[:] = [
            d
            for d in dirs
            if d not in (".git", "node_modules", "dist", "build", "venv")
        ]
        for fname in fnames:
            if fname.endswith(".html"):
                fpath = os.path.join(root_dir, fname)
                rel_path = os.path.relpath(fpath, repo_local_path).replace("\\", "/")
                try:
                    with open_safe(repo_local_path, fpath, "r", encoding="utf-8", errors="ignore") as f:
                        content = f.read()
                    for m in re.finditer(
                        r"https?://(?:cdn\.jsdelivr\.net/npm|unpkg\.com)/([a-zA-Z0-9_-]+)@([0-9.]+)",
                        content,
                    ):
                        dependencies.append(
                            {
                                "name": m.group(1),
                                "version": m.group(2),
                                "ecosystem": "npm",
                                "file": rel_path,
                            }
                        )
                except Exception as e:
                    print(f"Warning: Silent exception caught: {e}")

    def is_outdated(current: str, latest: str) -> bool:
        if current == latest or current in ("latest", "unknown", "*", ""):
            return False
        try:
            c_val = current.lstrip("vV")
            l_val = latest.lstrip("vV")
            c_parts = [int(x) for x in c_val.split(".") if x.isdigit()]
            l_parts = [int(x) for x in l_val.split(".") if x.isdigit()]
            if c_parts and l_parts:
                return l_parts > c_parts
        except Exception as e:
            print(f"Warning: Silent exception caught: {e}")
        return latest != current

    # An ambiguous Maven registry version must not become an upgrade candidate.
    from tools.maven_versions import maven_release_comparison
    ambiguous_maven = []

    # Check for outdated packages against public registries
    async def check_outdated(dep):
        if dep["version"] in ("unknown", "latest", "*", ""):
            return None
        try:
            async with httpx.AsyncClient() as client:
                if dep["ecosystem"] == "PyPI":
                    res = await client.get(
                        f"https://pypi.org/pypi/{dep['name']}/json", timeout=5
                    )
                    if res.status_code == 200:
                        latest = res.json().get("info", {}).get("version")
                        if latest and is_outdated(dep["version"], latest):
                            return latest
                elif dep["ecosystem"] == "npm":
                    res = await client.get(
                        f"https://registry.npmjs.org/{dep['name']}/latest", timeout=5
                    )
                    if res.status_code == 200:
                        latest = res.json().get("version")
                        if latest and is_outdated(dep["version"], latest):
                            return latest
                elif dep["ecosystem"] == "Maven":
                    parts = dep["name"].split(":")
                    if len(parts) >= 2:
                        grp, art = parts[0], parts[1]
                        url = f"https://search.maven.org/solrsearch/select?q=g:{grp}+AND+a:{art}&rows=1&wt=json"
                        res = await client.get(url, timeout=5)
                        if res.status_code == 200:
                            docs = res.json().get("response", {}).get("docs", [])
                            if docs:
                                latest = docs[0].get("latestVersion")
                                if latest:
                                    comparison = maven_release_comparison(dep["version"], latest)
                                    if comparison is True:
                                        return latest
                                    if comparison is None:
                                        ambiguous_maven.append(dep["name"])
                elif dep["ecosystem"] == "Go":
                    res = await client.get(
                        f"https://proxy.golang.org/{dep['name']}/@latest", timeout=5
                    )
                    if res.status_code == 200:
                        data = res.json()
                        latest = data.get("Version", "").lstrip("v")
                        if latest and is_outdated(dep["version"], latest):
                            return latest
                elif dep["ecosystem"] == "crates.io":
                    res = await client.get(
                        f"https://crates.io/api/v1/crates/{dep['name']}",
                        timeout=5,
                        headers={"User-Agent": "CodeSentinel/1.0"},
                    )
                    if res.status_code == 200:
                        latest = res.json().get("crate", {}).get("max_version")
                        if latest and is_outdated(dep["version"], latest):
                            return latest
        except Exception as e:
            print(f"[DependencyAnalyzer] Registry check failed for {dep['name']}: {e}")
        return None

    import asyncio

    outdated_results = await asyncio.gather(*(check_outdated(d) for d in dependencies))

    for dep, latest in zip(dependencies, outdated_results, strict=True):
        if latest:
            file_name = dep.get("file", "requirements.txt")
            if not dep.get("file"):
                if dep["ecosystem"] == "npm":
                    file_name = "package.json"
                elif dep["ecosystem"] == "Maven":
                    file_name = "pom.xml"
                elif dep["ecosystem"] == "Go":
                    file_name = "go.mod"
                elif dep["ecosystem"] == "crates.io":
                    file_name = "Cargo.toml"

            findings.append(
                {
                    "file": file_name,
                    "issue": f"Outdated dependency: {dep['name']} is at {dep['version']}, but latest is {latest}.",
                    "cve": "N/A",
                    "package": dep["name"],
                    "severity": "LOW",
                }
            )

    # Hit OSV API using batch query
    from tools.osv_client import batch_query_osv, fetch_vuln_details

    cves_map = await query_dependency_versions([
        dep for dep in dependencies if dep["version"] not in ("unknown", "latest", "*", "")
    ], batch_query_osv)
    osv_failed = False

    if cves_map is None:
        print("[DependencyAnalyzer] OSV batch query failed completely. Pipeline continuing without OSV data.")
        cves_map = {}
        osv_failed = True

    # Ground supported registry repairs in live data, never model release memory.
    # Restrict automatic candidates to a newer release within the installed major.
    candidates = [{**dep, "version": latest, "original_key": dependency_key(dep)} for dep, latest in zip(dependencies, outdated_results, strict=True)
                  if dep["ecosystem"] in {"npm", "PyPI"} and cves_map.get(dependency_key(dep))
                  and compatible_registry_update(dep["version"], latest)]
    candidate_cves = await query_dependency_versions(candidates, batch_query_osv) if candidates else {}
    safe_releases = {dep["original_key"]: dep["version"] for dep in candidates
                     if candidate_cves is not None and dependency_key(dep) in candidate_cves and not candidate_cves[dependency_key(dep)]}
        
    # Collect all unique vuln IDs to fetch details
    all_vuln_ids = set()
    for dep_cves in cves_map.values():
        for vuln in dep_cves:
            all_vuln_ids.add(vuln.get("id"))

    vuln_details = await fetch_vuln_details(list(all_vuln_ids))

    import subprocess

    for dep in dependencies:
        cves = cves_map.get(dependency_key(dep), [])
        if not cves:
            continue
            
        # A vulnerable manifest dependency is reportable even without a matching
        # source import. Imports may use another name or load indirectly, and a
        # failed git grep (e.g. sandbox ownership) is not evidence of non-use.
        highest_severity = "LOW"
        cve_ids = []
        for vuln in cves:
            vid = vuln.get("id", "Unknown")
            cve_ids.append(vid)
            # Extract severity from full details
            severity = "HIGH"
            full_vuln = vuln_details.get(vid, {})
            severity_arr = full_vuln.get("severity", [])
            if severity_arr:
                for sev_entry in severity_arr:
                    if (
                        isinstance(sev_entry, dict)
                        and sev_entry.get("type") == "CVSS_V3"
                    ):
                        score_str = sev_entry.get("score", "")
                        if ":" in score_str:
                            pass
                        elif score_str:
                            try:
                                cvss_score = float(score_str)
                                if cvss_score >= 9.0:
                                    severity = "CRITICAL"
                                elif cvss_score >= 7.0:
                                    severity = "HIGH"
                                elif cvss_score >= 4.0:
                                    severity = "MEDIUM"
                                else:
                                    severity = "LOW"
                            except ValueError:
                                pass
                        break

            db_spec = full_vuln.get("database_specific", {})
            if db_spec and db_spec.get("severity"):
                severity = db_spec.get("severity").upper()

            # Keep track of highest severity
            severity_levels = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
            if severity_levels.get(severity, 0) > severity_levels.get(
                highest_severity, 0
            ):
                highest_severity = severity

        file_name = dep.get("file", "requirements.txt")
        if not dep.get("file"):
            if dep["ecosystem"] == "npm":
                file_name = "package.json"
            elif dep["ecosystem"] == "Maven":
                file_name = "pom.xml"
            elif dep["ecosystem"] == "Go":
                file_name = "go.mod"
            elif dep["ecosystem"] == "crates.io":
                file_name = "Cargo.toml"

        findings.append(
            {
                "file": file_name,
                "issue": f"Vulnerable dependency: {dep['name']} {dep['version']}. CVEs: {', '.join(cve_ids)}. " +
                         (f"Registry/OSV candidate (compatibility not yet tested): {safe_releases[dependency_key(dep)]}." if dependency_key(dep) in safe_releases else
                          "No clean same-major candidate was verified; manual review is required."),
                "cve": ", ".join(cve_ids),
                "package": dep["name"],
                "severity": highest_severity,
                "ecosystem": dep["ecosystem"],
                "current_version": dep["version"],
                **({"recommended_version": safe_releases[dependency_key(dep)]} if dependency_key(dep) in safe_releases else
                   {"remediation_mode": "manual_review"}),
            }
        )

    graph = state.get("dependency_graph", {})
    cycles = graph.get("eager_cycles", graph.get("cycles", state.get(
        "knowledge_graph", {}
    ).get("dependency_graph_summary", {}).get("cycles", [])))
    for cycle in cycles:
        cycle_str = " -> ".join(cycle)
        findings.append(
            {
                "file": cycle[0] if cycle else "Architecture",
                "issue": f"Circular import detected: {cycle_str}",
                "cve": "N/A",
                "package": "Internal Architecture",
                "severity": "MEDIUM",
            }
        )

    if osv_failed:
        raise RuntimeError("OSV vulnerability scanning failed or was unavailable (Failing closed).")

    unknown_count = sum(dep["version"] in ("unknown", "latest", "*", "") for dep in dependencies)
    notes = [f"Dependency coverage: {len(dependencies) - unknown_count} of {len(dependencies)} discovered dependency declarations had concrete versions checked by OSV."]
    if unknown_count:
        notes.append(f"{unknown_count} dependency declaration(s) lacked concrete versions; their vulnerability status is unknown.")
    if ambiguous_maven:
        notes.append("Maven latest-version comparison unavailable for incompatible or ambiguous version schemes: "
                     + ", ".join(sorted(set(ambiguous_maven))) + ". Vulnerability checks are independent of this advisory.")
    result = {"dependency_findings": findings, "osv_failed": osv_failed, "dependency_scan_notes": notes}
    if state.get("_collect_scan_coverage") is True:
        result["clean_dependency_pins"] = [
            (dep.get("file"), dep["ecosystem"], dep["name"], dep["version"])
            for dep in dependencies if dependency_key(dep) in cves_map and not cves_map[dependency_key(dep)]
        ]
    return result


def resolved_npm_version(name, declared, manifest, lock, section):
    root = lock.get("packages", {}).get("", {})
    if root.get(section, {}) == manifest.get(section, {}):
        entry = lock.get("packages", {}).get("node_modules/" + name, {})
        version = entry.get("version", "")
        if re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", version):
            return version
    return declared if isinstance(declared, str) and re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", declared) else "unknown"


def compatible_registry_update(current, latest):
    if not all(isinstance(v, str) and re.fullmatch(r"\d+\.\d+\.\d+", v) for v in (current, latest)):
        return False
    before, after = tuple(map(int, current.split("."))), tuple(map(int, latest.split(".")))
    return before[0] == after[0] and after > before


def dependency_key(dependency):
    return dependency['ecosystem'], dependency['name'], dependency['version']


async def query_dependency_versions(packages, query):
    # The OSV adapter keys responses by name. Keep ecosystems and concurrently
    # installed versions in separate batches so one result cannot overwrite another.
    buckets = []
    for package in packages:
        for bucket in buckets:
            if bucket[0]['ecosystem'] == package['ecosystem'] and all(item['name'] != package['name'] for item in bucket):
                bucket.append(package)
                break
        else:
            buckets.append([package])
    responses = await asyncio.gather(*(query(bucket) for bucket in buckets))
    result = {}
    for bucket, response in zip(buckets, responses, strict=True):
        if response is None or any(package['name'] not in response for package in bucket):
            return None
        result.update({dependency_key(package): response[package['name']] for package in bucket})
    return result
