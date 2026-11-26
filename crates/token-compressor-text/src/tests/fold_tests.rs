// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.

#[test]
fn ansi_fold_strips_color_when_smaller() {
    let textValue = "\u{1b}[31mError\u{1b}[0m message";
    assert_eq!(fold(textValue, FoldAlgorithm::Ansi), "Error message");
}

#[test]
fn ansi_fold_keeps_plain_text() {
    assert_eq!(fold("plain", FoldAlgorithm::Ansi), "plain");
}

#[test]
fn runs_fold_collapses_repeats() {
    // Needs enough repeats: the marker line itself is ~22 bytes, so a
    // short run folds to something *larger* and is (correctly) left
    // untouched — see runs_fold_returns_original_when_not_smaller.
    let textValue = "tick\ntick\ntick\ntick\ntick\ntick\ntick\ntick";
    assert_eq!(fold(textValue, FoldAlgorithm::Runs), "tick\n... (repeated 8 times)");
}

#[test]
fn runs_fold_inverts_exactly() {
    let folded = fold("a\na\na", FoldAlgorithm::Runs);
    assert_eq!(expand_runs(&folded), "a\na\na");
}

#[test]
fn runs_fold_with_pre_existing_marker_is_stable() {
    // Input that already carries a marker must come back unchanged.
    let textValue = "x\n... (repeated 3 times)";
    assert_eq!(fold(textValue, FoldAlgorithm::Runs), textValue);
}

#[test]
fn paths_fold_produces_heading() {
    let textValue = "src/foo.rs\nsrc/bar.rs\nsrc/baz.rs";
    assert_eq!(fold(textValue, FoldAlgorithm::Paths), "src/\nfoo.rs\nbar.rs\nbaz.rs");
}

#[test]
fn paths_fold_inverts_exactly() {
    let textValue = "src/foo.rs\nsrc/bar.rs\nlib/baz.rs\nlib/qux.rs";
    assert_eq!(path_unheading(&fold(textValue, FoldAlgorithm::Paths)), textValue);
}

#[test]
fn paths_fold_rejects_ambiguous_tail() {
    // A trailing plain line would be mistaken for a basename on inversion,
    // so the round-trip fails and the original is returned.
    let textValue = "src/foo.rs\nsrc/bar.rs\nsee notes";
    assert_eq!(fold(textValue, FoldAlgorithm::Paths), textValue);
}

#[test]
fn diff_fold_strips_index_lines() {
    let textValue = "diff --git a/a b/a\nindex 1a2b3c4..5d6e7f8 100644\n--- a/a\n";
    assert_eq!(fold(textValue, FoldAlgorithm::Diff), "diff --git a/a b/a\n--- a/a\n");
}

#[test]
fn fold_returns_original_when_not_smaller() {
    // No repeats, no paths, no color: the candidate equals the original.
    assert_eq!(fold("a\nb\nc", FoldAlgorithm::Runs), "a\nb\nc");
    assert_eq!(fold("one", FoldAlgorithm::Diff), "one");
}

#[test]
fn fold_empty_input_short_circuits() {
    for alg in [
        FoldAlgorithm::Ansi,
        FoldAlgorithm::Runs,
        FoldAlgorithm::Paths,
        FoldAlgorithm::Diff,
    ] {
        assert_eq!(fold("", alg), "");
    }
}

#[test]
fn algorithm_ids_are_stable() {
    assert_eq!(FoldAlgorithm::Ansi.as_str(), "ansi");
    assert_eq!(FoldAlgorithm::Runs.as_str(), "runs");
    assert_eq!(FoldAlgorithm::Paths.as_str(), "paths");
    assert_eq!(FoldAlgorithm::Diff.as_str(), "diff");
}
