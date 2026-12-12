"""Verify queuing and promotion without starting the user's service."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from websockets.asyncio.server import unix_serve
from update_shared import activate, check, restart_idle, service_process_if_idle, version


class SharedUpdatesTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library = root / "managed"
        self.library.mkdir()
        self.sources = root / "extensions"
        self.sources.mkdir()
        self.active = self.binary(self.library, "0.173.0-alpha.4.1")
        self.queued = self.library / "codex-next"
        self.output = self.enterContext(redirect_stdout(io.StringIO()))

    @staticmethod
    def binary(directory, release):
        path = directory / "codex"
        path.write_text(f"#!/bin/sh\nprintf 'codex-cli {release}\\n'\n")
        path.chmod(0o700)
        return path

    def candidate(self, name, release):
        directory = self.sources / name
        directory.mkdir()
        return self.binary(directory, release)

    def test_candidate_is_independent_and_only_activated_on_service_start(self):
        candidate = self.candidate("vscode", "0.176.0-alpha.10")
        helper = candidate.with_name("codex-code-mode-host")
        helper.write_text("matching sidecar")
        desktop = self.candidate("chatgpt", "0.171.0-alpha.13")
        verify = AsyncMock()
        with patch("update_shared.installed_sources", return_value=[candidate, desktop]), \
             patch("update_shared.verify", verify):
            check(self.library)
            check(self.library)  # An unchanged installation does not rerun the probe.
        verify.assert_awaited_once_with(self.queued.resolve())
        self.assertEqual(version(self.active)[:3], (0, 173, 0))
        candidate.unlink()
        helper.unlink()
        self.assertEqual(self.queued.resolve().with_name(helper.name).read_text(), "matching sidecar")
        activate(self.library)
        self.assertEqual(version(self.active)[:3], (0, 176, 0))
        self.assertEqual(version(self.library / "codex-previous")[:3], (0, 173, 0))
        self.assertFalse(self.queued.exists())

    def test_rejected_update_keeps_the_existing_backend(self):
        candidate = self.candidate("desktop", "0.176.0")
        verify = AsyncMock(side_effect=[RuntimeError("desktop adapter rejected"), None])
        with patch("update_shared.installed_sources", return_value=[candidate]), \
             patch("update_shared.verify", verify):
            check(self.library)
        self.assertEqual(verify.await_count, 2)
        self.assertIn("desktop adapter rejected", self.output.getvalue())
        self.assertEqual(version(self.active)[:3], (0, 173, 0))
        self.assertFalse(self.queued.exists())
        self.assertEqual(list(self.library.glob("release-*")), [])

    def test_unknown_launch_cannot_fall_back_to_a_private_backend(self):
        root = Path(__file__).resolve().parent
        for adapter in ("codex-shared", "codex-desktop-shared"):
            with self.subTest(adapter=adapter):
                result = subprocess.run([root / "bin" / adapter, "app-server", "--new-mode"],
                                        capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 2)
                self.assertIn("Unsupported", result.stderr)


class IdleCutoverTests(unittest.IsolatedAsyncioTestCase):
    def test_legacy_code_mode_host_does_not_block_idle_cutover(self):
        base = "/extensions/removed/bin"
        with patch("update_shared.service_processes", return_value=("1", {"1", "2"})), \
             patch("update_shared.os.readlink", side_effect=[f"{base}/codex (deleted)",
                                                           f"{base}/codex-code-mode-host (deleted)"]):
            self.assertEqual(service_process_if_idle("legacy"), "1")
        with patch("update_shared.service_processes", return_value=("1", {"1", "2"})), \
             patch("update_shared.os.readlink", side_effect=[f"{base}/codex", "/usr/bin/python"]):
            self.assertIsNone(service_process_if_idle("legacy"))

    async def test_loaded_thread_defers_restart_and_restores_socket_permissions(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        target = directory / "bound.sock"
        socket_path = directory / "app.sock"
        socket_path.symlink_to(target)
        (directory / "codex-next").touch()

        async def server(socket):
            async for raw in socket:
                message = json.loads(raw)
                if message["method"] == "initialize":
                    await socket.send('{"id":1,"result":{}}')
                elif message["method"] == "thread/loaded/list":
                    self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0)
                    await socket.send('{"id":2,"result":{"data":["loaded-thread"]}}')

        async with unix_serve(server, path=str(target)):
            initial_mode = stat.S_IMODE(target.stat().st_mode)
            with patch("update_shared.service_process_if_idle", return_value="1234"), \
                 patch("update_shared.asyncio.create_subprocess_exec", new_callable=AsyncMock) as restart, \
                 redirect_stdout(io.StringIO()):
                await restart_idle(directory, socket_path)
            restart.assert_not_awaited()
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), initial_mode)
