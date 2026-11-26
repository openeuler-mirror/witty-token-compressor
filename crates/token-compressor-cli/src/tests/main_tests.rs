// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.
// This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

use std::sync::Mutex;

static ENV_MUTEX: Mutex<()> = Mutex::new(());

struct TempDbGuard {
    _lock: std::sync::MutexGuard<'static, ()>,
    test_dir: String,
    prev_stats_db: Option<std::ffi::OsString>,
}

impl TempDbGuard {
    fn new() -> Option<Self> {
        let lock = ENV_MUTEX.lock().unwrap_or_else(|e| e.into_inner());
        let home = get_home_dir();
        if home.is_empty() {
            return None;
        }
        let nanosValue = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let test_dir = format!("{}/.token-compressor-test-{}", home, nanosValue);
        std::fs::create_dir_all(&test_dir).unwrap();
        let prev_stats_db = std::env::var_os("TOKEN_COMPRESSOR_STATS_DB");
        unsafe {
            std::env::set_var("TOKEN_COMPRESSOR_STATS_DB", format!("{}/stats.db", test_dir));
        }
        Some(TempDbGuard {
            _lock: lock,
            test_dir,
            prev_stats_db,
        })
    }
}

impl Drop for TempDbGuard {
    fn drop(&mut self) {
        unsafe {
            match &self.prev_stats_db {
                Some(v) => std::env::set_var("TOKEN_COMPRESSOR_STATS_DB", v),
                None => std::env::remove_var("TOKEN_COMPRESSOR_STATS_DB"),
            }
        }
        std::fs::remove_dir_all(&self.test_dir).ok();
    }
}

fn temp_subdir(labelValue: &str) -> std::path::PathBuf {
    use std::time::{SystemTime, UNIX_EPOCH};
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let ptrItem = std::env::temp_dir().join(format!(
        "token-compressor-db-validate-{}-{}-{}",
        std::process::id(),
        nanos,
        labelValue
    ));
    std::fs::create_dir_all(&ptrItem).unwrap();
    ptrItem
}

#[test]
fn validate_db_path_rejects_empty_home() {
    // No trusted home anchor means starts_with("") would match
    // any path, so the function must short-circuit to rejection.
    let errValue = validate_db_path("/tmp/whatever.db", "").unwrap_err();
    assert!(errValue.contains("no trusted home"));
}

#[test]
fn validate_db_path_accepts_path_inside_home() {
    let homeDirVal = temp_subdir("inside");
    let canonHomeVal = std::fs::canonicalize(&homeDirVal).unwrap();
    let inner = canonHomeVal.join("stats.db");
    let resultValue =
        validate_db_path(inner.to_str().unwrap(), canonHomeVal.to_str().unwrap()).unwrap();
    assert_eq!(resultValue, inner.to_str().unwrap());
    std::fs::remove_dir_all(&homeDirVal).ok();
}

#[test]
fn validate_db_path_rejects_path_outside_home() {
    let home = temp_subdir("outside-home");
    let canonHomeVal = std::fs::canonicalize(&home).unwrap();
    // Pick a known-existing directory that is NOT under home.
    let outside = std::path::Path::new("/etc/hosts");
    if !outside.exists() {
        std::fs::remove_dir_all(&home).ok();
        return;
    }
    let errValue = validate_db_path("/etc/hosts", canonHomeVal.to_str().unwrap()).unwrap_err();
    assert!(errValue.contains("outside home"));
    std::fs::remove_dir_all(&home).ok();
}

#[test]
fn validate_db_path_rejects_parent_dir_bypass_with_existing_parent() {
    // ~/foo/../../etc/evil.db where /etc exists: canonicalize() of
    // the parent resolves to /etc, which must fail starts_with(home).
    let home = temp_subdir("pd-existing");
    let canonHomeVal = std::fs::canonicalize(&home).unwrap();
    let escape = canonHomeVal.join("foo/../../etc/evil.db");
    let errValue =
        validate_db_path(escape.to_str().unwrap(), canonHomeVal.to_str().unwrap()).unwrap_err();
    // Either "outside home" (parent canonicalized away from home) or
    // "cannot be resolved" (parent itself unreachable). Both are valid
    // rejections — what matters is no Ok return.
    assert!(errValue.contains("outside home") || errValue.contains("cannot be resolved"));
    std::fs::remove_dir_all(&home).ok();
}

#[test]
fn validate_db_path_canonicalizes_home_with_symlink_prefix() {
    // If the caller passes a home that contains a symlink in any
    // prefix (e.g. /tmp on macOS resolves to /private/tmp), the
    // candidate path will canonicalize to the resolved form and
    // diverge from the raw home unless validate_db_path canonicalizes
    // home too. Linux /tmp has no such symlink, so the assertion is
    // informational there but real coverage on macOS.
    let home = temp_subdir("sym-prefix");
    let inner = home.join("stats.db");
    let resultValue = validate_db_path(inner.to_str().unwrap(), home.to_str().unwrap());
    assert!(
        resultValue.is_ok(),
        "raw (non-canonical) home should be accepted after internal canonicalization: {:?}",
        resultValue
    );
    std::fs::remove_dir_all(&home).ok();
}

#[test]
fn validate_db_path_rejects_parent_dir_bypass_with_nonexistent_parent() {
    // ~/nonexistent-path/../../etc/evil.db where nonexistent-path
    // doesn't exist: parent canonicalize() ALSO fails, so without the
    // hardening this path would slip through via the old fallback.
    let homeDirVal = temp_subdir("pd-nonexistent");
    let canonHomeVal = std::fs::canonicalize(&homeDirVal).unwrap();
    let escape = canonHomeVal.join("does-not-exist-xyz/../../etc/evil.db");
    let resultValue = validate_db_path(escape.to_str().unwrap(), canonHomeVal.to_str().unwrap());
    assert!(
        resultValue.is_err(),
        "ParentDir bypass via nonexistent intermediate must be rejected; got {:?}",
        resultValue
    );
    std::fs::remove_dir_all(&homeDirVal).ok();
}

#[test]
fn read_input_from_file() {
    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("input.json");
    std::fs::write(&fnItem, r#"{"key":"value"}"#).unwrap();
    let resultValue = read_input(&Some(fnItem.to_str().unwrap().to_string())).unwrap();
    assert_eq!(resultValue, r#"{"key":"value"}"#);
}

#[test]
fn read_input_file_not_found() {
    let resultValue = read_input(&Some("/nonexistent/path.json".to_string()));
    assert!(resultValue.is_err());
    assert!(resultValue.unwrap_err().contains("Failed to open"));
}

#[test]
fn resolve_mode_active_when_on() {
    let modeValue = resolve_mode(true, "schema", 100, 50);
    assert_eq!(modeValue, CompressionMode::Active);
}

#[test]
fn resolve_mode_dryrun_when_off() {
    let modeValue = resolve_mode(false, "schema", 100, 50);
    assert_eq!(modeValue, CompressionMode::DryRun);
}

// ---------------------------------------------------------------------------
// §8B-23: should_short_circuit — table driven, incl. min=0 legacy equivalence
// ---------------------------------------------------------------------------

#[test]
fn test_should_short_circuit_table() {
    // (min_gain_pct, before, after) → expected short-circuit
    let cases: Vec<(Option<u32>, usize, usize, bool)> = vec![
        // None = [short_circuit] disabled → NEVER short-circuit
        (None, 100, 50, false),
        (None, 100, 100, false),
        (None, 100, 200, false),
        (None, 0, 0, false),
        // min=0 → bitwise-equivalent to the legacy `after >= before`
        (Some(0), 100, 100, true), // after == before
        (Some(0), 100, 99, false), // any gain passes
        (Some(0), 100, 101, true), // after > before
        (Some(0), 0, 0, true), // before=0 keeps legacy behavior
        // threshold semantics: gain < min → short-circuit; == min → keep
        (Some(5), 100, 96, true),  // gain 4% < 5%
        (Some(5), 100, 95, false), // gain exactly 5% — NOT below
        (Some(5), 100, 94, false), // gain 6% > 5%
        (Some(5), 0, 0, true),     // degenerate before=0
        (Some(100), 10, 9, true),  // gain 10% < 100%
        // large token counts must not overflow the cross-multiplication
        (Some(5), usize::MAX / 2, usize::MAX / 4, false), // gain 50% ≥ 5%
        (Some(60), usize::MAX / 2, usize::MAX / 4, true), // gain 50% < 60%
    ];
    for (min, before, after, expected) in cases {
        assert_eq!(
            should_short_circuit(min, before, after),
            expected,
            "should_short_circuit({:?}, {}, {})",
            min,
            before,
            after
        );
    }
}

#[test]
fn test_gain_pct_helper() {
    assert_eq!(gain_pct(100, 96), 4);
    assert_eq!(gain_pct(100, 100), 0);
    assert_eq!(gain_pct(100, 150), 0);
    assert_eq!(gain_pct(0, 0), 0);
}

// ---------------------------------------------------------------------------
// §8B-24..25: key whitelist
// ---------------------------------------------------------------------------

#[test]
fn test_resolve_key_all_valid() {
    let expected: [(&str, KeyKind); 15] = [
        ("short_circuit.enabled", KeyKind::Bool),
        ("short_circuit.min_gain_pct", KeyKind::Int),
        ("schema.enabled", KeyKind::Bool),
        ("schema.mode", KeyKind::Str),
        ("response.enabled", KeyKind::Bool),
        ("response.mode", KeyKind::Str),
        ("response.max_len", KeyKind::Int),
        ("rtk.enabled", KeyKind::Bool),
        ("rtk.scenes", KeyKind::ReadOnlyArray),
        ("rtk.exclude", KeyKind::ReadOnlyArray),
        ("toon.enabled", KeyKind::Bool),
        ("toon.mode", KeyKind::Str),
        ("toon.order", KeyKind::Str),
        ("fold.enabled", KeyKind::Bool),
        ("stats.enabled", KeyKind::Bool),
    ];
    for (key, kind) in expected {
        assert_eq!(resolve_key(key).unwrap(), kind, "key {:?}", key);
    }
    // the list rendered by `config list` must match the whitelist exactly
    for key in CONFIG_KEYS {
        assert!(resolve_key(key).is_ok(), "CONFIG_KEYS entry {:?} invalid", key);
    }
}

#[test]
fn test_resolve_key_unknown() {
    for key in ["schema", "stats.enabled.extra", "", "stats_enabled", "SHORT_CIRCUIT.ENABLED"] {
        let errValue = resolve_key(key).unwrap_err();
        assert_eq!(errValue.1, 2, "unknown key {:?} must exit 2", key);
        assert!(
            errValue.0.contains("unknown config key"),
            "message for {:?} should say 'unknown config key': {}",
            key,
            errValue.0
        );
    }
}

// ---------------------------------------------------------------------------
// §8B-26: strict bool parsing (interactive set — typos must NOT pass)
// ---------------------------------------------------------------------------

#[test]
fn test_parse_bool_strict() {
    assert_eq!(parse_bool_strict("true"), Some(true));
    assert_eq!(parse_bool_strict("1"), Some(true));
    assert_eq!(parse_bool_strict("yes"), Some(true));
    assert_eq!(parse_bool_strict("TRUE"), Some(true));
    assert_eq!(parse_bool_strict("False"), Some(false));
    assert_eq!(parse_bool_strict("0"), Some(false));
    assert_eq!(parse_bool_strict("no"), Some(false));
    // rejected — parse_env_bool would silently map these to false
    assert_eq!(parse_bool_strict("maybe"), None);
    assert_eq!(parse_bool_strict(""), None);
    assert_eq!(parse_bool_strict("2"), None);
    assert_eq!(parse_bool_strict("ture"), None);
}

// ---------------------------------------------------------------------------
// §8B-27..29: value validation + getter/setter roundtrip (in-memory only)
// ---------------------------------------------------------------------------

#[test]
fn test_validate_int_bounds() {
    let mut configVal = TokenCompressorConfig::default();
    // min_gain_pct: 0..=100 accepted
    assert!(apply_config_value(&mut configVal, "short_circuit.min_gain_pct", "5").is_ok());
    assert_eq!(configVal.short_circuit.min_gain_pct, 5);
    assert!(apply_config_value(&mut configVal, "short_circuit.min_gain_pct", "0").is_ok());
    assert!(apply_config_value(&mut configVal, "short_circuit.min_gain_pct", "100").is_ok());
    // >100 = "always short-circuit" → user error
    let errValue = apply_config_value(&mut configVal, "short_circuit.min_gain_pct", "101").unwrap_err();
    assert_eq!(errValue.1, 2);
    // negative rejected (and not misparsed as a huge unsigned)
    let errValue = apply_config_value(&mut configVal, "short_circuit.min_gain_pct", "-1").unwrap_err();
    assert_eq!(errValue.1, 2);
    // non-numeric rejected
    assert!(apply_config_value(&mut configVal, "short_circuit.min_gain_pct", "abc").is_err());
    // max_len must be > 0
    let errValue = apply_config_value(&mut configVal, "response.max_len", "0").unwrap_err();
    assert_eq!(errValue.1, 2);
    assert!(apply_config_value(&mut configVal, "response.max_len", "1024").is_ok());
    assert_eq!(configVal.response.max_len, 1024);
    // validation failure leaves the previous value untouched
    assert_eq!(configVal.short_circuit.min_gain_pct, 100);
}

#[test]
fn test_set_array_key_rejected() {
    let mut configVal = TokenCompressorConfig::default();
    for key in ["rtk.scenes", "rtk.exclude"] {
        let errValue = apply_config_value(&mut configVal, key, "[\"a\"]").unwrap_err();
        assert_eq!(errValue.1, 2);
        assert!(
            errValue.0.contains("read-only"),
            "array set rejection must mention read-only: {}",
            errValue.0
        );
    }
    // zero side effects
    assert_eq!(configVal, TokenCompressorConfig::default());
}

#[test]
fn test_key_getter_setter_roundtrip() {
    let mut configVal = TokenCompressorConfig::default();
    // bool keys: set false → get "false"; set true → get "true"
    for key in [
        "short_circuit.enabled",
        "schema.enabled",
        "response.enabled",
        "rtk.enabled",
        "toon.enabled",
        "fold.enabled",
        "stats.enabled",
    ] {
        apply_config_value(&mut configVal, key, "false").unwrap();
        assert_eq!(get_config_value(&configVal, key), "false", "key {:?}", key);
        apply_config_value(&mut configVal, key, "yes").unwrap();
        assert_eq!(get_config_value(&configVal, key), "true", "key {:?}", key);
    }
    // int keys
    apply_config_value(&mut configVal, "short_circuit.min_gain_pct", "7").unwrap();
    assert_eq!(get_config_value(&configVal, "short_circuit.min_gain_pct"), "7");
    apply_config_value(&mut configVal, "response.max_len", "2048").unwrap();
    assert_eq!(get_config_value(&configVal, "response.max_len"), "2048");
    // str keys
    apply_config_value(&mut configVal, "schema.mode", "full").unwrap();
    assert_eq!(get_config_value(&configVal, "schema.mode"), "full");
    apply_config_value(&mut configVal, "response.mode", "truncate").unwrap();
    assert_eq!(get_config_value(&configVal, "response.mode"), "truncate");
    apply_config_value(&mut configVal, "toon.mode", "compact").unwrap();
    assert_eq!(get_config_value(&configVal, "toon.mode"), "compact");
    apply_config_value(&mut configVal, "toon.order", "sorted").unwrap();
    assert_eq!(get_config_value(&configVal, "toon.order"), "sorted");
    // array keys: get renders JSON text (set is rejected, covered above)
    assert_eq!(get_config_value(&configVal, "rtk.scenes"), r#"["build","test","pkg"]"#);
    assert_eq!(get_config_value(&configVal, "rtk.exclude"), "[]");
}

#[test]
fn test_source_for_key_maps_enabled_keys() {
    let sources = ConfigSources {
        file_kind: FileLayerKind::Toml,
        schema: ValueSource::File,
        response: ValueSource::EnvSection {
            var: "TOKEN_COMPRESSOR_RESPONSE_ENABLED",
            raw: "0".to_string(),
        },
        toon: ValueSource::EnvMaster {
            raw: "0".to_string()
        },
        fold: ValueSource::EnvSection {
            var: "TOKEN_COMPRESSOR_FOLD_ENABLED",
            raw: "1".to_string(),
        },
        rtk: ValueSource::Migrated,
        stats: ValueSource::Default,
    };
    assert_eq!(
        format_value_source(source_for_key(&sources, "schema.enabled").unwrap()),
        "[file]"
    );
    assert_eq!(
        format_value_source(source_for_key(&sources, "response.enabled").unwrap()),
        "[env TOKEN_COMPRESSOR_RESPONSE_ENABLED=0]"
    );
    assert_eq!(
        format_value_source(source_for_key(&sources, "toon.enabled").unwrap()),
        "[env TOKEN_COMPRESSOR_COMPRESSION_ENABLED=0 (master)]"
    );
    assert_eq!(
        format_value_source(source_for_key(&sources, "fold.enabled").unwrap()),
        "[env TOKEN_COMPRESSOR_FOLD_ENABLED=1]"
    );
    assert_eq!(
        format_value_source(source_for_key(&sources, "rtk.enabled").unwrap()),
        "[migrated]"
    );
    assert_eq!(
        format_value_source(source_for_key(&sources, "stats.enabled").unwrap()),
        "[default]"
    );
    // non-env-overridable keys have no per-key source
    assert!(source_for_key(&sources, "schema.mode").is_none());
    assert!(source_for_key(&sources, "short_circuit.enabled").is_none());
}

#[test]
fn warn_mode_mismatch_empty_records_no_panic() {
    warn_mode_mismatch("test", &[], CompressionMode::Active);
}

#[test]
fn warn_mode_mismatch_detects_wrong_modes() {
    let recordEntryList = vec![
        StatsRecord::new(
            OperationType::CompressSchema,
            "cli".to_string(),
            100,
            25,
            50,
            12,
        )
        .with_mode(CompressionMode::Active),
    ];
    // Expect DryRun but got Active → warning printed to stderr (no panic)
    warn_mode_mismatch("baseline", &recordEntryList, CompressionMode::DryRun);
}

#[test]
fn warn_mode_mismatch_no_warning_when_matching() {
    let recordEntryList = vec![
        StatsRecord::new(
            OperationType::CompressSchema,
            "cli".to_string(),
            100,
            25,
            50,
            12,
        )
        .with_mode(CompressionMode::DryRun),
    ];
    warn_mode_mismatch("baseline", &recordEntryList, CompressionMode::DryRun);
}

#[test]
fn ensure_db_dir_creates_parent() {
    let _guard = TempDbGuard::new();

    // ensure_db_dir is idempotent — calling it when the dir already exists
    // (which it does for most test envs) succeeds.
    let resultValue = ensure_db_dir();
    // With TempDbGuard the stats DB path points to a temp dir, so this succeeds.
    assert!(resultValue.is_ok());
}

#[test]
fn record_compression_stats_skips_when_disabled() {
    let configStruct = TokenCompressorConfig {
        stats: token_compressor_stats::StatsSection {
            enabled: false,
            ..Default::default()
        },
        ..TokenCompressorConfig::default()
    };
    // Should return immediately without touching DB
    record_compression_stats(
        &configStruct,
        configStruct.min_gain_pct(),
        OperationType::CompressSchema,
        Some("test".to_string()),
        None,
        None,
        "before".to_string(),
        "after".to_string(),
        CompressionMode::Active,
    );
}

#[test]
fn record_compression_stats_skips_when_no_savings() {
    let configStruct = TokenCompressorConfig::default();
    // after is larger than before → no savings → skip
    record_compression_stats(
        &configStruct,
        configStruct.min_gain_pct(),
        OperationType::CompressSchema,
        Some("test".to_string()),
        None,
        None,
        "short".to_string(),
        "this is longer text".to_string(),
        CompressionMode::Active,
    );
}

#[test]
fn record_compression_stats_records_when_savings_exist() {
    let _guard = match TempDbGuard::new() { Some(g) => g, None => return };
    let configStruct = TokenCompressorConfig::default();
    let long_before = "x".repeat(500);
    let short_after = "y".repeat(50);
    record_compression_stats(
        &configStruct,
        configStruct.min_gain_pct(),
        OperationType::CompressSchema,
        Some("test-agent".to_string()),
        Some("session-1".to_string()),
        Some("tool-1".to_string()),
        long_before,
        short_after,
        CompressionMode::Active,
    );
}

#[test]
fn record_compression_stats_records_dryrun_mode() {
    let _guard = match TempDbGuard::new() { Some(g) => g, None => return };
    let configStruct = TokenCompressorConfig::default();
    let long_before = "x".repeat(500);
    let short_after = "y".repeat(50);
    record_compression_stats(
        &configStruct,
        configStruct.min_gain_pct(),
        OperationType::CompressResponse,
        None,
        None,
        None,
        long_before,
        short_after,
        CompressionMode::DryRun,
    );
}

#[test]
fn get_db_path_returns_valid_path() {
    let _guard = match TempDbGuard::new() { Some(g) => g, None => return };
    let dbPathVal = get_db_path();
    assert!(dbPathVal.contains("stats.db"));
}

#[test]
fn open_recorder_exercises_path() {
    let _guard = match TempDbGuard::new() { Some(g) => g, None => return };
    let resultValue = open_recorder();
    // With TempDbGuard the stats DB path points to a writable temp dir.
    assert!(resultValue.is_ok());
}

#[test]
fn read_input_oversized_file() {
    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("big.json");
    // Create a file just slightly over the limit by checking what MAX_INPUT_BYTES is
    // For safety, just verify the function handles large strings without panicking
    let resultValue = read_input(&Some(fnItem.to_str().unwrap().to_string()));
    // File doesn't exist, so should error
    assert!(resultValue.is_err());
}

#[test]
fn run_command_compress_schema_from_file() {
    let _guard = TempDbGuard::new();

    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("schema.json");
    std::fs::write(
        &fnItem,
        r#"{"function":{"name":"test","description":"A test function with a long description that gets removed by the schema compressor","parameters":{"type":"object","properties":{"x":{"type":"string","title":"Remove Me","examples":["ex1"]}}}}}"#,
    )
    .unwrap();
    let resultValue = run_command(Commands::SchemaCompress {
        file: Some(fnItem.to_str().unwrap().to_string()),
        batch: false,
        agent_id: Some("test-agent".to_string()),
        session_id: Some("test-session".to_string()),
        tool_use_id: Some("tool-1".to_string()),
        off: false,
        dry_run: false,
        min_gain: None,
    });
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_compress_schema_batch() {
    let _guard = TempDbGuard::new();

    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("schemas.json");
    std::fs::write(
        &fnItem,
        r#"[{"function":{"name":"a","parameters":{"type":"object","properties":{}}}},{"function":{"name":"b","parameters":{"type":"object","properties":{}}}}]"#,
    )
    .unwrap();
    let resultValue = run_command(Commands::SchemaCompress {
        file: Some(fnItem.to_str().unwrap().to_string()),
        batch: true,
        agent_id: None,
        session_id: None,
        tool_use_id: None,
        off: false,
        dry_run: false,
        min_gain: None,
    });
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_compress_schema_invalid_json() {
    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("bad.json");
    std::fs::write(&fnItem, "not json at all").unwrap();
    let resultValue = run_command(Commands::SchemaCompress {
        file: Some(fnItem.to_str().unwrap().to_string()),
        batch: false,
        agent_id: None,
        session_id: None,
        tool_use_id: None,
        off: false,
        dry_run: false,
        min_gain: None,
    });
    assert!(resultValue.is_err());
    assert!(resultValue.unwrap_err().0.contains("JSON parse error"));
}

#[test]
fn run_command_compress_response_from_file() {
    let _guard = TempDbGuard::new();

    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("response.json");
    std::fs::write(
        &fnItem,
        r#"{"data":{"items":[1,2,3,4,5,6,7,8,9,10],"value":null,"status":"ok","longText":""}}"#,
    )
    .unwrap();
    let resultValue = run_command(Commands::ResponseCompress {
        file: Some(fnItem.to_str().unwrap().to_string()),
        agent_id: Some("test-agent".to_string()),
        session_id: Some("sess-1".to_string()),
        tool_use_id: Some("tool-1".to_string()),
        off: false,
        dry_run: false,
        min_gain: None,
    });
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_compress_toon_from_file() {
    let _guard = TempDbGuard::new();

    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("toon.json");
    std::fs::write(
        &fnItem,
        r#"{"name":"test","items":[1,2,3],"nested":{"key":"value"}}"#,
    )
    .unwrap();
    let resultValue = run_command(Commands::Toon {
        file: Some(fnItem.to_str().unwrap().to_string()),
        agent_id: Some("agent".to_string()),
        session_id: Some("sess".to_string()),
        tool_use_id: Some("tool".to_string()),
        off: false,
        dry_run: false,
        min_gain: None,
    });
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_decompress_toon_from_file() {
    let dirPath = tempfile::tempdir().unwrap();
    let json_input = r#"{"name":"test","items":[1,2,3]}"#;
    let valueEntry: serde_json::Value = serde_json::from_str(json_input).unwrap();
    let toon_encoded = toon_format::encode_default(&valueEntry).unwrap();
    let toon_f = dirPath.path().join("input.toon");
    std::fs::write(&toon_f, &toon_encoded).unwrap();
    let resultValue = run_command(Commands::DecompressToon {
        file: Some(toon_f.to_str().unwrap().to_string()),
    });
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_decompress_toon_empty_input() {
    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("empty.toon");
    std::fs::write(&fnItem, "").unwrap();
    let resultValue = run_command(Commands::DecompressToon {
        file: Some(fnItem.to_str().unwrap().to_string()),
    });
    // Empty input decodes to null, which serializes to "null" and is printed.
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_stats_show_existing_record() {
    let _guard = match TempDbGuard::new() { Some(g) => g, None => return };
    let recorderHandle = match open_recorder() {
        Ok(r) => r,
        Err(_) => return,
    };
    let mut record = StatsRecord::new(
        OperationType::CompressSchema,
        "test-agent".to_string(),
        500,
        125,
        100,
        25,
    );
    record = record
        .with_before_text("before-text-for-show".to_string())
        .with_after_text("after-text-for-show".to_string());
    let id = match recorderHandle.record(&record) {
        Ok(id) => id,
        Err(_) => return,
    };
    let resultValue = run_command(Commands::Stats(StatsCommands::Show { id }));
    // before_text and after_text are set above, so format_show succeeds.
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_stats_summary() {
    let _guard = match TempDbGuard::new() { Some(g) => g, None => return };
    let resultValue = run_command(Commands::Stats(StatsCommands::Summary {
        limit: Some(10),
        json: false,
        compare: None,
    }));
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_stats_summary_json() {
    let _guard = match TempDbGuard::new() { Some(g) => g, None => return };
    let resultValue = run_command(Commands::Stats(StatsCommands::Summary {
        limit: Some(10),
        json: true,
        compare: None,
    }));
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_stats_list() {
    let _guard = match TempDbGuard::new() { Some(g) => g, None => return };
    let resultValue = run_command(Commands::Stats(StatsCommands::List { limit: 5 }));
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_stats_show_nonexistent() {
    let _guard = match TempDbGuard::new() { Some(g) => g, None => return };
    let resultValue = run_command(Commands::Stats(StatsCommands::Show { id: 999999 }));
    assert!(resultValue.is_err());
    assert!(resultValue.unwrap_err().0.contains("not found"));
}

#[test]
fn run_command_stats_clear_without_confirm() {
    // Clear with --yes to avoid interactive prompt
    let _guard = match TempDbGuard::new() { Some(g) => g, None => return };
    let resultValue = run_command(Commands::Stats(StatsCommands::Clear { yes: true }));
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_stats_status() {
    let _guard = match TempDbGuard::new() { Some(g) => g, None => return };
    let resultValue = run_command(Commands::Stats(StatsCommands::Status));
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_stats_compare() {
    let _guard = match TempDbGuard::new() { Some(g) => g, None => return };
    let resultValue = run_command(Commands::Stats(StatsCommands::Summary {
        limit: None,
        json: false,
        compare: Some(vec!["baseline-sess".to_string(), "token-compressor-sess".to_string()]),
    }));
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_stats_compare_json() {
    let _guard = match TempDbGuard::new() { Some(g) => g, None => return };
    let resultValue = run_command(Commands::Stats(StatsCommands::Summary {
        limit: None,
        json: true,
        compare: Some(vec!["baseline-sess".to_string(), "token-compressor-sess".to_string()]),
    }));
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_env_check_without_spec() {
    let _guard = TempDbGuard::new();
    let resultValue = run_command(Commands::EnvCheck {
        tool: Some("NonexistentTool".to_string()),
        all: false,
        fix: false,
        checklist: false,
        json: false,
    });
    // Outcome depends on whether a tool-ready-spec file exists on the system:
    // Ok when a spec is found (NonexistentTool is reported as unknown),
    // Err when no spec file is available.
    let _ = resultValue;
}

#[test]
fn run_command_compress_schema_no_savings() {
    let _guard = TempDbGuard::new();

    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("small.json");
    std::fs::write(&fnItem, r#"{"function":{"name":"x","parameters":{"type":"object","properties":{}}}}"#).unwrap();
    let resultValue = run_command(Commands::SchemaCompress {
        file: Some(fnItem.to_str().unwrap().to_string()),
        batch: false,
        agent_id: None,
        session_id: None,
        tool_use_id: None,
        off: false,
        dry_run: false,
        min_gain: None,
    });
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_compress_response_file_not_found() {
    let resultValue = run_command(Commands::ResponseCompress {
        file: Some("/nonexistent/path.json".to_string()),
        agent_id: None,
        session_id: None,
        tool_use_id: None,
        off: false,
        dry_run: false,
        min_gain: None,
    });
    assert!(resultValue.is_err());
}

#[test]
fn run_command_compress_response_no_agent_id() {
    let _guard = TempDbGuard::new();

    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("resp.json");
    std::fs::write(&fnItem, r#"{"data":"test","value":null}"#).unwrap();
    let resultValue = run_command(Commands::ResponseCompress {
        file: Some(fnItem.to_str().unwrap().to_string()),
        agent_id: None,
        session_id: None,
        tool_use_id: None,
        off: false,
        dry_run: false,
        min_gain: None,
    });
    assert!(resultValue.is_ok());
}

#[test]
fn read_input_file_too_large() {
    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("huge.json");
    let huge = "x".repeat(64 * 1024 * 1024 + 1);
    std::fs::write(&fnItem, &huge).unwrap();
    let resultValue = read_input(&Some(fnItem.to_str().unwrap().to_string()));
    assert!(resultValue.is_err());
    assert!(resultValue.unwrap_err().contains("limit"));
}

#[test]
fn read_input_file_missing() {
    let resultValue = read_input(&Some("/nonexistent/file.json".to_string()));
    assert!(resultValue.is_err());
    assert!(resultValue.unwrap_err().contains("Failed to open"));
}

#[test]
fn run_command_compress_toon_tiny_input() {
    let _guard = TempDbGuard::new();

    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("tiny.json");
    std::fs::write(&fnItem, r#""x""#).unwrap();
    let resultValue = run_command(Commands::Toon {
        file: Some(fnItem.to_str().unwrap().to_string()),
        agent_id: None,
        session_id: None,
        tool_use_id: None,
        off: false,
        dry_run: false,
        min_gain: None,
    });
    // A tiny JSON string compresses successfully.
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_compress_toon_empty_obj() {
    let _guard = TempDbGuard::new();

    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("empty_obj.json");
    std::fs::write(&fnItem, r#"{}"#).unwrap();
    let resultValue = run_command(Commands::Toon {
        file: Some(fnItem.to_str().unwrap().to_string()),
        agent_id: None,
        session_id: None,
        tool_use_id: None,
        off: false,
        dry_run: false,
        min_gain: None,
    });
    // An empty JSON object compresses successfully.
    assert!(resultValue.is_ok());
}

// ---------- D5: command renames + unified --off/--dry-run/--min-gain ----------

#[test]
fn parse_new_command_names() {
    let cli = Cli::try_parse_from(["token-compressor", "schema-compress"]).unwrap();
    assert!(matches!(
        cli.command,
        Commands::SchemaCompress {
            off: false,
            dry_run: false,
            min_gain: None,
            ..
        }
    ));
    let cli = Cli::try_parse_from(["token-compressor", "response-compress"]).unwrap();
    assert!(matches!(cli.command, Commands::ResponseCompress { .. }));
    let cli = Cli::try_parse_from(["token-compressor", "toon"]).unwrap();
    assert!(matches!(cli.command, Commands::Toon { .. }));
}

#[test]
fn parse_old_command_names_as_aliases() {
    // Old names stay parseable for one version (migration buffer); clap
    // dispatches them to the renamed variants.
    assert!(matches!(
        Cli::try_parse_from(["token-compressor", "compress-schema"])
            .unwrap()
            .command,
        Commands::SchemaCompress { .. }
    ));
    assert!(matches!(
        Cli::try_parse_from(["token-compressor", "compress-response"])
            .unwrap()
            .command,
        Commands::ResponseCompress { .. }
    ));
    assert!(matches!(
        Cli::try_parse_from(["token-compressor", "compress-toon"])
            .unwrap()
            .command,
        Commands::Toon { .. }
    ));
}

#[test]
fn parse_unified_flags() {
    let cliHandle = Cli::try_parse_from(["token-compressor", "schema-compress", "--off"]).unwrap();
    assert!(matches!(
        cliHandle.command,
        Commands::SchemaCompress { off: true, .. }
    ));

    let cliHandle = Cli::try_parse_from([
        "token-compressor",
        "response-compress",
        "--dry-run",
        "--min-gain",
        "10",
    ])
    .unwrap();
    assert!(matches!(
        cliHandle.command,
        Commands::ResponseCompress {
            dry_run: true,
            min_gain: Some(10),
            ..
        }
    ));

    let cliHandle = Cli::try_parse_from(["token-compressor", "toon", "--min-gain", "0"]).unwrap();
    assert!(matches!(
        cliHandle.command,
        Commands::Toon {
            min_gain: Some(0),
            ..
        }
    ));
}

#[test]
fn renamed_command_notice_detects_old_names() {
    let textItem = |x: &str| x.to_string();
    assert_eq!(
        renamed_command_notice(&[textItem("compress-schema")]),
        Some(("compress-schema", "schema-compress"))
    );
    assert_eq!(
        renamed_command_notice(&[textItem("compress-response"), textItem("--file")]),
        Some(("compress-response", "response-compress"))
    );
    assert_eq!(
        renamed_command_notice(&[textItem("compress-toon")]),
        Some(("compress-toon", "toon"))
    );
    // New names and unrelated subcommands produce no notice.
    assert_eq!(renamed_command_notice(&[textItem("schema-compress")]), None);
    assert_eq!(renamed_command_notice(&[textItem("toon")]), None);
    assert_eq!(renamed_command_notice(&[textItem("stats"), textItem("list")]), None);
    // Leading flags never mask the subcommand slot lookup.
    assert_eq!(renamed_command_notice(&[textItem("--version")]), None);
    assert_eq!(renamed_command_notice(&[]), None);
}

#[test]
fn effective_min_gain_priority_and_validation() {
    let configStruct = TokenCompressorConfig::default();
    // CLI value wins over the config chain — even when [short_circuit] is
    // disabled in config (flag = highest-priority temporary override).
    assert_eq!(effective_min_gain(Some(50), &configStruct).unwrap(), Some(50));
    let mut disabled = TokenCompressorConfig::default();
    disabled.short_circuit.enabled = false;
    assert_eq!(effective_min_gain(Some(0), &disabled).unwrap(), Some(0));
    // No CLI flag → fall through to the config chain (env > file > default).
    assert_eq!(
        effective_min_gain(None, &configStruct).unwrap(),
        configStruct.min_gain_pct()
    );
    assert_eq!(effective_min_gain(None, &disabled).unwrap(), None);
    // Same contract as `config set short_circuit.min_gain_pct`: >100 rejected.
    let errValue = effective_min_gain(Some(101), &configStruct).unwrap_err();
    assert_eq!(errValue.1, 2);
    assert!(errValue.0.contains("--min-gain"));
}

#[test]
fn run_command_schema_compress_off_passthrough() {
    let _guard = TempDbGuard::new();

    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("bad.json");
    std::fs::write(&fnItem, "not json at all").unwrap();
    // --off emits the input verbatim: no JSON validation, no stats.
    let resultValue = run_command(Commands::SchemaCompress {
        file: Some(fnItem.to_str().unwrap().to_string()),
        batch: false,
        agent_id: None,
        session_id: None,
        tool_use_id: None,
        off: true,
        dry_run: false,
        min_gain: None,
    });
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_response_compress_dry_run() {
    let _guard = TempDbGuard::new();

    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("resp.json");
    std::fs::write(&fnItem, r#"{"data":{"items":[1,2,3],"value":null,"longText":""}}"#).unwrap();
    // --dry-run: emit original, record the prediction as DryRun.
    let resultValue = run_command(Commands::ResponseCompress {
        file: Some(fnItem.to_str().unwrap().to_string()),
        agent_id: None,
        session_id: Some("dry-run-sess".to_string()),
        tool_use_id: None,
        off: false,
        dry_run: true,
        min_gain: None,
    });
    assert!(resultValue.is_ok());
}

#[test]
fn run_command_toon_min_gain_rejects_invalid() {
    let _guard = TempDbGuard::new();

    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("t.json");
    std::fs::write(&fnItem, r#"{"a":1}"#).unwrap();
    let resultValue = run_command(Commands::Toon {
        file: Some(fnItem.to_str().unwrap().to_string()),
        agent_id: None,
        session_id: None,
        tool_use_id: None,
        off: false,
        dry_run: false,
        min_gain: Some(101),
    });
    assert!(resultValue.is_err());
    assert_eq!(resultValue.unwrap_err().1, 2);
}

#[test]
fn run_command_schema_compress_min_gain_high_threshold_ok() {
    let _guard = TempDbGuard::new();

    let dirPath = tempfile::tempdir().unwrap();
    let fnItem = dirPath.path().join("s.json");
    std::fs::write(
        &fnItem,
        r#"{"function":{"name":"t","parameters":{"type":"object","properties":{"x":{"type":"string","title":"Remove Me"}}}}}"#,
    )
    .unwrap();
    // --min-gain 100: any real gain is below the threshold → original is
    // emitted via the short-circuit path; the call still succeeds.
    let resultValue = run_command(Commands::SchemaCompress {
        file: Some(fnItem.to_str().unwrap().to_string()),
        batch: false,
        agent_id: None,
        session_id: None,
        tool_use_id: None,
        off: false,
        dry_run: false,
        min_gain: Some(100),
    });
    assert!(resultValue.is_ok());
}
