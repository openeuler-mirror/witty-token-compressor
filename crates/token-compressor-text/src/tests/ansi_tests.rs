// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.

#[test]
fn strips_color_sequences() {
    assert_eq!(strip_ansi("\u{1b}[31mError\u{1b}[0m"), "Error");
}

#[test]
fn strips_multi_param_sgr() {
    assert_eq!(strip_ansi("\u{1b}[1;32;40mbold\u{1b}[0m"), "bold");
}

#[test]
fn strips_bare_reset() {
    assert_eq!(strip_ansi("\u{1b}[0m"), "");
}

#[test]
fn leaves_plain_text_untouched() {
    assert_eq!(strip_ansi("plain text"), "plain text");
}

#[test]
fn empty_input_returns_empty() {
    assert_eq!(strip_ansi(""), "");
}

#[test]
fn mixed_inline_sequences() {
    assert_eq!(strip_ansi("\u{1b}[31ma\u{1b}[0mb\u{1b}[33mc\u{1b}[0m"), "abc");
}

#[test]
fn keeps_non_sgr_csi_bytes() {
    // Only SGR (`m` final byte) sequences are stripped; other CSI stays.
    assert_eq!(strip_ansi("\u{1b}[2Jclear"), "\u{1b}[2Jclear");
}

#[test]
fn multi_line_colored_output() {
    let textValue = "\u{1b}[32mok\u{1b}[0m\n\u{1b}[31mfail\u{1b}[0m\n";
    assert_eq!(strip_ansi(textValue), "ok\nfail\n");
}

#[test]
fn is_idempotent() {
    let once = strip_ansi("\u{1b}[31mx\u{1b}[0m");
    assert_eq!(strip_ansi(&once), once);
}
