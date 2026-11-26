// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.
// This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

// Unit tests for the 7-section TOML config.
//
// All file-layer tests inject tempfile paths via `load_with(EnvOverrides{..},
// Some(toml), Some(json))` — zero process-env mutation, zero real-home
// dependency, parallel-safe.

fn no_envs() -> EnvOverrides {
    EnvOverrides::default()
}

fn envs_with(stats: Option<&str>, master: Option<&str>, schema: Option<&str>) -> EnvOverrides {
    EnvOverrides {
        stats: stats.map(|s| s.to_string()),
        compression_master: master.map(|s| s.to_string()),
        schema: schema.map(|s| s.to_string()),
        ..EnvOverrides::default()
    }
}

// ---------------------------------------------------------------------------
// §8A-1: defaults
// ---------------------------------------------------------------------------

#[test]
fn test_default_config_sections() {
    let configVal = TokenCompressorConfig::default();
    // short_circuit
    assert!(configVal.short_circuit.enabled);
    assert_eq!(configVal.short_circuit.min_gain_pct, 5);
    // schema
    assert!(configVal.schema.enabled);
    assert_eq!(configVal.schema.mode, "short");
    // response
    assert!(configVal.response.enabled);
    assert_eq!(configVal.response.mode, "trim");
    assert_eq!(configVal.response.max_len, 4096);
    // rtk
    assert!(configVal.rtk.enabled);
    assert_eq!(configVal.rtk.scenes, vec!["build", "test", "pkg"]);
    assert!(configVal.rtk.exclude.is_empty());
    // toon
    assert!(configVal.toon.enabled);
    assert_eq!(configVal.toon.mode, "normalize");
    assert_eq!(configVal.toon.order, "stable");
    // fold
    assert!(configVal.fold.enabled);
    assert!(configVal.is_fold_enabled());
    // stats
    assert!(configVal.stats.enabled);
    // accessors agree
    assert!(configVal.is_stats_enabled());
    assert!(configVal.is_compression_enabled());
    assert_eq!(configVal.min_gain_pct(), Some(5));
}

// ---------------------------------------------------------------------------
// §8A-2..6: TOML parsing
// ---------------------------------------------------------------------------

#[test]
fn test_toml_full_parse() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(
        &tomlPathVal,
        r#"
[short_circuit]
enabled = false
min_gain_pct = 12

[schema]
enabled = false
mode = "full"

[response]
enabled = false
mode = "truncate"
max_len = 1024

[rtk]
enabled = false
scenes = ["build"]
exclude = ["^git push"]

[toon]
enabled = false
mode = "compact"
order = "sorted"

[fold]
enabled = false

[stats]
enabled = false
"#,
    )
    .unwrap();
    let configVal = TokenCompressorConfig::load_with(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    assert!(!configVal.short_circuit.enabled);
    assert_eq!(configVal.short_circuit.min_gain_pct, 12);
    assert!(!configVal.schema.enabled);
    assert_eq!(configVal.schema.mode, "full");
    assert!(!configVal.response.enabled);
    assert_eq!(configVal.response.mode, "truncate");
    assert_eq!(configVal.response.max_len, 1024);
    assert!(!configVal.rtk.enabled);
    assert_eq!(configVal.rtk.scenes, vec!["build"]);
    assert_eq!(configVal.rtk.exclude, vec!["^git push"]);
    assert!(!configVal.toon.enabled);
    assert_eq!(configVal.toon.mode, "compact");
    assert_eq!(configVal.toon.order, "sorted");
    assert!(!configVal.fold.enabled);
    assert!(!configVal.stats.enabled);
}

#[test]
fn test_toml_partial_sections_default() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(&tomlPathVal, "[schema]\nenabled = false\n").unwrap();
    let configVal = TokenCompressorConfig::load_with(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    assert!(!configVal.schema.enabled);
    assert_eq!(configVal.schema.mode, "short"); // section default fills missing key
    // the other six sections keep built-in defaults
    assert!(configVal.short_circuit.enabled);
    assert_eq!(configVal.short_circuit.min_gain_pct, 5);
    assert!(configVal.response.enabled);
    assert_eq!(configVal.response.max_len, 4096);
    assert!(configVal.rtk.enabled);
    assert_eq!(configVal.rtk.scenes, vec!["build", "test", "pkg"]);
    assert!(configVal.toon.enabled);
    assert!(configVal.fold.enabled);
    assert!(configVal.stats.enabled);
}

#[test]
fn test_toml_unknown_fields_ignored() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    // A newer version may write fields/sections this binary does not know —
    // they must be ignored, not rejected (no deny_unknown_fields).
    std::fs::write(
        &tomlPathVal,
        "[stats]\nenabled = true\ndb = \"x\"\n\n[future_section]\nfoo = 1\n",
    )
    .unwrap();
    let configVal = TokenCompressorConfig::load_with(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    assert!(configVal.stats.enabled);
}

#[test]
fn test_toml_parse_error_fails_open() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(&tomlPathVal, "not toml [[[").unwrap();
    let configVal = TokenCompressorConfig::load_with(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    // fail-open: built-in defaults
    assert_eq!(configVal, TokenCompressorConfig::default());
    // and the broken TOML does NOT fall back to a legacy JSON file
    std::fs::write(&jsonPathVal, "{\"stats_enabled\":false}").unwrap();
    let configVal = TokenCompressorConfig::load_with(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    assert!(configVal.is_stats_enabled(), "toml parse error must not fall back to json");
}

#[test]
fn test_toml_negative_int_fails_open() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(&tomlPathVal, "[short_circuit]\nmin_gain_pct = -1\n").unwrap();
    let configVal = TokenCompressorConfig::load_with(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    // u32 rejects -1 → whole file fails open to defaults
    assert_eq!(configVal.short_circuit.min_gain_pct, 5);
}

// ---------------------------------------------------------------------------
// §8A-7..12: legacy JSON migration
// ---------------------------------------------------------------------------

#[test]
fn test_migrate_compression_disabled() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(
        &jsonPathVal,
        "{\"stats_enabled\":true,\"compression_enabled\":false}",
    )
    .unwrap();
    let configVal = TokenCompressorConfig::load_with(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    // all five compression sections off
    assert!(!configVal.schema.enabled);
    assert!(!configVal.response.enabled);
    assert!(!configVal.toon.enabled);
    assert!(!configVal.rtk.enabled);
    assert!(!configVal.fold.enabled);
    assert!(!configVal.is_compression_enabled());
    // critical: migrated baseline keeps the legacy 0% threshold, NOT the new 5
    assert_eq!(configVal.short_circuit.min_gain_pct, 0);
    assert_eq!(configVal.min_gain_pct(), Some(0));
    // stats mapped through
    assert!(configVal.stats.enabled);
}

#[test]
fn test_migrate_stats_disabled() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(
        &jsonPathVal,
        "{\"stats_enabled\":false,\"compression_enabled\":true}",
    )
    .unwrap();
    let configVal = TokenCompressorConfig::load_with(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    assert!(!configVal.stats.enabled);
    assert!(configVal.schema.enabled);
    assert!(configVal.response.enabled);
    assert!(configVal.toon.enabled);
    assert!(configVal.rtk.enabled);
    assert_eq!(configVal.short_circuit.min_gain_pct, 0);
}

#[test]
fn test_migrate_both_true() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(
        &jsonPathVal,
        "{\"stats_enabled\":true,\"compression_enabled\":true}",
    )
    .unwrap();
    let configVal = TokenCompressorConfig::load_with(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    let mut expected = TokenCompressorConfig::default();
    expected.short_circuit.min_gain_pct = 0;
    assert_eq!(configVal, expected, "all-true migration equals default except min_gain_pct=0");
}

#[test]
fn test_migrate_json_parse_error_fails_open() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(&jsonPathVal, "not json").unwrap();
    let configVal = TokenCompressorConfig::load_with(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    assert_eq!(configVal, TokenCompressorConfig::default());
}

#[test]
fn test_migration_does_not_write() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    let json_body = "{\"stats_enabled\":true,\"compression_enabled\":false}";
    std::fs::write(&jsonPathVal, json_body).unwrap();
    let _cfg = TokenCompressorConfig::load_with(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    // invariant 1: migration is read-only — no TOML is materialized...
    assert!(!tomlPathVal.exists(), "load path must never write config.toml");
    // ...and the legacy JSON is byte-identical
    assert_eq!(std::fs::read_to_string(&jsonPathVal).unwrap(), json_body);
}

#[test]
fn test_toml_wins_over_json() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    // conflicting files: toml says schema off + min_gain 7; json says all on
    std::fs::write(
        &tomlPathVal,
        "[schema]\nenabled = false\n\n[short_circuit]\nmin_gain_pct = 7\n",
    )
    .unwrap();
    std::fs::write(
        &jsonPathVal,
        "{\"stats_enabled\":true,\"compression_enabled\":true}",
    )
    .unwrap();
    let (cfg, sources) =
        TokenCompressorConfig::load_with_sources(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    assert!(!cfg.schema.enabled, "toml must win over legacy json");
    assert_eq!(cfg.short_circuit.min_gain_pct, 7);
    assert_eq!(sources.file_kind, FileLayerKind::Toml);
    assert_eq!(sources.schema, ValueSource::File);
}

// ---------------------------------------------------------------------------
// §8A-13..18: env override semantics
// ---------------------------------------------------------------------------

#[test]
fn test_env_section_override() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    let configVal = TokenCompressorConfig::load_with(
        envs_with(None, None, Some("0")),
        Some(&tomlPathVal),
        Some(&jsonPathVal),
    );
    // only schema is gated off; the rest keep defaults
    assert!(!configVal.schema.enabled);
    assert!(configVal.response.enabled);
    assert!(configVal.toon.enabled);
    assert!(configVal.rtk.enabled);
    assert!(configVal.stats.enabled);
}

#[test]
fn test_env_master_off_beats_all() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    let configVal = TokenCompressorConfig::load_with(
        envs_with(None, Some("0"), Some("1")),
        Some(&tomlPathVal),
        Some(&jsonPathVal),
    );
    // master=false hard-off; per-section env=true cannot revive it
    assert!(!configVal.schema.enabled);
    assert!(!configVal.response.enabled);
    assert!(!configVal.toon.enabled);
    assert!(!configVal.rtk.enabled);
    assert!(!configVal.fold.enabled);
    // stats is NOT affected by the compression master switch
    assert!(configVal.stats.enabled);
}

#[test]
fn test_env_master_on_does_not_force() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(&tomlPathVal, "[schema]\nenabled = false\n").unwrap();
    let configVal = TokenCompressorConfig::load_with(
        envs_with(None, Some("1"), None),
        Some(&tomlPathVal),
        Some(&jsonPathVal),
    );
    // master=true grants nothing — the file's false stays false
    assert!(!configVal.schema.enabled);
}

#[test]
fn test_env_master_off_ignores_file() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(
        &tomlPathVal,
        "[schema]\nenabled = true\n\n[response]\nenabled = true\n\n[toon]\nenabled = true\n\n[rtk]\nenabled = true\n",
    )
    .unwrap();
    let (cfg, sources) = TokenCompressorConfig::load_with_sources(
        envs_with(None, Some("0"), None),
        Some(&tomlPathVal),
        Some(&jsonPathVal),
    );
    assert!(!cfg.schema.enabled);
    assert!(!cfg.response.enabled);
    assert!(!cfg.toon.enabled);
    assert!(!cfg.rtk.enabled);
    assert_eq!(
        sources.schema,
        ValueSource::EnvMaster {
            raw: "0".to_string()
        }
    );
}

#[test]
fn test_env_empty_string_unset() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(&tomlPathVal, "[schema]\nenabled = false\n").unwrap();
    let configVal = TokenCompressorConfig::load_with(
        envs_with(None, None, Some("")),
        Some(&tomlPathVal),
        Some(&jsonPathVal),
    );
    // empty env = unset → file layer decides (false)
    assert!(!configVal.schema.enabled);
}

#[test]
fn test_env_stats_independent() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(&tomlPathVal, "[schema]\nenabled = false\n").unwrap();
    let configVal = TokenCompressorConfig::load_with(
        envs_with(Some("0"), Some("1"), None),
        Some(&tomlPathVal),
        Some(&jsonPathVal),
    );
    assert!(!configVal.stats.enabled, "stats env off");
    assert!(!configVal.schema.enabled, "file value honored, master=true grants nothing");
    assert!(configVal.response.enabled);
    assert!(configVal.toon.enabled);
    assert!(configVal.rtk.enabled);
}

// ---------------------------------------------------------------------------
// §8A-19..22: save / file-only / accessors
// ---------------------------------------------------------------------------

#[test]
fn test_save_writes_toml_roundtrip() {
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("nested/config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    let mut configVal = TokenCompressorConfig::default();
    configVal.schema.enabled = false;
    configVal.short_circuit.min_gain_pct = 0;
    configVal.response.max_len = 2048;
    configVal.save_to(&tomlPathVal).unwrap();

    let reloaded = TokenCompressorConfig::load_with(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    assert_eq!(reloaded, configVal);

    let textValue = std::fs::read_to_string(&tomlPathVal).unwrap();
    assert!(textValue.contains("[short_circuit]"), "must be sectioned TOML");
    assert!(!jsonPathVal.exists(), "save must never create legacy config.json");
}

#[test]
fn test_load_file_only_ignores_envs() {
    // file-only baseline vs env-aware load, with a non-empty env snapshot.
    let file_only = TokenCompressorConfig::load_file_only();
    let with_env = TokenCompressorConfig::load_with(
        envs_with(None, Some("0"), None),
        None,
        None,
    );
    // env master=0 forces every compression section off...
    assert!(!with_env.is_compression_enabled());
    // ...while the file-only baseline equals a no-env load of the same layer
    // (deterministic regardless of what exists in the real home).
    let no_env = TokenCompressorConfig::load_with(no_envs(), None, None);
    assert_eq!(file_only, no_env);
}

#[test]
fn test_is_compression_enabled_conjunction() {
    let mut configVal = TokenCompressorConfig::default();
    assert!(configVal.is_compression_enabled());
    configVal.toon.enabled = false;
    assert!(
        !configVal.is_compression_enabled(),
        "conjunction: one section off → false"
    );
    configVal.toon.enabled = true;
    configVal.rtk.enabled = false;
    assert!(!configVal.is_compression_enabled());
    configVal.rtk.enabled = true;
    configVal.fold.enabled = false;
    assert!(!configVal.is_compression_enabled(), "fold off also breaks the conjunction");
}

#[test]
fn test_min_gain_pct_gated_by_short_circuit_enabled() {
    let mut configVal = TokenCompressorConfig::default();
    assert_eq!(configVal.min_gain_pct(), Some(5));
    configVal.short_circuit.enabled = false;
    // field value stays 5, but the accessor returns None → never short-circuit
    assert_eq!(configVal.short_circuit.min_gain_pct, 5);
    assert_eq!(configVal.min_gain_pct(), None);
}

// ---------------------------------------------------------------------------
// Legacy-16 mappings: semantics preserved, APIs rewritten to injection form
// ---------------------------------------------------------------------------

#[test]
fn test_legacy_load_missing_files_defaults() {
    // old: test_load_missing_file — no config file at all → defaults
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    let (cfg, sources) =
        TokenCompressorConfig::load_with_sources(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    assert!(cfg.is_stats_enabled());
    assert_eq!(cfg, TokenCompressorConfig::default());
    assert_eq!(sources.file_kind, FileLayerKind::NoFile);
    assert_eq!(sources.stats, ValueSource::Default);
}

#[test]
fn test_legacy_env_stats_variants() {
    // old: test_env_override_enabled/disabled/true_string/yes_variant/false_string
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    for (val, expected) in [
        ("1", true),
        ("0", false),
        ("true", true),
        ("yes", true),
        ("YES", true),
        ("false", false),
        ("no", false),
    ] {
        let configVal = TokenCompressorConfig::load_with(
            envs_with(Some(val), None, None),
            Some(&tomlPathVal),
            Some(&jsonPathVal),
        );
        assert_eq!(
            configVal.is_stats_enabled(),
            expected,
            "stats env value {:?} should parse to {}",
            val,
            expected
        );
    }
}

#[test]
fn test_legacy_env_stats_overrides_file() {
    // old: test_env_override_overrides_file — file false, env "1" → true
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(&tomlPathVal, "[stats]\nenabled = false\n").unwrap();
    let (cfg, sources) = TokenCompressorConfig::load_with_sources(
        envs_with(Some("1"), None, None),
        Some(&tomlPathVal),
        Some(&jsonPathVal),
    );
    assert!(cfg.is_stats_enabled());
    assert_eq!(
        sources.stats,
        ValueSource::EnvSection {
            var: "TOKEN_COMPRESSOR_STATS_ENABLED",
            raw: "1".to_string()
        }
    );
}

#[test]
fn test_legacy_empty_env_stats_treated_as_unset() {
    // old: test_empty_env_treated_as_unset — file true, env Some("") → true
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(&tomlPathVal, "[stats]\nenabled = true\n").unwrap();
    let configVal = TokenCompressorConfig::load_with(
        envs_with(Some(""), None, None),
        Some(&tomlPathVal),
        Some(&jsonPathVal),
    );
    assert!(configVal.is_stats_enabled());
}

#[test]
fn test_legacy_compression_file_config_honored() {
    // old: test_compression_file_config_honored — migrated json false → off
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(&jsonPathVal, "{\"compression_enabled\":false}").unwrap();
    let (cfg, sources) =
        TokenCompressorConfig::load_with_sources(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    assert!(!cfg.is_compression_enabled());
    assert_eq!(sources.file_kind, FileLayerKind::LegacyJson);
    assert_eq!(sources.schema, ValueSource::Migrated);
}

#[test]
fn test_legacy_compression_empty_env_treated_as_unset() {
    // old: test_compression_empty_env_treated_as_unset — file false + env "" → false
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(&jsonPathVal, "{\"compression_enabled\":false}").unwrap();
    let configVal = TokenCompressorConfig::load_with(
        envs_with(None, Some(""), None),
        Some(&tomlPathVal),
        Some(&jsonPathVal),
    );
    assert!(!configVal.is_compression_enabled());
}

#[test]
fn test_legacy_both_env_overrides() {
    // old: test_both_env_overrides — the two switches stay independent.
    // (New master semantics: master="1" grants nothing, defaults decide.)
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");

    let configVal = TokenCompressorConfig::load_with(
        envs_with(Some("0"), Some("1"), None),
        Some(&tomlPathVal),
        Some(&jsonPathVal),
    );
    assert!(!configVal.is_stats_enabled());
    assert!(configVal.is_compression_enabled());

    let configVal = TokenCompressorConfig::load_with(
        envs_with(Some("1"), Some("0"), None),
        Some(&tomlPathVal),
        Some(&jsonPathVal),
    );
    assert!(configVal.is_stats_enabled());
    assert!(!configVal.is_compression_enabled());
}

#[test]
fn test_legacy_sls_enabled_field_ignored() {
    // old: test_legacy_sls_field_ignored — unknown fields in legacy JSON
    // (e.g. "sls_enabled") are ignored by the migration deserializer.
    let dirPath = tempfile::tempdir().unwrap();
    let tomlPathVal = dirPath.path().join("config.toml");
    let jsonPathVal = dirPath.path().join("config.json");
    std::fs::write(&jsonPathVal, "{\"stats_enabled\":false,\"sls_enabled\":true}").unwrap();
    let configVal = TokenCompressorConfig::load_with(no_envs(), Some(&tomlPathVal), Some(&jsonPathVal));
    assert!(!configVal.is_stats_enabled());
}

#[test]
fn test_serde_toml_round_trip() {
    // old: test_serde_round_trip — serialize/deserialize through the file format
    let mut configVal = TokenCompressorConfig::default();
    configVal.stats.enabled = false;
    configVal.schema.enabled = false;
    configVal.schema.mode = "full".to_string();
    let textValue = toml::to_string(&configVal).unwrap();
    let deserialized: TokenCompressorConfig = toml::from_str(&textValue).unwrap();
    assert_eq!(deserialized, configVal);
    assert!(!deserialized.stats.enabled);
    assert!(!deserialized.schema.enabled);
    assert_eq!(deserialized.schema.mode, "full");
}
