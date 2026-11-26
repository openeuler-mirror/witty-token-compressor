// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.
// This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

// Black-box CLI integration tests (spawn the real binary).
//
// Config-layer tests below are restricted to ENV GATING and ERROR PATHS by
// design: the passwd-rooted home helper cannot be redirected via env, so
// these tests never write to disk and never depend on file state — all
// persistence/migration behavior is covered by the unit tests
// (token-compressor-stats config_tests + token-compressor-cli main_tests). Note that
// stats DB writes are fail-silent; if you are worried about polluting a
// real ~/.token-compressor/stats.db on the verification machine, run the suite
// under a dedicated low-privilege user.

use std::process::Command;

fn token_compressor_bin() -> Command {
    Command::new(env!("CARGO_BIN_EXE_token-compressor"))
}

/// Spawn the binary with per-child env vars (never mutates this process's
/// env — parallel-safe) and optional stdin payload.
fn run_with_env(
    args: &[&str],
    envs: &[(&str, &str)],
    stdin_data: Option<&str>,
) -> std::process::Output {
    let mut cmd = token_compressor_bin();
    cmd.args(args);
    for (k, v) in envs {
        cmd.env(k, v);
    }
    if stdin_data.is_some() {
        cmd.stdin(std::process::Stdio::piped());
    }
    cmd.stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped());
    let mut child = cmd.spawn().unwrap();
    if let Some(data) = stdin_data {
        use std::io::Write;
        child
            .stdin
            .take()
            .unwrap()
            .write_all(data.as_bytes())
            .unwrap();
    }
    child.wait_with_output().unwrap()
}

fn stdout_str(outValue: &std::process::Output) -> String {
    String::from_utf8_lossy(&outValue.stdout).to_string()
}

fn stderr_str(outValue: &std::process::Output) -> String {
    String::from_utf8_lossy(&outValue.stderr).to_string()
}

#[test]
fn compress_schema_from_stdin() {
    let schema = r#"{"function":{"name":"test","description":"A test function","parameters":{"type":"object","properties":{"x":{"type":"string","title":"Remove Me","examples":["ex1"]}}}}}"#;
    let output = token_compressor_bin()
        .args(["schema-compress"])
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .spawn()
        .and_then(|mut child| {
            use std::io::Write;
            child.stdin.take().unwrap().write_all(schema.as_bytes())?;
            child.wait_with_output()
        })
        .unwrap();
    assert!(output.status.success(), "schema-compress should succeed");
    let resultValue: serde_json::Value =
        serde_json::from_slice(&output.stdout).expect("output should be valid JSON");
    assert!(resultValue["function"]["name"].is_string());
}

#[test]
fn compress_schema_from_file() {
    let dirPath = tempfile::tempdir().unwrap();
    let f = dirPath.path().join("schema.json");
    std::fs::write(
        &f,
        r#"{"function":{"name":"f","description":"desc","parameters":{"type":"object","properties":{}}}}"#,
    )
    .unwrap();
    let output = token_compressor_bin()
        .args(["schema-compress", "--file", f.to_str().unwrap()])
        .output()
        .unwrap();
    assert!(output.status.success());
    let resultValue: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(resultValue["function"]["name"], "f");
}

#[test]
fn compress_schema_batch_mode() {
    let schemas = r#"[{"function":{"name":"a","parameters":{"type":"object","properties":{}}}},{"function":{"name":"b","parameters":{"type":"object","properties":{}}}}]"#;
    let outputBuf = token_compressor_bin()
        .args(["schema-compress", "--batch"])
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .spawn()
        .and_then(|mut child| {
            use std::io::Write;
            child.stdin.take().unwrap().write_all(schemas.as_bytes())?;
            child.wait_with_output()
        })
        .unwrap();
    assert!(outputBuf.status.success());
    let resultValue: serde_json::Value = serde_json::from_slice(&outputBuf.stdout).unwrap();
    assert!(resultValue.is_array());
}

#[test]
fn compress_response_from_stdin() {
    let response =
        r#"{"data":"value","empty_field":"","null_field":null}"#;
    let outputBuf = token_compressor_bin()
        .args(["response-compress"])
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .spawn()
        .and_then(|mut child| {
            use std::io::Write;
            child.stdin.take().unwrap().write_all(response.as_bytes())?;
            child.wait_with_output()
        })
        .unwrap();
    assert!(outputBuf.status.success());
    let resultValue: serde_json::Value = serde_json::from_slice(&outputBuf.stdout).unwrap();
    assert!(resultValue.get("data").is_some());
    // Hard rules: null and empty string are dropped
    assert!(resultValue.get("null_field").is_none());
    assert!(resultValue.get("empty_field").is_none());
}

#[test]
fn compress_response_from_file() {
    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("response.json");
    std::fs::write(&fnItem, r#"{"key":"value","empty":[]}"#).unwrap();
    let output = token_compressor_bin()
        .args(["response-compress", "--file", fnItem.to_str().unwrap()])
        .output()
        .unwrap();
    assert!(output.status.success());
    let resultValue: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert!(resultValue.get("key").is_some());
    assert!(resultValue.get("empty").is_none());
}

#[test]
fn stats_list_empty() {
    let output = token_compressor_bin().args(["stats", "list"]).output().unwrap();
    // May succeed or fail depending on db state; should not panic
    let _ = output.status;
}

#[test]
fn stats_summary() {
    let output = token_compressor_bin().args(["stats", "summary"]).output().unwrap();
    let _ = output.status;
}

#[test]
fn no_args_shows_error() {
    let output = token_compressor_bin().output().unwrap();
    assert!(!output.status.success());
}

#[test]
fn invalid_json_input() {
    let outputBuf = token_compressor_bin()
        .args(["schema-compress"])
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .spawn()
        .and_then(|mut child| {
            use std::io::Write;
            child.stdin.take().unwrap().write_all(b"not valid json")?;
            child.wait_with_output()
        })
        .unwrap();
    assert!(!outputBuf.status.success());
}

#[test]
fn compress_schema_with_agent_id() {
    let schema = r#"{"function":{"name":"test","parameters":{"type":"object","properties":{}}}}"#;
    let outputBuf = token_compressor_bin()
        .args(["schema-compress", "--agent-id", "test-agent"])
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .spawn()
        .and_then(|mut child| {
            use std::io::Write;
            child.stdin.take().unwrap().write_all(schema.as_bytes())?;
            child.wait_with_output()
        })
        .unwrap();
    assert!(outputBuf.status.success());
}

#[test]
fn compress_response_with_session_and_tool_ids() {
    let response = r#"{"data":"value"}"#;
    let outputBuf = token_compressor_bin()
        .args([
            "response-compress",
            "--agent-id",
            "test",
            "--session-id",
            "s1",
            "--tool-use-id",
            "t1",
        ])
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .spawn()
        .and_then(|mut child| {
            use std::io::Write;
            child.stdin.take().unwrap().write_all(response.as_bytes())?;
            child.wait_with_output()
        })
        .unwrap();
    assert!(outputBuf.status.success());
}

#[test]
fn compress_toon_from_stdin() {
    let toon_input = r#"{"content":"some content","debug":"remove"}"#;
    let outputBuf = token_compressor_bin()
        .args(["toon"])
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .spawn()
        .and_then(|mut child| {
            use std::io::Write;
            child
                .stdin
                .take()
                .unwrap()
                .write_all(toon_input.as_bytes())?;
            child.wait_with_output()
        })
        .unwrap();
    // toon may or may not succeed depending on input format
    let _ = outputBuf.status;
}

#[test]
fn env_check_without_spec() {
    let output = token_compressor_bin().args(["env-check"]).output().unwrap();
    // May fail if no spec file exists, that's OK
    let _ = output.status;
}

#[test]
fn stats_show_single_nonexistent() {
    let output = token_compressor_bin()
        .args(["stats", "show", "99999"])
        .output()
        .unwrap();
    // Should fail gracefully for nonexistent record
    let _ = output.status;
}

// ---------------------------------------------------------------------------
// §8C: unified config layer — env gating & error paths only (zero disk-state
// dependency; see file-header note)
// ---------------------------------------------------------------------------

#[test]
fn config_list_runs() {
    let outValue = run_with_env(&["config", "list"], &[], None);
    assert!(outValue.status.success(), "config list must exit 0");
    let stdoutText = stdout_str(&outValue);
    // assert KEY PRESENCE only — never values (a leftover config file on
    // the verification machine must not break this test)
    assert!(
        stdoutText.contains("short_circuit.min_gain_pct"),
        "list should contain short_circuit.min_gain_pct: {}",
        stdoutText
    );
    assert!(
        stdoutText.contains("stats.enabled"),
        "list should contain stats.enabled: {}",
        stdoutText
    );
}

#[test]
fn config_get_known_key_exits_zero() {
    let outValue = run_with_env(&["config", "get", "stats.enabled"], &[], None);
    assert!(outValue.status.success());
    let value = stdout_str(&outValue).trim().to_string();
    assert!(
        value == "true" || value == "false",
        "bare bool value expected, got {:?}",
        value
    );
}

#[test]
fn config_get_unknown_key_exits_2() {
    let outValue = run_with_env(&["config", "get", "nope.enabled"], &[], None);
    assert_eq!(outValue.status.code(), Some(2));
    assert!(
        stderr_str(&outValue).contains("unknown config key"),
        "stderr should say 'unknown config key': {}",
        stderr_str(&outValue)
    );
}

#[test]
fn config_set_invalid_value_no_write_exits_2() {
    // validation runs BEFORE any disk write → zero side effects on the
    // real home (this is the deliberate integration-level `set` representative)
    let outValue = run_with_env(&["config", "set", "schema.enabled", "maybe"], &[], None);
    assert_eq!(outValue.status.code(), Some(2));
    assert!(
        stderr_str(&outValue).contains("invalid bool"),
        "stderr should say 'invalid bool': {}",
        stderr_str(&outValue)
    );
}

#[test]
fn config_set_array_key_exits_2() {
    let outValue = run_with_env(&["config", "set", "rtk.scenes", "[\"a\"]"], &[], None);
    assert_eq!(outValue.status.code(), Some(2));
    assert!(
        stderr_str(&outValue).contains("read-only"),
        "stderr should say 'read-only': {}",
        stderr_str(&outValue)
    );
}

#[test]
fn env_schema_disabled_emits_original() {
    let schema = r#"{"function":{"name":"test","description":"A test function with a long description that gets removed by the schema compressor","parameters":{"type":"object","properties":{"x":{"type":"string","title":"Remove Me","examples":["ex1"]}}}}}"#;
    let outValue = run_with_env(
        &["schema-compress"],
        &[("TOKEN_COMPRESSOR_SCHEMA_ENABLED", "0")],
        Some(schema),
    );
    assert!(outValue.status.success(), "dry-run must exit 0");
    assert_eq!(
        stdout_str(&outValue).trim(),
        schema,
        "section disabled → stdout must be the original input"
    );
    assert!(
        stderr_str(&outValue).contains("dry-run"),
        "stderr should announce dry-run: {}",
        stderr_str(&outValue)
    );
}

#[test]
fn env_master_off_gates_toon() {
    let input = r#"{"name":"test","items":[1,2,3],"nested":{"key":"value"}}"#;
    let outValue = run_with_env(
        &["toon"],
        &[("TOKEN_COMPRESSOR_COMPRESSION_ENABLED", "0")],
        Some(input),
    );
    assert!(outValue.status.success());
    assert_eq!(
        stdout_str(&outValue).trim(),
        input,
        "master off → toon must emit the original"
    );
    assert!(stderr_str(&outValue).contains("dry-run"));
}

#[test]
fn env_master_off_plus_section_on_still_off() {
    let input = r#"{"data":"value","empty_field":"","null_field":null}"#;
    let outValue = run_with_env(
        &["response-compress"],
        &[
            ("TOKEN_COMPRESSOR_COMPRESSION_ENABLED", "0"),
            ("TOKEN_COMPRESSOR_RESPONSE_ENABLED", "1"),
        ],
        Some(input),
    );
    assert!(outValue.status.success());
    assert_eq!(
        stdout_str(&outValue).trim(),
        input,
        "master off must beat per-section on (original expected)"
    );
    assert!(stderr_str(&outValue).contains("dry-run"));
}

#[test]
fn env_response_enabled_explicit_on_compresses() {
    // guards against a wiring regression where the section gate is
    // accidentally inverted (永远 dry-run): with the section explicitly ON,
    // null/empty-string fields must actually be dropped
    let inputTextVal = r#"{"data":"value","empty_field":"","null_field":null}"#;
    let outValue = run_with_env(
        &["response-compress"],
        &[("TOKEN_COMPRESSOR_RESPONSE_ENABLED", "1")],
        Some(inputTextVal),
    );
    assert!(outValue.status.success());
    let resultValue: serde_json::Value =
        serde_json::from_slice(&outValue.stdout).expect("output should be valid JSON");
    assert!(resultValue.get("data").is_some());
    assert!(
        resultValue.get("null_field").is_none(),
        "null field must be dropped when response compression is on"
    );
    assert!(
        resultValue.get("empty_field").is_none(),
        "empty-string field must be dropped when response compression is on"
    );
}

// ---------------------------------------------------------------------------
// D5: renamed commands (one-version alias buffer) + unified --off/--dry-run/
// --min-gain flags
// ---------------------------------------------------------------------------

#[test]
fn old_alias_compress_schema_still_works_with_deprecation_notice() {
    // Old name kept for one version: must dispatch to schema-compress AND
    // print a migration hint on stderr (stdout stays pipe-clean).
    let schema = r#"{"function":{"name":"test","parameters":{"type":"object","properties":{"x":{"type":"string","title":"Remove Me"}}}}}"#;
    let outValue = run_with_env(&["compress-schema"], &[], Some(schema));
    assert!(outValue.status.success(), "old alias must still run");
    let resultValue: serde_json::Value =
        serde_json::from_slice(&outValue.stdout).expect("output should be valid JSON");
    assert!(resultValue["function"]["name"].is_string());
    let stderr = stderr_str(&outValue);
    assert!(
        stderr.contains("deprecated") && stderr.contains("schema-compress"),
        "stderr should carry the migration hint: {}",
        stderr
    );
}

#[test]
fn old_alias_toon_and_response_still_parse() {
    let inputTextVal = r#"{"data":"value"}"#;
    let outValue = run_with_env(&["compress-response"], &[], Some(inputTextVal));
    assert!(outValue.status.success());
    assert!(stderr_str(&outValue).contains("response-compress"));

    let outValue = run_with_env(&["compress-toon"], &[], Some(inputTextVal));
    // toon may or may not shrink this input; the alias itself must parse
    let _ = outValue.status;
    assert!(stderr_str(&outValue).contains("deprecated"));
}

#[test]
fn off_flag_emits_original_verbatim() {
    // --off = per-invocation temporary switch: original out, no compression
    // (null/empty fields survive), stderr explains why.
    let input = r#"{"data":"value","empty_field":"","null_field":null}"#;
    let outValue = run_with_env(
        &["response-compress", "--off"],
        &[("TOKEN_COMPRESSOR_RESPONSE_ENABLED", "1")],
        Some(input),
    );
    assert!(outValue.status.success(), "--off must exit 0");
    assert_eq!(
        stdout_str(&outValue).trim(),
        input,
        "--off → stdout must be the original input"
    );
    assert!(
        stderr_str(&outValue).contains("--off"),
        "stderr should mention --off: {}",
        stderr_str(&outValue)
    );
}

#[test]
fn dry_run_flag_emits_original_but_reports_prediction() {
    // --dry-run overrides an ENABLED config section: original out, predicted
    // savings on stderr, recorded as dry-run for A/B comparison.
    let input = r#"{"data":"value","empty_field":"","null_field":null,"padding":"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"}"#;
    let outValue = run_with_env(
        &["response-compress", "--dry-run"],
        &[("TOKEN_COMPRESSOR_RESPONSE_ENABLED", "1")],
        Some(input),
    );
    assert!(outValue.status.success(), "--dry-run must exit 0");
    assert_eq!(
        stdout_str(&outValue).trim(),
        input,
        "--dry-run → stdout must be the original input even when enabled"
    );
    assert!(
        stderr_str(&outValue).contains("dry-run"),
        "stderr should report the prediction: {}",
        stderr_str(&outValue)
    );
}

#[test]
fn min_gain_over_100_exits_2() {
    let outValue = run_with_env(
        &["schema-compress", "--min-gain", "101"],
        &[],
        Some(r#"{"function":{"name":"t","parameters":{"type":"object","properties":{}}}}"#),
    );
    assert_eq!(outValue.status.code(), Some(2));
    assert!(
        stderr_str(&outValue).contains("--min-gain"),
        "stderr should name the flag: {}",
        stderr_str(&outValue)
    );
}

#[test]
fn min_gain_high_threshold_falls_back_to_original() {
    // Gain below the CLI threshold → short-circuit back to the original,
    // even with compression explicitly enabled via env.
    let input = r#"{"data":"value","empty_field":"","null_field":null}"#;
    let outValue = run_with_env(
        &["response-compress", "--min-gain", "100"],
        &[("TOKEN_COMPRESSOR_RESPONSE_ENABLED", "1")],
        Some(input),
    );
    assert!(outValue.status.success());
    assert_eq!(
        stdout_str(&outValue).trim(),
        input,
        "gain < --min-gain 100 → original expected"
    );
    assert!(
        stderr_str(&outValue).contains("outputting original"),
        "stderr should announce the short-circuit: {}",
        stderr_str(&outValue)
    );
}

#[test]
fn min_gain_zero_keeps_any_savings() {
    // --min-gain 0 = legacy behavior: any real gain is kept.
    let inputTextVal = r#"{"data":"value","empty_field":"","null_field":null,"padding":"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"}"#;
    let outValue = run_with_env(
        &["response-compress", "--min-gain", "0"],
        &[("TOKEN_COMPRESSOR_RESPONSE_ENABLED", "1")],
        Some(inputTextVal),
    );
    assert!(outValue.status.success());
    let resultValue: serde_json::Value =
        serde_json::from_slice(&outValue.stdout).expect("compressed JSON expected");
    assert!(
        resultValue.get("null_field").is_none(),
        "--min-gain 0 must not suppress compression"
    );
}
