//! Line-splitting helpers shared by the fold transforms.
//!
//! The folds are line-oriented: each needs to split the input into lines
//! while remembering whether the final line was newline-terminated, so the
//! transform can rejoin byte-exactly instead of always appending or always
//! dropping a trailing newline.

/// Split into lines, remembering whether a trailing newline was present.
///
/// Returns `(lines, had_trailing_newline)`. An empty input yields
/// `([], false)`.
pub(crate) fn split_keep_trailing(text: &str) -> (Vec<&str>, bool) {
    if text.is_empty() {
        return (Vec::new(), false);
    }
    match text.strip_suffix('\n') {
        Some(body) => (body.split('\n').collect(), true),
        None => (text.split('\n').collect(), false),
    }
}

/// Rejoin lines, restoring the trailing newline when one was present.
/// Exact inverse of [`split_keep_trailing`].
pub(crate) fn join(lines: &[String], had_trailing: bool) -> String {
    let mut out = lines.join("\n");
    if had_trailing {
        out.push('\n');
    }
    out
}
