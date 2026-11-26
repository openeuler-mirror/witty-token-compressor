// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.

//! Lossless text folding transforms for token-compressor.
//!
//! Byte-level, format-native folds ported from the headroom project
//! (Apache-2.0) `transforms/lossless_compaction.py`. Each transform keeps
//! the output *looking like its own format* — logs stay logs, diffs stay
//! diffs, path listings stay path listings — so an LLM reading the folded
//! text needs no marker protocol to stay oriented.
//!
//! Safety envelope (mirrors the witty A2 red lines — same contract as
//! `SchemaCompressor`/`ResponseCompressor`):
//! - never truncate, never fail: on any doubt the original text is
//!   returned unchanged;
//! - reversible folds are self-checked: the candidate must round-trip
//!   byte-exactly back to the original before it is adopted;
//! - a fold is only adopted when the result is strictly smaller.

mod ansi;
mod diff;
mod lines;
mod paths;
mod runs;

pub use ansi::strip_ansi;
pub use diff::diff_strip_index;
pub use paths::{path_heading, path_unheading};
pub use runs::{collapse_runs, expand_runs};

/// Which lossless fold to apply to plain text.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FoldAlgorithm {
    /// Strip ANSI CSI/SGR (color/style) escape sequences.
    /// One-way: color is non-semantic, so dropping it cannot lose meaning.
    Ansi,
    /// Collapse runs of >= 2 identical consecutive lines into a
    /// `... (repeated N times)` marker (syslog convention). Reversible.
    Runs,
    /// Fold pure file-path listings (`find` / `ls -1` / `rg -l` output)
    /// into directory-header + basename form. Reversible.
    Paths,
    /// Drop `index <sha>..<sha> [mode]` lines from unified diffs.
    /// Subtractive: the remaining hunks still apply. No inverse needed.
    Diff,
}

impl FoldAlgorithm {
    /// Stable identifier (matches the CLI `--algorithm` value).
    pub fn as_str(&self) -> &'static str {
        match self {
            FoldAlgorithm::Ansi => "ansi",
            FoldAlgorithm::Runs => "runs",
            FoldAlgorithm::Paths => "paths",
            FoldAlgorithm::Diff => "diff",
        }
    }
}

/// Apply one lossless fold with the full safety envelope.
///
/// Reversible algorithms (`Runs`, `Paths`) are adopted only when the
/// candidate round-trips byte-exactly back to the original (an input that
/// already contains marker-shaped lines is left untouched); every
/// algorithm is adopted only when the candidate is strictly smaller.
/// Any failure — round-trip mismatch or no gain — returns the original
/// unchanged. Never panics, never truncates.
pub fn fold(textValue: &str, algorithm: FoldAlgorithm) -> String {
    if textValue.is_empty() {
        return textValue.to_string();
    }
    let candidate = match algorithm {
        FoldAlgorithm::Ansi => strip_ansi(textValue),
        FoldAlgorithm::Runs => collapse_runs(textValue),
        FoldAlgorithm::Paths => path_heading(textValue),
        FoldAlgorithm::Diff => diff_strip_index(textValue),
    };
    // Round-trip self-check for the reversible folds: if the inverse does
    // not reproduce the original exactly, the fold is unsafe for this
    // input — discard the candidate.
    let round_trips = match algorithm {
        FoldAlgorithm::Runs => expand_runs(&candidate) == textValue,
        FoldAlgorithm::Paths => path_unheading(&candidate) == textValue,
        // Ansi/Diff intentionally drop non-semantic bits (color escapes,
        // blob-bookkeeping lines); no inverse exists.
        FoldAlgorithm::Ansi | FoldAlgorithm::Diff => true,
    };
    if round_trips && candidate.len() < textValue.len() {
        candidate
    } else {
        textValue.to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    include!("tests/fold_tests.rs");
}
