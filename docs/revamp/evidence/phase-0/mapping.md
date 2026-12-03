# Phase 0 test inventory — old file to pytest location

`checks` is the number of `check(...)` call sites in the old script. `tests` is the
number of pytest tests collected from the new module. Files not listed as a
driver kept their path.

| Old path | Old checks | New path | New tests |
|---|---:|---|---:|
| `tests/unit/test_account_delete.py` | 15 | `tests/unit/test_account_delete.py` | 15 |
| `tests/unit/test_activity_by_hour.py` | 8 | `tests/unit/test_activity_by_hour.py` | 7 |
| `tests/unit/test_app_factory.py` | 24 | `tests/unit/test_app_factory.py` | 24 |
| `tests/unit/test_assets_dist_url.py` | 0 | `tests/unit/test_assets_dist_url.py` | 5 |
| `tests/unit/test_att_firstpaint.py` | 0 | `tests/unit/test_att_firstpaint.py` | 4 |
| `tests/unit/test_attendance_view.py` | 55 | `tests/unit/test_attendance_view.py` | 75 |
| `tests/unit/test_audit_findings.py` | 0 | `tests/unit/test_audit_findings.py` | 75 |
| `tests/unit/test_auto_sync.py` | 16 | `tests/unit/test_auto_sync.py` | 4 |
| `tests/unit/test_canary_sync.py` | 15 | `tests/unit/test_canary_sync.py` | 15 |
| `tests/unit/test_captcha_dataset.py` | 2 | `tests/unit/test_captcha_dataset.py` | 14 |
| `tests/unit/test_comment_balance.py` | 0 | `tests/unit/test_comment_balance.py` | 3 |
| `tests/unit/test_cross_site_guard.py` | 31 | `tests/unit/test_cross_site_guard.py` | 31 |
| `tests/unit/test_css_safelist.py` | 10 | `tests/unit/test_css_safelist.py` | 13 |
| `tests/unit/test_data_state_route.py` | 6 | `tests/unit/test_data_state_route.py` | 6 |
| `tests/unit/test_db_concurrency.py` | 16 | `tests/unit/test_db_concurrency.py` | 13 |
| `tests/unit/test_db_layer.py` | 25 | `tests/unit/test_db_layer.py` | 25 |
| `tests/unit/test_exam_day_today.py` | 19 | `tests/unit/test_exam_day_today.py` | 20 |
| `tests/unit/test_exams.py` | 78 | `tests/unit/test_exams.py` | 67 |
| `tests/unit/test_exams_view.py` | 1 | `tests/unit/test_exams_view.py` | 4 |
| `tests/unit/test_fault_handling.py` | 1 | `tests/unit/test_fault_handling.py` | 12 |
| `tests/unit/test_feedback.py` | 91 | `tests/unit/test_feedback.py` | 86 |
| `tests/unit/test_fernet_rotation.py` | 40 | `tests/unit/test_fernet_rotation.py` | 4 |
| `tests/unit/test_healthz.py` | 2 | `tests/unit/test_healthz.py` | 6 |
| `tests/unit/test_hourwise_join.py` | 0 | `tests/unit/test_hourwise_join.py` | 13 |
| `tests/unit/test_layout.py` | 26 | `tests/unit/test_layout.py` | 20 |
| `tests/unit/test_legacy_gone.py` | 7 | `tests/unit/test_legacy_gone.py` | 7 |
| `tests/unit/test_logging_telemetry.py` | 1 | `tests/unit/test_logging_telemetry.py` | 17 |
| `tests/unit/test_login_guide_static.py` | 0 | `tests/unit/test_login_guide_static.py` | 9 |
| `tests/unit/test_login_hardening.py` | 0 | `tests/unit/test_login_hardening.py` | 24 |
| `tests/unit/test_login_reject.py` | 0 | `tests/unit/test_login_reject.py` | 0 |
| `tests/unit/test_logout_wipes_caches.py` | 4 | `tests/unit/test_logout_wipes_caches.py` | 4 |
| `tests/unit/test_marks_view.py` | 0 | `tests/unit/test_marks_view.py` | 41 |
| `tests/unit/test_metrics.py` | 2 | `tests/unit/test_metrics.py` | 12 |
| `tests/unit/test_observability_assets.py` | 2 | `tests/unit/test_observability_assets.py` | 39 |
| `tests/unit/test_official_tt.py` | 58 | `tests/unit/test_official_tt.py` | 43 |
| `tests/unit/test_offline_shell.py` | 0 | `tests/unit/test_offline_shell.py` | 16 |
| `tests/unit/test_perf_budget.py` | 21 | `tests/unit/test_perf_budget.py` | 23 |
| `tests/unit/test_product_analytics.py` | 2 | `tests/unit/test_product_analytics.py` | 11 |
| `tests/unit/test_push_api.py` | 37 | `tests/unit/test_push_api.py` | 15 |
| `tests/unit/test_push_calc.py` | 34 | `tests/unit/test_push_calc.py` | 14 |
| `tests/unit/test_push_send.py` | 16 | `tests/unit/test_push_send.py` | 9 |
| `tests/unit/test_push_store.py` | 27 | `tests/unit/test_push_store.py` | 9 |
| `tests/unit/test_push_tick.py` | 27 | `tests/unit/test_push_tick.py` | 9 |
| `tests/unit/test_readpath_netid.py` | 0 | `tests/unit/test_readpath_netid.py` | 4 |
| `tests/unit/test_relogin_save.py` | 9 | `tests/unit/test_relogin_save.py` | 3 |
| `tests/unit/test_rollback_flag.py` | 20 | `tests/unit/test_rollback_flag.py` | 10 |
| `tests/unit/test_route_auth.py` | 0 | `tests/unit/test_route_auth.py` | 27 |
| `tests/unit/test_scope_academics.py` | 0 | `tests/unit/test_scope_academics.py` | 12 |
| `tests/unit/test_scope_campus.py` | 0 | `tests/unit/test_scope_campus.py` | 15 |
| `tests/unit/test_scope_client.py` | 0 | `tests/unit/test_scope_client.py` | 27 |
| `tests/unit/test_scope_fees.py` | 0 | `tests/unit/test_scope_fees.py` | 24 |
| `tests/unit/test_scope_only_mode.py` | 0 | `tests/unit/test_scope_only_mode.py` | 6 |
| `tests/unit/test_scope_profile.py` | 0 | `tests/unit/test_scope_profile.py` | 9 |
| `tests/unit/test_scope_sync_backoff.py` | 0 | `tests/unit/test_scope_sync_backoff.py` | 2 |
| `tests/unit/test_sessions.py` | 0 | `tests/unit/test_sessions.py` | 16 |
| `tests/unit/test_settings_push_ssr.py` | 0 | `tests/unit/test_settings_push_ssr.py` | 4 |
| `tests/unit/test_state_classes.py` | 2 | `tests/unit/test_state_classes.py` | 11 |
| `tests/unit/test_supply_chain.py` | 51 | `tests/unit/test_supply_chain.py` | 57 |
| `tests/unit/test_sw_precache_no_html.py` | 0 | `tests/unit/test_sw_precache_no_html.py` | 4 |
| `tests/unit/test_sync_cache.py` | 2 | `tests/unit/test_sync_cache.py` | 6 |
| `tests/unit/test_sync_queue.py` | 2 | `tests/unit/test_sync_queue.py` | 9 |
| `tests/unit/test_telemetry_trap.py` | 0 | `tests/unit/test_telemetry_trap.py` | 3 |
| `tests/unit/test_tt_hero.py` | 3 | `tests/unit/test_tt_hero.py` | 3 |
| `tests/unit/test_tt_history.py` | 18 | `tests/unit/test_tt_history.py` | 8 |
| `tests/unit/test_tt_island_live.py` | 8 | `tests/unit/test_tt_island_live.py` | 8 |
| `tests/unit/test_vision_verify.py` | 23 | `tests/unit/test_vision_verify.py` | 23 |
| `tests/e2e/test_att_dut.py` | 19 | `tests/e2e/test_att_dut.py` | 19 |
| `tests/e2e/test_att_view_rearm.py` | 9 | `tests/e2e/test_att_view_rearm.py` | 9 |
| `tests/e2e/test_background_dut.py` | 24 | `tests/e2e/test_background_dut.py` | 24 |
| `tests/e2e/test_copy_rearm.py` | 24 | `tests/e2e/test_copy_rearm.py` | 1 |
| `tests/e2e/test_dash_fit.py` | 30 | `tests/e2e/test_dash_fit.py` | 31 |
| `tests/e2e/test_delete_dut.py` | 12 | `tests/e2e/test_delete_dut.py` | 12 |
| `tests/e2e/test_dut_official_tt.py` | 14 | `tests/e2e/test_dut_official_tt.py` | 14 |
| `tests/e2e/test_feedback_contrast.py` | 0 | `tests/e2e/test_feedback_contrast.py` | 1 |
| `tests/e2e/test_feedback_dut.py` | 31 | `tests/e2e/test_feedback_dut.py` | 31 |
| `tests/e2e/test_fees_dut.py` | 46 | `tests/e2e/test_fees_dut.py` | 1 |
| `tests/e2e/test_island_api.py` | 0 | `tests/e2e/test_island_api.py` | 1 |
| `tests/e2e/test_login_guide_check.py` | 0 | `tests/e2e/test_login_guide_check.py` | 32 |
| `tests/e2e/test_login_guide_server.py` | 0 | `tests/e2e/test_login_guide_server.py` | 0 |
| `tests/e2e/test_lowtier_dut.py` | 13 | `tests/e2e/test_lowtier_dut.py` | 13 |
| `tests/e2e/test_marks_dut.py` | 29 | `tests/e2e/test_marks_dut.py` | 29 |
| `tests/e2e/test_nav_routes.py` | 10 | `tests/e2e/test_nav_routes.py` | 10 |
| `tests/e2e/test_navbar.py` | 34 | `tests/e2e/test_navbar.py` | 34 |
| `tests/e2e/test_offline_routes.py` | 52 | `tests/e2e/test_offline_routes.py` | 1 |
| `tests/e2e/test_page_chrome_dut.py` | 11 | `tests/e2e/test_page_chrome_dut.py` | 11 |
| `tests/e2e/test_panel_api.py` | 0 | `tests/e2e/test_panel_api.py` | 31 |
| `tests/e2e/test_perf_budget_e2e.py` | 12 | `tests/e2e/test_perf_budget_e2e.py` | 12 |
| `tests/e2e/test_personal.py` | 24 | `tests/e2e/test_personal.py` | 24 |
| `tests/e2e/test_pull_dut.py` | 12 | `tests/e2e/test_pull_dut.py` | 12 |
| `tests/e2e/test_push_sw.py` | 11 | `tests/e2e/test_push_sw.py` | 11 |
| `tests/e2e/test_push_ui.py` | 25 | `tests/e2e/test_push_ui.py` | 25 |
| `tests/e2e/test_refresh_wiring.py` | 12 | `tests/e2e/test_refresh_wiring.py` | 1 |
| `tests/e2e/test_route_panels.py` | 0 | `tests/e2e/test_route_panels.py` | 9 |
| `tests/e2e/test_scope_first_paint.py` | 10 | `tests/e2e/test_scope_first_paint.py` | 10 |
| `tests/e2e/test_scope_profile_dut.py` | 16 | `tests/e2e/test_scope_profile_dut.py` | 1 |
| `tests/e2e/test_sw.py` | 7 | `tests/e2e/test_sw.py` | 7 |
| `tests/e2e/test_sync_data_dut.py` | 24 | `tests/e2e/test_sync_data_dut.py` | 1 |
| `tests/e2e/test_timetable_edit_dut.py` | 22 | `tests/e2e/test_timetable_edit_dut.py` | 22 |
| `tests/e2e/test_touchfeel_dut.py` | 7 | `tests/e2e/test_touchfeel_dut.py` | 7 |
| `tests/e2e/test_widget_parity_dut.py` | 5 | `tests/e2e/test_widget_parity_dut.py` | 5 |
| `tests/e2e/test_xss.py` | 0 | `tests/e2e/test_xss.py` | 1 |
| `tests/e2e/a11y.py` | n/a (route loop) | `tests/e2e/test_a11y.py` | 26 |
| `tests/e2e/stress.py` | n/a (flaky loop) | `tests/e2e/test_stress.py` | 15 |
| `tests/e2e/route_paint.py` + `offline_paint.py` + `scripts/offline_proof.sh` | 17 | `tests/e2e/test_offline_proof.py` | 2 |

Totals: old meaningful checks **1458** (857 unit + 545 e2e scripts + ~56 driver rows);
new collected tests **1654** (1158 unit + 496 e2e). Every converted browser flow
asserts each recorded row; flows that end in one aggregate test record all their rows
and fail on the first failing row.
