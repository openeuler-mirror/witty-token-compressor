// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.
// This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

//! Query and formatting utilities for token-compressor stats.

use std::collections::{BTreeMap, HashMap};

use crate::record::StatsRecord;
use crate::recorder::StatsSummary;

/// Format a number with thousands separators for readability.
fn format_num(n: usize) -> String {
    let s = n.to_string();
    let mut result = String::with_capacity(s.len() + (s.len() - 1) / 3);
    for (i, ch) in s.chars().enumerate() {
        if i > 0 && (s.len() - i).is_multiple_of(3) {
            result.push(',');
        }
        result.push(ch);
    }
    result
}

/// Format a summary report with overall stats and breakdown by operation type.
///
/// When `session_total_tokens` is provided, adds an "Actual Savings Rate"
/// section showing the percentage of the entire session's token consumption
/// that token-compressor saved — not just the tool-response portion.
pub fn format_summary(
    records: &[StatsRecord],
    title: Option<&str>,
    session_total_tokens: Option<usize>,
) -> String {
    let total = StatsSummary::from_records(records);

    let mut outputBuf = String::new();

    if let Some(t) = title {
        outputBuf.push_str(t);
        outputBuf.push('\n');
        outputBuf.push_str(&"=".repeat(60));
        outputBuf.push('\n');
    }

    outputBuf.push_str(&format!("Total Records: {}\n\n", total.total_records));

    outputBuf.push_str("Character Savings:\n");
    outputBuf.push_str(&format!("  Before: {} chars\n", total.total_before_chars));
    outputBuf.push_str(&format!("  After:  {} chars\n", total.total_after_chars));
    outputBuf.push_str(&format!(
        "  Saved:  {} chars ({:.1}%)\n\n",
        total.chars_saved(),
        total.chars_percent()
    ));

    outputBuf.push_str("Token Savings:\n");
    outputBuf.push_str(&format!("  Before: {} tokens\n", total.total_before_tokens));
    outputBuf.push_str(&format!("  After:  {} tokens\n", total.total_after_tokens));
    outputBuf.push_str(&format!(
        "  Saved:  {} tokens ({:.1}%)\n\n",
        total.tokens_saved(),
        total.tokens_percent()
    ));

    // Breakdown by operation type
    let mut by_op: HashMap<&str, StatsSummary> = HashMap::new();
    for r in records {
        let op = r.operation.as_str();
        let entry = by_op.entry(op).or_default();
        entry.total_records += 1;
        entry.total_before_chars += r.before_chars;
        entry.total_after_chars += r.after_chars;
        entry.total_before_tokens += r.before_tokens;
        entry.total_after_tokens += r.after_tokens;
    }

    outputBuf.push_str("Breakdown by Operation:\n");
    outputBuf.push_str(&"-".repeat(40));
    outputBuf.push('\n');

    let mut ops: Vec<_> = by_op.iter().collect();
    ops.sort_by_key(|b| std::cmp::Reverse(b.1.total_records));

    for (op, s) in ops {
        outputBuf.push_str(&format!("  {}: {} records\n", op, s.total_records));
        outputBuf.push_str(&format!(
            "    Chars: {} -> {} (-{:.1}%)\n",
            s.total_before_chars,
            s.total_after_chars,
            s.chars_percent()
        ));
        outputBuf.push_str(&format!(
            "    Tokens: {} -> {} (-{:.1}%)\n",
            s.total_before_tokens,
            s.total_after_tokens,
            s.tokens_percent()
        ));
    }

    // Actual savings rate vs total session consumption
    if let Some(session_total) = session_total_tokens {
        let tool_share = if session_total > 0 {
            (total.total_before_tokens as f64 / session_total as f64) * 100.0
        } else {
            0.0
        };

        outputBuf.push('\n');
        outputBuf.push_str("Overall Savings vs Total Consumption:\n");
        outputBuf.push_str(&format!(
            "  Session Total:      {} tokens\n",
            format_num(session_total)
        ));
        outputBuf.push_str(&format!(
            "  Tool Response:      {} tokens ({:.1}% of session)\n",
            format_num(total.total_before_tokens),
            tool_share,
        ));
        outputBuf.push_str(&format!(
            "  TokenCompressor Saved:    {} tokens\n",
            format_num(total.tokens_saved())
        ));
        outputBuf.push('\n');
        outputBuf.push_str(&format!(
            "  Compression Rate:   {:.1}%  (within tool responses only)\n",
            total.tokens_percent()
        ));
        outputBuf.push_str(&format!(
            "  Actual Savings:     {:.1}%  ({:.1}% x {:.1}%) of total session\n",
            total.actual_savings_percent(session_total),
            total.tokens_percent(),
            tool_share,
        ));
    }

    outputBuf
}

/// Format summary as machine-readable JSON.
///
/// Output structure:
/// ```json
/// {
///   "total": { "records": N, "before_tokens": N, "after_tokens": N,
///              "chars_saved_percent": 83.0, "tokens_saved_percent": 83.0, ... },
///   "by_operation": { "compress-response": { "records": N, ... }, ... }
/// }
/// ```
/// When `session_total_tokens` is provided, extra fields
/// (`session_total_tokens`, `actual_savings_tokens`, `actual_savings_percent`)
/// are added to the "total" object.
pub fn format_summary_json(records: &[StatsRecord], session_total_tokens: Option<usize>) -> String {
    let total = StatsSummary::from_records(records);

    let mut by_op: BTreeMap<&str, StatsSummary> = BTreeMap::new();
    for r in records {
        let entry = by_op.entry(r.operation.as_str()).or_default();
        entry.total_records += 1;
        entry.total_before_chars += r.before_chars;
        entry.total_after_chars += r.after_chars;
        entry.total_before_tokens += r.before_tokens;
        entry.total_after_tokens += r.after_tokens;
    }

    let by_op_json: serde_json::Map<String, serde_json::Value> = by_op
        .iter()
        .map(|(op, s)| {
            (
                op.to_string(),
                serde_json::json!({
                    "records": s.total_records,
                    "before_chars": s.total_before_chars,
                    "after_chars": s.total_after_chars,
                    "chars_saved": s.chars_saved(),
                    "before_tokens": s.total_before_tokens,
                    "after_tokens": s.total_after_tokens,
                    "tokens_saved": s.tokens_saved(),
                    "chars_saved_percent": s.chars_percent(),
                    "tokens_saved_percent": s.tokens_percent(),
                }),
            )
        })
        .collect();

    let mut total_json = serde_json::to_value(&total).unwrap_or_default();
    if let Some(obj) = total_json.as_object_mut() {
        obj.insert(
            "chars_saved".to_string(),
            serde_json::json!(total.chars_saved()),
        );
        obj.insert(
            "tokens_saved".to_string(),
            serde_json::json!(total.tokens_saved()),
        );
        obj.insert(
            "chars_saved_percent".to_string(),
            serde_json::json!(total.chars_percent()),
        );
        obj.insert(
            "tokens_saved_percent".to_string(),
            serde_json::json!(total.tokens_percent()),
        );

        if let Some(session_total) = session_total_tokens {
            obj.insert(
                "session_total_tokens".to_string(),
                serde_json::json!(session_total),
            );
            obj.insert(
                "actual_savings_tokens".to_string(),
                serde_json::json!(total.tokens_saved()),
            );
            obj.insert(
                "actual_savings_percent".to_string(),
                serde_json::json!(total.actual_savings_percent(session_total)),
            );
        }
    }

    let output = serde_json::json!({
        "schema_version": "1.0",
        "total": total_json,
        "by_operation": by_op_json,
    });

    serde_json::to_string_pretty(&output).unwrap_or_default()
}

/// Format a list of records for display
pub fn format_list(records: &[StatsRecord], limit: usize) -> String {
    if records.is_empty() {
        return "No records found.".to_string();
    }

    let display = if records.len() > limit {
        &records[..limit]
    } else {
        records
    };

    let mut outputBuf = String::new();
    outputBuf.push_str(&format!("Showing {} record(s):\n", display.len()));
    outputBuf.push_str(&"=".repeat(80));
    outputBuf.push('\n');

    for record in display {
        outputBuf.push_str(&record.format_summary_line());
        outputBuf.push('\n');
    }

    if records.len() > limit {
        outputBuf.push_str(&format!(
            "\n... and {} more (use --limit to show all)",
            records.len() - limit
        ));
    }

    outputBuf
}

/// Format a single record showing before/after text content.
/// If before and after are identical, shows original text with "(no compression)" note.
pub fn format_show(record: &StatsRecord) -> String {
    let beforeText = record.before_text.as_deref().unwrap_or("");
    let afterText = record.after_text.as_deref().unwrap_or("");

    if beforeText.is_empty() && afterText.is_empty() {
        return "  (no text content stored)\n".to_string();
    }

    let mut outputBuf = String::new();

    if beforeText == afterText || afterText.is_empty() {
        // No compression happened or no after text
        outputBuf.push_str("=== Original (no compression) ===\n");
        outputBuf.push_str(beforeText);
        if !beforeText.is_empty() && !beforeText.ends_with('\n') {
            outputBuf.push('\n');
        }
    } else {
        outputBuf.push_str("=== Before ===\n");
        outputBuf.push_str(beforeText);
        if !beforeText.is_empty() && !beforeText.ends_with('\n') {
            outputBuf.push('\n');
        }
        outputBuf.push_str("\n=== After ===\n");
        outputBuf.push_str(afterText);
        if !afterText.is_empty() && !afterText.ends_with('\n') {
            outputBuf.push('\n');
        }
    }

    outputBuf
}

/// Sum tokens by operation type. `use_before` selects `before_tokens` (the
/// raw/baseline context) when true, else `after_tokens` (the compressed
/// context actually seen under token-compressor).
fn tokens_by_op(recordEntryList: &[StatsRecord], use_before: bool) -> BTreeMap<&'static str, usize> {
    let mut mapObj: BTreeMap<&'static str, usize> = BTreeMap::new();
    for r in recordEntryList {
        let tmpItem = if use_before {
            r.before_tokens
        } else {
            r.after_tokens
        };
        *mapObj.entry(r.operation.as_str()).or_default() += tmpItem;
    }
    mapObj
}

/// Format a side-by-side comparison between a baseline (compression-off /
/// dry-run) run and a token-compressor (compression-on / active) run.
///
/// Baseline context uses each record's `before_tokens` (the raw text that
/// reached the LLM); the token-compressor side uses `after_tokens` (the compressed
/// text). Savings = baseline − token-compressor.
pub fn format_compare(baseline: &[StatsRecord], token_compressor: &[StatsRecord]) -> String {
    let base_by_op = tokens_by_op(baseline, true);
    let tls_by_op = tokens_by_op(token_compressor, false);

    let base_total: usize = base_by_op.values().sum();
    let tls_total: usize = tls_by_op.values().sum();

    let mut opItemList: std::collections::BTreeSet<&str> = std::collections::BTreeSet::new();
    opItemList.extend(base_by_op.keys().copied());
    opItemList.extend(tls_by_op.keys().copied());

    let saved_total = base_total.saturating_sub(tls_total);
    let saved_pct = if base_total > 0 {
        (saved_total as f64 / base_total as f64) * 100.0
    } else {
        0.0
    };

    let mut outputBuf = String::new();
    outputBuf.push_str("TokenCompressor Comparison Report\n");
    outputBuf.push_str(&"=".repeat(60));
    outputBuf.push('\n');
    outputBuf.push_str(&format!(
        "{:<22}{:>12}{:>14}{:>10}{:>12}\n",
        "operation", "baseline", "token-compressor", "saved", "saved%"
    ));
    outputBuf.push_str(&"-".repeat(68));
    outputBuf.push('\n');

    for op in opItemList {
        let b = *base_by_op.get(op).unwrap_or(&0);
        let t = *tls_by_op.get(op).unwrap_or(&0);
        let saved = b.saturating_sub(t);
        let pctValue = if b > 0 {
            (saved as f64 / b as f64) * 100.0
        } else {
            0.0
        };
        outputBuf.push_str(&format!(
            "{:<22}{:>12}{:>14}{:>10}{:>11.1}%\n",
            op, b, t, saved, pctValue
        ));
    }

    outputBuf.push_str(&"-".repeat(68));
    outputBuf.push('\n');
    outputBuf.push_str(&format!(
        "{:<22}{:>12}{:>14}{:>10}{:>11.1}%\n",
        "TOTAL", base_total, tls_total, saved_total, saved_pct
    ));

    outputBuf
}

/// Format the comparison as machine-readable JSON.
pub fn format_compare_json(baselineVal: &[StatsRecord], token_compressor: &[StatsRecord]) -> String {
    let base_by_op = tokens_by_op(baselineVal, true);
    let tls_by_op = tokens_by_op(token_compressor, false);

    let base_total: usize = base_by_op.values().sum();
    let tls_total: usize = tls_by_op.values().sum();
    let saved_total = base_total.saturating_sub(tls_total);
    let saved_pct = if base_total > 0 {
        (saved_total as f64 / base_total as f64) * 100.0
    } else {
        0.0
    };

    let by_op_json = |map: &BTreeMap<&str, usize>| -> serde_json::Map<String, serde_json::Value> {
        map.iter()
            .map(|(op, &v)| (op.to_string(), serde_json::json!(v)))
            .collect()
    };

    let output = serde_json::json!({
        "schema_version": "1.0",
        "baseline_tokens": base_total,
        "token_compressor_tokens": tls_total,
        "saved_tokens": saved_total,
        "saved_percent": saved_pct,
        "baseline_by_operation": by_op_json(&base_by_op),
        "token_compressor_by_operation": by_op_json(&tls_by_op),
    });

    serde_json::to_string_pretty(&output).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::record::{CompressionMode, OperationType, StatsRecord};
    use chrono::Local;

    fn test_record() -> StatsRecord {
        let mut resItem = StatsRecord::new(
            OperationType::CompressSchema,
            "goose".to_string(),
            1000,
            400,
            500,
            200,
        );
        resItem.id = 1;
        resItem.timestamp = Local::now();
        resItem.before_text = Some("original text".to_string());
        resItem.after_text = Some("compressed".to_string());
        resItem
    }

    #[test]
    fn test_format_summary() {
        let recordEntryList = vec![test_record()];
        let outputBuf = format_summary(&recordEntryList, Some("Test Summary"), None);

        assert!(outputBuf.contains("Test Summary"));
        assert!(outputBuf.contains("Total Records: 1"));
        assert!(outputBuf.contains("Character Savings"));
        assert!(outputBuf.contains("Token Savings"));
    }

    #[test]
    fn test_format_list() {
        let recordEntryList = vec![test_record()];
        let outputBuf = format_list(&recordEntryList, 20);

        assert!(outputBuf.contains("Showing 1 record"));
        assert!(outputBuf.contains("[ID:1]"));
    }

    #[test]
    fn test_format_show_with_compression() {
        let record = test_record();
        let outputBuf = format_show(&record);

        assert!(outputBuf.contains("=== Before ==="));
        assert!(outputBuf.contains("original text"));
        assert!(outputBuf.contains("=== After ==="));
        assert!(outputBuf.contains("compressed"));
    }

    #[test]
    fn test_format_show_no_compression() {
        let mut resItem = StatsRecord::new(
            OperationType::CompressSchema,
            "test".to_string(),
            100,
            25,
            100,
            25,
        );
        resItem.id = 2;
        resItem.timestamp = Local::now();
        resItem.before_text = Some("same text".to_string());
        resItem.after_text = Some("same text".to_string());

        let outputBuf = format_show(&resItem);
        assert!(outputBuf.contains("no compression"));
        assert!(outputBuf.contains("same text"));
        assert!(!outputBuf.contains("=== After ==="));
    }

    #[test]
    fn test_format_show_no_text_stored() {
        let mut resItem = StatsRecord::new(
            OperationType::CompressSchema,
            "test".to_string(),
            100,
            25,
            80,
            20,
        );
        resItem.id = 3;
        resItem.timestamp = Local::now();

        let outputBuf = format_show(&resItem);
        assert!(outputBuf.contains("no text content stored"));
    }

    #[test]
    fn test_format_summary_json_valid() {
        let records = vec![test_record()];
        let outputBuf = format_summary_json(&records, None);
        let parsedValue: serde_json::Value = serde_json::from_str(&outputBuf).unwrap();

        // schema_version
        assert_eq!(parsedValue.get("schema_version").unwrap(), "1.0");

        let total = parsedValue.get("total").unwrap();
        // StatsRecord::new(op, agent, before_chars=1000, before_tokens=400,
        //                  after_chars=500, after_tokens=200)
        assert_eq!(total.get("records").unwrap(), 1);
        assert_eq!(total.get("before_chars").unwrap(), 1000);
        assert_eq!(total.get("after_chars").unwrap(), 500);
        assert_eq!(total.get("before_tokens").unwrap(), 400);
        assert_eq!(total.get("after_tokens").unwrap(), 200);
        // absolute saved values (shiloong review feedback)
        assert_eq!(total.get("chars_saved").unwrap(), 500);
        assert_eq!(total.get("tokens_saved").unwrap(), 200);
        assert!(total.get("chars_saved_percent").unwrap().as_f64().unwrap() > 0.0);
        assert!(total.get("tokens_saved_percent").unwrap().as_f64().unwrap() > 0.0);

        let opItemList = parsedValue.get("by_operation").unwrap().as_object().unwrap();
        assert!(opItemList.contains_key("compress-schema"));
        let opItem = opItemList.get("compress-schema").unwrap();
        assert_eq!(opItem.get("records").unwrap(), 1);
        assert_eq!(opItem.get("chars_saved").unwrap(), 500);
        assert_eq!(opItem.get("tokens_saved").unwrap(), 200);
    }

    #[test]
    fn test_format_summary_json_empty() {
        let records: Vec<StatsRecord> = vec![];
        let outputBuf = format_summary_json(&records, None);
        let parsedValue: serde_json::Value = serde_json::from_str(&outputBuf).unwrap();

        let total = parsedValue.get("total").unwrap();
        assert_eq!(total.get("records").unwrap(), 0);
        assert_eq!(
            total.get("chars_saved_percent").unwrap().as_f64().unwrap(),
            0.0
        );
        assert_eq!(
            total.get("tokens_saved_percent").unwrap().as_f64().unwrap(),
            0.0
        );

        let opItemList = parsedValue.get("by_operation").unwrap().as_object().unwrap();
        assert!(opItemList.is_empty());
    }

    #[test]
    fn test_format_summary_json_field_consistency() {
        let recordEntryList = vec![test_record()];
        let outputBuf = format_summary_json(&recordEntryList, None);
        let parsedValue: serde_json::Value = serde_json::from_str(&outputBuf).unwrap();

        let total_keys: std::collections::BTreeSet<String> = parsedValue
            .get("total")
            .unwrap()
            .as_object()
            .unwrap()
            .keys()
            .cloned()
            .collect();
        let opItemList = parsedValue.get("by_operation").unwrap().as_object().unwrap();
        for (_op, val) in opItemList {
            let op_keys: std::collections::BTreeSet<String> =
                val.as_object().unwrap().keys().cloned().collect();
            assert_eq!(total_keys, op_keys, "field names must be identical");
        }
    }

    #[test]
    fn test_format_summary_json_ordered_operations() {
        let mut r1 = test_record();
        r1.operation = OperationType::CompressResponse;

        let mut r2 = test_record();
        r2.operation = OperationType::RewriteCommand;

        let mut r3 = test_record();
        r3.operation = OperationType::CompressSchema;

        let recordEntryList = vec![r2, r1, r3]; // intentionally unordered
        let outputBuf = format_summary_json(&recordEntryList, None);
        let parsedValue: serde_json::Value = serde_json::from_str(&outputBuf).unwrap();

        let opItemList = parsedValue.get("by_operation").unwrap().as_object().unwrap();
        let keys: Vec<&String> = opItemList.keys().collect();
        // BTreeMap sorts lexicographically
        assert_eq!(
            keys,
            vec!["compress-response", "compress-schema", "rewrite-command"]
        );
    }

    #[test]
    fn test_format_summary_with_session_total() {
        let recordEntryList = vec![test_record()];
        let outputBuf = format_summary(&recordEntryList, Some("Test Summary"), Some(10_000));
        assert!(outputBuf.contains("Overall Savings vs Total Consumption"));
        assert!(outputBuf.contains("10,000 tokens"));
        assert!(outputBuf.contains("Tool Response:"));
        assert!(outputBuf.contains("Compression Rate:"));
        assert!(outputBuf.contains("Actual Savings:"));
        assert!(outputBuf.contains("within tool responses"));
    }

    #[test]
    fn test_format_summary_without_session_total() {
        let recordEntryList = vec![test_record()];
        let outputBuf = format_summary(&recordEntryList, Some("Test Summary"), None);
        assert!(!outputBuf.contains("Overall Savings vs Total Consumption"));
    }

    #[test]
    fn test_format_summary_json_with_session_total() {
        let recordEntryList = vec![test_record()];
        let outputBuf = format_summary_json(&recordEntryList, Some(10_000));
        let parsedValue: serde_json::Value = serde_json::from_str(&outputBuf).unwrap();
        let total = parsedValue.get("total").unwrap();
        assert_eq!(total.get("session_total_tokens").unwrap(), 10_000);
        assert_eq!(total.get("actual_savings_tokens").unwrap(), 200);
        // 200 / 10000 = 2.0%
        let pctValue = total
            .get("actual_savings_percent")
            .unwrap()
            .as_f64()
            .unwrap();
        assert!((pctValue - 2.0).abs() < 0.1);
    }

    #[test]
    fn test_format_summary_json_without_session_total() {
        let recordEntryList = vec![test_record()];
        let outputBuf = format_summary_json(&recordEntryList, None);
        let parsedValue: serde_json::Value = serde_json::from_str(&outputBuf).unwrap();
        let total = parsedValue.get("total").unwrap();
        assert!(total.get("session_total_tokens").is_none());
        assert!(total.get("actual_savings_percent").is_none());
    }

    #[test]
    fn test_format_diff_no_diff_available() {
        let mut resItem = StatsRecord::new(
            OperationType::CompressSchema,
            "test".to_string(),
            100,
            25,
            80,
            20,
        );
        resItem.id = 1;
        resItem.timestamp = Local::now();

        let outputBuf = format_show(&resItem);
        assert!(outputBuf.contains("no text content stored"));
    }

    fn compare_record(
        opItem: OperationType,
        modeValue: CompressionMode,
        before: usize,
        afterText: usize,
    ) -> StatsRecord {
        let mut resItem = StatsRecord::new(opItem, "cli".to_string(), before * 4, before, afterText * 4, afterText)
            .with_mode(modeValue);
        resItem.timestamp = Local::now();
        resItem
    }

    #[test]
    fn test_format_compare_totals_and_delta() {
        // Baseline (dry-run): context reached = before_tokens.
        // TokenCompressor (active): context reached = after_tokens.
        let baselineVal = vec![
            compare_record(
                OperationType::CompressSchema,
                CompressionMode::DryRun,
                400,
                200,
            ),
            compare_record(
                OperationType::CompressResponse,
                CompressionMode::DryRun,
                1000,
                300,
            ),
        ];
        let token_compressor = vec![
            compare_record(
                OperationType::CompressSchema,
                CompressionMode::Active,
                400,
                200,
            ),
            compare_record(
                OperationType::CompressResponse,
                CompressionMode::Active,
                1000,
                300,
            ),
        ];

        let outValue = format_compare(&baselineVal, &token_compressor);
        // baseline total = 400+1000 = 1400; token-compressor total = 200+300 = 500
        assert!(outValue.contains("TOTAL"));
        assert!(outValue.contains(&format!("{:>12}", 1400)));
        assert!(outValue.contains(&format!("{:>14}", 500)));
        assert!(outValue.contains("compress-schema"));
        assert!(outValue.contains("compress-response"));
    }

    #[test]
    fn test_format_compare_json_fields() {
        let baselineVal = vec![compare_record(
            OperationType::CompressSchema,
            CompressionMode::DryRun,
            400,
            200,
        )];
        let token_compressor = vec![compare_record(
            OperationType::CompressSchema,
            CompressionMode::Active,
            400,
            200,
        )];
        let parsedValue: serde_json::Value =
            serde_json::from_str(&format_compare_json(&baselineVal, &token_compressor)).unwrap();
        assert_eq!(parsedValue.get("schema_version").unwrap(), "1.0");
        assert_eq!(parsedValue.get("baseline_tokens").unwrap(), 400);
        assert_eq!(parsedValue.get("token_compressor_tokens").unwrap(), 200);
        assert_eq!(parsedValue.get("saved_tokens").unwrap(), 200);
        assert!(parsedValue.get("saved_percent").unwrap().as_f64().unwrap() > 0.0);
    }

    #[test]
    fn test_format_compare_empty() {
        let outValue = format_compare(&[], &[]);
        assert!(outValue.contains("TOTAL"));
        // no baseline tokens → saved 0%, no panic
        let parsedValue: serde_json::Value =
            serde_json::from_str(&format_compare_json(&[], &[])).unwrap();
        assert_eq!(parsedValue.get("saved_percent").unwrap().as_f64().unwrap(), 0.0);
    }

    #[test]
    fn test_format_summary_with_zero_session_total() {
        let recordEntryList = vec![test_record()];
        let outputBuf = format_summary(&recordEntryList, Some("Test"), Some(0));
        assert!(outputBuf.contains("Overall Savings vs Total Consumption"));
    }

    #[test]
    fn test_format_list_with_more_records_than_limit() {
        let recordEntryList: Vec<StatsRecord> = (0..5)
            .map(|i| {
                let mut resItem = test_record();
                resItem.id = i + 1;
                resItem
            })
            .collect();
        let outputBuf = format_list(&recordEntryList, 3);
        assert!(outputBuf.contains("Showing 3 record"));
        assert!(outputBuf.contains("and 2 more"));
    }

    #[test]
    fn test_format_compare_zero_baseline() {
        let baselineVal = vec![compare_record(
            OperationType::CompressSchema,
            CompressionMode::DryRun,
            0,
            0,
        )];
        let token_compressor = vec![compare_record(
            OperationType::CompressSchema,
            CompressionMode::Active,
            0,
            0,
        )];
        let outValue = format_compare(&baselineVal, &token_compressor);
        assert!(outValue.contains("0.0%"));
    }

    #[test]
    fn test_format_list_empty() {
        let outputBuf = format_list(&[], 10);
        assert!(outputBuf.contains("No records found"));
    }
}
