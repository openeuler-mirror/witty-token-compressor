//! ANSI escape stripping.

use regex::Regex;
use std::sync::OnceLock;

/// ANSI CSI SGR (color/style) escape sequences: `ESC [ <params> m`.
/// Color is non-semantic, so stripping it cannot lose meaning.
fn ansi_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"\x1b\[[0-9;]*m").expect("static ANSI regex must compile")
    })
}

/// Remove ANSI CSI/SGR (color) escape sequences. Color is non-semantic.
///
/// One-way by design: there is no inverse (the original colors cannot be
/// reconstructed), so callers only need the "strictly smaller" guard —
/// see [`crate::fold`].
pub fn strip_ansi(textValue: &str) -> String {
    ansi_re().replace_all(textValue, "").into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;
    include!("tests/ansi_tests.rs");
}
