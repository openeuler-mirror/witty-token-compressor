// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.
// This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

//! TokenCompressor CLI - LLM token optimization via schema and response compression.
mod env_check;

use clap::{Parser, Subcommand};
use std::fs;
use std::io::{self, Read};
use std::process;
use token_compressor_schema::{ResponseCompressor, SchemaCompressor};
use token_compressor_text::{fold, FoldAlgorithm};
use token_compressor_stats::{
    CompressionMode, ConfigSources, FileLayerKind, OperationType, StatsRecord, StatsRecorder,
    TokenCompressorConfig, ValueSource,
};
use token_compressor_stats::{estimate_tokens, estimate_tokens_from_bytes};
use token_compressor_stats::{
    format_compare, format_compare_json, format_list, format_show, format_summary,
};

#[derive(Parser)]
#[command(
    name = "token-compressor",
    version,
    about = "LLM token optimization via schema and response compression"
)]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    /// Compress OpenAI Function Calling tool schemas
    ///
    /// Renamed from `compress-schema`; the old name is kept as an alias for
    /// one release and will be removed in the next version.
    #[command(name = "schema-compress", visible_alias = "compress-schema")]
    SchemaCompress {
        #[arg(short, long)]
        file: Option<String>,
        /// Compress a JSON array of schemas
        #[arg(long)]
        batch: bool,
        /// Agent ID for stats (e.g. "goose")
        #[arg(long)]
        agent_id: Option<String>,
        /// Session ID for grouping
        #[arg(long)]
        session_id: Option<String>,
        /// Tool use ID
        #[arg(long)]
        tool_use_id: Option<String>,
        /// Disable compression for this invocation (emit the original text)
        #[arg(long)]
        off: bool,
        /// Predict savings and record as dry-run, but emit the original text
        #[arg(long)]
        dry_run: bool,
        /// Minimum gain % to keep the compressed result (overrides
        /// short_circuit.min_gain_pct for this invocation; 0-100)
        #[arg(long, value_name = "PCT")]
        min_gain: Option<u32>,
    },
    /// Compress API responses
    ///
    /// Renamed from `compress-response`; the old name is kept as an alias for
    /// one release and will be removed in the next version.
    #[command(name = "response-compress", visible_alias = "compress-response")]
    ResponseCompress {
        #[arg(short, long)]
        file: Option<String>,
        /// Agent ID for stats
        #[arg(long)]
        agent_id: Option<String>,
        /// Session ID for grouping
        #[arg(long)]
        session_id: Option<String>,
        /// Tool use ID
        #[arg(long)]
        tool_use_id: Option<String>,
        /// Disable compression for this invocation (emit the original text)
        #[arg(long)]
        off: bool,
        /// Predict savings and record as dry-run, but emit the original text
        #[arg(long)]
        dry_run: bool,
        /// Minimum gain % to keep the compressed result (overrides
        /// short_circuit.min_gain_pct for this invocation; 0-100)
        #[arg(long, value_name = "PCT")]
        min_gain: Option<u32>,
    },
    /// View and export statistics
    #[command(subcommand)]
    Stats(StatsCommands),
    /// Read/write unified configuration (TOML at ~/.token-compressor/config.toml)
    #[command(subcommand)]
    Config(ConfigCommands),
    /// Encode JSON to TOON format
    ///
    /// Renamed from `compress-toon`; the old name is kept as an alias for
    /// one release and will be removed in the next version.
    #[command(name = "toon", visible_alias = "compress-toon")]
    Toon {
        #[arg(short, long)]
        file: Option<String>,
        /// Agent ID for stats
        #[arg(long)]
        agent_id: Option<String>,
        /// Session ID for grouping
        #[arg(long)]
        session_id: Option<String>,
        /// Tool use ID
        #[arg(long)]
        tool_use_id: Option<String>,
        /// Disable TOON encoding for this invocation (emit the original text)
        #[arg(long)]
        off: bool,
        /// Predict savings and record as dry-run, but emit the original text
        #[arg(long)]
        dry_run: bool,
        /// Minimum gain % to keep the encoded result (overrides
        /// short_circuit.min_gain_pct for this invocation; 0-100)
        #[arg(long, value_name = "PCT")]
        min_gain: Option<u32>,
    },
    /// Fold plain-text (non-JSON) tool output with a lossless compaction
    /// algorithm ported from headroom
    ///
    /// Each algorithm keeps the output looking like its own format, is
    /// round-trip verified (reversible folds) or purely subtractive, and is
    /// only adopted when the folded result is strictly smaller. JSON input
    /// belongs to `response-compress` / `toon` instead.
    #[command(name = "fold-compress")]
    FoldCompress {
        #[arg(short, long)]
        file: Option<String>,
        /// Folding algorithm to apply
        #[arg(long)]
        algorithm: FoldAlgorithmArg,
        /// Agent ID for stats
        #[arg(long)]
        agent_id: Option<String>,
        /// Session ID for grouping
        #[arg(long)]
        session_id: Option<String>,
        /// Tool use ID
        #[arg(long)]
        tool_use_id: Option<String>,
        /// Disable folding for this invocation (emit the original text)
        #[arg(long)]
        off: bool,
        /// Predict savings and record as dry-run, but emit the original text
        #[arg(long)]
        dry_run: bool,
        /// Minimum gain % to keep the folded result (overrides
        /// short_circuit.min_gain_pct for this invocation; 0-100)
        #[arg(long, value_name = "PCT")]
        min_gain: Option<u32>,
    },
    /// Decode TOON format back to JSON
    DecompressToon {
        #[arg(short, long)]
        file: Option<String>,
    },
    /// Check tool environment readiness
    EnvCheck {
        /// Check a specific tool
        #[arg(long)]
        tool: Option<String>,
        /// Check all tools
        #[arg(long)]
        all: bool,
        /// Auto-fix missing dependencies
        #[arg(long)]
        fix: bool,
        /// Output full checklist
        #[arg(long)]
        checklist: bool,
        /// Output machine-readable JSON (for hook/plugin consumption)
        #[arg(long)]
        json: bool,
    },
}

/// CLI-local fold algorithm selector — mirrors `FoldAlgorithm` from
/// `token-compressor-text` so that crate stays free of clap. Each variant's
/// help text is the "standalone explanation" for one ported transform.
#[derive(Debug, Clone, Copy, PartialEq, Eq, clap::ValueEnum)]
enum FoldAlgorithmArg {
    /// Strip ANSI SGR color/reset escape sequences (CSI ...m sequences)
    Ansi,
    /// Collapse runs of >= 2 identical consecutive lines into one line plus
    /// a `... (repeated N times)` marker (reversible)
    Runs,
    /// Fold path listings (find / ls -1 / rg -l output) into
    /// directory-header + basename form (reversible)
    Paths,
    /// Strip `index <sha>..<sha> [mode]` lines from unified diffs
    Diff,
}

impl FoldAlgorithmArg {
    /// Map to the library enum that owns the actual transforms.
    fn to_lib(self) -> FoldAlgorithm {
        match self {
            FoldAlgorithmArg::Ansi => FoldAlgorithm::Ansi,
            FoldAlgorithmArg::Runs => FoldAlgorithm::Runs,
            FoldAlgorithmArg::Paths => FoldAlgorithm::Paths,
            FoldAlgorithmArg::Diff => FoldAlgorithm::Diff,
        }
    }

    /// Map to the per-algorithm stats operation type (kebab-case in DB/JSON).
    fn operation_type(self) -> OperationType {
        match self {
            FoldAlgorithmArg::Ansi => OperationType::CompressFoldAnsi,
            FoldAlgorithmArg::Runs => OperationType::CompressFoldRuns,
            FoldAlgorithmArg::Paths => OperationType::CompressFoldPaths,
            FoldAlgorithmArg::Diff => OperationType::CompressFoldDiff,
        }
    }
}

#[derive(Subcommand)]
enum StatsCommands {
    /// Show summary statistics with breakdown by operation
    Summary {
        #[arg(long)]
        limit: Option<usize>,
        /// Output machine-readable JSON
        #[arg(long)]
        json: bool,
        /// Compare two runs by session: baseline (compression-off) vs token-compressor (compression-on).
        /// Provide exactly two session IDs.
        #[arg(long, num_args = 2, value_names = ["BASELINE_SESSION", "TOKEN_COMPRESSOR_SESSION"])]
        compare: Option<Vec<String>>,
    },
    /// List recent records
    List {
        #[arg(short, long, default_value = "20")]
        limit: usize,
    },
    /// Show before/after text content for a specific record
    Show {
        /// Record database ID
        id: i64,
    },
    /// Clear all statistics
    Clear {
        #[arg(long)]
        yes: bool,
    },
    /// Show stats recording status
    Status,
    /// Enable stats recording
    Enable,
    /// Disable stats recording
    Disable,
}

#[derive(Subcommand)]
enum ConfigCommands {
    /// Print the effective value of a config key (bare value, script-friendly)
    Get {
        /// Dotted config key, e.g. schema.enabled
        key: String,
    },
    /// Set a config key and persist to ~/.token-compressor/config.toml
    Set {
        /// Dotted config key, e.g. schema.enabled
        key: String,
        /// New value (bool: true/false/1/0/yes/no; int; string)
        value: String,
    },
    /// List all config keys with effective values and their sources
    List,
}

/// Value type of a resolved config key — drives parsing/validation in
/// `config set` and rendering in `config get`/`list`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum KeyKind {
    Bool,
    Int,
    Str,
    ReadOnlyArray,
}

/// The 15 whitelisted dotted config keys (rendering order for `config list`).
const CONFIG_KEYS: [&str; 15] = [
    "short_circuit.enabled",
    "short_circuit.min_gain_pct",
    "schema.enabled",
    "schema.mode",
    "response.enabled",
    "response.mode",
    "response.max_len",
    "rtk.enabled",
    "rtk.scenes",
    "rtk.exclude",
    "toon.enabled",
    "toon.mode",
    "toon.order",
    "fold.enabled",
    "stats.enabled",
];

/// Resolve a dotted config key against the whitelist. Unknown keys are a
/// user error (exit code 2) — never silently accepted.
fn resolve_key(key: &str) -> Result<KeyKind, (String, i32)> {
    match key {
        "short_circuit.enabled" => Ok(KeyKind::Bool),
        "short_circuit.min_gain_pct" => Ok(KeyKind::Int),
        "schema.enabled" => Ok(KeyKind::Bool),
        "schema.mode" => Ok(KeyKind::Str),
        "response.enabled" => Ok(KeyKind::Bool),
        "response.mode" => Ok(KeyKind::Str),
        "response.max_len" => Ok(KeyKind::Int),
        "rtk.enabled" => Ok(KeyKind::Bool),
        "rtk.scenes" | "rtk.exclude" => Ok(KeyKind::ReadOnlyArray),
        "toon.enabled" => Ok(KeyKind::Bool),
        "toon.mode" => Ok(KeyKind::Str),
        "toon.order" => Ok(KeyKind::Str),
        "fold.enabled" => Ok(KeyKind::Bool),
        "stats.enabled" => Ok(KeyKind::Bool),
        _ => Err((
            format!(
                "unknown config key: '{}' (valid keys: {})",
                key,
                CONFIG_KEYS.join(", ")
            ),
            2,
        )),
    }
}

/// Strict boolean parsing for interactive `config set`: only
/// true/false/1/0/yes/no (case-insensitive). Deliberately NOT
/// `parse_env_bool` — silently storing a typo like `ture` as false
/// would be an accident waiting to happen.
fn parse_bool_strict(valueItem: &str) -> Option<bool> {
    match valueItem.to_ascii_lowercase().as_str() {
        "true" | "1" | "yes" => Some(true),
        "false" | "0" | "no" => Some(false),
        _ => None,
    }
}

/// Render one config value as bare text (arrays as JSON text).
fn get_config_value(cfg: &TokenCompressorConfig, key: &str) -> String {
    match key {
        "short_circuit.enabled" => cfg.short_circuit.enabled.to_string(),
        "short_circuit.min_gain_pct" => cfg.short_circuit.min_gain_pct.to_string(),
        "schema.enabled" => cfg.schema.enabled.to_string(),
        "schema.mode" => cfg.schema.mode.clone(),
        "response.enabled" => cfg.response.enabled.to_string(),
        "response.mode" => cfg.response.mode.clone(),
        "response.max_len" => cfg.response.max_len.to_string(),
        "rtk.enabled" => cfg.rtk.enabled.to_string(),
        "rtk.scenes" => serde_json::to_string(&cfg.rtk.scenes).unwrap_or_else(|_| "[]".to_string()),
        "rtk.exclude" => {
            serde_json::to_string(&cfg.rtk.exclude).unwrap_or_else(|_| "[]".to_string())
        }
        "toon.enabled" => cfg.toon.enabled.to_string(),
        "toon.mode" => cfg.toon.mode.clone(),
        "toon.order" => cfg.toon.order.clone(),
        "fold.enabled" => cfg.fold.enabled.to_string(),
        "stats.enabled" => cfg.stats.enabled.to_string(),
        // resolve_key rejects unknown keys before this function is reached
        _ => String::new(),
    }
}

/// Mutate one boolean key on an already-loaded config.
fn set_bool_field(configVal: &mut TokenCompressorConfig, keyValue: &str, valueEntry: bool) {
    match keyValue {
        "short_circuit.enabled" => configVal.short_circuit.enabled = valueEntry,
        "schema.enabled" => configVal.schema.enabled = valueEntry,
        "response.enabled" => configVal.response.enabled = valueEntry,
        "rtk.enabled" => configVal.rtk.enabled = valueEntry,
        "toon.enabled" => configVal.toon.enabled = valueEntry,
        "fold.enabled" => configVal.fold.enabled = valueEntry,
        "stats.enabled" => configVal.stats.enabled = valueEntry,
        // resolve_key rejects unknown/non-bool keys before this is reached
        _ => {}
    }
}

/// Shared write path for boolean keys — used by BOTH `config set <bool-key>`
/// and the `stats enable|disable` aliases so they can never drift.
///
/// Baseline is `load_file_only()`: persisting an env-derived value would
/// freeze a temporary override into the file (a pre-TOML bug).
fn set_config_bool_key(key: &str, valueEntry: bool) -> Result<(), (String, i32)> {
    let mut configVal = TokenCompressorConfig::load_file_only();
    set_bool_field(&mut configVal, key, valueEntry);
    configVal.save()
        .map_err(|e| (format!("Failed to save config: {}", e), 1))
}

/// The env-overridable subset of keys → their per-key source annotation.
fn source_for_key<'a>(sources: &'a ConfigSources, keyValue: &str) -> Option<&'a ValueSource> {
    match keyValue {
        "schema.enabled" => Some(&sources.schema),
        "response.enabled" => Some(&sources.response),
        "toon.enabled" => Some(&sources.toon),
        "fold.enabled" => Some(&sources.fold),
        "rtk.enabled" => Some(&sources.rtk),
        "stats.enabled" => Some(&sources.stats),
        _ => None,
    }
}

/// Render a ValueSource as the `[...]` annotation used by `config list`.
fn format_value_source(src: &ValueSource) -> String {
    match src {
        ValueSource::EnvSection { var, raw } => format!("[env {}={}]", var, raw),
        ValueSource::EnvMaster { raw } => format!(
            "[env TOKEN_COMPRESSOR_COMPRESSION_ENABLED={} (master)]",
            raw
        ),
        ValueSource::File => "[file]".to_string(),
        ValueSource::Migrated => "[migrated]".to_string(),
        ValueSource::Default => "[default]".to_string(),
    }
}

/// `token-compressor config get <key>` — effective value (env included), bare
/// output for pipes/scripts: `$(token-compressor config get schema.enabled)`.
fn run_config_get(keyValue: &str) -> Result<(), (String, i32)> {
    resolve_key(keyValue)?;
    let configVal = TokenCompressorConfig::load();
    println!("{}", get_config_value(&configVal, keyValue));
    Ok(())
}

/// Validate and apply one config key onto `cfg` — pure in-memory, NO disk
/// I/O, so a rejected value has zero side effects. Covers the full
/// whitelist: bool (strict parse), int (range-checked), str (non-empty,
/// no whitelist — mode/order are not enforced so a value whitelist would
/// only block forward compatibility), array keys (always rejected).
fn apply_config_value(
    configVal: &mut TokenCompressorConfig,
    key: &str,
    value: &str,
) -> Result<(), (String, i32)> {
    match resolve_key(key)? {
        KeyKind::Bool => {
            let parsedValue = parse_bool_strict(value).ok_or_else(|| {
                (
                    format!(
                        "invalid bool value: '{}' (expected true/false/1/0/yes/no)",
                        value
                    ),
                    2,
                )
            })?;
            set_bool_field(configVal, key, parsedValue);
            Ok(())
        }
        KeyKind::Int => {
            let numItem: i128 = value
                .trim()
                .parse()
                .map_err(|_| (format!("invalid int value: '{}'", value), 2))?;
            match key {
                "short_circuit.min_gain_pct" => {
                    // >100 means "always short-circuit" — treated as a user
                    // error and rejected.
                    if !(0..=100).contains(&numItem) {
                        return Err((
                            format!(
                                "invalid value: '{}' — min_gain_pct must be between 0 and 100",
                                value
                            ),
                            2,
                        ));
                    }
                    configVal.short_circuit.min_gain_pct = numItem as u32;
                }
                "response.max_len" => {
                    if numItem <= 0 {
                        return Err((
                            format!("invalid value: '{}' — max_len must be > 0", value),
                            2,
                        ));
                    }
                    configVal.response.max_len = numItem as usize;
                }
                // resolve_key maps Int only to the two keys above
                _ => {}
            }
            Ok(())
        }
        KeyKind::Str => {
            if value.is_empty() {
                return Err((
                    "invalid value: string keys must not be empty".to_string(),
                    2,
                ));
            }
            match key {
                "schema.mode" => configVal.schema.mode = value.to_string(),
                "response.mode" => configVal.response.mode = value.to_string(),
                "toon.mode" => configVal.toon.mode = value.to_string(),
                "toon.order" => configVal.toon.order = value.to_string(),
                // resolve_key maps Str only to the four keys above
                _ => {}
            }
            Ok(())
        }
        KeyKind::ReadOnlyArray => Err((
            "array keys are read-only in this version; edit ~/.token-compressor/config.toml directly"
                .to_string(),
            2,
        )),
    }
}

/// `token-compressor config set <key> <value>` — validate fully BEFORE touching
/// disk (zero side effects on a rejected value), then persist TOML.
fn run_config_set(key: &str, value: &str) -> Result<(), (String, i32)> {
    let kindName = resolve_key(key)?;
    if kindName == KeyKind::Bool {
        // Strict-parse first (zero side effects on a typo), then go through
        // the shared bool write path — the same one `stats enable|disable`
        // uses, so the two entry points can never drift.
        let parsedValue = parse_bool_strict(value).ok_or_else(|| {
            (
                format!(
                    "invalid bool value: '{}' (expected true/false/1/0/yes/no)",
                    value
                ),
                2,
            )
        })?;
        set_config_bool_key(key, parsedValue)?;
    } else {
        // Int/Str/ReadOnlyArray: load the FILE-only baseline (never persist
        // env-derived values), validate in memory, then save.
        let mut configVal = TokenCompressorConfig::load_file_only();
        apply_config_value(&mut configVal, key, value)?;
        configVal.save()
            .map_err(|e| (format!("Failed to save config: {}", e), 1))?;
    }

    let pathValue = TokenCompressorConfig::toml_path();
    let saved = TokenCompressorConfig::load_file_only();
    println!(
        "{} = {} (saved to {})",
        key,
        get_config_value(&saved, key),
        pathValue.display()
    );
    // If an env var currently overrides this key, the saved value is NOT
    // what's in effect — say so.
    let (_, sources) = TokenCompressorConfig::load_sources();
    if let Some(src) = source_for_key(&sources, key) {
        match src {
            ValueSource::EnvSection { var, .. } => {
                println!("note: currently overridden by {}", var);
            }
            ValueSource::EnvMaster { .. } => {
                println!(
                    "note: currently overridden by TOKEN_COMPRESSOR_COMPRESSION_ENABLED (master switch)"
                );
            }
            _ => {}
        }
    }
    if TokenCompressorConfig::legacy_json_path().exists() {
        eprintln!("[token-compressor] legacy config.json is kept but ignored; you may delete it");
    }
    Ok(())
}

/// `token-compressor config list` — every key's effective value plus its source.
/// Source annotations consume `ConfigSources` (single source of truth —
/// never re-derived here). Always exits 0.
fn run_config_list() {
    let (cfg, sources) = TokenCompressorConfig::load_sources();
    match sources.file_kind {
        FileLayerKind::Toml => {
            println!("# source: (file) {}", TokenCompressorConfig::toml_path().display());
        }
        FileLayerKind::LegacyJson => {
            println!("# source: (migrated from config.json, not yet written)");
            println!("# run any 'token-compressor config set' to persist as config.toml");
        }
        FileLayerKind::NoFile => println!("# source: (defaults, no file)"),
        FileLayerKind::ParseError => {
            println!("# source: (defaults — parse error, see warning above)");
        }
    }
    // Non-enabled keys have no per-key source tracking; approximate from
    // the file layer and say so.
    let file_ann = match sources.file_kind {
        FileLayerKind::Toml => "[file]",
        FileLayerKind::LegacyJson => "[migrated]",
        FileLayerKind::NoFile | FileLayerKind::ParseError => "[default]",
    };
    println!("# non-enabled keys: source approximated from file layer ({})", file_ann);
    for key in CONFIG_KEYS {
        let ann = match source_for_key(&sources, key) {
            Some(src) => format_value_source(src),
            None => file_ann.to_string(),
        };
        println!("{} = {}  {}", key, get_config_value(&cfg, key), ann);
    }
}

/// Maximum input size (64 MiB) to prevent OOM on accidental large-file stdin.
const MAX_INPUT_BYTES: usize = 64 * 1024 * 1024;

fn read_input(file: &Option<String>) -> Result<String, String> {
    // Cap stream reads at MAX_INPUT_BYTES + 1 via Read::take so a hostile
    // input cannot allocate gigabytes before the size check fires. The
    // post-read length comparison catches the truncated-at-limit case so
    // we still reject (rather than silently process a partial buffer).
    let limit = MAX_INPUT_BYTES as u64 + 1;
    let too_large = || {
        format!(
            "Input exceeds {} MiB limit",
            MAX_INPUT_BYTES / (1024 * 1024)
        )
    };
    match file {
        Some(path) => {
            let mut contentValue = String::new();
            fs::File::open(path)
                .map_err(|e| format!("Failed to open file '{}': {}", path, e))?
                .take(limit)
                .read_to_string(&mut contentValue)
                .map_err(|e| format!("Failed to read file '{}': {}", path, e))?;
            if contentValue.len() > MAX_INPUT_BYTES {
                return Err(too_large());
            }
            Ok(contentValue)
        }
        None => {
            use std::io::IsTerminal as _;
            if io::stdin().is_terminal() {
                return Err("No input provided. Use --file <path> or pipe via stdin: echo '{...}' | token-compressor <command>".to_string());
            }
            let mut bufferValue = String::new();
            io::stdin()
                .lock()
                .take(limit)
                .read_to_string(&mut bufferValue)
                .map_err(|e| format!("Failed to read stdin: {}", e))?;
            if bufferValue.len() > MAX_INPUT_BYTES {
                return Err(too_large());
            }
            if bufferValue.trim().is_empty() {
                return Err("No input received on stdin".to_string());
            }
            Ok(bufferValue)
        }
    }
}

/// Resolve the current user's home directory.
///
/// Re-exports `token_compressor_stats::get_home_dir` so both the CLI binary and
/// shared stats/config code agree on a single passwd-rooted source of
/// truth (see `token_compressor_stats::home`).
pub fn get_home_dir() -> String {
    token_compressor_stats::get_home_dir()
}

/// Resolve the database path. When `TOKEN_COMPRESSOR_STATS_DB` is set, the path
/// is validated to ensure it resides under the user's home directory;
/// otherwise the env var is ignored and the default path is used. This
/// prevents an attacker from redirecting the database to a system-critical
/// location (e.g. `/etc/evil.db`).
fn get_db_path() -> String {
    let home = get_home_dir();
    // When no trusted home is available (empty string from passwd lookup
    // failure), return a path that will safely fail on open/create rather
    // than silently writing to / or CWD.
    if home.is_empty() {
        eprintln!("[token-compressor] no home directory available — stats DB writes disabled");
        return "/dev/null/.token-compressor/stats.db".to_string();
    }
    match std::env::var("TOKEN_COMPRESSOR_STATS_DB") {
        Ok(env_path) if !env_path.is_empty() => match validate_db_path(&env_path, &home) {
            Ok(path) => return path,
            Err(reason) => eprintln!("[token-compressor] ignoring TOKEN_COMPRESSOR_STATS_DB: {}", reason),
        },
        _ => {}
    }
    format!("{}/.token-compressor/stats.db", home)
}

/// Validate a TOKEN_COMPRESSOR_STATS_DB candidate against the user's home directory.
/// Returns the original path on success, or a human-readable rejection reason.
///
/// Extracted from `get_db_path` so unit tests can exercise the bypass paths
/// (ParentDir traversal, nonexistent parents, missing home anchor) without
/// mutating process-wide env vars.
fn validate_db_path(env_path: &str, home: &str) -> Result<String, String> {
    // Reject when we have no trusted home anchor:
    // Path::starts_with("") returns true for every path, which would
    // let an attacker point the database at any system location.
    if home.is_empty() {
        return Err("no trusted home directory available".to_string());
    }
    // Canonicalize the home anchor as well as the candidate path. Passwd
    // entries can name a directory that traverses a symlink (e.g. macOS
    // /Users/u where /Users is a symlink to /home, or distros that put
    // /home/u behind /export/home/u). If we compare a canonicalized
    // env_path against a raw home, the prefix check rejects legitimate
    // paths AND, conversely, a `home == "/"` slip-through (rejected at
    // the passwd layer in token-compressor-stats::home but defended in depth
    // here) would match every absolute path under `starts_with`.
    let canonical_home = std::path::Path::new(home)
        .canonicalize()
        .map_err(|e| format!("home directory '{}' cannot be resolved: {}", home, e))?;
    let ptrItem = std::path::Path::new(env_path);
    // Accept only paths under the user's real home directory.
    // For not-yet-created DB files, the parent directory MUST itself
    // canonicalize — falling back to an unresolved parent would let
    // `~/x/../../etc/evil.db` slip past the starts_with(&home) check,
    // since Path::starts_with matches components literally and an
    // unresolved path still begins with the home prefix.
    let resolved = ptrItem
        .canonicalize()
        .or_else(|_| {
            ptrItem.parent()
                .ok_or_else(|| std::io::Error::from(std::io::ErrorKind::NotFound))
                .and_then(|parent| parent.canonicalize())
        })
        .map_err(|e| format!("path '{}' cannot be resolved: {}", env_path, e))?;
    if resolved.starts_with(&canonical_home) {
        Ok(env_path.to_string())
    } else {
        Err(format!(
            "path '{}' is outside home directory '{}'",
            env_path, home
        ))
    }
}

fn ensure_db_dir() -> Result<(), (String, i32)> {
    let dbPathVal = get_db_path();
    if let Some(parent) = std::path::Path::new(&dbPathVal).parent() {
        fs::create_dir_all(parent)
            .map_err(|e| (format!("Failed to create database directory: {}", e), 1))?;
    }
    Ok(())
}

fn open_recorder() -> Result<StatsRecorder, (String, i32)> {
    ensure_db_dir()?;
    StatsRecorder::new(get_db_path()).map_err(|e| (format!("Failed to open database: {}", e), 1))
}

/// Old → new subcommand names. The old names are kept as clap
/// `visible_alias`es for one release (smooth migration for the 8 adapters
/// and the opencode plugin) and will be removed in the next version.
const RENAMED_COMMANDS: [(&str, &str); 3] = [
    ("compress-schema", "schema-compress"),
    ("compress-response", "response-compress"),
    ("compress-toon", "toon"),
];

/// Return `(old, new)` when `args` (argv[1..]) invoke one of the renamed
/// commands by its old name. The first non-flag argument is the subcommand
/// name (top-level token-compressor takes no positional args). Pure lookup —
/// separated from the stderr print so unit tests can exercise it.
fn renamed_command_notice(argItems: &[String]) -> Option<(&'static str, &'static str)> {
    let cmd = argItems.iter().find(|a| !a.starts_with('-'))?;
    RENAMED_COMMANDS
        .iter()
        .find(|(old, _)| *old == cmd.as_str())
        .copied()
}

/// Print a deprecation notice to stderr when the CLI is invoked via one of
/// the old command names. Alias dispatch itself is handled by clap
/// (`visible_alias`); this only adds the migration hint.
fn warn_renamed_command(argItems: &[String]) {
    if let Some((old, new)) = renamed_command_notice(argItems) {
        eprintln!(
            "token-compressor: warning: '{}' is deprecated and will be removed in the next release — use '{}' instead",
            old, new
        );
    }
}

fn run() -> Result<(), (String, i32)> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    warn_renamed_command(&args);
    let cli = Cli::parse();
    run_command(cli.command)
}

fn run_command(command: Commands) -> Result<(), (String, i32)> {
    match command {
        Commands::SchemaCompress {
            file,
            batch,
            agent_id,
            session_id,
            tool_use_id,
            off,
            dry_run,
            min_gain,
        } => {
            if off {
                return run_off_passthrough(&file, "schema compression");
            }
            let input = read_input(&file).map_err(|e| (e, 2))?;
            let value: serde_json::Value = serde_json::from_str(&input)
                .map_err(|e| (format!("JSON parse error: {}", e), 2))?;

            let config = TokenCompressorConfig::load();
            let min_gain_pct = effective_min_gain(min_gain, &config)?;
            // --dry-run forces the dry-run path (emit original, record
            // prediction) even when the config section is enabled.
            let compressionOnVal = !dry_run && config.is_schema_enabled();
            let compressor = SchemaCompressor::new();

            let after_compact = if batch || value.is_array() {
                let arrValue = value
                    .as_array()
                    .ok_or_else(|| ("Expected a JSON array for --batch mode".to_string(), 1))?;
                let results: Vec<serde_json::Value> =
                    arrValue.iter().map(|item| compressor.compress(item)).collect();
                serde_json::to_string(&results).unwrap_or_default()
            } else {
                let result = compressor.compress(&value);
                serde_json::to_string(&result).unwrap_or_default()
            };

            let before_tokens = estimate_tokens(&input);
            let after_tokens = estimate_tokens(&after_compact);
            let output_text = if should_short_circuit(min_gain_pct, before_tokens, after_tokens) {
                emit_short_circuit_warning(
                    "schema compression",
                    min_gain_pct.unwrap_or(0),
                    before_tokens,
                    after_tokens,
                );
                input.clone()
            } else {
                after_compact.clone()
            };

            let mode = resolve_mode(compressionOnVal, "schema", before_tokens, after_tokens);
            let emitTextVal = if compressionOnVal {
                output_text.clone()
            } else {
                input.clone()
            };
            println!("{}", emitTextVal);

            record_compression_stats(
                &config,
                min_gain_pct,
                OperationType::CompressSchema,
                agent_id,
                session_id,
                tool_use_id,
                input,
                output_text,
                mode,
            );
        }
        Commands::ResponseCompress {
            file,
            agent_id,
            session_id,
            tool_use_id,
            off,
            dry_run,
            min_gain,
        } => {
            if off {
                return run_off_passthrough(&file, "response compression");
            }
            let input = read_input(&file).map_err(|e| (e, 2))?;
            let value: serde_json::Value = serde_json::from_str(&input)
                .map_err(|e| (format!("JSON parse error: {}", e), 2))?;

            let compressor = ResponseCompressor::new();
            let config = TokenCompressorConfig::load();
            let min_gain_pct = effective_min_gain(min_gain, &config)?;
            // --dry-run forces the dry-run path (emit original, record
            // prediction) even when the config section is enabled.
            let compressionOnVal = !dry_run && config.is_response_enabled();
            let result = compressor.compress(&value);
            let after_compact = serde_json::to_string(&result).unwrap_or_else(|_| String::new());

            let before_tokens = estimate_tokens(&input);
            let after_tokens = estimate_tokens(&after_compact);
            let output_text = if should_short_circuit(min_gain_pct, before_tokens, after_tokens) {
                emit_short_circuit_warning(
                    "response compression",
                    min_gain_pct.unwrap_or(0),
                    before_tokens,
                    after_tokens,
                );
                input.clone()
            } else {
                after_compact.clone()
            };

            let mode = resolve_mode(compressionOnVal, "response", before_tokens, after_tokens);
            let emitTextVal = if compressionOnVal {
                output_text.clone()
            } else {
                input.clone()
            };
            println!("{}", emitTextVal);

            record_compression_stats(
                &config,
                min_gain_pct,
                OperationType::CompressResponse,
                agent_id,
                session_id,
                tool_use_id,
                input,
                output_text,
                mode,
            );
        }
        Commands::Stats(stats_cmd) => {
            // NOTE: open_recorder() is called per-arm below (Summary/List/
            // Show/Clear only). Status/Enable/Disable never touch the DB and
            // must not be blocked by DB errors.
            match stats_cmd {
                StatsCommands::Summary {
                    limit,
                    json,
                    compare,
                } => {
                    let recorderHandle = open_recorder()?;
                    if let Some(sessions) = compare {
                        let baseline_sid = sessions[0].as_str();
                        let token_compressor_sid = sessions[1].as_str();
                        let baseline = recorderHandle
                            .records_by_session(baseline_sid, limit)
                            .map_err(|e| (format!("Failed to query baseline: {}", e), 1))?;
                        let token_compressor = recorderHandle
                            .records_by_session(token_compressor_sid, limit)
                            .map_err(|e| (format!("Failed to query token-compressor: {}", e), 1))?;
                        // Warn if a session's records do not match the expected mode,
                        // i.e. the baseline run was not recorded as dry-run.
                        warn_mode_mismatch("baseline", &baseline, CompressionMode::DryRun);
                        warn_mode_mismatch("token-compressor", &token_compressor, CompressionMode::Active);
                        if json {
                            println!("{}", format_compare_json(&baseline, &token_compressor));
                        } else {
                            println!("{}", format_compare(&baseline, &token_compressor));
                        }
                        return Ok(());
                    }
                    let records = recorderHandle
                        .all_records(limit)
                        .map_err(|e| (format!("Failed to query records: {}", e), 1))?;
                    if json {
                        println!("{}", token_compressor_stats::format_summary_json(&records, None));
                    } else {
                        println!(
                            "{}",
                            format_summary(&records, Some("TokenCompressor Statistics Summary"), None)
                        );
                    }
                }
                StatsCommands::List { limit } => {
                    let recorderHandle = open_recorder()?;
                    let records = recorderHandle
                        .all_records(Some(limit))
                        .map_err(|e| (format!("Failed to query records: {}", e), 1))?;
                    println!("{}", format_list(&records, limit));
                }
                StatsCommands::Show { id } => {
                    let recorderHandle = open_recorder()?;
                    let record = recorderHandle
                        .record_by_id(id)
                        .map_err(|e| (format!("Failed to query record: {}", e), 1))?
                        .ok_or_else(|| (format!("Record not found: {}", id), 1))?;
                    println!("{}", format_show(&record));
                }
                StatsCommands::Clear { yes } => {
                    let recorderHandle = open_recorder()?;
                    if !yes {
                        print!("Are you sure you want to clear all statistics? [y/N] ");
                        use std::io::Write;
                        let _ = io::stdout().flush();
                        let mut input = String::new();
                        if io::stdin().read_line(&mut input).unwrap_or(0) == 0 {
                            println!("Cancelled.");
                            return Ok(());
                        }
                        if !input.trim().eq_ignore_ascii_case("y") {
                            println!("Cancelled.");
                            return Ok(());
                        }
                    }
                    recorderHandle
                        .clear()
                        .map_err(|e| (format!("Failed to clear: {}", e), 1))?;
                    println!("Statistics cleared.");
                }
                StatsCommands::Status => {
                    // Source determination consumes ConfigSources — the same
                    // single source of truth as `config list` (never
                    // re-derived here). Output format is stable: downstream
                    // scripts parse "Stats recording: ENABLED (via ...)".
                    let (config, sources) = TokenCompressorConfig::load_sources();
                    let stats_state = if config.is_stats_enabled() {
                        "ENABLED"
                    } else {
                        "DISABLED"
                    };
                    let stats_source = match &sources.stats {
                        ValueSource::EnvSection { .. } => "env override",
                        ValueSource::File | ValueSource::Migrated => "config file",
                        // stats is never affected by the compression master
                        // switch, so EnvMaster cannot occur here; defaults
                        // cover NoFile/ParseError.
                        ValueSource::EnvMaster { .. } | ValueSource::Default => "default",
                    };
                    println!("Stats recording: {} (via {})", stats_state, stats_source);
                }
                StatsCommands::Enable => {
                    // Alias for `config set stats.enabled true` — same write
                    // path (load_file_only baseline, TOML output). stdout
                    // text is preserved verbatim (downstream scripts parse it).
                    set_config_bool_key("stats.enabled", true)?;
                    println!("Stats recording enabled.");
                }
                StatsCommands::Disable => {
                    set_config_bool_key("stats.enabled", false)?;
                    println!("Stats recording disabled.");
                }
            }
        }
        Commands::Config(config_cmd) => {
            // Config never touches the stats DB — no open_recorder here.
            match config_cmd {
                ConfigCommands::Get { key } => run_config_get(&key)?,
                ConfigCommands::Set { key, value } => run_config_set(&key, &value)?,
                ConfigCommands::List => run_config_list(),
            }
        }
        Commands::Toon {
            file,
            agent_id,
            session_id,
            tool_use_id,
            off,
            dry_run,
            min_gain,
        } => {
            if off {
                return run_off_passthrough(&file, "TOON encoding");
            }
            let input = read_input(&file).map_err(|e| (e, 2))?;
            let value: serde_json::Value = serde_json::from_str(&input)
                .map_err(|e| (format!("JSON parse error: {}", e), 2))?;
            let output = toon_format::encode_default(&value)
                .map_err(|e| (format!("toon encode failed: {}", e), 2))?;
            let output = output.trim_end().to_string();

            let config = TokenCompressorConfig::load();
            let min_gain_pct = effective_min_gain(min_gain, &config)?;
            // --dry-run forces the dry-run path (emit original, record
            // prediction) even when the config section is enabled.
            let compressionOnVal = !dry_run && config.is_toon_enabled();

            // If the gain is below the short-circuit threshold (or TOON
            // produced nothing), output original instead of TOON result.
            // The hard `output.is_empty()` short-circuit is preserved.
            let before_tokens = estimate_tokens_from_bytes(input.len());
            let after_tokens = estimate_tokens_from_bytes(output.len());
            let no_savings =
                output.is_empty() || should_short_circuit(min_gain_pct, before_tokens, after_tokens);
            if no_savings {
                emit_short_circuit_warning(
                    "TOON encoding",
                    min_gain_pct.unwrap_or(0),
                    before_tokens,
                    after_tokens,
                );
            }

            let mode = resolve_mode(compressionOnVal, "toon", before_tokens, after_tokens);
            // Active: emit the TOON result (or original if no savings).
            // Dry-run: emit the original so context stays uncompressed, but
            // still record the TOON result as the predicted savings below.
            let emitTextVal = if compressionOnVal && !no_savings {
                output.clone()
            } else {
                input.clone()
            };
            println!("{}", emitTextVal);

            // Recorded `after` = the predicted TOON result (or original when
            // TOON did not reduce size), so dry-run captures the prediction.
            let record_after = if no_savings { input.clone() } else { output };
            record_compression_stats(
                &config,
                min_gain_pct,
                OperationType::CompressToon,
                agent_id,
                session_id,
                tool_use_id,
                input,
                record_after,
                mode,
            );
        }
        Commands::FoldCompress {
            file,
            algorithm,
            agent_id,
            session_id,
            tool_use_id,
            off,
            dry_run,
            min_gain,
        } => {
            if off {
                return run_off_passthrough(&file, "text folding");
            }
            let input = read_input(&file).map_err(|e| (e, 2))?;
            // `fold()` is the safe wrapper from token-compressor-text:
            // round-trip verified, never truncates, and returns the
            // original unchanged when the fold gains nothing.
            let output = fold(&input, algorithm.to_lib());

            let config = TokenCompressorConfig::load();
            let min_gain_pct = effective_min_gain(min_gain, &config)?;
            // --dry-run forces the dry-run path (emit original, record
            // prediction) even when the config section is enabled.
            let compressionOnVal = !dry_run && config.is_fold_enabled();

            // Same short-circuit predicate as the other compressors. The
            // length guard covers the nothing-folded case (equal length):
            // emit the original instead of a pointless rewrite.
            let before_tokens = estimate_tokens_from_bytes(input.len());
            let after_tokens = estimate_tokens_from_bytes(output.len());
            let no_savings = output.len() >= input.len()
                || should_short_circuit(min_gain_pct, before_tokens, after_tokens);
            if no_savings {
                emit_short_circuit_warning(
                    "text folding",
                    min_gain_pct.unwrap_or(0),
                    before_tokens,
                    after_tokens,
                );
            }

            let mode = resolve_mode(compressionOnVal, "fold", before_tokens, after_tokens);
            // Active: emit the folded result (or original if no savings).
            // Dry-run: emit the original so context stays uncompressed, but
            // still record the folded result as the predicted savings below.
            let emitTextVal = if compressionOnVal && !no_savings {
                output.clone()
            } else {
                input.clone()
            };
            println!("{}", emitTextVal);

            // Recorded `after` = the predicted fold result (or original
            // when the fold did not reduce size), so dry-run captures the
            // prediction.
            let record_after = if no_savings { input.clone() } else { output };
            record_compression_stats(
                &config,
                min_gain_pct,
                algorithm.operation_type(),
                agent_id,
                session_id,
                tool_use_id,
                input,
                record_after,
                mode,
            );
        }
        Commands::DecompressToon { file } => {
            let input = read_input(&file).map_err(|e| (e, 2))?;
            let value: serde_json::Value = toon_format::decode_default(&input)
                .map_err(|e| (format!("toon decode failed: {}", e), 2))?;
            let output = serde_json::to_string_pretty(&value)
                .map_err(|e| (format!("Serialization error: {}", e), 2))?;
            let output = output.trim_end().to_string();
            if !output.is_empty() {
                println!("{}", output);
            }
        }
        Commands::EnvCheck {
            tool,
            all,
            fix,
            checklist,
            json,
        } => {
            env_check::run(tool.as_deref(), all, fix, checklist, json)?;
        }
    }

    Ok(())
}

/// Resolve the recording mode from a section's compression toggle.
///
/// When the section is disabled (dry-run), the original input is emitted so
/// the LLM context stays uncompressed, but the predicted savings are still
/// recorded — enabling A/B comparison of the same task with/without
/// compression. `section` names the gating config section for the stderr
/// notice (e.g. "schema" / "response" / "toon").
fn resolve_mode(
    compressionOnVal: bool,
    section: &str,
    before_tokens: usize,
    afterTokensVal: usize,
) -> CompressionMode {
    if compressionOnVal {
        CompressionMode::Active
    } else {
        eprintln!(
            "token-compressor: dry-run mode ({} disabled by config or --dry-run) — emitted original, predicted {} -> {} est. tokens",
            section, before_tokens, afterTokensVal
        );
        CompressionMode::DryRun
    }
}

/// Resolve the effective minimum-gain threshold for one invocation.
///
/// Priority: CLI `--min-gain` > config chain (env > file > default). A
/// CLI-provided value applies even when `[short_circuit]` is disabled in
/// config (the flag is the highest-priority temporary override and is
/// never persisted). Values above 100 are rejected — same contract as
/// `config set short_circuit.min_gain_pct`.
fn effective_min_gain(
    cli_min_gain: Option<u32>,
    configStruct: &TokenCompressorConfig,
) -> Result<Option<u32>, (String, i32)> {
    match cli_min_gain {
        Some(pct) if pct > 100 => Err((
            format!("invalid value: '{}' — --min-gain must be between 0 and 100", pct),
            2,
        )),
        Some(pct) => Ok(Some(pct)),
        None => Ok(configStruct.min_gain_pct()),
    }
}

/// `--off` path shared by the three compression commands: emit the input
/// verbatim — no compression, no JSON validation, no stats recording —
/// plus a stderr note explaining why the output is unchanged. This is the
/// per-invocation temporary switch (`--off` > `--dry-run` > config).
fn run_off_passthrough(fileValue: &Option<String>, labelValue: &str) -> Result<(), (String, i32)> {
    let inputTextVal = read_input(fileValue).map_err(|e| (e, 2))?;
    eprintln!(
        "token-compressor: --off specified — {} disabled for this invocation",
        labelValue
    );
    println!("{}", inputTextVal);
    Ok(())
}

/// Decide whether to emit the ORIGINAL text instead of the compressed one.
///
/// `true` = short-circuit (emit original). `min_gain_pct = None` means the
/// `[short_circuit]` section is disabled → never short-circuit. With
/// `min_gain_pct = Some(0)` this is bitwise-equivalent to the legacy
/// `after_tokens >= before_tokens` check (invariant 3: migrated users keep
/// their behavior). A gain exactly equal to the threshold does NOT
/// short-circuit (spec: only `< min` falls back).
fn should_short_circuit(
    minGainPctVal: Option<u32>,
    beforeTokensVal: usize,
    afterTokensVal: usize,
) -> bool {
    let Some(min) = minGainPctVal else { return false };
    if afterTokensVal >= beforeTokensVal {
        return true; // no gain (includes before=0 — legacy behavior)
    }
    if min == 0 {
        return false; // 0% threshold = exactly the legacy check
    }
    // Integer cross-multiplication avoids float boundary issues; u128 keeps
    // the products overflow-free even for usize-scale token counts.
    (beforeTokensVal - afterTokensVal) as u128 * 100 < min as u128 * beforeTokensVal as u128
}

/// Estimated gain percentage, saturating at 0 when there is no reduction
/// (also covers before=0). Display helper for short-circuit warnings.
fn gain_pct(beforeTokensVal: usize, afterTokensVal: usize) -> usize {
    if beforeTokensVal > afterTokensVal {
        (beforeTokensVal - afterTokensVal) * 100 / beforeTokensVal
    } else {
        0
    }
}

/// stderr notice when a compression result is short-circuited back to the
/// original text; includes the actual gain% and the configured threshold.
fn emit_short_circuit_warning(
    label: &str,
    min_gain: u32,
    before_tokens: usize,
    afterTokensVal: usize,
) {
    let gain = gain_pct(before_tokens, afterTokensVal);
    if gain == 0 {
        eprintln!(
            "token-compressor: {} did not reduce size ({} -> {} est. tokens), outputting original",
            label, before_tokens, afterTokensVal
        );
    } else {
        eprintln!(
            "token-compressor: {} gain {}% below min_gain_pct {}% ({} -> {} est. tokens), outputting original",
            label, gain, min_gain, before_tokens, afterTokensVal
        );
    }
}

/// Warn (to stderr) when a session's records were not recorded in the expected
/// mode, e.g. a "baseline" session that was not run with compression disabled.
/// A non-blocking sanity hint — comparison still proceeds.
fn warn_mode_mismatch(label: &str, recordEntryList: &[StatsRecord], expected: CompressionMode) {
    if recordEntryList.is_empty() {
        return;
    }
    let mismatched = recordEntryList.iter().filter(|r| r.mode != expected).count();
    if mismatched > 0 {
        eprintln!(
            "token-compressor: warning — {} session has {} record(s) not in {} mode (comparison may be inaccurate)",
            label,
            mismatched,
            expected.as_str()
        );
    }
}

/// Record compression stats — fail-silent so compression output
/// is never blocked by database errors.
///
/// All metrics (chars, tokens) are derived from actual text content,
/// never from caller-supplied estimates.
#[allow(clippy::too_many_arguments)]
fn record_compression_stats(
    configStruct: &TokenCompressorConfig,
    minGainPctVal: Option<u32>,
    opItem: OperationType,
    agent_id: Option<String>,
    session_id: Option<String>,
    tool_use_id: Option<String>,
    before_text: String,
    after_text: String,
    modeValue: CompressionMode,
) {
    // Short-circuit when stats recording is disabled.
    if !configStruct.is_stats_enabled() {
        return;
    }

    let before_bytes = before_text.len();
    let after_bytes = after_text.len();

    // Same short-circuit predicate as the output path — stats must never
    // claim savings for content that was not actually injected into the
    // context (dry-run predictions below the threshold are intentionally
    // not recorded either; "record every prediction" belongs to the future
    // CompressionOutcome rework). `min_gain_pct` is the effective threshold
    // (CLI --min-gain override included), so stats and output can never
    // disagree about what counted as a gain.
    let before_tokens = estimate_tokens_from_bytes(before_bytes);
    let after_tokens = estimate_tokens_from_bytes(after_bytes);
    if should_short_circuit(minGainPctVal, before_tokens, after_tokens) {
        return;
    }

    let pid = std::process::id();
    let agent = agent_id
        .as_deref()
        .map(|a| a.to_string())
        .unwrap_or_else(|| "cli".to_string());
    let mut record = StatsRecord::new(
        opItem,
        agent,
        before_bytes,
        before_tokens,
        after_bytes,
        after_tokens,
    )
    .with_before_text(before_text)
    .with_after_text(after_text);
    if let Some(sid) = session_id {
        record = record.with_session_id(sid);
    }
    if let Some(tuid) = tool_use_id {
        record = record.with_tool_use_id(tuid);
    }
    record = record.with_source_pid(pid as i64).with_mode(modeValue);

    // SQLite stats recording — fail-silent so compression output
    // is never blocked by database errors.
    if let Ok(recorder) = open_recorder() {
        let _ = recorder.record(&record);
    }
}

fn main() {
    if let Err((msg, code)) = run() {
        eprintln!("Error: {}", msg);
        process::exit(code);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    include!("tests/main_tests.rs");
}
