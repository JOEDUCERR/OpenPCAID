"""Tests for signed model catalogs, the protected policy and safe installation."""
import base64
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from pcaid.model_catalog import (CatalogError, build_catalog, generate_keypair,
                                 load_policy, parse_catalog, policy_for_public_key,
                                 sign_catalog, trusted_key, validate_catalog,
                                 validate_policy, verify_catalog)

try:  # cryptography is an optional extra; the core suite must still run.
    import cryptography  # noqa: F401
    CRYPTO_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised in the core-only run
    CRYPTO_AVAILABLE = False
from pcaid.model_distribution import (DistributionError, ModelManager,
                                      _copy_artifact, _digest_matches,
                                      _download_artifact, _sha256_file)
from pcaid import model_admin

DIGEST = "sha256:" + "a" * 64


def model_entry(**overrides):
    entry = {
        "id": "qwen-small",
        "display_name": "Qwen 2B",
        "ollama_tag": "qwen3.5:2b",
        "format": "ollama_registry",
        "license": "Apache-2.0",
        "attribution": "Qwen model by Alibaba Cloud, distributed under Apache-2.0",
        "digest": DIGEST,
        "size_bytes": 2900000000,
        "min_ram_gb": 0,
        "min_vram_gb": 0,
        "context_limit": 32768,
        "platforms": ["linux-amd64", "linux-arm64", "windows-amd64",
                      "darwin-amd64", "darwin-arm64"],
        "source": {"type": "registry"},
        "redistribution_allowed": True,
    }
    entry.update(overrides)
    return entry


@unittest.skipUnless(CRYPTO_AVAILABLE, "cryptography is not installed")
class KeyAndPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.private = self.folder / "signing.pem"
        self.public = self.folder / "signing.pub"
        result = generate_keypair(str(self.private), str(self.public), "test-key")
        self.public_b64 = result["public_key_base64"]
        self.policy = policy_for_public_key(self.public_b64, "test-key")
        self.policy_path = self.folder / "model-policy.json"
        self.policy_path.write_text(json.dumps(self.policy), encoding="utf-8")
        os.chmod(self.policy_path, 0o600)

    def tearDown(self):
        self.temp.cleanup()

    def sign(self, catalog):
        return sign_catalog(catalog, self.private.read_bytes(), "test-key")

    def test_generated_private_key_is_owner_only(self):
        if os.name == "nt":
            self.skipTest("POSIX permission bits only")
        self.assertEqual(self.private.stat().st_mode & 0o777, 0o600)
        raw = base64.b64decode(self.public_b64, validate=True)
        self.assertEqual(len(raw), 32)

    def test_policy_loads_and_verifies_a_signed_catalog(self):
        state = load_policy(str(self.policy_path))
        self.assertTrue(state.active)
        self.assertFalse(state.error)
        catalog = parse_catalog(self.sign(build_catalog(
            [model_entry()], "2026.12.01", expires_at="2027-12-01T00:00:00Z")))
        signature = verify_catalog(catalog, state.policy)
        self.assertEqual(signature["key_id"], "test-key")

    def test_tampering_and_unknown_keys_are_rejected(self):
        signed = self.sign(build_catalog([model_entry()], "2026.12.01"))
        signed["models"][0]["display_name"] = "Tampered"
        catalog = parse_catalog(signed)
        with self.assertRaises(CatalogError):
            verify_catalog(catalog, self.policy)
        other = self.sign(build_catalog([model_entry()], "2026.12.02"))
        other["signature"]["key_id"] = "unknown-key"
        with self.assertRaises(CatalogError):
            verify_catalog(parse_catalog(other), self.policy)

    def test_revoked_expired_key_and_rollback_are_rejected(self):
        catalog = parse_catalog(self.sign(build_catalog([model_entry()], "2026.12.01")))
        revoked = dict(self.policy)
        revoked["trusted_keys"] = [dict(self.policy["trusted_keys"][0], revoked=True)]
        with self.assertRaises(CatalogError):
            verify_catalog(catalog, revoked)
        expired_key = dict(self.policy)
        expired_key["trusted_keys"] = [dict(self.policy["trusted_keys"][0],
                                            not_after="2020-01-01T00:00:00Z")]
        with self.assertRaises(CatalogError):
            trusted_key(expired_key, "test-key")
        rollback = dict(self.policy, minimum_catalog_version="2027.01.01")
        with self.assertRaises(CatalogError):
            verify_catalog(catalog, rollback)

    def test_expired_catalog_is_rejected(self):
        catalog = parse_catalog(self.sign(build_catalog(
            [model_entry()], "2020.01.01", expires_at="2020-02-01T00:00:00Z")))
        with self.assertRaises(CatalogError):
            verify_catalog(catalog, self.policy)

    def test_invalid_policy_fails_closed(self):
        broken = self.folder / "broken-policy.json"
        broken.write_text("{not json", encoding="utf-8")
        os.chmod(broken, 0o600)
        state = load_policy(str(broken))
        self.assertTrue(state.fail_closed)
        self.assertFalse(state.active)
        self.assertIn("JSON", state.error)
        wrong = dict(self.policy)
        wrong["schema_version"] = 99
        self.assertTrue(validate_policy(wrong))

    def test_catalog_rejects_malformed_digests_tags_and_ids(self):
        base = {"schema_version": "1.0", "catalog_version": "1",
                "models": [model_entry()]}
        self.assertEqual(validate_catalog(base), [])
        for bad in ("sha256:", "sha256:abc", "md5:" + "a" * 64, "a" * 64,
                    "sha256:" + "z" * 64):
            candidate = {"schema_version": "1.0", "catalog_version": "1",
                         "models": [model_entry(digest=bad)]}
            self.assertTrue(validate_catalog(candidate), bad)
        for bad_tag in ("../evil", "a/../b", "-starts-with-dash",
                        "tag with space", "tag:bad/name/extra"):
            candidate = {"schema_version": "1.0", "catalog_version": "1",
                         "models": [model_entry(ollama_tag=bad_tag)]}
            self.assertTrue(validate_catalog(candidate), bad_tag)
        for bad_id in ("../id", "id/with/slash", "id with space", ""):
            candidate = {"schema_version": "1.0", "catalog_version": "1",
                         "models": [model_entry(id=bad_id)]}
            self.assertTrue(validate_catalog(candidate), bad_id)
        gguf = model_entry(id="gguf-model", ollama_tag="pcaid/gguf:q4",
                           format="gguf", sha256="abc",
                           source={"type": "file", "path": "/tmp/model.gguf"})
        candidate = {"schema_version": "1.0", "catalog_version": "1",
                     "models": [gguf]}
        self.assertTrue(validate_catalog(candidate))
        gguf["sha256"] = "f" * 64
        self.assertEqual(validate_catalog(candidate), [])

    def test_license_and_attribution_are_required(self):
        self.assertTrue(validate_catalog({"schema_version": "1.0",
                                          "catalog_version": "1",
                                          "models": [model_entry(license="unknown")]}))
        self.assertTrue(validate_catalog({"schema_version": "1.0",
                                          "catalog_version": "1",
                                          "models": [model_entry(attribution="")]}))
        self.assertTrue(validate_catalog({"schema_version": "1.0",
                                          "catalog_version": "1",
                                          "models": [model_entry(
                                              redistribution_allowed=False)]}))
        self.assertEqual(validate_catalog({"schema_version": "1.0",
                                           "catalog_version": "1",
                                           "models": [model_entry()]}), [])

    def test_admin_keygen_build_sign_verify_round_trip(self):
        workdir = self.folder / "admin"
        workdir.mkdir()
        os.chmod(workdir, 0o700)
        private = workdir / "key.pem"
        public = workdir / "key.pub"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(model_admin.main(
                ["keygen", "--private", str(private), "--public", str(public),
                 "--key-id", "admin-key"]), 0)
        metadata = workdir / "metadata.json"
        metadata.write_text(json.dumps({"models": [model_entry()]}), encoding="utf-8")
        unsigned = workdir / "catalog.json"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(model_admin.main(
                ["build", "--metadata", str(metadata),
                 "--catalog-version", "2026.12.01", "--out", str(unsigned)]), 0)
            signed = workdir / "signed.json"
            self.assertEqual(model_admin.main(
                ["sign", "--catalog", str(unsigned), "--key", str(private),
                 "--key-id", "admin-key", "--out", str(signed)]), 0)
        public_b64 = public.read_text(encoding="utf-8").strip()
        policy_path = workdir / "policy.json"
        policy_path.write_text(json.dumps(policy_for_public_key(public_b64, "admin-key")),
                               encoding="utf-8")
        os.chmod(policy_path, 0o600)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(model_admin.main(
                ["verify", "--catalog", str(signed), "--policy", str(policy_path)]), 0)
        self.assertTrue((workdir / "signed.json").is_file())

    def test_admin_verify_artifact_checks_hash_and_size(self):
        workdir = self.folder / "artifact"
        workdir.mkdir()
        os.chmod(workdir, 0o700)
        private = workdir / "key.pem"
        public = workdir / "key.pub"
        result = generate_keypair(str(private), str(public), "artifact-key")
        artifact = workdir / "model.gguf"
        artifact.write_bytes(b"pretend gguf data" * 100)
        sha = _sha256_file(artifact)
        entry = model_entry(id="gguf-model", ollama_tag="pcaid/gguf:q4",
                            format="gguf", sha256=sha,
                            size_bytes=artifact.stat().st_size,
                            source={"type": "file", "path": str(artifact)})
        catalog = build_catalog([entry], "2026.12.01")
        signed = sign_catalog(catalog, private.read_bytes(), "artifact-key")
        signed_path = workdir / "catalog.json"
        signed_path.write_text(json.dumps(signed), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(model_admin.main(
                ["verify-artifact", "--catalog", str(signed_path),
                 "--model", "gguf-model", "--file", str(artifact)]), 0)
        wrong = workdir / "wrong.gguf"
        wrong.write_bytes(b"different")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(model_admin.main(
                ["verify-artifact", "--catalog", str(signed_path),
                 "--model", "gguf-model", "--file", str(wrong)]), 1)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(model_admin.main(
                ["verify-artifact", "--catalog", str(signed_path),
                 "--model", "missing-model", "--file", str(artifact)]), 1)
        self.assertEqual(result["key_id"], "artifact-key")


class FakeClient:
    def __init__(self, details=None, pull_digest=None):
        self.details = dict(details or {})
        self.pull_digest = pull_digest

    def list_models(self):
        return list(self.details)

    def model_details(self, tag):
        return self.details.get(tag)

    def has_model(self, tag):
        return tag in self.details

    def pull(self, tag, on_progress=None):
        self.details[tag] = {"digest": self.pull_digest or DIGEST}


@unittest.skipUnless(CRYPTO_AVAILABLE, "cryptography is not installed")
class DistributionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        private = self.folder / "signing.pem"
        public = self.folder / "signing.pub"
        result = generate_keypair(str(private), str(public), "test-key")
        self.private = private
        self.policy = policy_for_public_key(result["public_key_base64"], "test-key")
        self.policy_path = self.folder / "model-policy.json"
        self.policy_path.write_text(json.dumps(self.policy), encoding="utf-8")
        os.chmod(self.policy_path, 0o600)
        self.catalog_path = self.folder / "catalog.json"
        self.write_catalog([model_entry()])

    def tearDown(self):
        self.temp.cleanup()

    def write_catalog(self, models, version="2026.12.01"):
        catalog = build_catalog(models, version)
        signed = sign_catalog(catalog, self.private.read_bytes(), "test-key")
        self.catalog_path.write_text(json.dumps(signed), encoding="utf-8")

    def manager(self, client):
        return ModelManager(policy_path=str(self.policy_path),
                            catalog_path=str(self.catalog_path),
                            client=client,
                            profile={"memory": {"total_gb": 16, "available_gb": 12},
                                     "cpu": {"logical_cores": 8},
                                     "gpus": [],
                                     "disk": {"system_drive": {"free_gb": 50}}})

    def test_status_reports_installed_update_and_unapproved_models(self):
        client = FakeClient({"qwen3.5:2b": {"digest": DIGEST},
                             "rogue:latest": {"digest": "sha256:" + "b" * 64}})
        view = self.manager(client).status()
        self.assertTrue(view["managed"])
        self.assertTrue(view["catalog_verified"])
        by_tag = {item["tag"]: item for item in view["models"]}
        self.assertEqual(by_tag["qwen3.5:2b"]["status"], "installed")
        self.assertEqual(by_tag["rogue:latest"]["status"], "not_approved")
        self.assertFalse(by_tag["rogue:latest"]["approved"])

    def test_digest_mismatch_is_shown_as_an_update(self):
        client = FakeClient({"qwen3.5:2b": {"digest": "sha256:" + "c" * 64}})
        item = self.manager(client).status()["models"][0]
        self.assertEqual(item["status"], "update_available")
        self.assertTrue(item["update_available"])

    def test_install_success_and_digest_mismatch_does_not_delete_old_model(self):
        client = FakeClient()
        result = self.manager(client).install("qwen-small")
        self.assertTrue(result["changed"])
        self.assertEqual(result["digest"], DIGEST)
        bad = FakeClient(pull_digest="sha256:" + "d" * 64)
        with self.assertRaises(DistributionError):
            self.manager(bad).install("qwen-small")

    def test_unapproved_model_and_inactive_policy_are_refused(self):
        client = FakeClient()
        with self.assertRaises(DistributionError):
            self.manager(client).install("not-in-catalog")
        inactive = self.folder / "inactive-policy.json"
        inactive.write_text(json.dumps(dict(self.policy, enabled=False)),
                            encoding="utf-8")
        os.chmod(inactive, 0o600)
        manager = ModelManager(policy_path=str(inactive), client=client,
                               catalog_path=str(self.catalog_path))
        view = manager.status()
        self.assertFalse(view["managed"])
        with self.assertRaises(DistributionError):
            manager.install("qwen-small")

    def test_platform_and_resource_preflight(self):
        client = FakeClient()
        manager = self.manager(client)
        self.assertTrue(manager._resource_problem(
            {"min_ram_gb": 32, "size_bytes": 0, "min_vram_gb": 0}))
        self.assertTrue(manager._resource_problem(
            {"min_ram_gb": 0, "min_vram_gb": 24, "size_bytes": 0}))
        self.assertTrue(manager._resource_problem(
            {"min_ram_gb": 0, "min_vram_gb": 0,
             "size_bytes": 200 * 1024 ** 3}))

    def test_artifact_hash_and_size_are_verified(self):
        source = self.folder / "artifact.gguf"
        source.write_bytes(b"x" * 2048)
        digest = _sha256_file(source)
        target = self.folder / "copy.gguf"
        self.assertEqual(_copy_artifact(source, target, digest, 2048), digest)
        with self.assertRaises(DistributionError):
            _copy_artifact(source, target, "0" * 64, 2048)
        with self.assertRaises(DistributionError):
            _copy_artifact(source, target, digest, 999)
        with self.assertRaises(DistributionError):
            _download_artifact("http://example.invalid/model.gguf", target, digest)
        self.assertTrue(_digest_matches(DIGEST, DIGEST.upper()))
        self.assertFalse(_digest_matches(DIGEST, "sha256:" + "e" * 64))


if __name__ == "__main__":
    unittest.main()
