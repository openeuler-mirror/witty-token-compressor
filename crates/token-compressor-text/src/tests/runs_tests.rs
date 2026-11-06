// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.

#[test]
fn collapses_three_identical_lines() {
    assert_eq!(collapse_runs("x\nx\nx"), "x\n... (repeated 3 times)");
}

#[test]
fn collapses_two_identical_lines() {
    assert_eq!(collapse_runs("y\ny"), "y\n... (repeated 2 times)");
}

#[test]
fn collapses_blank_line_runs() {
    assert_eq!(collapse_runs("\n\n\n"), "\n... (repeated 3 times)\n");
}

#[test]
fn single_line_untouched() {
    assert_eq!(collapse_runs("x"), "x");
}

#[test]
fn distinct_lines_untouched() {
    assert_eq!(collapse_runs("a\nb\nc"), "a\nb\nc");
}

#[test]
fn empty_input() {
    assert_eq!(collapse_runs(""), "");
}

#[test]
fn preserves_trailing_newline() {
    assert_eq!(collapse_runs("x\nx\n"), "x\n... (repeated 2 times)\n");
}

#[test]
fn multiple_runs_in_one_text() {
    assert_eq!(
        collapse_runs("a\na\nb\nb\nb\nc"),
        "a\n... (repeated 2 times)\nb\n... (repeated 3 times)\nc"
    );
}

#[test]
fn expands_run_marker() {
    assert_eq!(expand_runs("x\n... (repeated 3 times)"), "x\nx\nx");
}

#[test]
fn expand_preserves_trailing_newline() {
    assert_eq!(expand_runs("x\n... (repeated 2 times)\n"), "x\nx\n");
}

#[test]
fn expand_empty_input() {
    assert_eq!(expand_runs(""), "");
}

#[test]
fn round_trips_byte_exactly() {
    let cases = ["x\nx\nx\nx", "a\nb\nb\nc", "solo", "a\na\nb\nb\nc", "\n\n\n"];
    for text in cases {
        assert_eq!(expand_runs(&collapse_runs(text)), text, "case: {text:?}");
    }
}

#[test]
fn expand_huge_count_is_not_materialized() {
    // A hostile marker claiming 4 billion repeats must not allocate 4B
    // lines; it falls through to plain passthrough.
    let text = "x\n... (repeated 4000000000 times)";
    assert_eq!(expand_runs(text), text);
}

#[test]
fn expand_overflowing_count_is_plain_line() {
    // A count beyond usize fails to parse; treated as a plain line.
    let text = "x\n... (repeated 99999999999999999999999 times)";
    assert_eq!(expand_runs(text), text);
}

#[test]
fn marker_without_digits_is_plain_line() {
    let text = "x\n... (repeated many times)";
    assert_eq!(expand_runs(text), text);
}

#[test]
fn lone_marker_at_end_is_untouched() {
    // A marker as the very last line has no preceding line to expand.
    let text = "... (repeated 3 times)";
    assert_eq!(expand_runs(text), text);
}

#[test]
fn pre_collapsed_text_is_idempotent() {
    let text = "x\n... (repeated 3 times)";
    assert_eq!(collapse_runs(text), text);
}

#[test]
fn unicode_lines_round_trip() {
    let text = "信息\n信息\n信息";
    assert_eq!(expand_runs(&collapse_runs(text)), text);
}
