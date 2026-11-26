// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.
// This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

//! Configuration for token-compressor.
//!
//! Stored at `~/.token-compressor/config.toml` (7 sections). A legacy flat JSON
//! file at `~/.token-compressor/config.json` (`stats_enabled`/`compression_enabled`)
//! is auto-migrated on read only — it is never rewritten or deleted; the
//! first `token-compressor config set` (or `stats enable/disable`) persists the
//! migrated baseline as `config.toml`.
//!
//! Priority chain (highest first):
//!   CLI flags (none in this version)
//!   > master env `TOKEN_COMPRESSOR_COMPRESSION_ENABLED=false` (hard-off for the
//!     five compression sections; it can only turn sections OFF, never ON)
//!   > per-section env `TOKEN_COMPRESSOR_{SCHEMA,RESPONSE,TOON,RTK,FOLD}_ENABLED`
//!   > `config.toml` file
//!   > migrated legacy `config.json`
//!   > built-in defaults
//!
//! `TOKEN_COMPRESSOR_STATS_ENABLED` overrides `[stats].enabled` independently and
//! is NOT affected by the compression master switch.
//!
//! All parse/read failures fail open: built-in defaults are used and a
//! warning is printed to stderr. Compression commands never exit non-zero
//! because of configuration problems.

use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

fn default_true() -> bool {
    true
}
fn default_min_gain_pct() -> u32 {
    5
}
fn default_response_max_len() -> usize {
    4096
}
fn default_schema_mode() -> String {
    "short".to_string()
}
fn default_response_mode() -> String {
    "trim".to_string()
}
fn default_toon_mode() -> String {
    "normalize".to_string()
}
fn default_toon_order() -> String {
    "stable".to_string()
}
fn default_rtk_scenes() -> Vec<String> {
    vec!["build".to_string(), "test".to_string(), "pkg".to_string()]
}

/// `[short_circuit]` — global "emit original when the gain is too low" gate.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ShortCircuitSection {
    /// When false, short-circuit checking is disabled entirely
    /// (`min_gain_pct()` returns None → never short-circuit).
    #[serde(default = "default_true")]
    pub enabled: bool,
    /// Short-circuit (emit original) when gain `(before-after)/before*100`
    /// is below this percentage. 0 is bitwise-equivalent to the legacy
    /// `after >= before` check.
    #[serde(default = "default_min_gain_pct")]
    pub min_gain_pct: u32,
}

impl Default for ShortCircuitSection {
    fn default() -> Self {
        Self {
            enabled: default_true(),
            min_gain_pct: default_min_gain_pct(),
        }
    }
}

/// `[schema]` — gates `compress-schema`. `mode` is stored but not enforced
/// in this version.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SchemaSection {
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(default = "default_schema_mode")]
    pub mode: String,
}

impl Default for SchemaSection {
    fn default() -> Self {
        Self {
            enabled: default_true(),
            mode: default_schema_mode(),
        }
    }
}

/// `[response]` — gates `compress-response`. `mode`/`max_len` are stored
/// but not enforced in this version (oversize passthrough is future work).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ResponseSection {
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(default = "default_response_mode")]
    pub mode: String,
    #[serde(default = "default_response_max_len")]
    pub max_len: usize,
}

impl Default for ResponseSection {
    fn default() -> Self {
        Self {
            enabled: default_true(),
            mode: default_response_mode(),
            max_len: default_response_max_len(),
        }
    }
}

/// `[rtk]` — defined and readable/writable via `config get/set/list`, but
/// the CLI has no rtk wiring point in this version (the engine lives in
/// `third_party/rtk`, excluded from the workspace). `scenes`/`exclude` are
/// read-only through `config set` (edit the TOML file directly).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RtkSection {
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(default = "default_rtk_scenes")]
    pub scenes: Vec<String>,
    /// Safety blacklist (regex prefixes). Empty by design in the default
    /// file; the design doc suggests e.g. `["^git push", "^git commit"]`.
    #[serde(default)]
    pub exclude: Vec<String>,
}

impl Default for RtkSection {
    fn default() -> Self {
        Self {
            enabled: default_true(),
            scenes: default_rtk_scenes(),
            exclude: Vec::new(),
        }
    }
}

/// `[toon]` — gates `compress-toon`. `mode`/`order` are stored but not
/// enforced in this version (encoding stays `toon_format::encode_default`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ToonSection {
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(default = "default_toon_mode")]
    pub mode: String,
    #[serde(default = "default_toon_order")]
    pub order: String,
}

impl Default for ToonSection {
    fn default() -> Self {
        Self {
            enabled: default_true(),
            mode: default_toon_mode(),
            order: default_toon_order(),
        }
    }
}

/// `[fold]` — gates the plain-text `fold-compress` subcommand (ANSI strip /
/// run collapse / path heading / diff index strip). Unlike the JSON-oriented
/// sections it operates on non-JSON text; every transform is verified
/// round-trip safe (or purely subtractive) inside the text crate.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct FoldSection {
    #[serde(default = "default_true")]
    pub enabled: bool,
}

impl Default for FoldSection {
    fn default() -> Self {
        Self {
            enabled: default_true(),
        }
    }
}

/// `[stats]` — carries the legacy `stats_enabled` semantics. `db` and
/// `cjk_aware` from the design doc are intentionally NOT introduced here
/// (the DB path stays on `TOKEN_COMPRESSOR_STATS_DB` + `get_db_path`); unknown
/// fields in the TOML are ignored (no `deny_unknown_fields`) so files
/// written by newer versions still parse.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StatsSection {
    #[serde(default = "default_true")]
    pub enabled: bool,
}

impl Default for StatsSection {
    fn default() -> Self {
        Self {
            enabled: default_true(),
        }
    }
}

/// Global token-compressor configuration — seven TOML tables, no top-level scalars
/// (keeps `toml::to_string` free of "value after table" ordering issues).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TokenCompressorConfig {
    #[serde(default)]
    pub short_circuit: ShortCircuitSection,
    #[serde(default)]
    pub schema: SchemaSection,
    #[serde(default)]
    pub response: ResponseSection,
    #[serde(default)]
    pub rtk: RtkSection,
    #[serde(default)]
    pub toon: ToonSection,
    #[serde(default)]
    pub fold: FoldSection,
    #[serde(default)]
    pub stats: StatsSection,
}

impl Default for TokenCompressorConfig {
    fn default() -> Self {
        Self {
            short_circuit: ShortCircuitSection::default(),
            schema: SchemaSection::default(),
            response: ResponseSection::default(),
            rtk: RtkSection::default(),
            toon: ToonSection::default(),
            fold: FoldSection::default(),
            stats: StatsSection::default(),
        }
    }
}

/// Legacy flat JSON config (`~/.token-compressor/config.json`), read-only, used
/// solely for migration. Never written by this version.
#[derive(Debug, Deserialize)]
struct LegacyJsonConfig {
    #[serde(default = "default_true")]
    stats_enabled: bool,
    #[serde(default = "default_true")]
    compression_enabled: bool,
}

/// Which file layer produced the base config.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FileLayerKind {
    /// Parsed from `config.toml`.
    Toml,
    /// Migrated (read-only translation) from legacy `config.json`.
    LegacyJson,
    /// No config file exists — built-in defaults.
    NoFile,
    /// A config file exists but failed to parse — fail-open to defaults.
    ParseError,
}

/// Per-key effective origin, for `config list` source annotations.
#[derive(Debug, Clone, PartialEq)]
pub enum ValueSource {
    /// Overridden by a per-section env var (e.g. `TOKEN_COMPRESSOR_SCHEMA_ENABLED`).
    EnvSection { var: &'static str, raw: String },
    /// Hard-disabled by the master env `TOKEN_COMPRESSOR_COMPRESSION_ENABLED=false`.
    EnvMaster { raw: String },
    /// Read from `config.toml`.
    File,
    /// Translated from legacy `config.json`.
    Migrated,
    /// Built-in default.
    Default,
}

/// Source annotations for the seven `enabled` toggles plus the file-layer kind.
/// Non-`enabled` keys derive their annotation from `file_kind`.
#[derive(Debug, Clone, PartialEq)]
pub struct ConfigSources {
    pub file_kind: FileLayerKind,
    pub schema: ValueSource,
    pub response: ValueSource,
    pub toon: ValueSource,
    pub rtk: ValueSource,
    pub fold: ValueSource,
    pub stats: ValueSource,
}

/// Explicit snapshot of the seven `TOKEN_COMPRESSOR_*` env toggles.
/// `None` = unset or empty (empty strings are normalized to unset).
#[derive(Debug, Clone, Default, PartialEq)]
pub struct EnvOverrides {
    pub stats: Option<String>,
    pub compression_master: Option<String>,
    pub schema: Option<String>,
    pub response: Option<String>,
    pub toon: Option<String>,
    pub rtk: Option<String>,
    pub fold: Option<String>,
}

impl EnvOverrides {
    /// Snapshot the seven env vars from the process environment.
    pub fn from_env() -> Self {
        fn var(nameValue: &str) -> Option<String> {
            std::env::var(nameValue).ok().filter(|v| !v.is_empty())
        }
        Self {
            stats: var("TOKEN_COMPRESSOR_STATS_ENABLED"),
            compression_master: var("TOKEN_COMPRESSOR_COMPRESSION_ENABLED"),
            schema: var("TOKEN_COMPRESSOR_SCHEMA_ENABLED"),
            response: var("TOKEN_COMPRESSOR_RESPONSE_ENABLED"),
            toon: var("TOKEN_COMPRESSOR_TOON_ENABLED"),
            rtk: var("TOKEN_COMPRESSOR_RTK_ENABLED"),
            fold: var("TOKEN_COMPRESSOR_FOLD_ENABLED"),
        }
    }

    /// Normalize empty-string values to `None` — an empty env var means
    /// "unset" (legacy `load_with_envs_and_path` semantics, preserved so a
    /// hand-built snapshot behaves exactly like a process-env snapshot).
    fn normalized(mut self) -> Self {
        for slot in [
            &mut self.stats,
            &mut self.compression_master,
            &mut self.schema,
            &mut self.response,
            &mut self.toon,
            &mut self.rtk,
            &mut self.fold,
        ] {
            if slot.as_ref().is_some_and(|v| v.is_empty()) {
                *slot = None;
            }
        }
        self
    }
}

/// Parse a boolean env value: "1", "true", "yes" (case-insensitive) → true.
/// All other non-empty values — including "0", "false", "no" — return false.
/// (Empty strings are filtered to `None` by callers before reaching this
/// function, so they never reach here.)
fn parse_env_bool(valueItem: &str) -> bool {
    valueItem == "1" || valueItem.eq_ignore_ascii_case("true") || valueItem.eq_ignore_ascii_case("yes")
}

/// Map the file-layer kind to the annotation used for file-derived values.
fn file_value_source(kindName: FileLayerKind) -> ValueSource {
    match kindName {
        FileLayerKind::Toml => ValueSource::File,
        FileLayerKind::LegacyJson => ValueSource::Migrated,
        FileLayerKind::NoFile | FileLayerKind::ParseError => ValueSource::Default,
    }
}

/// Resolve one compression-section toggle.
///
/// Master env semantics (deliberately one-directional): when
/// `TOKEN_COMPRESSOR_COMPRESSION_ENABLED` is set and parses false, the section is
/// hard-OFF — a per-section env `=true` cannot override it. When the master
/// parses true (or is unset), it grants nothing: the per-section env, then
/// the file layer, decide.
fn resolve_section_enabled(
    master: &Option<String>,
    section_env: &Option<String>,
    section_var: &'static str,
    file_value: bool,
    file_source: &ValueSource,
) -> (bool, ValueSource) {
    if let Some(v) = master {
        if !parse_env_bool(v) {
            return (false, ValueSource::EnvMaster { raw: v.clone() });
        }
    }
    if let Some(v) = section_env {
        return (
            parse_env_bool(v),
            ValueSource::EnvSection {
                var: section_var,
                raw: v.clone(),
            },
        );
    }
    (file_value, file_source.clone())
}

impl TokenCompressorConfig {
    /// `~/.token-compressor`, resolved via the shared passwd-rooted helper so an
    /// attacker cannot redirect the config path by setting `$HOME` before
    /// invoking any token-compressor binary. When no trusted home is available,
    /// return a path under /dev/null so open/create fails loudly (ENOENT or
    /// ENOTDIR) rather than silently landing in the CWD.
    fn config_dir() -> PathBuf {
        let home = crate::home::get_home_dir();
        if home.is_empty() {
            return PathBuf::from("/dev/null/.token-compressor");
        }
        PathBuf::from(home).join(".token-compressor")
    }

    /// Path of the canonical TOML config file.
    pub fn toml_path() -> PathBuf {
        Self::config_dir().join("config.toml")
    }

    /// Path of the legacy JSON config file (read-only migration source).
    pub fn legacy_json_path() -> PathBuf {
        Self::config_dir().join("config.json")
    }

    /// Whether any user config file exists on disk (TOML or legacy JSON).
    pub fn config_file_exists() -> bool {
        Self::toml_path().exists() || Self::legacy_json_path().exists()
    }

    /// Read the file layer: TOML first, then legacy JSON migration, then
    /// defaults. Fail-open with a stderr warning on parse errors.
    /// NEVER writes to disk (migration is read-only by design).
    fn load_file_layer(tomlPathVal: &Path, jsonPathVal: &Path) -> (Self, FileLayerKind) {
        if tomlPathVal.exists() {
            return match std::fs::read_to_string(tomlPathVal)
                .ok()
                .and_then(|s| toml::from_str::<TokenCompressorConfig>(&s).ok())
            {
                Some(cfg) => (cfg, FileLayerKind::Toml),
                None => {
                    eprintln!(
                        "[token-compressor] warning: failed to parse {}; using defaults",
                        tomlPathVal.display()
                    );
                    (Self::default(), FileLayerKind::ParseError)
                }
            };
        }
        if jsonPathVal.exists() {
            return match std::fs::read_to_string(jsonPathVal)
                .ok()
                .and_then(|s| serde_json::from_str::<LegacyJsonConfig>(&s).ok())
            {
                Some(legacy) => (Self::migrate_legacy(legacy), FileLayerKind::LegacyJson),
                None => {
                    eprintln!(
                        "[token-compressor] warning: failed to parse legacy {}; using defaults",
                        jsonPathVal.display()
                    );
                    (Self::default(), FileLayerKind::ParseError)
                }
            };
        }
        (Self::default(), FileLayerKind::NoFile)
    }

    /// Translate the legacy 2-boolean JSON config into the 6-section model.
    /// Read-only: never persisted unless the user runs `config set`.
    fn migrate_legacy(legacy: LegacyJsonConfig) -> Self {
        let mut configVal = Self::default();
        configVal.stats.enabled = legacy.stats_enabled;
        if !legacy.compression_enabled {
            // Legacy master-off → all five compression sections off (dry-run).
            configVal.schema.enabled = false;
            configVal.response.enabled = false;
            configVal.toon.enabled = false;
            configVal.rtk.enabled = false;
            configVal.fold.enabled = false;
        }
        // Critical: preserve the legacy short-circuit behavior (emit original
        // only when after >= before, i.e. a 0% threshold) instead of the new
        // 5% default — migrated users' behavior must not silently change.
        configVal.short_circuit.min_gain_pct = 0;
        configVal
    }

    /// Full load with explicit env snapshot, optional custom paths, and
    /// per-key source annotations. The single source of truth for the
    /// priority chain — `config list` annotations and runtime gating both
    /// consume this, so they can never disagree.
    pub fn load_with_sources(
        envs: EnvOverrides,
        toml_path: Option<&Path>,
        jsonPathVal: Option<&Path>,
    ) -> (Self, ConfigSources) {
        let envs = envs.normalized();
        let default_toml = Self::toml_path();
        let default_json = Self::legacy_json_path();
        let toml_path = toml_path.unwrap_or(&default_toml);
        let jsonPathVal = jsonPathVal.unwrap_or(&default_json);

        let (mut cfg, file_kind) = Self::load_file_layer(toml_path, jsonPathVal);
        let file_src = file_value_source(file_kind);

        let (schema_on, schema_src) = resolve_section_enabled(
            &envs.compression_master,
            &envs.schema,
            "TOKEN_COMPRESSOR_SCHEMA_ENABLED",
            cfg.schema.enabled,
            &file_src,
        );
        let (response_on, response_src) = resolve_section_enabled(
            &envs.compression_master,
            &envs.response,
            "TOKEN_COMPRESSOR_RESPONSE_ENABLED",
            cfg.response.enabled,
            &file_src,
        );
        let (toon_on, toon_src) = resolve_section_enabled(
            &envs.compression_master,
            &envs.toon,
            "TOKEN_COMPRESSOR_TOON_ENABLED",
            cfg.toon.enabled,
            &file_src,
        );
        let (rtk_on, rtk_src) = resolve_section_enabled(
            &envs.compression_master,
            &envs.rtk,
            "TOKEN_COMPRESSOR_RTK_ENABLED",
            cfg.rtk.enabled,
            &file_src,
        );
        let (fold_on, fold_src) = resolve_section_enabled(
            &envs.compression_master,
            &envs.fold,
            "TOKEN_COMPRESSOR_FOLD_ENABLED",
            cfg.fold.enabled,
            &file_src,
        );
        // stats is independent of the compression master switch.
        let (stats_on, stats_src) = match &envs.stats {
            Some(v) => (
                parse_env_bool(v),
                ValueSource::EnvSection {
                    var: "TOKEN_COMPRESSOR_STATS_ENABLED",
                    raw: v.clone(),
                },
            ),
            None => (cfg.stats.enabled, file_src),
        };

        cfg.schema.enabled = schema_on;
        cfg.response.enabled = response_on;
        cfg.toon.enabled = toon_on;
        cfg.rtk.enabled = rtk_on;
        cfg.fold.enabled = fold_on;
        cfg.stats.enabled = stats_on;

        (
            cfg,
            ConfigSources {
                file_kind,
                schema: schema_src,
                response: response_src,
                toon: toon_src,
                rtk: rtk_src,
                fold: fold_src,
                stats: stats_src,
            },
        )
    }

    /// Load with an explicit env snapshot and optional custom paths.
    pub fn load_with(
        envs: EnvOverrides,
        toml_path: Option<&Path>,
        jsonPathVal: Option<&Path>,
    ) -> Self {
        Self::load_with_sources(envs, toml_path, jsonPathVal).0
    }

    /// Load the effective config: env vars override the file layer, the
    /// file layer overrides defaults. Priority: master env (off only) >
    /// per-section env > config.toml > migrated config.json > default.
    pub fn load() -> Self {
        Self::load_with(EnvOverrides::from_env(), None, None)
    }

    /// Load the effective config plus per-key sources (default paths,
    /// process env). Used by `config list` / `stats status`.
    pub fn load_sources() -> (Self, ConfigSources) {
        Self::load_with_sources(EnvOverrides::from_env(), None, None)
    }

    /// Load the FILE layer only, without env overrides. This is the
    /// write-baseline for `config set` / `stats enable|disable`: persisting
    /// an env-derived value would freeze a temporary override into the file
    /// (a bug in the pre-TOML implementation).
    pub fn load_file_only() -> Self {
        Self::load_file_layer(&Self::toml_path(), &Self::legacy_json_path()).0
    }

    /// Save to the canonical TOML path (`~/.token-compressor/config.toml`).
    pub fn save(&self) -> std::io::Result<()> {
        self.save_to(&Self::toml_path())
    }

    /// Save to an explicit path (TOML format, owner-only permissions).
    /// Never writes or deletes the legacy config.json.
    pub fn save_to(&self, path: &Path) -> std::io::Result<()> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let text = toml::to_string(self)
            .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
        std::fs::write(path, text)?;
        // Restrict to owner-only — the config may contain per-user
        // settings that should not be readable by other local users.
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o600)).ok();
        }
        Ok(())
    }

    /// Returns true if stats recording is enabled (env override or file config).
    pub fn is_stats_enabled(&self) -> bool {
        self.stats.enabled
    }

    /// Legacy global compression toggle equivalent: true only when all five
    /// compression sections are enabled. Kept for compatibility; prefer the
    /// per-section accessors below.
    pub fn is_compression_enabled(&self) -> bool {
        self.schema.enabled
            && self.response.enabled
            && self.toon.enabled
            && self.rtk.enabled
            && self.fold.enabled
    }

    /// Whether schema compression is applied (false → dry-run semantics).
    pub fn is_schema_enabled(&self) -> bool {
        self.schema.enabled
    }

    /// Whether response compression is applied (false → dry-run semantics).
    pub fn is_response_enabled(&self) -> bool {
        self.response.enabled
    }

    /// Whether TOON encoding is applied (false → dry-run semantics).
    pub fn is_toon_enabled(&self) -> bool {
        self.toon.enabled
    }

    /// Whether the RTK strategy is enabled. No CLI wiring point in this
    /// version (the rtk engine lives in third_party); readable/writable via
    /// `config` and overridable via `TOKEN_COMPRESSOR_RTK_ENABLED`.
    pub fn is_rtk_enabled(&self) -> bool {
        self.rtk.enabled
    }

    /// Whether the plain-text fold transforms are applied (false → dry-run
    /// semantics). Overridable via `TOKEN_COMPRESSOR_FOLD_ENABLED`.
    pub fn is_fold_enabled(&self) -> bool {
        self.fold.enabled
    }

    /// Effective short-circuit threshold in percent. `None` when
    /// `[short_circuit].enabled = false` (never short-circuit).
    pub fn min_gain_pct(&self) -> Option<u32> {
        self.short_circuit.enabled.then_some(self.short_circuit.min_gain_pct)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    include!("tests/config_tests.rs");
}
