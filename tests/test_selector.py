"""
Tests for pcaid.selector. They use made-up profiles, so no hardware is probed
and no model is needed.

Run from the project root:
    python -m unittest discover -s tests -v
"""
import unittest

from pcaid.profiler import collect_profile
from pcaid.selector import (OUTCOME_CAN_RUN, OUTCOME_NOT_RECOMMENDED,
                            OUTCOME_RECOMMENDED, ModelSettings, ModelSpec,
                            Selection, architecture_kv_bytes, assess_model,
                            estimate_memory, find_model, load_models,
                            read_capacity, select_model, spec_from_ollama)

MODELS, SETTINGS = load_models()
HEADROOM = SETTINGS.disk_headroom_gb


def make_profile(free_ram=8.0, total_ram=16.0, threads=8, free_disk=50.0,
                 gpus=None, internet=True):
    """Build a profile with the same shape profiler.collect_profile() returns."""
    profile = {
        "memory": {"total_gb": total_ram, "available_gb": free_ram},
        "cpu": {"logical_cores": threads},
        "gpus": gpus or [],
        "disk": {"temp_dir": {"free_gb": free_disk}},
    }
    if internet is not None:
        profile["network"] = {"model_hosts_reachable": {"huggingface.co": internet}}
    return profile


def gpu(vendor="NVIDIA", vram_gb=None, unified=False, free_gb=None):
    return {"name": f"{vendor} test GPU", "vendor": vendor,
            "vram_gb": vram_gb, "vram_free_gb": free_gb, "unified_memory": unified}


def choose(profile, preference="auto", ctx=None):
    return select_model(profile, MODELS, preference, SETTINGS, ctx)


class ConfigTests(unittest.TestCase):
    def test_models_json_loads_in_size_order(self):
        self.assertEqual([m.id for m in MODELS], ["tiny", "small", "medium", "large"])
        self.assertGreater(HEADROOM, 0)
        self.assertIsInstance(SETTINGS, ModelSettings)

    def test_tiers_do_not_carry_permission_flags(self):
        for model in MODELS:
            self.assertFalse(hasattr(model, "can_write_commands"))
            self.assertTrue(model.supports_tools)
            self.assertNotIn("min_ram_gb", model.__dataclass_fields__)

    def test_every_tier_has_architecture_metadata(self):
        for model in MODELS:
            architecture = model.architecture
            self.assertGreater(architecture.get("parameters_b"), 0)
            self.assertGreater(architecture.get("kv_bytes_per_token"), 0)
            self.assertGreater(architecture.get("max_context_tokens"), 0)
            self.assertTrue(architecture.get("estimated"))

    def test_find_model_accepts_a_missing_latest_suffix(self):
        self.assertEqual(find_model(MODELS, "qwen3.5:4b").id, "medium")
        self.assertIsNone(find_model(MODELS, "not-a-model"))


class EstimateTests(unittest.TestCase):
    def test_larger_context_needs_a_larger_kv_cache(self):
        cap = make_profile(free_ram=24, total_ram=32, gpus=[gpu("NVIDIA", 12)])
        small = estimate_memory(find_model(MODELS, "qwen3.5:4b"),
                                read_capacity(cap), 4096, SETTINGS)
        large = estimate_memory(find_model(MODELS, "qwen3.5:4b"),
                                read_capacity(cap), 16384, SETTINGS)
        self.assertGreater(large.kv_cache_gb, small.kv_cache_gb)
        self.assertGreater(large.required_gb, small.required_gb)

    def test_breakdown_adds_up(self):
        cap = read_capacity(make_profile(
            free_ram=24, total_ram=32, gpus=[gpu("NVIDIA", 12)]))
        estimate = estimate_memory(find_model(MODELS, "qwen3.5:4b"), cap, 8192, SETTINGS)
        total = (estimate.weights_gb + estimate.kv_cache_gb
                 + estimate.runtime_overhead_gb + estimate.reserve_gb)
        self.assertAlmostEqual(estimate.required_gb, total, places=6)
        self.assertEqual(estimate.mode, "gpu")

    def test_free_vram_is_used_when_available(self):
        cap = read_capacity(make_profile(
            free_ram=24, total_ram=32, gpus=[gpu("NVIDIA", 12, free_gb=2.0)]))
        result = choose(make_profile(free_ram=24, total_ram=32,
                                     gpus=[gpu("NVIDIA", 12, free_gb=2.0)]))
        # With only 2 GB free VRAM, the 9B model cannot sit on the GPU and
        # there is enough RAM for only the smaller tiers.
        self.assertNotEqual(result.model.id, "large")
        self.assertEqual(cap.vram_free_gb, 2.0)


class AutoSelectionTests(unittest.TestCase):
    def test_strong_nvidia_pc_gets_largest_model(self):
        result = choose(make_profile(free_ram=24, total_ram=32, threads=16,
                                     gpus=[gpu("NVIDIA", 12.0)]))
        self.assertEqual(result.model.id, "large")
        self.assertEqual(result.assessments[-1].outcome, OUTCOME_RECOMMENDED)

    def test_amd_laptop_from_real_windows_run(self):
        # Numbers from the first real Windows run: AMD GPU with unknown VRAM,
        # 7.4 GB RAM free, 16 threads, 53 GB disk.
        result = choose(make_profile(
            free_ram=7.4, total_ram=15.3, threads=16, free_disk=53.0,
            gpus=[gpu("AMD", 0.5), gpu("AMD", None)]))
        self.assertEqual(result.model.id, "medium")
        self.assertTrue(any("Qwen3.5 9B" in r and "cannot run" in r
                            for r in result.reasons))
        self.assertTrue(any("Qwen3.5 4B" in r and "6.5 GB" in r
                            for r in result.reasons))

    def test_gpu_lets_a_bigger_model_run_than_ram_alone(self):
        # 4B is a vision model: the GPU estimate includes the CUDA projector
        # reserve, so 9 GB is needed where the old estimate fit in 6 GB.
        result = choose(make_profile(free_ram=3.0, total_ram=8.0, threads=4,
                                     gpus=[gpu("NVIDIA", 9.0)]))
        self.assertEqual(result.model.id, "medium")

    def test_11gb_gpu_does_not_choose_the_9b_vision_model_that_oomed(self):
        # Real profile of the 2026-12-16 failed run: 4 x GTX 1080 Ti, 11 GB
        # cards, one showing 10.9 GB free. Ollama's qwen3.5:9b CUDA vision
        # reserve caused a runtime out-of-memory abort mid-diagnosis.
        profile = make_profile(free_ram=44.2, total_ram=47.0, threads=4,
                               gpus=[gpu("NVIDIA", 11.0, free_gb=10.9)])
        result = choose(profile)
        self.assertEqual(result.model.id, "medium")
        large = find_model(MODELS, "qwen3.5:9b")
        low_cpu = make_profile(free_ram=1.0, total_ram=47.0, threads=4,
                               gpus=[gpu("NVIDIA", 11.0, free_gb=10.9)])
        estimate = estimate_memory(large, read_capacity(low_cpu), 8192, SETTINGS)
        self.assertEqual(estimate.mode, "gpu")
        self.assertGreater(estimate.runtime_overhead_gb, large.runtime_overhead_gb)
        self.assertFalse(estimate.fits)

    def test_gpu_vision_overhead_is_not_added_for_cpu_runs(self):
        large = find_model(MODELS, "qwen3.5:9b")
        cpu = make_profile(free_ram=32.0, total_ram=64.0, threads=16)
        estimate = estimate_memory(large, read_capacity(cpu), 8192, SETTINGS)
        self.assertEqual(estimate.mode, "cpu")
        self.assertAlmostEqual(estimate.runtime_overhead_gb,
                               large.runtime_overhead_gb, places=6)

    def test_apple_silicon_uses_unified_memory(self):
        result = choose(make_profile(free_ram=10.0, total_ram=16.0, threads=8,
                                     gpus=[gpu("Apple", None, unified=True)]))
        self.assertEqual(result.model.id, "medium")

    def test_apple_silicon_with_more_free_memory_gets_the_largest(self):
        result = choose(make_profile(free_ram=14.0, total_ram=16.0, threads=8,
                                     gpus=[gpu("Apple", None, unified=True)]))
        self.assertEqual(result.model.id, "large")

    def test_amd_and_intel_gpus_do_not_count_as_acceleration(self):
        result = choose(make_profile(free_ram=3.0, total_ram=4.5, threads=4,
                                     gpus=[gpu("AMD", 8.0), gpu("Intel", 2.0)]))
        self.assertEqual(result.model.id, "tiny")
        self.assertEqual(result.assessments[0].memory.mode, "cpu")

    def test_few_cpu_threads_hold_the_choice_back(self):
        result = choose(make_profile(free_ram=12.0, total_ram=16.0, threads=2))
        self.assertEqual(result.model.id, "tiny")

    def test_nothing_comfortable_falls_back_to_smallest_with_warning(self):
        result = choose(make_profile(free_ram=5.0, total_ram=16.0, threads=1))
        self.assertEqual(result.model.id, "tiny")
        self.assertTrue(any("threads" in w for w in result.warnings))


class PreferenceTests(unittest.TestCase):
    def test_light_picks_smallest_even_on_a_strong_pc(self):
        result = choose(make_profile(free_ram=24, total_ram=32, threads=16,
                                     gpus=[gpu("NVIDIA", 12.0)]), "light")
        self.assertEqual(result.model.id, "tiny")

    def test_heavy_never_exceeds_what_fits(self):
        result = choose(make_profile(free_ram=7.4, total_ram=15.3, threads=16), "heavy")
        self.assertEqual(result.model.id, "medium")  # the 9B does not fit

    def test_heavy_can_pick_a_slow_model_but_warns(self):
        result = choose(make_profile(free_ram=12.0, total_ram=16.0, threads=2), "heavy")
        self.assertEqual(result.model.id, "large")
        self.assertTrue(any("threads" in w for w in result.warnings))

    def test_unknown_preference_is_rejected(self):
        with self.assertRaises(ValueError):
            choose(make_profile(), "turbo")


class LimitTests(unittest.TestCase):
    def test_too_little_ram_means_no_model(self):
        result = choose(make_profile(free_ram=1.5, total_ram=4.0))
        self.assertIsNone(result.model)
        self.assertTrue(any("smallest" in r and "about" in r for r in result.reasons))

    def test_no_model_even_when_light_is_requested(self):
        self.assertIsNone(choose(make_profile(free_ram=1.5), "light").model)

    def test_unreadable_ram_means_no_model(self):
        result = choose(make_profile(free_ram=None, total_ram=None))
        self.assertIsNone(result.model)

    def test_low_disk_limits_the_choice(self):
        result = choose(make_profile(free_ram=32, total_ram=32, threads=16, free_disk=4.0))
        self.assertEqual(result.model.id, "tiny")
        self.assertTrue(any("disk" in r for r in result.reasons))

    def test_too_little_disk_for_any_model(self):
        self.assertIsNone(choose(make_profile(free_disk=1.0)).model)

    def test_assess_model_reports_three_outcomes(self):
        profile = make_profile(free_ram=7.4, total_ram=15.3, threads=16)
        outcomes = [assess_model(model, profile=profile, settings=SETTINGS).outcome
                    for model in MODELS]
        self.assertEqual(outcomes, [OUTCOME_RECOMMENDED, OUTCOME_RECOMMENDED,
                                    OUTCOME_RECOMMENDED, OUTCOME_NOT_RECOMMENDED])


class ContextTests(unittest.TestCase):
    def test_ctx_is_honoured_in_the_estimate(self):
        profile = make_profile(free_ram=6.25, total_ram=16.0, threads=8)
        small_ctx = choose(profile, ctx=2048)
        large_ctx = choose(profile, ctx=32768)
        self.assertEqual(small_ctx.context_tokens, 2048)
        self.assertEqual(large_ctx.context_tokens, 32768)
        # A large KV cache must not make the estimate shrink.
        self.assertGreater(large_ctx.assessments[0].memory.kv_cache_gb,
                           small_ctx.assessments[0].memory.kv_cache_gb)

    def test_requested_context_is_clamped_for_the_estimate(self):
        model = find_model(MODELS, "qwen3.5:4b")
        profile = make_profile(free_ram=32, total_ram=64)
        result = assess_model(model, profile=profile, settings=SETTINGS,
                              context_tokens=2_000_000)
        self.assertLessEqual(result.memory.context_tokens, model.max_context_tokens)
        self.assertEqual(result.outcome, OUTCOME_CAN_RUN)
        self.assertIn("maximum", result.problem)
        self.assertTrue(result.memory.clamped)

    def test_a_clamped_context_is_reported_as_a_warning(self):
        result = choose(make_profile(free_ram=32, total_ram=64), ctx=2_000_000)
        self.assertTrue(any("clamp" in warning for warning in result.warnings))


class ArchitectureTests(unittest.TestCase):
    def test_kv_bytes_are_computed_from_architecture(self):
        model = find_model(MODELS, "qwen3.5:4b")
        expected = 2 * 8 * 4 * 256 * 2  # K+V * full layers * kv heads * head dim * bytes
        self.assertEqual(architecture_kv_bytes(model.architecture), expected)
        self.assertEqual(model.kv_bytes_per_token, expected)

    def test_missing_architecture_falls_back_to_the_precomputed_value(self):
        model = ModelSpec(id="x", name="x", ollama_tag="x", download_gb=1.0,
                          architecture={"kv_bytes_per_token": 999})
        self.assertEqual(model.kv_bytes_per_token, 999)

    def test_unknown_metadata_uses_the_conservative_default(self):
        model = ModelSpec(id="x", name="x", ollama_tag="x", download_gb=1.0)
        cap = read_capacity(make_profile(free_ram=32, total_ram=64))
        estimate = estimate_memory(model, cap, 1024, SETTINGS)
        expected = (SETTINGS.default_kv_kib_per_token * 1024 * 1024) / (1024 ** 3)
        self.assertAlmostEqual(estimate.kv_cache_gb, expected, places=6)


class GpuCapacityTests(unittest.TestCase):
    def test_multiple_gpus_use_the_best_single_card_not_the_sum(self):
        # pcaid's estimate is conservative: it does not assume a model is
        # split across several cards, so two 8 GB cards are treated as 8 GB.
        cap = read_capacity(make_profile(
            free_ram=16, total_ram=32,
            gpus=[gpu("NVIDIA", 8.0, free_gb=8.0),
                  gpu("NVIDIA", 8.0, free_gb=8.0)]))
        self.assertEqual(cap.vram_gb, 8.0)
        self.assertEqual(cap.vram_free_gb, 8.0)

    def test_high_vram_usage_falls_back_to_ram(self):
        result = choose(make_profile(
            free_ram=16.0, total_ram=32.0,
            gpus=[gpu("NVIDIA", 12.0, free_gb=1.0)]))
        self.assertNotEqual(result.assessments[-1].memory.mode, "gpu")


class CustomTagTests(unittest.TestCase):
    def test_spec_is_built_from_ollama_metadata(self):
        details = {"size": 5 * 1024 ** 3,
                   "details": {"family": "qwen3", "context_length": 40960}}
        show = {"model_info": {
            "qwen3.block_count": 36,
            "qwen3.attention.head_count_kv": 8,
            "qwen3.attention.key_length": 128,
            "qwen3.context_length": 40960,
        }}
        spec = spec_from_ollama("qwen3:8b", details, show)
        self.assertIsNotNone(spec)
        self.assertAlmostEqual(spec.weights_gb, 4.75, places=2)
        self.assertEqual(spec.max_context_tokens, 40960)
        self.assertEqual(spec.kv_bytes_per_token, 2 * 36 * 8 * 128 * 2)
        self.assertEqual(spec.gpu_runtime_overhead_gb, 0.0)

    def test_vision_tag_gets_the_cuda_projector_overhead(self):
        details = {"size": 6 * 1024 ** 3,
                   "details": {"family": "qwen35", "context_length": 262144}}
        show = {"model_info": {
                    "qwen35.block_count": 32,
                    "qwen35.attention.head_count_kv": 4,
                    "qwen35.attention.key_length": 256,
                    "qwen35.context_length": 262144,
                },
                "projector_info": {"clip.has_vision_encoder": True}}
        spec = spec_from_ollama("qwen3.5:9b", details, show)
        self.assertIsNotNone(spec)
        self.assertGreater(spec.gpu_runtime_overhead_gb, 0.0)

    def test_a_tag_without_a_known_size_is_not_guessed(self):
        self.assertIsNone(spec_from_ollama("mystery", {}))
        self.assertIsNone(spec_from_ollama("mystery", {"size": 0}))


class WarningTests(unittest.TestCase):
    def test_unreachable_model_hosts_warn_but_do_not_block(self):
        result = choose(make_profile(internet=False))
        self.assertIsNotNone(result.model)
        self.assertTrue(any("could not be reached" in w for w in result.warnings))

    def test_skipped_network_check_adds_no_warning(self):
        self.assertEqual(choose(make_profile(internet=None)).warnings, [])

    def test_unknown_disk_warns_but_does_not_block(self):
        result = choose(make_profile(free_disk=None))
        self.assertIsNotNone(result.model)
        self.assertTrue(any("disk" in w for w in result.warnings))


class SmokeTest(unittest.TestCase):
    def test_works_with_a_real_profile_of_this_machine(self):
        result = choose(collect_profile(check_network=False))
        self.assertIsInstance(result, Selection)
        self.assertTrue(result.reasons)


if __name__ == "__main__":
    unittest.main()
