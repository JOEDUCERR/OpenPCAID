"""
Tests for pcaid.runtime: download, unload, deletion and crash cleanup.

Run from the project root:
    python -m unittest discover -s tests -v
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from pcaid.ollama_client import OllamaClient, OllamaError
from pcaid.runtime import Lifecycle
from fake_ollama import FakeOllama

MODEL = "qwen3.5:4b"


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

    def test_existing_model_is_not_downloaded(self):
        fake, client = self.start()
        life = self.lifecycle(client)
        downloaded = life.prepare(MODEL)
        self.assertFalse(downloaded)
        self.assertEqual(fake.pull_requests(), [])
        self.assertTrue((self.state_dir / "active.json").exists())

    def test_missing_model_is_downloaded(self):
        fake, client = self.start(models=())
        life = self.lifecycle(client)
        downloaded = life.prepare(MODEL)
        self.assertTrue(downloaded)
        self.assertTrue(client.has_model(MODEL))
        self.assertEqual(fake.pull_requests()[0]["model"], MODEL)
        marker = json.loads((self.state_dir / "active.json").read_text(encoding="utf-8"))
        self.assertTrue(marker["downloaded"])
        self.assertEqual(marker["tag"], MODEL)

    def test_download_error_is_explained(self):
        _, client = self.start(models=(), pull_error="no space left")
        life = self.lifecycle(client)
        with self.assertRaisesRegex(OllamaError, "Could not download"):
            life.prepare(MODEL)
        self.assertFalse((self.state_dir / "active.json").exists())

    def test_no_download_flag(self):
        _, client = self.start(models=())
        life = self.lifecycle(client)
        with self.assertRaisesRegex(OllamaError, "downloads are disabled"):
            life.prepare(MODEL, allow_download=False)

    def test_finish_unloads_and_deletes_what_we_downloaded(self):
        fake, client = self.start(models=())
        life = self.lifecycle(client)
        downloaded = life.prepare(MODEL)
        life.finish(MODEL, downloaded)
        self.assertEqual(len(fake.unload_requests()), 1)
        self.assertFalse(client.has_model(MODEL))
        self.assertFalse((self.state_dir / "active.json").exists())

    def test_finish_does_not_delete_a_preexisting_model(self):
        fake, client = self.start()
        life = self.lifecycle(client)
        life.prepare(MODEL)
        life.finish(MODEL, downloaded=False)
        self.assertTrue(client.has_model(MODEL))
        self.assertEqual(fake.delete_requests(), [])

    def test_keep_leaves_the_model_on_disk(self):
        fake, client = self.start(models=())
        life = self.lifecycle(client, keep_model=True)
        downloaded = life.prepare(MODEL)
        life.finish(MODEL, downloaded)
        self.assertTrue(client.has_model(MODEL))
        self.assertEqual(fake.delete_requests(), [])

    def test_keep_loaded_skips_the_unload(self):
        _, client = self.start()
        life = self.lifecycle(client, keep_loaded=True)
        life.prepare(MODEL)
        life.finish(MODEL, downloaded=False)
        self.assertEqual(_.unload_requests(), [])

    def test_orphan_marker_removes_a_model_from_a_crashed_run(self):
        fake, client = self.start(models=())
        # Pretend a previous run downloaded the model and was killed.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "active.json").write_text(json.dumps({
            "tag": MODEL, "downloaded": True, "pid": 999999, "started": time.time() - 3600,
        }), encoding="utf-8")
        fake.models.append(MODEL)
        life = self.lifecycle(client)
        messages = life.sweep_orphans()
        self.assertTrue(messages)
        self.assertFalse(client.has_model(MODEL))
        self.assertFalse((self.state_dir / "active.json").exists())

    def test_orphan_marker_for_a_preexisting_model_only_clears_itself(self):
        _, client = self.start()
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "active.json").write_text(json.dumps({
            "tag": MODEL, "downloaded": False, "pid": 999999, "started": time.time() - 3600,
        }), encoding="utf-8")
        life = self.lifecycle(client)
        self.assertEqual(life.sweep_orphans(), [])
        self.assertFalse((self.state_dir / "active.json").exists())
        self.assertTrue(client.has_model(MODEL))

    def test_a_live_session_marker_is_left_alone(self):
        _, client = self.start()
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "active.json").write_text(json.dumps({
            "tag": MODEL, "downloaded": True, "pid": os.getpid(), "started": time.time(),
        }), encoding="utf-8")
        life = self.lifecycle(client)
        self.assertEqual(life.sweep_orphans(), [])
        self.assertTrue((self.state_dir / "active.json").exists())
        self.assertTrue(client.has_model(MODEL))

    def test_a_long_running_live_session_is_never_interrupted(self):
        # A second pcaid starting an hour into the first one must not delete
        # the model the first one is using.
        _, client = self.start()
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "active.json").write_text(json.dumps({
            "tag": MODEL, "downloaded": True, "pid": os.getpid(),
            "started": time.time() - 3600,
        }), encoding="utf-8")
        life = self.lifecycle(client)
        self.assertEqual(life.sweep_orphans(), [])
        self.assertTrue((self.state_dir / "active.json").exists())
        self.assertTrue(client.has_model(MODEL))

    def test_broken_marker_is_ignored(self):
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "active.json").write_text("not json", encoding="utf-8")
        _, client = self.start()
        self.assertEqual(self.lifecycle(client).sweep_orphans(), [])
        self.assertFalse((self.state_dir / "active.json").exists())

    def test_failed_delete_keeps_the_marker_for_the_next_run(self):
        fake, client = self.start(models=())
        life = self.lifecycle(client)
        downloaded = life.prepare(MODEL)
        fake.delete_error = "model is busy"
        life.finish(MODEL, downloaded)
        self.assertTrue((self.state_dir / "active.json").exists())
        self.assertTrue(client.has_model(MODEL))
        # Pretend the process died afterwards; the next run retries the delete.
        marker = self.state_dir / "active.json"
        data = json.loads(marker.read_text(encoding="utf-8"))
        data["pid"] = 999999
        marker.write_text(json.dumps(data), encoding="utf-8")
        fake.delete_error = None
        messages = self.lifecycle(client).sweep_orphans()
        self.assertTrue(messages)
        self.assertFalse(client.has_model(MODEL))
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
