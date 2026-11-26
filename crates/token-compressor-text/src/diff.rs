//! Unified-diff `index` line stripping.

use crate::lines::{join, split_keep_trailing};
use regex::Regex;
use std::sync::OnceLock;

/// unified-diff `index <sha>..<sha> [mode]` line. The diff still applies
/// without it (git only uses it for rename/blob bookkeeping).
fn diff_index_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"^index [0-9a-fA-F]+\.\.[0-9a-fA-F]+( [0-7]+)?$")
            .expect("static diff-index regex must compile")
    })
}

/// Drop `index <sha>..<sha> [mode]` lines from a unified diff.
///
/// Purely subtractive of non-semantic bookkeeping lines; the remaining
/// hunks still apply. No inverse exists (nothing semantic is removed), so
/// only the "strictly smaller" guard in [`crate::fold`] applies.
pub fn diff_strip_index(textValue: &str) -> String {
    let (lines, had_trailing) = split_keep_trailing(textValue);
    if lines.is_empty() {
        return textValue.to_string();
    }
    let outValue: Vec<String> = lines
        .iter()
        .filter(|line| !diff_index_re().is_match(line))
        .map(|line| line.to_string())
        .collect();
    join(&outValue, had_trailing)
}

#[cfg(test)]
mod tests {
    use super::*;
    include!("tests/diff_tests.rs");
}
