//! Pure file-path listing fold (`find` / `ls -1` / `rg -l` output).

use crate::lines::{join, split_keep_trailing};
use regex::Regex;
use std::sync::OnceLock;

/// A whole-line file path: optional `./`/`../` root, >= 1 directory segment,
/// then a basename. No whitespace or ':' (so grep `path:line:content` rows
/// are excluded). Directory-only lines (trailing '/') don't match (empty
/// basename), which keeps the fold unambiguous.
fn path_row_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"^(?P<dir>(?:\.{0,2}/)?(?:[^/\s:]+/)+)(?P<base>[^/\s:]+)$")
            .expect("static path-row regex must compile")
    })
}

/// Fold a *pure* file-path listing into ripgrep-heading form: each parent
/// directory printed once on its own line (ending in `/`), then the bare
/// basenames beneath it.
///
/// Requires >= 2 path rows in the whole input or there is nothing to group.
/// Non-path lines (including blank lines) pass through and reset the active
/// header. Reversibility is not assumed here — [`crate::fold`] verifies the
/// exact round-trip via [`path_unheading`] and discards the fold on any
/// mismatch (e.g. a stray no-slash line mistaken for a basename), so mixed
/// content is always safe.
pub fn path_heading(textValue: &str) -> String {
    let (lines, had_trailing) = split_keep_trailing(textValue);
    if lines.iter().filter(|l| path_row_re().is_match(l)).count() < 2 {
        return textValue.to_string();
    }
    let mut outValue: Vec<String> = Vec::new();
    let mut current: Option<&str> = None;
    for line in lines {
        if let Some(m) = path_row_re().captures(line) {
            let dir = m.name("dir").map(|d| d.as_str()).unwrap_or_default();
            if current != Some(dir) {
                outValue.push(dir.to_string());
                current = Some(dir);
            }
            outValue.push(
                m.name("base")
                    .map(|b| b.as_str())
                    .unwrap_or_default()
                    .to_string(),
            );
        } else {
            // Blank or non-path line inside/around the listing.
            outValue.push(line.to_string());
            current = None;
        }
    }
    join(&outValue, had_trailing)
}

/// Exact inverse of [`path_heading`].
///
/// A *header* is a line ending in `/` immediately followed by a basename row
/// (a non-empty line with no `/`); it is consumed and re-prefixed onto each
/// following basename row until a blank line or another header.
pub fn path_unheading(textValue: &str) -> String {
    let (lines, had_trailing) = split_keep_trailing(textValue);
    if lines.is_empty() {
        return textValue.to_string();
    }
    let mut outValue: Vec<String> = Vec::new();
    let mut current: Option<&str> = None;
    let numItem = lines.len();
    let mut idx = 0;
    while idx < numItem {
        let line = lines[idx];
        let is_base = !line.is_empty() && !line.contains('/');
        if is_base {
            if let Some(dir) = current {
                outValue.push(format!("{dir}{line}"));
                idx += 1;
                continue;
            }
        }
        if line.ends_with('/')
            && idx + 1 < numItem
            && !lines[idx + 1].is_empty()
            && !lines[idx + 1].contains('/')
        {
            current = Some(line);
            idx += 1;
            continue;
        }
        current = None;
        outValue.push(line.to_string());
        idx += 1;
    }
    join(&outValue, had_trailing)
}

#[cfg(test)]
mod tests {
    use super::*;
    include!("tests/paths_tests.rs");
}
