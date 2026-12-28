import unittest

from tools.maven_versions import maven_release_comparison


class MavenVersionComparisonTests(unittest.TestCase):
    def test_timestamp_is_not_a_comparable_release(self):
        self.assertIsNone(maven_release_comparison("2.6", "20030203.000550"))
        self.assertIsNone(maven_release_comparison("20030203.000550", "2.21.0"))

    def test_numeric_release_and_known_variants(self):
        self.assertTrue(maven_release_comparison("2.6", "2.21.0"))
        self.assertTrue(maven_release_comparison("28.0-jre", "33.4.8-jre"))
        self.assertFalse(maven_release_comparison("33.4.8-jre", "28.0-jre"))
        self.assertFalse(maven_release_comparison("2.6", "2.6.0-Final"))

    def test_ambiguous_qualifiers_and_variants(self):
        for version in ("3.0-SNAPSHOT", "3.0-rc1", "3.0-android", "latest", "[2.0,3.0)"):
            self.assertIsNone(maven_release_comparison("2.6-jre", version))

    def test_registry_advisory_skips_timestamp_but_preserves_osv(self):
        import asyncio
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import AsyncMock, patch
        from agents.dependency_analyzer import agent_dependency_analyzer

        with TemporaryDirectory() as temp:
            Path(temp, "pom.xml").write_text(
                "<project><dependencies>"
                "<dependency><groupId>example</groupId><artifactId>legacy</artifactId>"
                "<version>2.6</version></dependency>"
                "<dependency><groupId>example</groupId><artifactId>variant</artifactId>"
                "<version>28.0-jre</version></dependency></dependencies></project>"
            )
            async def registry(url, **kwargs):
                version = "20030203.000550" if "legacy" in url else "33.4.8-jre"
                return type("Response", (), {"status_code": 200, "json": lambda self: {
                    "response": {"docs": [{"latestVersion": version}]}}})()

            async def osv(dependencies):
                return {d["name"]: [{"id": "TEST-legacy"}] if d["name"] == "example:legacy" else []
                        for d in dependencies}

            client = AsyncMock()
            client.__aenter__.return_value = client
            client.get.side_effect = registry
            with patch("httpx.AsyncClient", return_value=client), \
                 patch("tools.osv_client.batch_query_osv", side_effect=osv), \
                 patch("tools.osv_client.fetch_vuln_details", new=AsyncMock(return_value={})):
                result = asyncio.run(agent_dependency_analyzer({"repo_local_path": temp}))
            findings = result["dependency_findings"]
            self.assertTrue(any(f.get("package") == "example:legacy" and f.get("cve") != "N/A" for f in findings))
            self.assertFalse(any("20030203.000550" in f["issue"] for f in findings))
            self.assertTrue(any("33.4.8-jre" in f["issue"] for f in findings))
            self.assertTrue(any("ambiguous version schemes: example:legacy" in note
                                for note in result["dependency_scan_notes"]))
