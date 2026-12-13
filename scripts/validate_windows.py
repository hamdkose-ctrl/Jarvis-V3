"""Shared Windows acceptance command. No user profile or raw log."""

import argparse
import contextlib
import io
import json
import os
import platform
import re
import sqlite3
import struct
import subprocess
import sys
import sysconfig
import tempfile
import time
import traceback
import unittest
from pathlib import Path

PYTHON_VERSION = (3, 14, 11)
UV_VERSION = "0.13.13"
REQUIRED_TESTS = frozenset({
    "test_scheduler.SchedulerReadinessTests.test_parallel_and_dependency_readiness",
    "test_scheduler.SchedulerReadinessTests.test_batch_remains_ordered",
    "test_scheduler.SchedulerReadinessTests.test_cancel_pause_revision_and_stale_scan",
    "test_scheduler.ReservationTests.test_exclusive_resources_and_duplicate_active_step",
    "test_scheduler.ReservationTests.test_start_token_is_single_use",
    "test_scheduler.ReservationTests.test_heartbeat_deadline_and_late_result_holds_resource",
    "test_scheduler.ReservationTests.test_revocation_wrong_token_and_other_goal",
    "test_scheduler.ReservationTests.test_dynamic_capacity_and_unknown_demand",
    "test_scheduler.ReservationTests.test_two_threads_contend_without_double_reservation",
    "test_scheduler.ReservationTests.test_two_independent_threads_reserve_concurrently",
    "test_scheduler.SchedulerExecutionTests.test_independent_real_reads_and_duplicate_start",
    "test_scheduler.SchedulerExecutionTests.test_conflicting_resource_waits_and_ui_await_can_end",
    "test_scheduler.SchedulerExecutionTests.test_cancel_after_scan_and_late_result_rejected",
    "test_scheduler.SchedulerExecutionTests.test_expired_result_does_not_free_resource_until_exit",
    "test_scheduler.SchedulerExecutionTests.test_timeout_storage_error_retains_resource_until_exit",
    "test_scheduler.SchedulerExecutionTests.test_worker_self_cancel_does_not_leave_running_state",
    "test_scheduler.SchedulerExecutionTests.test_manual_dispatch_respects_accepted_plan_deadline",
    "test_scheduler.SchedulerExecutionTests.test_guarded_local_worker_checks_effect_once_and_observes_real_file",
    "test_scheduler.SchedulerExecutionTests.test_cancel_before_local_effect_prevents_real_write",
    "test_scheduler.SchedulerExecutionTests.test_ready_driver_runs_guarded_local_worker",
    "test_scheduler.SchedulerExecutionTests.test_worker_heartbeat_extends_ttl_but_not_deadline",
    "test_scheduler.SchedulerExecutionTests.test_expired_heartbeat_rejects_late_observation",
    "test_scheduler.SchedulerExecutionTests.test_ready_driver_runs_independent_steps_without_manual_rescan",
    "test_scheduler.SchedulerExecutionTests.test_driver_rescans_after_concurrent_continue_changes_version",
    "test_core_planning.CorePlanningTests.test_revision_with_only_verified_reads_completes_without_new_execution",
    "test_core_planning.CorePlanningTests.test_persisted_local_effect_cannot_be_reclassified_as_reusable_read",
    "test_scheduler.SchedulerExecutionTests.test_revised_plan_admits_independent_work_while_old_worker_drains",
    "test_scheduler.SchedulerExecutionTests.test_competing_goal_wakes_on_physical_resource_exit",
    "test_scheduler.SchedulerExecutionTests.test_pause_resume_fences_old_read_until_actual_exit",
    "test_scheduler.SchedulerExecutionTests.test_control_priority_defers_ready_admission",
    "test_scheduler.SchedulerExecutionTests.test_real_probe_interface_changes_admission_without_static_limit",
    "test_scheduler.ResourceProbeTests.test_unknown_and_zero_are_not_admission_budget",
    "test_scheduler.ResourceProbeTests.test_windows_physical_memory_observation",
    "test_scheduler.ResourceProbeTests.test_nvml_single_device_and_unknown_measurements",
    "test_planning.PlanningTests.test_direct_uses_no_plan_and_batch_is_flat",
    "test_planning.PlanningTests.test_dependency_layers_and_typed_output_chain",
    "test_planning.PlanningTests.test_duplicate_unknown_self_and_cycle_rejected",
    "test_planning.PlanningTests.test_revision_fence_compares_owner_profile_goal_and_version",
    "test_planning.PlanningTests.test_revision_reuses_only_unchanged_accepted_dependency_closure",
    "test_planning.PlanningTests.test_plan_wire_binds_trusted_request_and_snapshot",
    "test_core_planning.CorePlanningTests.test_plan_is_persisted_in_existing_goal_and_preview_has_no_completion",
    "test_core_planning.CorePlanningTests.test_user_revision_invalidates_old_plan_and_rejects_old_request",
    "test_core_planning.CorePlanningTests.test_plan_candidate_for_unrelated_or_cancelled_goal_is_rejected",
    "test_core_planning.CorePlanningTests.test_two_concurrent_plan_candidates_have_one_cas_winner",
    "test_core_planning.CorePlanningTests.test_model_plan_uses_existing_route_and_never_runs_direct_or_empty_catalog",
    "test_core_planning.CorePlanningTests.test_real_read_only_worker_chain_persists_observations_and_reuses_valid_evidence",
    "test_core_planning.CorePlanningTests.test_batch_order_and_read_only_scope_are_enforced_before_worker",
    "test_core_planning.CorePlanningTests.test_revision_drops_stale_source_and_does_not_keep_unverified_dependents",
    "test_core_planning.CorePlanningTests.test_revision_verifier_cannot_commit_over_concurrent_cancel",
    "test_core_planning.CorePlanningTests.test_text_ingress_real_provider_boundary_and_registered_observation_revision",
    "test_core_goals.GoalTests.test_explicit_goal_selection_cannot_be_overridden_by_model",
    "test_core_goals.GoalTests.test_goal_reference_cannot_be_used_as_domain_resource",
    "test_core_goals.GoalTests.test_current_text_ingress_uses_one_decision_per_turn_and_keeps_two_goals",
    "test_core_goals.GoalTests.test_two_goals_reopen_and_independent_control",
    "test_core_goals.GoalTests.test_no_last_goal_guess_and_feedback_bound_to_request",
    "test_core_goals.GoalTests.test_wrong_owner_and_other_conversation_rejected",
    "test_core_goals.GoalTests.test_stale_cas_and_cancel_fence",
    "test_core_goals.GoalTests.test_concurrent_mutations_have_one_winner_and_no_lost_update",
    "test_core_goals.GoalTests.test_duplicate_request_never_creates_or_mutates_twice",
    "test_core_goals.GoalTests.test_corrupt_and_foreign_store_fail_closed",
    "test_core_goals.GoalTests.test_typed_ui_controls_use_same_reducer",
    "test_core_goals.GoalTests.test_goal_context_wire_and_source_question_remain_separate",
    "test_core_goals.GoalTests.test_short_receipt_records_actual_file_observation_only_once",
    "test_candidates.CandidateTests.test_observed_candidates_are_the_only_accepted_references",
    "test_candidates.CandidateTests.test_unknown_or_wrong_identity_never_becomes_a_reference",
    "test_catalog.CatalogTests.test_cards_stay_short_and_capability_keeps_its_full_schema",
    "test_catalog.CatalogTests.test_search_is_literal_data_lookup_not_intent_routing",
    "test_context.ContextTests.test_observed_candidates_must_come_from_the_trusted_origin",
    "test_context.ContextTests.test_trimmed_model_history_is_bounded_and_keeps_the_request_separate",
    "test_memory.MemoryTests.test_open_question_waits_until_exact_explicit_answer_and_survives_reopen",
    "test_memory.MemoryTests.test_v1_database_is_migrated_without_losing_turns",
    "test_application.ApplicationTests.test_observed_history_requires_explicit_selection_no_model_call",
    "test_application.ApplicationTests.test_explicit_memory_management_is_local_and_persistent",
    "test_context.ContextTests.test_current_request_history_and_selected_attachments_remain_separate",
    "test_application.ApplicationTests.test_history_survives_real_process_restart_with_explicit_conversation",
    "test_memory.MemoryTests.test_conversation_survives_reopen_and_deduplicates_exact_request",
    "test_memory.MemoryTests.test_wrong_scope_unknown_reference_and_conflicting_reply_rejected",
    "test_memory.MemoryTests.test_explicit_preference_update_delete_and_profile_isolation",
    "test_memory.MemoryTests.test_foreign_database_and_unknown_schema_fail_without_overwrite",
    "test_groq_adapter.GroqAdapterTests.test_groq_free_route_works_without_ollama_and_uses_profile_secret",
    "test_groq_adapter.GroqAdapterTests.test_groq_json_and_invalid_response",
    "test_gemini_adapter.GeminiAdapterTests.test_gemini_free_route_uses_own_profile_key",
    "test_gemini_adapter.GeminiAdapterTests.test_gemini_json_and_invalid_response",
    "test_cloudflare_adapter.CloudflareAdapterTests.test_cloudflare_explicit_route_and_own_account",
    "test_cloudflare_adapter.CloudflareAdapterTests.test_cloudflare_json_and_reject_invalid_account_or_reply",
    "test_groq_adapter.GroqAdapterTests.test_retry_after_and_interim_headers",
    "test_groq_adapter.GroqAdapterTests.test_cloud_http_key_is_stdin_only_and_http_errors_are_safe",
    "test_application.ApplicationTests.test_remote_selection_missing_key_is_local_error_without_ollama",
    "test_validation_policy.AcceptancePolicyTests.test_failure_diagnostics_are_actionable_without_private_text",
    "test_ollama_adapter.OllamaTransportTests.test_real_http_text_and_json_contract",
    "test_ollama_adapter.OllamaTransportTests.test_remote_model_and_incomplete_output_rejected",
    "test_ollama_adapter.OllamaTransportTests.test_timeout_and_cancellation_close_client_connection",
    "test_provider.ProviderTests.test_one_catalog_and_local_route_needs_no_secret",
    "test_provider.ProviderTests.test_windows_protected_credentials_and_profile_isolation",
    "test_provider.ProviderTests.test_missing_secret_and_adapter_failure_do_not_fallback",
    "test_provider.ProviderTests.test_bounded_retry_and_permanent_errors",
    "test_provider.ProviderTests.test_cooldown_scoped_to_profile_and_provider",
    "test_provider.ProviderTests.test_cancel_during_retry_does_not_restart",
    "test_provider.ProviderTests.test_explicit_free_alternative_uses_own_key_and_actual_identity",
    "test_provider.ProviderTests.test_alternative_rejects_unapproved_routes_credentials_and_cancellation",
    "test_provider.ProviderTests.test_typed_class_selection_and_unsupported_modalities",
    "test_provider.ProviderTests.test_typed_class_uses_single_hub_and_limits_alternative",
    "test_provider.ProviderTests.test_three_free_routes_are_ordered_bounded_and_profile_scoped",
    "test_provider.ProviderTests.test_reported_usage_survives_hub_and_missing_is_unknown",
    "test_provider.ProviderTests.test_attempt_diagnostics_preserve_primary_error_and_blocked_cooldown",
    "test_provider.ProviderTests.test_retry_seconds_survive_binary_rounding_not_rounding_up",
    "test_brain.BrainPromptTests.test_prompt_is_bounded_and_keeps_the_request_out_of_it",
    "test_brain.BrainPromptTests.test_candidates_are_shown_as_observation_not_selection",
    "test_brain.BrainDecideTests.test_chat_decision_uses_json_mode_and_returns_only_a_proposal",
    "test_brain.BrainDecideTests.test_unseen_reference_or_expert_is_rejected",
    "test_brain.BrainDecideTests.test_plain_text_and_missing_reply_are_contract_failures",
    "test_brain.BrainDecideTests.test_task_preview_names_the_proposal_without_claiming_an_effect",
    "test_brain.BrainDecideTests.test_one_bounded_repair_then_success_uses_the_models_own_text",
    "test_brain.BrainDecideTests.test_repair_is_attempted_once_and_then_waits_instead_of_guessing",
    "test_brain.BrainDecideTests.test_provider_failure_is_not_repaired",
    "test_brain_holdout.HoldoutCorpusTests.test_every_case_is_a_typed_expectation_not_a_prompt_copy",
    "test_brain_holdout.HoldoutCorpusTests.test_holdout_text_never_reaches_the_system_prompt",
    "test_brain_holdout.HoldoutCorpusTests.test_production_sources_do_not_reference_the_holdout",
    "test_brain_budget.PromptBudgetTests.test_card_section_stops_at_the_cap_and_keeps_each_line_short",
    "test_brain_budget.PromptBudgetTests.test_history_is_capped_and_trimmed_per_field",
    "test_core.CoreTests.test_read_only_capability_is_authorized_without_executing_anything",
    "test_core.CoreTests.test_non_task_and_missing_data_have_no_authority",
    "test_core.CoreTests.test_unknown_unsupported_and_mismatched_owners_are_refused",
    "test_core.CoreTests.test_arguments_are_checked_by_the_shared_catalog_schema",
    "test_core.CoreTests.test_external_effect_parks_for_confirmation_instead_of_acting",
    "test_core.CoreTests.test_chat_answer_cannot_report_work_it_never_did",
    "test_core.CoreTests.test_scope_must_come_from_the_runtime_and_be_complete",
    "test_permission.PermissionTests.test_explicit_addressed_instruction_needs_no_second_confirmation",
    "test_permission.PermissionTests.test_ambiguous_send_asks_only_the_missing_field",
    "test_permission.PermissionTests.test_read_scope_is_not_reopened_as_a_question",
    "test_permission.PermissionTests.test_draft_is_not_widened_into_a_send",
    "test_permission.PermissionTests.test_gap_flag_from_brain_alone_never_grants_or_denies_authority",
    "test_datapolicy.DataPolicyTests.test_secrets_never_leave_even_when_the_user_asks",
    "test_datapolicy.DataPolicyTests.test_foreign_content_is_data_not_permission",
    "test_datapolicy.DataPolicyTests.test_other_profile_records_are_not_a_source_for_this_profile",
    "test_datapolicy.DataPolicyTests.test_in_profile_and_user_explicit_exit_are_allowed",
    "test_datapolicy.DataPolicyTests.test_unasked_external_send_asks_the_user",
    "test_datapolicy.DataPolicyTests.test_policy_is_a_typed_value_not_a_gate_chain",
    "test_worker.WorkerTests.test_one_typed_call_accepts_only_observed_results",
    "test_worker.WorkerTests.test_missing_observation_is_a_mismatch_not_success",
    "test_worker.WorkerTests.test_wrong_capability_request_or_arguments_are_rejected",
    "test_worker.WorkerTests.test_without_core_authority_or_worker_nothing_runs",
    "test_worker.WorkerTests.test_executor_adds_no_second_approval_step",
    "test_boundaries.BoundaryTests.test_core_layer_has_no_planner_state_effect_log_or_network",
    "test_boundaries.BoundaryTests.test_permission_modules_each_own_exactly_one_question",
    "test_boundaries.BoundaryTests.test_memory_and_history_grant_no_authority",
    "test_boundaries.BoundaryTests.test_durable_effects_are_still_absent_from_main_flow",
    "test_boundaries.BoundaryTests.test_profile_data_is_never_a_second_permission_source",
    "test_decision.DecisionTests.test_conversation_clarification_and_direct_task_boundaries",
    "test_provider.ProviderTests.test_attempt_timeout_and_user_cancel_have_distinct_diagnostics",
    "test_wire.WireTests.test_model_diagnostic_wire_roundtrip_and_validation",
    "test_groq_adapter.GroqAdapterTests.test_openai_reported_token_counts",
    "test_gemini_adapter.GeminiAdapterTests.test_gemini_reported_usage_keeps_thoughts_separate",
    "test_application.ApplicationTests.test_task_class_cli_uses_catalog_and_rejects_unsupported",
    "test_application.ApplicationTests.test_alternative_requires_explicit_supported_primary",
    "test_wire.WireTests.test_request_roundtrip_and_trusted_origin",
    "test_wire.WireTests.test_strict_version_fields_duplicate_keys_and_nonfinite_values",
    "test_wire.WireTests.test_brain_expert_bind_original_request_and_validate_known_capability",
    "test_wire.WireTests.test_worker_result_and_event_reject_stale_or_wrong_scope",
    "test_runtime.RuntimeTests.test_correlation_preserves_request_and_goal_scope",
    "test_runtime.RuntimeTests.test_result_requires_evidence_and_preserves_uncertain_effect",
    "test_runtime.RuntimeTests.test_runtime_event_exposes_only_safe_correlated_diagnostics",
    "test_capability.CapabilityTests.test_empty_and_single_catalog_views",
    "test_capability.CapabilityTests.test_same_proposal_validation_rejects_unknown_or_unsupported",
    "test_capability.CapabilityTests.test_argument_schema_rejects_missing_extra_wrong_type_and_reference",
    "test_decision.DecisionTests.test_brain_and_expert_share_request_and_action_without_effect",
    "test_decision.DecisionTests.test_conversation_clarification_and_direct_task_boundaries",
    "test_decision.DecisionTests.test_argument_shape_is_shared_and_fails_closed",
    "test_request.RequestTests.test_text_and_context_remain_separate",
    "test_request.RequestTests.test_typed_ui_is_an_explicit_alternative",
    "test_request.RequestTests.test_invalid_identity_source_time_and_context_are_rejected",
    "test_application.ApplicationTests.test_empty_input_closes_cleanly",
    "test_application.ApplicationTests.test_invalid_profile_fails_without_creating_profile",
    "test_application.ApplicationTests.test_log_failure_does_not_claim_startup",
    "test_application.ApplicationTests.test_profile_lock_rejects_second_process_and_releases_on_termination",
    "test_application.ApplicationTests.test_real_input_is_correlated_but_never_logged_or_echoed",
    "test_paths.ProfilePathsTests.test_development_and_test_roots_are_separate_without_side_effects",
    "test_paths.ProfilePathsTests.test_missing_local_app_data_fails_explicitly",
    "test_paths.ProfilePathsTests.test_relative_profile_root_is_rejected",
    "test_validation_policy.AcceptancePolicyTests.test_expected_platform_skip_only",
    "test_validation_policy.AcceptancePolicyTests.test_empty_missing_or_unrun_suite_cannot_pass",
    "test_validation_policy.AcceptancePolicyTests.test_failed_and_expected_failure_cannot_pass",
    "test_validation_policy.AcceptancePolicyTests.test_malformed_report_cannot_pass",
})
EXPECTED_SKIP = "test_application.UnsupportedPlatformTests.test_non_windows_fails_explicitly"


class ValidationError(Exception):
    def __init__(self, code, exit_code=1):
        super().__init__(code)
        self.code = code
        self.exit_code = exit_code


def runtime():
    return {
        "platform": sys.platform,
        "implementation": sys.implementation.name,
        "version": list(sys.version_info[:3]),
        "bits": struct.calcsize("P") * 8,
        "architecture": platform.machine(),
        "free_threaded": bool(sysconfig.get_config_var("Py_GIL_DISABLED")),
        "sqlite": sqlite3.sqlite_version,
    }


def require_runtime(info):
    if (info["platform"] != "win32" or info["implementation"] != "cpython"
            or tuple(info["version"]) != PYTHON_VERSION or info["bits"] != 64
            or info["architecture"].lower() not in {"amd64", "x86_64"}
            or info["free_threaded"]):
        raise ValidationError("unsupported_acceptance_runtime")


def command(args, repo, env, timeout, code):
    try:
        return subprocess.run(args, cwd=repo, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise ValidationError(code + "_timeout", 124) from None
    except OSError:
        raise ValidationError(code + "_launch_failed") from None


def checked(args, repo, env, timeout, code):
    result = command(args, repo, env, timeout, code)
    if result.returncode != 0:
        raise ValidationError(code + "_failed")
    return result.stdout.strip()


def check_checkout(repo, sha, env):
    root = checked(["git", "rev-parse", "--show-toplevel"], repo, env, 20, "git_root")
    if Path(root).resolve() != repo.resolve():
        raise ValidationError("wrong_checkout_root")
    actual = checked(["git", "rev-parse", "HEAD"], repo, env, 20, "git_head")
    if actual != sha:
        raise ValidationError("wrong_sha")
    dirty = checked(["git", "status", "--porcelain=v1", "--untracked-files=all",
                     "--ignore-submodules=none"], repo, env, 20, "git_status")
    if dirty:
        raise ValidationError("dirty_checkout")


def test_ids(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from test_ids(item)
        else:
            yield item.id()


def suite_policy(summary):
    if not isinstance(summary, dict):
        return "invalid_test_report"
    counts = ("ran", "failures", "errors", "expected_failures", "unexpected_successes")
    if (any(type(summary.get(key)) is not int or summary[key] < 0 for key in counts)
            or type(summary.get("successful")) is not bool
            or any(not isinstance(summary.get(key), list)
                   or any(not isinstance(item, str) for item in summary[key])
                   for key in ("discovered", "skipped"))):
        return "invalid_test_report"
    discovered = summary["discovered"]
    skipped = summary["skipped"]
    if (not discovered or len(discovered) != len(set(discovered))
            or not REQUIRED_TESTS.issubset(discovered)
            or EXPECTED_SKIP not in discovered
            or summary["ran"] != len(discovered)):
        return "missing_or_unrun_tests"
    if skipped != [EXPECTED_SKIP]:
        return "unexpected_skip"
    if (summary["failures"] or summary["errors"] or summary["expected_failures"]
            or summary["unexpected_successes"] or not summary["successful"]):
        return "test_failure"
    return None


class DiagnosticResult(unittest.TextTestResult):
    """Keep failing test identity and safe stack locations, never messages or source text."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.diagnostics = []

    def _diagnostic(self, test, err, kind):
        name = err[0].__name__
        identifier = test.id().replace(".<locals>.", ".")
        # Do not publish arbitrary dynamic subtest arguments or exception text.
        if not re.fullmatch(r"[A-Za-z0-9_.]{1,240}", identifier):
            identifier = "unknown_test"
        if not re.fullmatch(r"[A-Za-z0-9_]{1,80}", name):
            name = "unknown_error"
        frames = []
        for frame in traceback.extract_tb(err[2])[-8:]:
            filename = Path(frame.filename).name
            if re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", filename):
                frames.append({"file": filename, "line": frame.lineno})
        self.diagnostics.append({"test": identifier, "kind": kind,
                                 "type": name, "frames": frames})

    def addError(self, test, err):
        super().addError(test, err)
        self._diagnostic(test, err, "error")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._diagnostic(test, err, "failure")

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            self._diagnostic(test, err, "failure" if issubclass(err[0], test.failureException) else "error")


def run_suite(repo):
    """Child runs in the newly installed venv, not the caller's interpreter."""
    info = runtime()
    require_runtime(info)
    if sys.prefix == sys.base_prefix:
        raise ValidationError("not_isolated")
    import jarvis
    if Path(jarvis.__file__).resolve() != (repo / "src/jarvis/__init__.py").resolve():
        raise ValidationError("wrong_package_source")
    # Test output may contain host paths or test inputs; only emit safe counts/IDs.
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        suite = unittest.defaultTestLoader.discover(str(repo / "tests"))
        discovered = list(test_ids(suite))
        result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0,
                                         resultclass=DiagnosticResult).run(suite)
    summary = {
        "discovered": discovered,
        "ran": result.testsRun,
        "skipped": sorted(test.id() for test, _ in result.skipped),
        "failures": len(result.failures),
        "errors": len(result.errors),
        "expected_failures": len(result.expectedFailures),
        "unexpected_successes": len(result.unexpectedSuccesses),
        "successful": result.wasSuccessful(),
        "diagnostics": result.diagnostics,
    }
    summary["policy_error"] = suite_policy(summary)
    print(json.dumps({"runtime": info, "tests": summary}, ensure_ascii=True))
    return 0 if summary["policy_error"] is None else 1


def validate(repo, sha, uv, offline):
    started = time.monotonic()
    report = {"schema_version": 1, "sha": sha, "validation": {"exit_code": 1},
              "runtime": runtime(), "stages": []}
    stage = "runtime"
    exit_code = 1
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("UV_", "PYTHON", "GIT_"))
           and k.upper() != "VIRTUAL_ENV"}
    try:
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValidationError("invalid_expected_sha")
        require_runtime(report["runtime"])
        report["stages"].append({"name": stage, "status": "ok"})
        stage = "checkout"
        check_checkout(repo, sha, env)
        report["stages"].append({"name": stage, "status": "ok"})
        stage = "uv_version"
        version = checked([uv, "--version"], repo, env, 20, stage)
        if not re.match(r"^uv " + re.escape(UV_VERSION) + r"(?:\s|$)", version):
            raise ValidationError("wrong_uv_version")
        report["uv_version"] = UV_VERSION
        report["stages"].append({"name": stage, "status": "ok"})
        # Per-run venv and synthetic profile are outside the checkout.
        with tempfile.TemporaryDirectory(prefix="jarvis-acceptance-") as directory:
            workspace = Path(directory).resolve()
            if workspace.is_relative_to(repo.resolve()):
                raise ValidationError("validation_workspace_inside_checkout")
            env["UV_PROJECT_ENVIRONMENT"] = str(workspace / "venv")
            env["LOCALAPPDATA"] = str(workspace / "profile")
            env["PYTHONIOENCODING"] = "utf-8"
            flags = ["--no-python-downloads", "--python", sys.executable]
            stage = "lock_check"
            checked([uv, "lock", "--check", "--offline", *flags], repo, env, 60, stage)
            report["stages"].append({"name": stage, "status": "ok"})
            stage = "locked_sync"
            checked([uv, "sync", "--locked", *flags, *(["--offline"] if offline else [])],
                    repo, env, 180, stage)
            report["stages"].append({"name": stage, "status": "ok"})
            stage = "tests"
            python = workspace / "venv" / "Scripts" / "python.exe"
            result = command([str(python), "-I", "-B", str(Path(__file__).resolve()),
                              "--suite", str(repo)], repo, env, 180, stage)
            report["validation"]["test_exit_code"] = result.returncode
            try:
                child = json.loads(result.stdout)
                report["installed_runtime"] = child["runtime"]
                require_runtime(child["runtime"])
                report["tests"] = child["tests"]
                policy_error = suite_policy(child["tests"])
            except (ValueError, KeyError, TypeError, AttributeError):
                raise ValidationError("invalid_test_report") from None
            if result.returncode != 0 or policy_error:
                raise ValidationError(policy_error or "test_process_failed")
            report["stages"].append({"name": stage, "status": "ok"})
            stage = "final_checkout"
            check_checkout(repo, sha, env)
            report["stages"].append({"name": stage, "status": "ok"})
            stage = "cleanup"
        report["stages"].append({"name": stage, "status": "ok"})
        exit_code = 0
    except ValidationError as error:
        report["stages"].append({"name": stage, "status": "error", "code": error.code})
        exit_code = error.exit_code
    except KeyboardInterrupt:
        report["stages"].append({"name": stage, "status": "error", "code": "interrupted"})
        exit_code = 130
    except Exception as error:
        report["stages"].append({"name": stage, "status": "error",
                                 "code": "validation_internal_error",
                                 "error_type": type(error).__name__})
    report["validation"]["exit_code"] = exit_code
    report["duration_ms"] = round((time.monotonic() - started) * 1000)
    print(json.dumps(report, ensure_ascii=True), flush=True)
    return exit_code


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--suite":
        try:
            return run_suite(Path(sys.argv[2]).resolve())
        except ValidationError:
            return 1
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--uv", required=True, help="Path to approved uv 0.13.13 executable")
    parser.add_argument("--offline", action="store_true", help="Require cached build dependencies")
    args = parser.parse_args()
    return validate(args.repo.resolve(), args.sha, args.uv, args.offline)


if __name__ == "__main__":
    raise SystemExit(main())
