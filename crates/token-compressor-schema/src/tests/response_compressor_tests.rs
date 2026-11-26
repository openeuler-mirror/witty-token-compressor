// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.
// This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

use serde_json::json;

#[test]
fn test_drop_nulls() {
    let compressorObj = ResponseCompressor::new();

    let obj = json!({
        "name": "test",
        "value": null,
        "count": 5
    });

    let resultValue = compressorObj.compress(&obj);
    let objResultVal = resultValue.as_object().unwrap();

    assert!(objResultVal.contains_key("name"));
    assert!(objResultVal.contains_key("count"));
    assert!(!objResultVal.contains_key("value"));
}

#[test]
fn test_drop_nulls_disabled() {
    let compressorObj = ResponseCompressor::new().with_drop_nulls(false);

    let obj = json!({
        "name": "test",
        "value": null
    });

    let resultValue = compressorObj.compress(&obj);
    let objResultVal = resultValue.as_object().unwrap();

    assert!(objResultVal.contains_key("value"));
}

#[test]
fn test_drop_empty_fields() {
    let compressorObj = ResponseCompressor::new();

    let obj = json!({
        "name": "test",
        "empty_string": "",
        "empty_array": [],
        "valid": "data"
    });

    let resultValue = compressorObj.compress(&obj);
    let objResultVal = resultValue.as_object().unwrap();

    assert!(objResultVal.contains_key("name"));
    assert!(objResultVal.contains_key("valid"));
    assert!(!objResultVal.contains_key("empty_string"));
    assert!(!objResultVal.contains_key("empty_array"));
}

#[test]
fn test_empty_object_kept() {
    // Design rule ② enumerates only "" and [] as empty — {} is kept.
    let compressorObj = ResponseCompressor::new();

    let obj = json!({
        "empty_object": {}
    });

    let resultValue = compressorObj.compress(&obj);
    let objResultVal = resultValue.as_object().unwrap();

    assert!(objResultVal.contains_key("empty_object"));
}

#[test]
fn test_drop_empty_fields_disabled() {
    let compressorObj = ResponseCompressor::new().with_drop_empty_fields(false);

    let obj = json!({
        "empty_string": "",
        "empty_array": []
    });

    let resultValue = compressorObj.compress(&obj);
    let objResultVal = resultValue.as_object().unwrap();

    assert!(objResultVal.contains_key("empty_string"));
    assert!(objResultVal.contains_key("empty_array"));
}

#[test]
fn test_nested_object_recursive_compression() {
    let compressorObj = ResponseCompressor::new().with_drop_nulls(true);

    let nested = json!({
        "outer": {
            "inner": {
                "long_text": "This text is preserved verbatim — no truncation",
                "null_field": null,
                "number": 42
            }
        }
    });

    let resultValue = compressorObj.compress(&nested);

    // Strings are never truncated
    let inner_text = resultValue["outer"]["inner"]["long_text"].as_str().unwrap();
    assert_eq!(inner_text, "This text is preserved verbatim — no truncation");

    // Check nested null removal
    assert!(resultValue["outer"]["inner"].get("null_field").is_none());

    // Check number preserved
    assert_eq!(resultValue["outer"]["inner"]["number"], 42);
}

#[test]
fn test_array_drop_nulls_and_empties() {
    let compressorObj = ResponseCompressor::new();

    let arrValue = json!([1, null, "", [], "kept"]);

    let resultValue = compressorObj.compress(&arrValue);
    assert_eq!(resultValue, json!([1, "kept"]));
}

#[test]
fn test_long_string_preserved() {
    // No truncation: arbitrarily long strings pass through unchanged.
    let compressorObj = ResponseCompressor::new();

    let long_string = "x".repeat(50000);
    let resultValue = compressorObj.compress(&json!(long_string));

    assert_eq!(resultValue.as_str().unwrap(), long_string);
}

#[test]
fn test_long_array_preserved() {
    // No truncation: arbitrarily long arrays pass through unchanged.
    let compressorObj = ResponseCompressor::new();

    let arrValue: Vec<i32> = (1..=1000).collect();
    let resultValue = compressorObj.compress(&json!(arrValue));

    assert_eq!(resultValue.as_array().unwrap().len(), 1000);
}

#[test]
fn test_debug_like_fields_preserved() {
    // No field blacklist: named fields are semantic content and are kept.
    let compressorObj = ResponseCompressor::new();

    let obj = json!({
        "data": "important",
        "debug": "kept",
        "stack": "kept",
        "logs": "kept"
    });

    let resultValue = compressorObj.compress(&obj);
    let objResultVal = resultValue.as_object().unwrap();

    assert_eq!(objResultVal.len(), 4);
}

#[test]
fn test_deep_nesting_preserved() {
    // No depth truncation: deeply nested structures pass through unchanged.
    let compressorObj = ResponseCompressor::new();

    let deep = json!({
        "l1": { "l2": { "l3": { "l4": { "l5": { "l6": { "l7": { "l8": { "l9": { "l10": "deep value" } } } } } } } } }
    });

    let resultValue = compressorObj.compress(&deep);
    assert_eq!(
        resultValue["l1"]["l2"]["l3"]["l4"]["l5"]["l6"]["l7"]["l8"]["l9"]["l10"],
        json!("deep value")
    );
}

#[test]
fn test_preserve_primitives() {
    let compressorObj = ResponseCompressor::new();

    assert_eq!(compressorObj.compress(&json!(true)), json!(true));
    assert_eq!(compressorObj.compress(&json!(false)), json!(false));
    assert_eq!(compressorObj.compress(&json!(42)), json!(42));
    assert_eq!(compressorObj.compress(&json!(42.5)), json!(42.5));
    assert_eq!(compressorObj.compress(&json!("short")), json!("short"));
}

#[test]
fn test_no_change_returns_original() {
    let compressorObj = ResponseCompressor::new();

    let obj = json!({"a": 1, "b": "text"});
    let resultValue = compressorObj.compress(&obj);
    assert_eq!(resultValue, obj);
}

#[test]
fn test_compress_null_preserves() {
    let compressorObj = ResponseCompressor::new().with_drop_nulls(false);
    let resultValue = compressorObj.compress(&Value::Null);
    assert!(resultValue.is_null());
}

#[test]
fn test_is_empty_value() {
    let compressorObj = ResponseCompressor::new();
    assert!(compressorObj.is_empty_value(&json!("")));
    assert!(compressorObj.is_empty_value(&json!([])));
    assert!(!compressorObj.is_empty_value(&json!({})));
    assert!(!compressorObj.is_empty_value(&json!("x")));
    assert!(!compressorObj.is_empty_value(&json!(0)));
    assert!(!compressorObj.is_empty_value(&json!(null)));
}
