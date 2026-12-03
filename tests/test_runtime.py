"""
Tests for pcaid.runtime: persistent cache, unload policy and session state.

Run from the project root:
    python -m unittest discover -s tests -v
"""
import json
import os
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path

from pcaid.ollama_client import OllamaClient, OllamaError
from pcaid.runtime import Lifecycle, _pid_start_time
from fake_ollama import FakeOllama

MODEL = "qwen3.5:4b"


class _StubClient:
    """Minimal lifecycle client for concurrency tests (no HTTP server)."""

    def __init__(self):
        self.models = set()
        self.pulls = []
        self.pull_started = threading.Event()
        self.release = threading.Event()
        self.block_pull = False
        self._lock = threading.Lock()

    def has_model(self, tag):
        with self._lock:
            return tag in self.models

    def pull(self, tag, on_progress=None):
        with self._lock:
            self.pulls.append(tag)
        self.pull_started.set()
        if self.block_pull:
            self.release.wait(timeout=5)
        with self._lock:
            self.models.add(tag)

    def unload(self, tag):
        pass


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.TemporaryDirectory()
        self.addCleanup(self.state.cleanup)
        self.state_dir = Path(self.state.name) / "state"

    def start(self, **options):
        fake = FakeOllama(**options).start()
        self.addCleanup(fake.stop)
        return fake, OllamaClient(fake.url)

    def lifecycle(self, client, **options):
        return Lifecycle(client, state_dir=str(self.state_dir), out=lambda text: None, **options)

    def registry(self):
        return json.loads((self.state_dir / "sessions.json").read_text(encoding="utf-8"))

    def test_existing_model_is_not_downloaded(self):
        fake, client = self.start()
        life = self.lifecycle(client)
        downloaded = life.prepare(MODEL)
        self.assertFalse(downloaded)
        self.assertEqual(fake.pull_requests(), [])
        self.assertTrue(self.state_dir.joinpath("sessions.json").exists())

    def test_missing_model_is_downloaded_and_kept(self):
        fake, client = self.start(models=())
        life = self.lifecycle(client)
        downloaded = life.prepare(MODEL)
        self.assertTrue(downloaded)
        self.assertTrue(client.has_model(MODEL))
        self.assertEqual(fake.pull_requests()[0]["model"], MODEL)
        registry = self.registry()
        self.assertEqual(len(registry["sessions"]), 1)
        entry = next(iter(registry["sessions"].values()))
        self.assertEqual(entry["tag"], MODEL)
        self.assertEqual(entry["pid"], os.getpid())

    def test_download_error_is_explained(self):
        _, client = self.start(models=(), pull_error="no space left")
        life = self.lifecycle(client)
        with self.assertRaisesRegex(OllamaError, "Could not download"):
            life.prepare(MODEL)
        self.assertFalse((self.state_dir / "sessions.json").exists())

    def test_no_download_flag(self):
        _, client = self.start(models=())
        life = self.lifecycle(client)
        with self.assertRaisesRegex(OllamaError, "downloads are disabled"):
            life.prepare(MODEL, allow_download=False)

    def test_finish_never_deletes_a_downloaded_model(self):
        fake, client = self.start(models=())
        life = self.lifecycle(client)
        downloaded = life.prepare(MODEL)
        life.finish(MODEL, downloaded)
        self.assertTrue(client.has_model(MODEL))
        self.assertEqual(fake.delete_requests(), [])
        self.assertEqual(fake.unload_requests(), [])

    def test_finish_does_not_delete_a_preexisting_model(self):
        fake, client = self.start()
        life = self.lifecycle(client)
        life.prepare(MODEL)
        life.finish(MODEL, downloaded=False)
        self.assertTrue(client.has_model(MODEL))
        self.assertEqual(fake.delete_requests(), [])

    def test_keep_model_is_accepted_and_changes_nothing(self):
        fake, client = self.start(models=())
        life = self.lifecycle(client, keep_model=True)
        downloaded = life.prepare(MODEL)
        life.finish(MODEL, downloaded)
        self.assertTrue(client.has_model(MODEL))
        self.assertEqual(fake.delete_requests(), [])

    def test_keep_loaded_is_accepted_and_is_the_default(self):
        fake, client = self.start()
        life = self.lifecycle(client, keep_loaded=True)
        life.prepare(MODEL)
        life.finish(MODEL, downloaded=False)
        self.assertEqual(fake.unload_requests(), [])

    def test_unload_flag_unloads_when_no_one_else_uses_the_model(self):
        fake, client = self.start()
        life = self.lifecycle(client, unload=True)
        life.prepare(MODEL)
        life.finish(MODEL)
        self.assertEqual(len(fake.unload_requests()), 1)

    def test_unload_is_skipped_when_another_live_session_uses_the_model(self):
        fake, client = self.start()
        first = self.lifecycle(client, unload=True)
        first.prepare(MODEL)
        second = self.lifecycle(client)
        second.prepare(MODEL)
        self.assertTrue(first.in_use(MODEL))
        first.finish(MODEL)
        self.assertEqual(fake.unload_requests(), [])
        second.finish(MODEL)
        self.assertFalse(first.in_use(MODEL))

    def test_stale_registry_record_is_removed_without_touching_the_model(self):
        _, client = self.start()
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "sessions.json").write_text(json.dumps({
            "sessions": {
                "999999-1-dead": {"tag": MODEL, "pid": 999999,
                                  "started": time.time() - 3600},
            }
        }), encoding="utf-8")
        messages = self.lifecycle(client).sweep_orphans()
        self.assertTrue(messages)
        self.assertTrue(client.has_model(MODEL))
        self.assertFalse(self.registry()["sessions"])

    def test_live_registry_record_is_left_alone(self):
        _, client = self.start()
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "sessions.json").write_text(json.dumps({
            "sessions": {
                "live": {"tag": MODEL, "pid": os.getpid(),
                         "started": time.time()},
            }
        }), encoding="utf-8")
        life = self.lifecycle(client)
        self.assertEqual(life.sweep_orphans(), [])
        self.assertIn("live", self.registry()["sessions"])
        self.assertTrue(client.has_model(MODEL))

    def test_legacy_orphan_marker_is_cleared_but_deletes_nothing(self):
        fake, client = self.start(models=())
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "active.json").write_text(json.dumps({
            "tag": MODEL, "downloaded": True, "pid": 999999, "started": time.time() - 3600,
        }), encoding="utf-8")
        fake.models.append(MODEL)
        life = self.lifecycle(client)
        messages = life.sweep_orphans()
        self.assertTrue(messages)
        self.assertTrue(client.has_model(MODEL))
        self.assertEqual(fake.delete_requests(), [])
        self.assertFalse((self.state_dir / "active.json").exists())

    def test_broken_legacy_marker_is_ignored(self):
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "active.json").write_text("not json", encoding="utf-8")
        _, client = self.start()
        self.lifecycle(client).sweep_orphans()
        self.assertFalse((self.state_dir / "active.json").exists())
        self.assertTrue(client.has_model(MODEL))

    def test_registry_update_is_atomic_and_survives_a_broken_file(self):
        _, client = self.start()
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "sessions.json").write_text("not json", encoding="utf-8")
        life = self.lifecycle(client)
        life.prepare(MODEL)
        self.assertEqual(len(self.registry()["sessions"]), 1)
        self.assertFalse((self.state_dir / "sessions.tmp").exists())

    def test_two_sessions_prepare_the_same_model_only_once(self):
        client = _StubClient()
        client.block_pull = True
        first = Lifecycle(client, state_dir=str(self.state_dir), out=lambda text: None)
        second = Lifecycle(client, state_dir=str(self.state_dir), out=lambda text: None)
        results = {}

        def run(life, key):
            results[key] = life.prepare(MODEL)

        one = threading.Thread(target=run, args=(first, "first"))
        one.start()
        self.assertTrue(client.pull_started.wait(timeout=2))
        two = threading.Thread(target=run, args=(second, "second"))
        two.start()
        time.sleep(0.1)
        self.assertEqual(len(client.pulls), 1, "the second session started a second pull")
        client.release.set()
        one.join(timeout=5)
        two.join(timeout=5)
        self.assertEqual(len(client.pulls), 1)
        self.assertEqual(sorted(results.values()), [False, True])

    def test_reused_pid_is_not_treated_as_a_live_session(self):
        _, client = self.start()
        actual_start = _pid_start_time(os.getpid())
        if actual_start is None:
            self.skipTest("this platform does not expose a process start time")
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "sessions.json").write_text(json.dumps({
            "sessions": {
                "reused": {"tag": MODEL, "pid": os.getpid(),
                           "pid_start": actual_start + 1, "started": time.time()},
            }
        }), encoding="utf-8")
        life = self.lifecycle(client)
        self.assertFalse(life.in_use(MODEL))
        life.sweep_orphans()
        self.assertFalse(self.registry()["sessions"])

    def test_state_folder_is_owner_only(self):
        if os.name == "nt":
            self.skipTest("POSIX permission bits are not meaningful on Windows")
        _, client = self.start()
        self.lifecycle(client)
        mode = stat.S_IMODE(self.state_dir.stat().st_mode)
        self.assertEqual(mode, 0o700)

    def test_registry_and_lock_files_are_owner_only(self):
        if os.name == "nt":
            self.skipTest("POSIX permission bits are not meaningful on Windows")
        _, client = self.start()
        life = self.lifecycle(client)
        life.prepare(MODEL)
        registry = self.state_dir / "sessions.json"
        self.assertEqual(stat.S_IMODE(registry.stat().st_mode), 0o600)
        locks = list(self.state_dir.glob("*.lock"))
        self.assertTrue(locks)
        for path in locks:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
