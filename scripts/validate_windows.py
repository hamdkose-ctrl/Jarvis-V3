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
from functools import partial
from pathlib import Path

PYTHON_VERSION = (3, 14, 11)
UV_VERSION = "0.13.13"
REQUIRED_TESTS = frozenset({
    "test_file_documents.FileDocumentTests.test_document_index_purges_deleted_terms_without_losing_other_files",
    "test_file_documents.FileDocumentTests.test_document_index_rebuilds_version_two_without_legacy_terms",
    "test_validation_policy.AcceptancePolicyTests.test_timeout_reports_only_bounded_test_identity_and_state",
    "test_youtube_window.YouTubeWindowTests.test_control_never_accepts_a_different_video_ad_or_failed_admission",
    "test_youtube_window.YouTubeWindowTests.test_native_media_actions_verify_fresh_state_without_retry",
    "test_youtube_window.YouTubeWindowTests.test_youtube_search_only_opens_native_results_and_never_selects_a_video",
    "test_text_session.DesktopSessionTests.test_youtube_media_and_search_use_core_once_per_native_operation",
    "test_browser_session.OwnedBrowserTests.test_two_snapshot_routes_are_bound_to_their_own_tab_and_used_once",
    "test_browser_session.OwnedBrowserTests.test_selected_tab_uses_exact_url_and_same_loaded_document",
    "test_browser_session.OwnedBrowserTests.test_public_transport_pins_the_checked_address_and_keeps_tls_hostname",
    "test_browser_session.OwnedBrowserTests.test_research_preserves_healthy_source_when_browser_read_fails",
    "test_browser_session.OwnedBrowserTests.test_one_explicit_url_binds_a_single_target",
    "test_browser_session.OwnedBrowserTests.test_explicit_target_fields_must_match_complete_inventory",
    "test_text_session.DesktopSessionTests.test_public_search_choice_only_reads_one_current_bound_result",
    "test_text_session.DesktopSessionTests.test_offline_form_fill_uses_core_intent_and_rejects_changed_value",
    "test_text_session.DesktopSessionTests.test_written_tab_read_uses_only_explicit_selected_public_url",
    "test_application.ApplicationTests.test_text_rename_denies_late_destination_and_cannot_rename_unadmitted_source",
    "test_application.ApplicationTests.test_typed_text_rename_round_trips_same_file_without_overwrite",
    "test_desktop_observation.ControlObservationTests.test_native_last_guard_rechecks_root_and_focus_before_effect",
    "test_desktop_observation.ControlObservationTests.test_native_write_guard_rejects_late_focus_root_and_expiry",
    "test_application.ApplicationTests.test_typed_window_effect_uses_one_admission_and_verified_receipt",
    "test_desktop_observation.DesktopObservationTests.test_packaged_window_can_minimize_then_restore_only_same_observed_window",
    "test_application.ApplicationTests.test_typed_packaged_app_receipt_requires_verified_identity",
    "test_desktop_observation.DesktopObservationTests.test_packaged_foreground_checks_app_identity_twice_without_using_title",
    "test_desktop_observation.DesktopObservationTests.test_hosted_calculator_read_requires_one_stable_packaged_child",
    "test_desktop_observation.DesktopObservationTests.test_activate_window_needs_stable_source_and_observed_foreground_result",
    "test_application.ApplicationTests.test_typed_window_switch_obeys_verification_and_stays_out_of_brain",
    "test_desktop_observation.DesktopObservationTests.test_calculator_display_proof_rejects_changed_binding_or_value",
    "test_application.ApplicationTests.test_typed_calculator_display_verifies_without_disclosing_label",
    "test_application.ApplicationTests.test_typed_calculator_digit_uses_one_guarded_effect_without_model_or_result_text",
    "test_application.ApplicationTests.test_typed_switch_distinguishes_windows_denial_from_uncertain_effect",
    "test_application.ApplicationTests.test_cancellation_during_desktop_admission_prevents_native_effect",
    "test_desktop_observation.DesktopObservationTests.test_calculator_digit_binds_host_button_and_read_only_result_before_admission",
    "test_application.ApplicationTests.test_typed_existing_text_checks_expected_bytes_without_disclosing_read_content",
    "test_application.ApplicationTests.test_typed_save_new_text_verifies_file_and_refuses_overwrite",
    "test_application.ApplicationTests.test_save_new_text_requires_live_admission_and_rejects_invalid_targets",
    "test_text_session.DesktopSessionTests.test_desktop_opens_only_last_verified_save_and_reports_only_exact_proof",
    "test_desktop_observation.DesktopObservationTests.test_saved_notepad_needs_admission_and_exact_proof_without_relaunch",
    "test_desktop_observation.DesktopObservationTests.test_native_field_writer_preserves_intervening_edit_on_the_same_control",
    "test_measure_desktop.DesktopMeasurementTests.test_native_powershell_scripts_parse_without_running_actions",
    "test_measure_desktop.DesktopMeasurementTests.test_uia_requires_complete_tree_and_keeps_editable_name_masked",
    "test_measure_desktop.DesktopMeasurementTests.test_missing_ocr_is_unmeasured_not_success",
    "test_desktop_observation.ControlObservationTests.test_untyped_explorer_proxy_is_inert_but_keeps_duplicate_identity_visible",
    "test_desktop_observation.ControlObservationTests.test_private_search_label_change_invalidates_same_list_row_binding",
    "test_desktop_observation.ControlObservationTests.test_selection_binding_expires_before_native_dispatch",
    "test_desktop_observation.ControlObservationTests.test_two_field_bindings_share_one_observation_and_reject_stale_peer",
    "test_application.ApplicationTests.test_typed_form_never_reports_unverified_fields_or_persists_values",
    "test_application.ApplicationTests.test_typed_field_copy_binds_both_endpoints_and_reports_only_verification",
    "test_application.ApplicationTests.test_typed_button_only_succeeds_with_bound_verified_result",
    "test_desktop_observation.ControlObservationTests.test_expired_observation_cannot_reach_apply",
    "test_desktop_observation.ControlObservationTests.test_menu_binding_is_limited_to_menu_item_and_expand_operation",
    "test_application.ApplicationTests.test_typed_foreground_expand_requires_verified_menu_state",
    "test_application.ApplicationTests.test_typed_checkbox_requires_live_admission_and_observed_state",
    "test_desktop_observation.DesktopObservationTests.test_desktop_effect_reservation_covers_threads_until_exit",
    "test_application.ApplicationTests.test_typed_foreground_write_reads_text_from_stdin_without_storing_it",
    "test_application.ApplicationTests.test_typed_foreground_selection_requires_live_admission_and_verified_result",
    "test_desktop_observation.ControlObservationTests.test_selection_binding_rejects_same_control_id_in_a_different_window",
    "test_desktop_observation.ControlObservationTests.test_action_target_excludes_root_and_rejects_pattern_or_identity_changes",
    "test_application.ApplicationTests.test_foreground_control_summary_uses_local_receipt",
    "test_desktop_observation.DesktopObservationTests.test_reused_pid_and_handle_rejected",
    "test_desktop_observation.DesktopObservationTests.test_focus_change_during_last_identity_read_is_rejected",
    "test_desktop_observation.ControlObservationTests.test_stale_window_is_rejected_before_uia",
    "test_desktop_observation.ControlObservationTests.test_native_uia_request_binds_process_lifetime",
    "test_desktop_observation.ControlObservationTests.test_unknown_control_name_cannot_reveal_text_or_act_as_a_target",
    "test_desktop_observation.ControlObservationTests.test_edit_name_is_not_a_discovered_value",
    "test_memory.MemoryTests.test_dotted_turkish_i_reaches_bounded_memory_candidates",
    "test_brain.BrainDecideTests.test_task_does_not_turn_recalled_memory_into_authority_or_an_extra_call",
    "test_text_session.TextSessionTests.test_forget_keeps_unrelated_chat_and_verified_windows_result",
    "test_text_session.TextSessionTests.test_forget_with_local_recall_restores_original_and_excludes_forgotten_fact",
    "test_brain.BrainDecideTests.test_explicit_memory_answer_cannot_use_model_guess_or_an_unobserved_source",
    "test_text_session.TextSessionTests.test_default_cloud_reads_local_record_without_sending_value",
    "test_text_session.TextSessionTests.test_memory_target_handles_turkish_inflection_and_refuses_negated_record",
    "test_text_session.TextSessionTests.test_memory_target_matches_confirmed_turkish_suffix_but_not_neighbouring_records",
    "test_text_session.TextSessionTests.test_memory_target_requires_agreement_and_finds_collisions_before_model_label",
    "test_text_session.TextSessionTests.test_memory_matches_possessive_record_name_without_falling_back",
    "test_text_session.TextSessionTests.test_memory_rejects_ambiguous_single_word_inflections",
    "test_text_session.TextSessionTests.test_preference_recall_is_local_unambiguous_and_forgettable",
    "test_text_session.TextSessionTests.test_direct_memory_question_skips_broad_scan_even_when_allowed",
    "test_text_session.TextSessionTests.test_on_demand_recall_respects_deletion_during_first_decision",
    "test_text_session.TextSessionTests.test_memory_resolves_possessives_and_rejects_two_spellings_in_both_directions",
    "test_text_session.TextSessionTests.test_reopened_history_stays_local_but_current_session_still_reaches_brain",
    "test_brain.BrainDecideTests.test_memory_answer_refuses_other_records_and_old_questions_after_forget",
    "test_brain.BrainDecideTests.test_missing_memory_disposition_does_not_publish_free_text",
    "test_brain.BrainDecideTests.test_ordinary_chat_does_not_reopen_recall_or_recheck_its_reply",
    "test_memory.MemoryTests.test_original_reply_keeps_its_own_source_and_loses_removed_derivatives",
    "test_memory.MemoryTests.test_preference_recreation_rejects_old_snapshot",
    "test_memory.MemoryTests.test_forgetting_preference_removes_replies_across_revisions",
    "test_memory.MemoryTests.test_concurrent_forget_and_reply_cannot_restore_a_source",
    "test_memory.MemoryTests.test_private_derivatives_do_not_reenter_unconsented_history",
    "test_llama_cpp_adapter.LocalEngineTests.test_budget_includes_context_compute_and_host_mapped_weights",
    "test_llama_cpp_adapter.LocalEngineTests.test_catalog_has_only_one_local_route",
    "test_llama_cpp_adapter.LocalEngineTests.test_installed_inventory_uses_gguf_and_ollama_manifest_without_download",
    "test_llama_cpp_adapter.LocalEngineTests.test_select_fitting_model_uses_measured_capacity_and_cpu_when_needed",
    "test_llama_cpp_adapter.LocalEngineTests.test_cpu_only_admission_uses_same_reservations_without_gpu",
    "test_llama_cpp_adapter.LocalEngineTests.test_changed_installed_model_never_starts_or_sends_prompt",
    "test_llama_cpp_adapter.LocalEngineTests.test_cpu_process_threads_match_reserved_cores_and_payload_identity",
    "test_llama_cpp_adapter.LocalEngineTests.test_windows_local_listener_pid_matches_only_actual_owner",
    "test_llama_cpp_adapter.LocalEngineTests.test_unknown_or_low_resources_and_active_recording_do_not_start",
    "test_llama_cpp_adapter.LocalEngineTests.test_no_measurement_never_starts_or_sends_prompt",
    "test_llama_cpp_adapter.LocalEngineTests.test_connected_owner_mismatch_sends_neither_key_nor_body",
    "test_llama_cpp_adapter.LocalEngineTests.test_established_connection_checks_exact_server_and_client_ports",
    "test_llama_cpp_adapter.LocalEngineTests.test_owned_socket_disappears_without_reconnecting",
    "test_llama_cpp_adapter.LocalEngineTests.test_reply_does_not_free_lease_before_confirmed_process_exit",
    "test_llama_cpp_adapter.LocalEngineTests.test_cancellation_waits_for_owned_process_exit",
    "test_llama_cpp_adapter.LocalEngineTests.test_incomplete_or_wrong_model_reply_rejected",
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
    "test_scheduler.SchedulerExecutionTests.test_execution_record_survives_reopen_and_matches_receipt",
    "test_scheduler.SchedulerExecutionTests.test_execution_record_interrupted_not_late_success",
    "test_scheduler.SchedulerExecutionTests.test_process_exit_before_receipt_never_retries_and_after_receipt_stays_done",
    "test_scheduler.SchedulerExecutionTests.test_verified_artifact_is_persisted_with_goal_and_provenance",
    "test_scheduler.SchedulerExecutionTests.test_artifact_dependency_is_bound_only_after_verified_read",
    "test_text_session.DesktopSessionTests.test_normal_calculator_transfer_uses_local_selection_and_never_persists_display",
    "test_scheduler.SchedulerExecutionTests.test_windows_document_plan_opens_only_the_file_chosen_for_save",
    "test_scheduler.SchedulerExecutionTests.test_effect_admission_crash_never_retries_uncertain_operation",
    "test_scheduler.SchedulerExecutionTests.test_wrong_effect_target_cannot_confirm_an_admitted_operation",
    "test_scheduler.SchedulerExecutionTests.test_revised_unknown_step_keeps_original_operation_for_read_only_probe",
    "test_text_session.DesktopSessionTests.test_delivery_ack_follows_visible_message_even_with_full_history",
    "test_text_session.DesktopSessionTests.test_explicit_notepad_return_uses_current_desktop_session_once",
    "test_text_session.DesktopSessionTests.test_visible_text_surfaces_only_local_match_after_same_window_confirmation",
    "test_windows_device.VisibleTextTests.test_visible_text_prefers_structured_label_and_limits_fallback",
    "test_windows_device.VisibleTextTests.test_visible_text_cancels_and_reaps_local_helper",
    "test_windows_device.VisibleTextTests.test_visible_text_discards_result_after_focus_change_or_cancellation",
    "test_text_session.DesktopSessionTests.test_new_text_saved_locally_in_one_desktop_session_without_replay",
    "test_text_session.DesktopSessionTests.test_desktop_close_during_save_admission_leaves_no_file",
    "test_desktop_observation.DesktopObservationTests.test_calculator_result_requires_same_window_control_and_value",
    "test_desktop_observation.DesktopObservationTests.test_notepad_tooltip_needs_exact_path_and_current_tab_identity",
    "test_text_session.DesktopSessionTests.test_calculator_result_saved_after_explicit_choice_without_model_or_history_leak",
    "test_text_session.DesktopSessionTests.test_desktop_rejects_same_bytes_in_a_replacement_saved_file",
    "test_text_session.DesktopSessionTests.test_written_calculator_request_uses_brain_and_local_result",
    "test_text_session.DesktopSessionTests.test_uncertain_document_button_only_submits_a_read_only_recheck",
    "test_text_session.DesktopSessionTests.test_written_menu_and_form_wait_for_verified_local_target_and_confirmation",
    "test_desktop_observation.DesktopObservationTests.test_notepad_return_rejects_ambiguity_and_lost_gui_foreground",
    "test_text_session.TextSessionTests.test_resume_renders_pending_reply_once_without_replaying_the_effect",
    "test_application.ApplicationTests.test_direct_unadmitted_claim_never_reports_success",
    "test_worker.WorkerTests.test_reference_requires_openable_scoped_domain_evidence",
    "test_application.ApplicationTests.test_control_process_exit_and_restart_delivers_once_without_reapplying",
    "test_scheduler.SchedulerExecutionTests.test_timeout_storage_error_retains_resource_until_exit",
    "test_scheduler.SchedulerExecutionTests.test_worker_self_cancel_does_not_leave_running_state",
    "test_scheduler.SchedulerExecutionTests.test_manual_dispatch_respects_accepted_plan_deadline",
    "test_scheduler.SchedulerExecutionTests.test_guarded_local_worker_checks_effect_once_and_observes_real_file",
    "test_scheduler.SchedulerExecutionTests.test_windows_volume_uses_live_effect_fence_after_reading_target",
    "test_scheduler.SchedulerExecutionTests.test_desktop_session_applies_only_an_approved_current_volume_step",
    "test_text_session.DesktopSessionTests.test_desktop_confirmation_previews_exact_volume_and_rejects_close",
    "test_core_planning.CorePlanningTests.test_desktop_plan_volume_depends_on_local_answer_and_verified_readback",
    "test_scheduler.SchedulerExecutionTests.test_cancel_before_local_effect_prevents_real_write",
    "test_scheduler.SchedulerExecutionTests.test_ready_driver_runs_guarded_local_worker",
    "test_scheduler.SchedulerExecutionTests.test_worker_heartbeat_extends_ttl_but_not_deadline",
    "test_scheduler.SchedulerExecutionTests.test_expired_heartbeat_rejects_late_observation",
    "test_scheduler.SchedulerExecutionTests.test_ready_driver_runs_independent_steps_without_manual_rescan",
    "test_scheduler.SchedulerExecutionTests.test_driver_rescans_after_concurrent_continue_changes_version",
    "test_scheduler.SchedulerExecutionTests.test_session_keeps_resume_sent_during_paused_driver_exit",
    "test_scheduler.SchedulerExecutionTests.test_session_retires_finished_goals_without_waiting_for_another_submit",
    "test_scheduler.SchedulerExecutionTests.test_session_duplicate_terminal_submission_does_not_replay_notice_or_worker",
    "test_scheduler.SchedulerExecutionTests.test_session_discards_replayed_binding_after_newer_plan_finishes",
    "test_scheduler.SchedulerExecutionTests.test_fresh_session_resumes_only_the_read_plan_on_a_new_request",
    "test_scheduler.SchedulerExecutionTests.test_fresh_session_never_reuses_a_planned_write_permission",
    "test_brain.BrainDecideTests.test_background_result_is_not_a_reference_and_requires_recall_consent",
    "test_scheduler.SchedulerExecutionTests.test_missing_worker_leaves_plan_unstarted_with_a_notice",
    "test_scheduler.SchedulerExecutionTests.test_delivered_background_result_is_available_after_reopening_only_its_history",
    "test_scheduler.SchedulerExecutionTests.test_reopening_never_delivers_a_forgotten_pending_plan_result",
    "test_text_session.DesktopSessionTests.test_window_closes_while_pending_work_is_still_draining",
    "test_text_session.DesktopSessionTests.test_capture_priority_ends_on_final_not_on_button_release",
    "test_scheduler.SchedulerExecutionTests.test_session_defers_plan_during_capture_then_starts_once_without_resubmit",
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
    "test_core_planning.CorePlanningTests.test_production_read_worker_and_stale_plan_fence",
    "test_core_planning.CorePlanningTests.test_stage08_record_survives_plan_schema_upgrade",
    "test_core_planning.CorePlanningTests.test_scheduler_schema_upgrade_does_not_invent_execution_history",
    "test_core_planning.CorePlanningTests.test_revision_drops_stale_source_and_does_not_keep_unverified_dependents",
    "test_core_planning.CorePlanningTests.test_revision_verifier_cannot_commit_over_concurrent_cancel",
    "test_core_planning.CorePlanningTests.test_text_ingress_real_provider_boundary_and_registered_observation_revision",
    "test_core_goals.GoalTests.test_bounded_goal_pages_do_not_hide_remaining_goals",
    "test_core_goals.GoalTests.test_cancel_without_open_goals_leaves_no_unanswerable_question",
    "test_core_goals.GoalTests.test_concurrent_mutations_have_one_winner_and_no_lost_update",
    "test_core_goals.GoalTests.test_concurrent_request_delivery_has_one_memory_claim",
    "test_core_goals.GoalTests.test_corrupt_and_foreign_store_fail_closed",
    "test_core_goals.GoalTests.test_current_text_ingress_uses_one_decision_per_turn_and_keeps_two_goals",
    "test_core_goals.GoalTests.test_duplicate_request_never_creates_or_mutates_twice",
    "test_core_goals.GoalTests.test_explicit_goal_selection_cannot_be_overridden_by_model",
    "test_core_goals.GoalTests.test_explicit_target_survives_a_full_page_of_literal_matches",
    "test_core_goals.GoalTests.test_goal_context_wire_and_source_question_remain_separate",
    "test_core_goals.GoalTests.test_goal_question_uses_versions_seen_before_brain_decides",
    "test_core_goals.GoalTests.test_goal_reference_cannot_be_used_as_domain_resource",
    "test_core_goals.GoalTests.test_ingress_reconciles_committed_source_answer_before_brain",
    "test_core_goals.GoalTests.test_long_source_answer_creates_goal_only_after_source_validation",
    "test_core_goals.GoalTests.test_no_last_goal_guess_and_feedback_bound_to_request",
    "test_core_goals.GoalTests.test_overflow_distinctive_goal_name_beats_common_words",
    "test_core_goals.GoalTests.test_overflow_target_remains_answerable_after_clarification",
    "test_core_goals.GoalTests.test_overflow_text_retrieves_literal_title_without_selecting_for_brain",
    "test_core_goals.GoalTests.test_pending_target_question_rejects_new_and_changed_candidates",
    "test_core_goals.GoalTests.test_reference_receipt_roundtrips_as_typed_result",
    "test_core_goals.GoalTests.test_replayed_short_request_reaches_worker_only_once",
    "test_core_goals.GoalTests.test_short_receipt_records_actual_file_observation_only_once",
    "test_core_goals.GoalTests.test_source_identity_survives_restart_and_revision",
    "test_core_goals.GoalTests.test_source_question_commit_recovery_reuses_original_goal",
    "test_core_goals.GoalTests.test_stale_cas_and_cancel_fence",
    "test_core_goals.GoalTests.test_target_question_survives_restart_and_only_exact_answer_consumes",
    "test_core_goals.GoalTests.test_text_ingress_keeps_goal_question_across_restart_and_independent_chat",
    "test_core_goals.GoalTests.test_two_goals_reopen_and_independent_control",
    "test_core_goals.GoalTests.test_typed_ui_controls_use_same_reducer",
    "test_core_goals.GoalTests.test_unavailable_goal_store_does_not_close_chat_or_allow_goal_mutation",
    "test_core_goals.GoalTests.test_wrong_owner_and_other_conversation_rejected",
    "check_request_boundary.RequestBoundaryTests.test_copy_and_deepcopy_cannot_create_second_request",
    "check_request_boundary.RequestBoundaryTests.test_replace_and_direct_construction_cannot_mint_final",
    "test_conversation_view_candidate.TkViewTests.test_fault_does_not_prevent_ending_active_capture_or_speech",
    "test_conversation_view_candidate.TkViewTests.test_independent_device_failure_preserves_other_controls",
    "test_voice_probe.ProbeMetrics.test_early_endpoint_with_slow_processing_not_latency_success",
    "test_voice_probe.ProbeMetrics.test_empty_early_endpoint_then_late_final_not_success",
    "test_voice_probe.ProbeMetrics.test_single_valid_endpoint_measures_wall_clock",
    # Roadmap 07 isolated preparation regressions (not physical device acceptance).
    "check_request_boundary.RequestBoundaryTests.test_actual_common_request_and_unmodified_meaning",
    "check_request_boundary.RequestBoundaryTests.test_concurrent_final_claim_has_one_winner",
    "check_request_boundary.RequestBoundaryTests.test_empty_final_rejected_by_common_contract",
    "check_request_boundary.RequestBoundaryTests.test_final_is_claimed_only_once",
    "check_request_boundary.RequestBoundaryTests.test_origin_mismatch_and_non_final_fail_closed",
    "test_conversation_view_candidate.PresentationTests.test_mute_does_not_imply_work_cancelled",
    "test_conversation_view_candidate.PresentationTests.test_one_identity_and_exact_failure",
    "test_conversation_view_candidate.PresentationTests.test_simultaneous_state_not_hidden",
    "test_conversation_view_candidate.PresentationTests.test_snapshot_type_validation",
    "test_conversation_view_candidate.PresentationTests.test_stale_or_wrong_profile_rejected",
    "test_conversation_view_candidate.PresentationTests.test_voice_error_preserves_work_status",
    "test_conversation_view_candidate.TkViewTests.test_controls_are_typed_and_do_not_mutate_state",
    "test_conversation_view_candidate.TkViewTests.test_real_widgets_render_literal_truth_and_owner_history",
    "test_conversation_view_candidate.DesktopFlowTests.test_desktop_sends_clock_to_shared_session_and_renders_receipt",
    "test_conversation_view_candidate.DesktopFlowTests.test_desktop_microphone_uses_one_released_turn_and_the_same_receipt",
    "test_conversation_view_candidate.DesktopFlowTests.test_desktop_listening_status_requires_an_open_stream",
    "test_conversation_view_candidate.TkViewTests.test_submission_no_fake_reply_and_rejected_draft_retained",
    "test_conversation_view_candidate.TkViewTests.test_voice_unavailable_does_not_disable_text",
    "test_live_device_probe.DeviceTests.test_capture_failure",
    "test_live_device_probe.DeviceTests.test_capture_final",
    "test_live_device_probe.DeviceTests.test_cut_not_exercised",
    "test_live_device_probe.DeviceTests.test_empty_capture",
    "test_live_device_probe.DeviceTests.test_model_fingerprint_changes_with_weights",
    "test_live_device_probe.DeviceTests.test_no_audio_and_producer_error",
    "test_live_device_probe.DeviceTests.test_old_callback_cannot_drain_new_pcm",
    "test_live_device_probe.DeviceTests.test_pcm",
    "test_live_device_probe.DeviceTests.test_play_completes",
    "test_live_device_probe.DeviceTests.test_play_does_not_insert_silence_between_ready_pcm_chunks",
    "test_live_device_probe.DeviceTests.test_play_cut",
    "test_live_device_probe.DeviceTests.test_external_interrupt_aborts_only_active_stream",
    "test_live_device_probe.DeviceTests.test_muted_output_skips_device_and_unmute_plays_a_new_response",
    "test_live_device_probe.DeviceTests.test_session_mute_stops_current_voice_and_only_new_output_resumes",
    "test_live_device_probe.DeviceTests.test_release_crossing_first_block_is_not_lost",
    "test_live_device_probe.DeviceTests.test_summary_does_not_turn_missing_into_pass",
    "test_live_device_probe.DeviceTests.test_timeout_before_first_audio_keeps_timeout",
    "test_live_device_probe.DeviceTests.test_output_opens_only_after_first_pcm_is_available",
    "test_live_device_probe.DeviceTests.test_session_stop_aborts_active_speech",
    "test_live_device_probe.DeviceTests.test_session_distinguishes_preparation_and_driver_drain",
    "test_conversation_view_candidate.DesktopFlowTests.test_temporary_capture_failure_keeps_microphone_available_for_retry",
    "test_conversation_view_candidate.DesktopFlowTests.test_stop_button_dispatches_before_a_pending_reply_can_take_the_audio_lock",
    "test_live_device_probe.DeviceTests.test_interrupt_while_buffering_never_opens_speaker",
    "test_voice_contract_candidate.CaptureTests.test_capture_fault_invalidates_pending_final",
    "test_voice_contract_candidate.CaptureTests.test_missing_token_never_owns_idle_capture",
    "test_voice_contract_candidate.CaptureTests.test_no_submission_before_release_or_double_final",
    "test_voice_contract_candidate.CaptureTests.test_silence_never_submits",
    "test_voice_contract_candidate.CaptureTests.test_stale_final_cannot_cross_profiles",
    "test_voice_contract_candidate.PlaybackTests.test_bad_and_oversized_pcm",
    "test_voice_contract_candidate.PlaybackTests.test_buffer_backpressure_and_drain",
    "test_voice_contract_candidate.PlaybackTests.test_delayed_producer_thread_cannot_overwrite_current",
    "test_voice_contract_candidate.PlaybackTests.test_interruption_discards_buffer_and_late_chunk",
    "test_voice_contract_candidate.PlaybackTests.test_missing_token_never_owns_idle_buffer",
    "test_voice_contract_candidate.PlaybackTests.test_mute_unmute_does_not_revive_audio",
    "test_voice_contract_candidate.PlaybackTests.test_old_completion_does_not_stop_new_answer",
    "test_voice_contract_candidate.PlaybackTests.test_other_owner_token_is_rejected",
    "test_voice_contract_candidate.PlaybackTests.test_voice_identity_not_silently_switched",
    "test_voice_probe.ProbeMetrics.test_kulak_ctc_padding",
    "test_voice_probe.ProbeMetrics.test_missing_endpoints_and_silence",
    "test_voice_probe.ProbeMetrics.test_negation_not_erased",
    "test_voice_probe.ProbeMetrics.test_numbers_not_erased",
    "test_voice_probe.ProbeMetrics.test_percentile",
    "test_voice_probe.ProbeMetrics.test_turkish",
    "test_brain_measurement.BrainMeasurementTests.test_corpus_gate_distinguishes_complete_failed_and_unmeasured",
    "test_brain_measurement.BrainMeasurementTests.test_acceptance_requires_exact_clean_source_and_complete_measurement",
    "test_catalog.CatalogTests.test_health_view_uses_existing_tool_and_model_declarations",
    "test_provider.ProviderTests.test_health_reports_observations_and_active_cooldown_without_probing",
    "test_text_session.TextSessionTests.test_pending_question_keeps_original_sources_after_many_unrelated_turns",
    "test_text_session.TextSessionTests.test_invalid_model_decision_is_not_a_user_clarification",
    "test_core.CoreTests.test_target_device_account_and_operation_must_match_trusted_binding",
    "test_core.CoreTests.test_direct_core_and_expert_reject_unobserved_and_stale_references",
    "test_core.CoreTests.test_argument_provenance_is_not_inferred_from_model_or_action_binding",
    "test_worker.WorkerTests.test_actual_core_refusals_never_reach_worker",
    "test_worker.WorkerTests.test_dispatch_rejects_unbound_authorization_before_worker",
    "test_brain.BrainPromptTests.test_prompt_exposes_typed_action_schema_to_model",
    "test_application.ApplicationTests.test_natural_read_uses_worker_receipt_instead_of_model_claim",
    "test_application.ApplicationTests.test_voice_final_uses_same_brain_core_and_clock_receipt_without_write_authority",
    "test_application.ApplicationTests.test_released_and_raw_voice_cannot_write_windows_state",
    "test_application.ApplicationTests.test_desktop_without_stdin_separates_status_and_uses_the_single_mute_owner",
    "test_device_authority.DeviceAuthorityTests.test_voice_scope_rejects_bound_windows_write_and_allows_bound_read",
    "test_application.ApplicationTests.test_natural_reads_keep_working_when_a_reference_is_pending",
    "test_application.ApplicationTests.test_written_model_report_cannot_execute_or_store_a_success_claim",
    "test_device_authority.DeviceAuthorityTests.test_model_only_local_proposals_never_call_the_device",
    "test_device_authority.DeviceAuthorityTests.test_trusted_reflex_control_must_stay_inside_scope_and_literal_value",
    "test_device_authority.DeviceAuthorityTests.test_explicit_typed_level_uses_the_same_worker_without_text_or_model",
    "test_device_authority.DeviceAuthorityTests.test_typed_control_rejects_mismatched_binding_and_invalid_value",
    "test_level_evidence.LevelEvidenceTests.test_live_counterexample_rejects_25_and_accepts_explicit_26",
    "test_level_evidence.LevelEvidenceTests.test_signed_decimal_ambiguous_or_quoted_levels_never_reach_worker",
    "test_level_evidence.LevelEvidenceTests.test_unique_literal_levels_keep_the_existing_text_flows",
    "test_windows_device.PanelAdapterTests.test_numeric_success_and_provider_result_without_numeric_status",
    "test_windows_device.PanelAdapterTests.test_cim_exception_nonzero_status_or_unexpected_type_fails",
    "test_windows_device.PanelAdapterTests.test_wrong_panel_and_unsupported_level_cannot_write",
    "test_windows_worker.WindowsWorkerTests.test_cancel_during_device_probe_prevents_write",
    "test_windows_worker.WindowsWorkerTests.test_matching_level_is_rechecked_without_a_write",
    "test_windows_worker.WindowsWorkerTests.test_changed_window_is_rejected_before_native_close",
    "test_windows_worker.WindowsWorkerTests.test_wrong_installation_cannot_become_the_requested_app",
    "test_windows_worker.WindowsWorkerTests.test_device_read_error_before_change_is_not_an_unknown_write",
    "test_application.ApplicationTests.test_exact_volume_reports_only_verified_readback",
    "test_windows_worker.WindowsWorkerTests.test_scope_and_invalid_targets_never_reach_device",
    "test_windows_worker.WindowsWorkerTests.test_levels_require_exact_typed_readback_on_same_device",
    "test_windows_worker.WindowsWorkerTests.test_no_device_or_ambiguous_target_and_uncertain_write",
    "test_windows_worker.WindowsWorkerTests.test_application_matches_path_and_observed_window_state",
    "test_windows_worker.WindowsWorkerTests.test_missing_application_or_still_visible_cannot_succeed",
    "test_reflex.ReflexTests.test_exact_commands_only_propose_typed_actions",
    "test_reflex.ReflexTests.test_no_reflex_for_ambiguous_quoted_compound_or_invalid_input",
    "test_reflex.ReflexTests.test_selected_context_and_other_origins_never_use_text_reflex",
    "test_application.ApplicationTests.test_clock_and_date_reach_worker_without_model",
    "test_application.ApplicationTests.test_slow_windows_operation_announces_once_and_never_claims_failed_effect",
    "test_application.ApplicationTests.test_reflex_duration_excludes_log_delay_and_windows_time",
    "test_application.ApplicationTests.test_interrupt_reports_unverified_windows_outcome_not_muting",
    "test_application.ApplicationTests.test_non_exact_reflex_keeps_brain_route",
    "test_application.ApplicationTests.test_reflex_does_not_open_configured_model_or_consume_brain_fallback",
    "test_application.ApplicationTests.test_exact_reflex_leaves_pending_reference_unanswered",
    "test_candidates.CandidateTests.test_observed_candidates_are_the_only_accepted_references",
    "test_candidates.CandidateTests.test_unknown_or_wrong_identity_never_becomes_a_reference",
    "test_catalog.CatalogTests.test_cards_stay_short_and_capability_keeps_its_full_schema",
    "test_catalog.CatalogTests.test_search_is_literal_data_lookup_not_intent_routing",
    "test_context.ContextTests.test_observed_candidates_must_come_from_the_trusted_origin",
    "test_context.ContextTests.test_trimmed_model_history_is_bounded_and_keeps_the_request_separate",
    "test_memory.MemoryTests.test_open_question_waits_until_exact_explicit_answer_and_survives_reopen",
    "test_memory.MemoryTests.test_v1_database_is_migrated_without_losing_turns",
    "test_memory.MemoryTests.test_sourced_knowledge_correction_deletion_and_profile_isolation",
    "test_memory.MemoryTests.test_v2_migration_preserves_existing_preference_and_history",
    "test_memory.MemoryTests.test_v3_migration_preserves_knowledge",
    "test_memory.MemoryTests.test_v4_migration_preserves_reply_provenance",
    "test_memory.MemoryTests.test_preference_edit_preserves_history_and_future_data_is_not_context",
    "test_memory.MemoryTests.test_forget_conversation_removes_knowledge_linked_to_exact_turn",
    "test_memory.MemoryTests.test_recall_older_relevant_events_and_facts_and_forget_sources",
    "test_memory.MemoryTests.test_correction_and_forget_clear_transitive_reply_provenance",
    "test_core_goals.GoalTests.test_experience_requires_real_core_receipt_and_explicit_feedback",
    "test_brain.BrainDecideTests.test_recalled_data_requires_remote_consent_and_never_adds_references",
    "test_application.ApplicationTests.test_observed_history_requires_explicit_selection_no_model_call",
    "test_application.ApplicationTests.test_explicit_memory_management_is_local_and_persistent",
    "test_context.ContextTests.test_current_request_history_and_selected_attachments_remain_separate",
    "test_application.ApplicationTests.test_history_survives_real_process_restart_with_explicit_conversation",
    "test_memory.MemoryTests.test_conversation_survives_reopen_and_deduplicates_exact_request",
    "test_memory.MemoryTests.test_wrong_scope_unknown_reference_and_conflicting_reply_rejected",
    "test_memory.MemoryTests.test_explicit_preference_update_delete_and_profile_isolation",
    "test_memory.MemoryTests.test_foreign_database_and_unknown_schema_fail_without_overwrite",
    "test_groq_adapter.GroqAdapterTests.test_groq_free_route_works_without_local_engine_and_uses_profile_secret",
    "test_groq_adapter.GroqAdapterTests.test_groq_json_and_invalid_response",
    "test_gemini_adapter.GeminiAdapterTests.test_gemini_free_route_uses_own_profile_key",
    "test_gemini_adapter.GeminiAdapterTests.test_gemini_json_and_invalid_response",
    "test_cloudflare_adapter.CloudflareAdapterTests.test_cloudflare_explicit_route_and_own_account",
    "test_cloudflare_adapter.CloudflareAdapterTests.test_cloudflare_json_and_reject_invalid_account_or_reply",
    "test_groq_adapter.GroqAdapterTests.test_retry_after_and_interim_headers",
    "test_groq_adapter.GroqAdapterTests.test_cloud_http_key_is_stdin_only_and_http_errors_are_safe",
    "test_application.ApplicationTests.test_remote_selection_missing_key_is_local_error_without_local_engine",
    "test_validation_policy.AcceptancePolicyTests.test_failure_diagnostics_are_actionable_without_private_text",
    "test_provider.ProviderTests.test_one_catalog_and_local_route_needs_no_secret",
    "test_provider.ProviderTests.test_windows_protected_credentials_and_profile_isolation",
    "test_provider.ProviderTests.test_missing_secret_and_adapter_failure_do_not_fallback",
    "test_provider.ProviderTests.test_bounded_retry_and_permanent_errors",
    "test_provider.ProviderTests.test_cooldown_scoped_to_profile_and_provider",
    "test_provider.ProviderTests.test_cancel_during_retry_does_not_restart",
    "test_provider.ProviderTests.test_explicit_free_alternative_uses_own_key_and_actual_identity",
    "test_provider.ProviderTests.test_alternative_rejects_unapproved_routes_credentials_and_cancellation",
    "test_provider.ProviderTests.test_typed_class_selection_and_unsupported_modalities",
    "test_text_session.PersonalLaunchTests.test_personal_launch_uses_gemini_then_cloudflare_without_expanded_recall",
    "test_text_session.PersonalLaunchTests.test_gemini_rejects_expanded_recall_before_opening_profile",
    "test_text_session.PersonalLaunchTests.test_personal_memory_permission_does_not_enable_alternate_by_itself",
    "test_text_session.PersonalLaunchTests.test_local_only_selects_local_without_egress_or_fallback",
    "test_text_session.PersonalLaunchTests.test_missing_local_inventory_does_not_start_cloud_session",
    "test_text_session.PersonalLaunchTests.test_remote_session_cannot_reopen_local_conversation",
    "test_memory.MemoryTests.test_local_conversation_stays_local_after_reopen_and_remote_recall",
    "test_memory.MemoryTests.test_v8_migration_and_local_conversation_lock",
    "test_text_session.PersonalLaunchTests.test_default_and_explicit_gemini_do_not_expand_direct_model_permission",
    "test_provider.ProviderTests.test_catalog_gemini_fallback_and_local_failure_do_not_cross_privacy_boundary",
    "test_application.ApplicationTests.test_preferred_gemini_does_not_grant_experimental_direct_effect",
    "test_application.ApplicationTests.test_gemini_accepts_approved_cloudflare_alternative",
    "test_brain.BrainDecideTests.test_remote_reply_does_not_send_saved_preference_without_memory_consent",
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
    "test_brain.BrainDecideTests.test_goal_control_accepts_explicit_uncertainty_without_guessing",
    "test_brain.BrainDecideTests.test_goal_control_cannot_select_and_claim_target_missing",
    "test_brain.BrainDecideTests.test_goal_control_with_no_choice_uses_existing_bounded_repair",
    "test_brain.BrainDecideTests.test_goal_reference_repair_names_the_inner_object_fields",
    "test_brain.BrainDecideTests.test_one_bounded_repair_then_success_uses_the_models_own_text",
    "test_brain.BrainDecideTests.test_argument_schema_repair_uses_trusted_catalog",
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
    "test_custom_provider.CustomProviderTests.test_private_dns_blocks_transport_before_sending_key",
    "test_custom_provider.CustomProviderTests.test_public_ip_is_pinned_and_free_route_is_unchanged",
    "test_custom_provider.CustomProviderTests.test_key_is_not_allowed_in_public_settings",
    "test_custom_provider.CustomProviderTests.test_echoed_key_in_output_and_prompt_is_blocked",
    "test_custom_provider.CustomProviderTests.test_escaped_key_in_brain_json_is_blocked",
    "test_custom_provider.CustomProviderTests.test_explicit_token_field_and_existing_record_compatibility",
    "test_text_session.PersonalLaunchTests.test_explicit_model_pair_uses_the_catalog_and_rejects_mismatch",
    "test_custom_provider.CustomProviderTests.test_custom_matches_address_model_and_role",
    "test_custom_provider.CustomProviderTests.test_paid_temporary_error_never_retries_or_falls_back",
    "test_custom_provider.CustomProviderTests.test_replaced_credential_cannot_leak_to_previous_endpoint",
    "test_custom_provider.CustomProviderTests.test_transport_keeps_key_out_of_argv_and_does_not_follow_redirect",
    "test_custom_provider.CustomCLITests.test_local_enrollment_and_removal_and_no_paid_brain_repair",
    "test_wire.WireTests.test_model_diagnostic_wire_roundtrip_and_validation",
    "test_groq_adapter.GroqAdapterTests.test_openai_reported_token_counts",
    "test_gemini_adapter.GeminiAdapterTests.test_gemini_reported_usage_keeps_thoughts_separate",
    "test_application.ApplicationTests.test_task_class_cli_uses_catalog_and_rejects_unsupported",
    "test_application.ApplicationTests.test_alternative_rejects_local_primary",
    "test_application.ApplicationTests.test_clear_local_text_level_runs_without_reasking",
    "test_application.ApplicationTests.test_natural_level_does_not_run_off_terminal_or_with_unverified_model",
    "test_device_authority.DeviceAuthorityTests.test_local_text_ingress_must_bind_current_request_and_scope",
    "test_device_authority.DeviceAuthorityTests.test_audited_false_local_proposals_cannot_reach_windows",
    "test_device_authority.DeviceAuthorityTests.test_coherent_model_output_cannot_supply_its_own_local_console_proof",
    "test_application.ApplicationTests.test_typed_control_clock_runs_at_real_cli_without_model",
    "test_application.ApplicationTests.test_typed_control_fails_when_windows_does_not_verify_the_effect",
    "test_application.ApplicationTests.test_typed_control_has_no_fallback_to_text_or_other_capabilities",
    "test_device_authority.DeviceAuthorityTests.test_absolute_level_binds_explicit_device_even_when_the_other_is_mentioned",
    "test_device_authority.DeviceAuthorityTests.test_typed_effect_read_and_proposal_must_agree",
    "test_device_authority.DeviceAuthorityTests.test_direct_open_needs_exactly_one_named_supported_app_and_never_closes",
    "test_wire.WireTests.test_request_roundtrip_and_trusted_origin",
    "test_wire.WireTests.test_strict_version_fields_duplicate_keys_and_nonfinite_values",
    "test_wire.WireTests.test_brain_expert_bind_original_request_and_validate_known_capability",
    "test_wire.WireTests.test_worker_result_and_event_reject_stale_or_wrong_scope",
    "test_runtime.RuntimeTests.test_correlation_preserves_request_and_goal_scope",
    "test_runtime.RuntimeTests.test_result_requires_evidence_and_preserves_uncertain_effect",
    "test_runtime.RuntimeTests.test_runtime_event_exposes_only_safe_correlated_diagnostics",
    "test_capability.CapabilityTests.test_empty_and_single_catalog_views",
    "test_capability.CapabilityTests.test_only_a_local_change_can_allow_direct_local_text",
    "test_capability.CapabilityTests.test_same_proposal_validation_rejects_unknown_or_unsupported",
    "test_capability.CapabilityTests.test_argument_schema_rejects_missing_extra_wrong_type_and_reference",
    "test_decision.DecisionTests.test_brain_and_expert_share_request_and_action_without_effect",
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
    "test_desktop_export.DesktopExportTests.test_explicit_csv_export_uses_bound_source_and_verified_output",
    "test_desktop_export.DesktopExportTests.test_normal_csv_export_rejects_structured_reader_even_when_injected",
    "test_export_delivery.ExportDeliveryTests.test_semicolon_csv_preserves_decimal_comma_and_exact_cells",
    "test_export_delivery.ExportDeliveryTests.test_mixed_irregular_csv_never_guesses_a_delimiter_or_writes",
    "test_validation_policy.AcceptancePolicyTests.test_missing_or_skipped_csv_export_checks_cannot_pass_windows_acceptance",
    "test_validation_policy.AcceptancePolicyTests.test_expected_platform_skip_only",
    "test_validation_policy.AcceptancePolicyTests.test_empty_missing_or_unrun_suite_cannot_pass",
    "test_validation_policy.AcceptancePolicyTests.test_failed_and_expected_failure_cannot_pass",
    "test_validation_policy.AcceptancePolicyTests.test_malformed_report_cannot_pass",
})
EXPECTED_SKIP = "test_application.UnsupportedPlatformTests.test_non_windows_fails_explicitly"


class ValidationError(Exception):
    def __init__(self, code, exit_code=1, *, test_progress=None):
        super().__init__(code)
        self.code = code
        self.exit_code = exit_code
        self.test_progress = test_progress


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


_TEST_PROGRESS = re.compile(rb"JARVIS_TEST_PROGRESS (started|finished) ([A-Za-z0-9_.]{1,240})")


def _last_test_progress(stderr):
    if isinstance(stderr, str):
        stderr = stderr[-4096:].encode("utf-8", errors="replace")
    if not isinstance(stderr, bytes):
        return None
    for line in reversed(stderr[-4096:].splitlines()):
        match = _TEST_PROGRESS.fullmatch(line)
        if match:
            state, test = (part.decode("ascii") for part in match.groups())
            return {"test": test, "state": state}
    return None


def command(args, repo, env, timeout, code):
    try:
        return subprocess.run(args, cwd=repo, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        progress = _last_test_progress(exc.stderr) if code == "tests" else None
        raise ValidationError(code + "_timeout", 124, test_progress=progress) from None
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

    def __init__(self, *args, progress=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.diagnostics = []
        self.progress = progress

    def _progress(self, test, state):
        if self.progress is not None:
            name = test.id()
            if re.fullmatch(r"[A-Za-z0-9_.]{1,240}", name):
                print(f"JARVIS_TEST_PROGRESS {state} {name}", file=self.progress, flush=True)

    def startTest(self, test):
        super().startTest(test)
        self._progress(test, "started")

    def stopTest(self, test):
        self._progress(test, "finished")
        super().stopTest(test)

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
    progress = sys.stderr
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        suite = unittest.defaultTestLoader.discover(str(repo / "tests"))
        discovered = list(test_ids(suite))
        result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0,
                                         resultclass=partial(DiagnosticResult, progress=progress)).run(suite)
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


def validate(repo, sha, uv, offline, offline_cache=None):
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
            # Do not inherit ambient uv settings or change the online CI path.
            uv_env = env
            if offline_cache is not None:
                uv_env = env | {"UV_CACHE_DIR": str(offline_cache)}
                report["explicit_offline_cache"] = True
            stage = "lock_check"
            checked([uv, "lock", "--check", "--offline", *flags], repo, uv_env, 60, stage)
            report["stages"].append({"name": stage, "status": "ok"})
            stage = "locked_sync"
            checked([uv, "sync", "--locked", "--extra", "documents", *flags, *(["--offline"] if offline else [])],
                    repo, uv_env, 180, stage)
            report["stages"].append({"name": stage, "status": "ok"})
            stage = "tests"
            python = workspace / "venv" / "Scripts" / "python.exe"
            # Use the resolved per-run workspace, not the runner's TEMP spelling.
            # Jarvis must still reject non-canonical document paths in production.
            fixtures = workspace / "fixtures"
            fixtures.mkdir()
            suite_env = env | dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(fixtures))
            result = command([str(python), "-I", "-B", str(Path(__file__).resolve()),
                              "--suite", str(repo)], repo, suite_env, 180, stage)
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
        failure = {"name": stage, "status": "error", "code": error.code}
        if error.test_progress is not None:
            failure["test_progress"] = error.test_progress
        report["stages"].append(failure)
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
    parser.add_argument("--offline-cache", type=Path, help="Existing absolute uv cache, only with --offline")
    args = parser.parse_args()
    repo = args.repo.resolve()
    cache = args.offline_cache
    if cache is not None:
        if not args.offline or not cache.is_absolute():
            parser.error("--offline-cache requires --offline and an absolute path")
        try:
            cache = cache.resolve(strict=True)
        except (OSError, RuntimeError):
            parser.error("--offline-cache must be an existing directory")
        if not cache.is_dir() or cache.is_relative_to(repo) or repo.is_relative_to(cache):
            parser.error("--offline-cache must be outside and separate from the checkout")
    return validate(repo, args.sha, args.uv, args.offline, cache)


if __name__ == "__main__":
    raise SystemExit(main())
