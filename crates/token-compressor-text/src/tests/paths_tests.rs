// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.

#[test]
fn folds_same_dir_paths() {
    let textValue = "src/foo.rs\nsrc/bar.rs\nsrc/baz.rs";
    assert_eq!(path_heading(textValue), "src/\nfoo.rs\nbar.rs\nbaz.rs");
}

#[test]
fn folds_multiple_dirs() {
    let textValue = "src/a.rs\nsrc/b.rs\nlib/c.rs";
    assert_eq!(path_heading(textValue), "src/\na.rs\nb.rs\nlib/\nc.rs");
}

#[test]
fn needs_two_path_rows_minimum() {
    assert_eq!(path_heading("src/foo.rs"), "src/foo.rs");
    assert_eq!(path_heading("src/foo.rs\nplain line"), "src/foo.rs\nplain line");
}

#[test]
fn non_path_line_resets_header() {
    let textValue = "src/a.rs\n\nsrc/b.rs";
    assert_eq!(path_heading(textValue), "src/\na.rs\n\nsrc/\nb.rs");
}

#[test]
fn dot_prefix_paths_supported() {
    let textValue = "./a/x.rs\n./a/y.rs";
    assert_eq!(path_heading(textValue), "./a/\nx.rs\ny.rs");
    assert_eq!(path_unheading("./a/\nx.rs\ny.rs"), textValue);
}

#[test]
fn parent_dir_paths_supported() {
    let textValue = "../a/x.rs\n../a/y.rs";
    assert_eq!(path_heading(textValue), "../a/\nx.rs\ny.rs");
}

#[test]
fn round_trips_through_inverse() {
    let textValue = "src/foo.rs\nsrc/bar.rs\nlib/baz.rs\nlib/qux.rs";
    assert_eq!(path_unheading(&path_heading(textValue)), textValue);
}

#[test]
fn round_trips_with_trailing_newline() {
    let textValue = "src/foo.rs\nsrc/bar.rs\n";
    assert_eq!(path_unheading(&path_heading(textValue)), textValue);
}

#[test]
fn grep_rows_are_not_path_rows() {
    // Colon-delimited grep output must not be folded as paths.
    let textValue = "src/foo.rs:12:let x = 1;\nsrc/bar.rs:8:let y = 2;";
    assert_eq!(path_heading(textValue), textValue);
}

#[test]
fn directory_only_lines_do_not_match() {
    // A trailing-slash-only line is not a path row (empty basename).
    let text = "src/\nfoo.rs\nbar.rs";
    assert_eq!(path_heading(text), text);
}

#[test]
fn spaces_exclude_a_row() {
    // Paths containing spaces are passed through untouched.
    let text = "my dir/a.rs\nsrc/b.rs\nsrc/c.rs";
    assert_eq!(path_heading(text), "my dir/a.rs\nsrc/\nb.rs\nc.rs");
}

#[test]
fn unheading_header_requires_basename_next() {
    // `src/` followed by a slash-containing line is not a header.
    let text = "src/\nlib/x.rs";
    assert_eq!(path_unheading(text), text);
}

#[test]
fn unheading_header_requires_nonempty_next() {
    // `src/` followed by a blank line is not a header.
    let text = "src/\n\nfoo.rs";
    assert_eq!(path_unheading(text), text);
}

#[test]
fn unheading_plain_text_untouched() {
    assert_eq!(path_unheading("hello\nworld"), "hello\nworld");
}

#[test]
fn unheading_empty() {
    assert_eq!(path_unheading(""), "");
}
