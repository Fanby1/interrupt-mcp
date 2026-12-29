import json
from pathlib import Path
import tempfile
import unittest

from interrupt_v2 import evidence


class TerminalEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.binary = self.home / "codex-test"
        self.binary.write_bytes(b"test-build")
        self.manifest = self.home / "services.json"
        self.manifest.write_text(json.dumps(dict(codex=str(self.binary))))
        self.build = evidence.fingerprint(self.binary)
        self.services = {role: dict(state="ready", implementation=self.build["implementation"])
                         for role in ("session", "delivery")}
        self.services["session"]["codex_sha256"] = self.build["codex"]

    def state(self):
        return evidence.report(self.home, self.services)["state"]

    def test_only_matching_build_and_session(self):
        self.assertEqual(self.state(), "untested")
        evidence.record(self.home, self.build, self.binary)
        self.assertEqual(self.state(), "verified_in_isolation")
        before = evidence.begin(self.home, self.binary)
        self.assertEqual(self.state(), "incomplete")
        evidence.record(self.home, before, self.binary)
        self.services["delivery"]["implementation"] = "old"
        self.assertEqual(self.state(), "unmatched")
        self.binary.write_bytes(b"replacement")
        self.assertEqual(self.state(), "stale")
        with self.assertRaises(ValueError):
            evidence.record(self.home, self.build, self.binary)

    def test_malformed_or_other_launch_mode(self):
        evidence.record(self.home, self.build, self.binary)
        self.manifest.write_text(json.dumps(dict(codex=str(self.binary), vscode=True)))
        self.assertEqual(self.state(), "unmatched")
        (self.home / "terminal-probe.json").write_text("{")
        self.assertEqual(self.state(), "unavailable")

    def test_gui_components_and_running_mode_must_match(self):
        from unittest.mock import patch
        import sys
        extension = self.home / "extension"
        extension.mkdir()
        source = extension / "script.js"
        source.write_text("first")
        self.enterContext(patch.object(evidence, "gui_files", return_value=[extension]))
        self.manifest.write_text(json.dumps(dict(codex=str(self.binary), python=sys.executable, vscode=True)))
        def state():
            return evidence.report(self.home, self.services, "vscode")["state"]

        before = evidence.begin(self.home, self.binary, "vscode")
        self.assertEqual(state(), "incomplete")
        evidence.record(self.home, before, self.binary, "vscode")
        self.assertEqual(state(), "unmatched")
        self.services["session"]["vscode"] = True
        self.assertEqual(state(), "verified_in_isolation")
        self.assertEqual(self.state(), "untested")
        self.assertEqual(evidence.report(self.home, self.services, "desktop")["state"], "untested")
        source.write_text("replacement")
        self.assertEqual(state(), "stale")
        before = evidence.begin(self.home, self.binary, "vscode")
        source.write_text("updated again")
        with self.assertRaises(ValueError):
            evidence.record(self.home, before, self.binary, "vscode")
        self.assertEqual(state(), "incomplete")
