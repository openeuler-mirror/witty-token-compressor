// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.

#[test]
fn strips_index_lines() {
    let textValue = "diff --git a/a b/a\nindex 1a2b3c4..5d6e7f8 100644\n--- a/a\n+++ b/a\n@@ -1 +1 @@\n-x\n+y\n";
    let expect = "diff --git a/a b/a\n--- a/a\n+++ b/a\n@@ -1 +1 @@\n-x\n+y\n";
    assert_eq!(diff_strip_index(textValue), expect);
}

#[test]
fn strips_bare_index_without_mode() {
    // All lines removed: only the trailing newline marker remains.
    assert_eq!(diff_strip_index("index abc123..def456\n"), "\n");
}

#[test]
fn uppercase_hex_and_mode() {
    assert_eq!(diff_strip_index("index 1A2B3C..4D5E6F 100755\n"), "\n");
}

#[test]
fn multiple_index_lines() {
    let textValue = "index a1..b2 100644\nx\nindex c3..d4\ny\n";
    assert_eq!(diff_strip_index(textValue), "x\ny\n");
}

#[test]
fn no_index_lines_untouched() {
    let textValue = "--- a/x\n+++ b/x\n@@ -1,1 +1,1 @@\n old\n+new\n";
    assert_eq!(diff_strip_index(textValue), textValue);
}

#[test]
fn empty_input() {
    assert_eq!(diff_strip_index(""), "");
}

#[test]
fn keeps_similar_but_non_index_lines() {
    // Non-hex blobs or `indexed ...` wording must not be stripped.
    let textValue = "index xyz..abc\nindexed 1a2b3c4..5d6e7f8\n";
    assert_eq!(diff_strip_index(textValue), textValue);
}

#[test]
fn rejects_non_octal_mode_suffix() {
    // Mode `1088` contains a non-octal digit, so the line is not an index
    // line and must be kept.
    assert_eq!(diff_strip_index("index a..b 1088\n"), "index a..b 1088\n");
}
