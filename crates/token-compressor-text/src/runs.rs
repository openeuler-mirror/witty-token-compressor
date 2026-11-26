//! Repeated-line run collapse (syslog convention).

use crate::lines::{join, split_keep_trailing};
use regex::Regex;
use std::sync::OnceLock;

/// Run-collapse marker line: `... (repeated N times)`.
/// The count is captured for exact inversion.
fn run_marker_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"^\.\.\. \(repeated (\d+) times\)$")
            .expect("static run-marker regex must compile")
    })
}

/// Upper bound on the total bytes [`expand_runs`] will materialize.
///
/// Legitimate markers carry a count bounded by the line count of the text
/// that was collapsed (the CLI caps inputs at 64 MiB), so any marker whose
/// expansion would exceed this bound cannot be legitimate — it is treated
/// as a plain line, and the round-trip check in [`crate::fold`] then
/// discards the candidate. This is the Rust counterpart of headroom's
/// "never raise" envelope (Python would hit MemoryError here and fall
/// back to the original).
const MAX_EXPANSION_BYTES: usize = 64 * 1024 * 1024;

/// Collapse runs of >= 2 identical consecutive lines (syslog convention).
///
/// A run of N (N >= 2) identical lines becomes the line once followed by
/// `... (repeated N times)`. Exact inverse: [`expand_runs`].
pub fn collapse_runs(textValue: &str) -> String {
    let (lines, had_trailing) = split_keep_trailing(textValue);
    if lines.is_empty() {
        return textValue.to_string();
    }
    let mut outValue: Vec<String> = Vec::new();
    let mut idx = 0;
    let numItem = lines.len();
    while idx < numItem {
        let mut jdx = idx;
        while jdx + 1 < numItem && lines[jdx + 1] == lines[idx] {
            jdx += 1;
        }
        let run_len = jdx - idx + 1;
        if run_len >= 2 {
            outValue.push(lines[idx].to_string());
            outValue.push(format!("... (repeated {} times)", run_len));
        } else {
            outValue.push(lines[idx].to_string());
        }
        idx = jdx + 1;
    }
    join(&outValue, had_trailing)
}

/// Exact inverse of [`collapse_runs`].
///
/// A marker line `... (repeated N times)` immediately after a line expands
/// that line N times. Markers with a count that cannot parse or whose
/// expansion would blow [`MAX_EXPANSION_BYTES`] (hostile or corrupt input)
/// are treated as plain lines.
pub fn expand_runs(textValue: &str) -> String {
    let (lines, had_trailing) = split_keep_trailing(textValue);
    if lines.is_empty() {
        return textValue.to_string();
    }
    let mut outValue: Vec<String> = Vec::new();
    let mut expansion_budget = MAX_EXPANSION_BYTES;
    let mut idx = 0;
    let numItem = lines.len();
    while idx < numItem {
        let lineValue = lines[idx];
        if idx + 1 < numItem {
            if let Some(m) = run_marker_re().captures(lines[idx + 1]) {
                if let Ok(count) = m[1].parse::<usize>() {
                    // Each copy costs the line plus one newline; saturating
                    // mul makes an overflow claim blow the budget and fall
                    // through to plain passthrough.
                    let need = count.saturating_mul(lineValue.len() + 1);
                    if need <= expansion_budget {
                        expansion_budget -= need;
                        outValue.reserve(count);
                        for _ in 0..count {
                            outValue.push(lineValue.to_string());
                        }
                        idx += 2;
                        continue;
                    }
                }
            }
        }
        outValue.push(lineValue.to_string());
        idx += 1;
    }
    join(&outValue, had_trailing)
}

#[cfg(test)]
mod tests {
    use super::*;
    include!("tests/runs_tests.rs");
}
