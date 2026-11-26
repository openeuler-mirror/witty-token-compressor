// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.
// This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

//! Integration tests for token-compressor-schema crate.
//!
//! Tests cover SchemaCompressor and ResponseCompressor functionality
//! including real-world fixture schemas.

use serde_json::{Value, json};
use token_compressor_schema::{ResponseCompressor, SchemaCompressor};

// ============================================================
// Helper
// ============================================================

fn fixtures_dir() -> String {
    format!("{}/tests/fixtures/schemas", env!("CARGO_MANIFEST_DIR"))
}

fn load_schema(nameValue: &str) -> Value {
    let path = format!("{}/{}", fixtures_dir(), nameValue);
    let content = std::fs::read_to_string(&path)
        .unwrap_or_else(|e| panic!("Failed to load schema {}: {}", path, e));
    serde_json::from_str(&content).unwrap()
}

// ============================================================
// SchemaCompressor – basic functionality
// ============================================================

#[test]
fn test_compress_simple_schema() {
    let compressorObj = SchemaCompressor::new();
    let schemaObj = json!({
        "function": {
            "name": "greet",
            "description": "Say hello",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": { "type": "string" }
                }
            }
        }
    });

    let resultValue = compressorObj.compress(&schemaObj);
    assert!(resultValue.is_object());
    assert_eq!(resultValue["function"]["name"], "greet");
}

#[test]
fn test_compress_nested_properties() {
    let compressorObj = SchemaCompressor::new();
    let schemaObj = json!({
        "function": {
            "name": "nested",
            "parameters": {
                "type": "object",
                "properties": {
                    "address": {
                        "type": "object",
                        "title": "Address",
                        "properties": {
                            "street": {
                                "type": "string",
                                "title": "Street Name"
                            },
                            "city": {
                                "type": "string",
                                "title": "City Name"
                            }
                        }
                    }
                }
            }
        }
    });

    let resultValue = compressorObj.compress(&schemaObj);

    // Nested structure preserved
    assert!(
        resultValue
            .pointer("/function/parameters/properties/address/properties/street")
            .is_some()
    );

    // Titles removed at all levels
    assert!(
        resultValue
            .pointer("/function/parameters/properties/address")
            .unwrap()
            .get("title")
            .is_none()
    );
    assert!(
        resultValue
            .pointer("/function/parameters/properties/address/properties/street")
            .unwrap()
            .get("title")
            .is_none()
    );
}

#[test]
fn test_protected_fields_preserved() {
    let compressorObj = SchemaCompressor::new();
    let schemaObj = json!({
        "function": {
            "name": "calc",
            "parameters": {
                "type": "object",
                "required": ["op"],
                "properties": {
                    "op": {
                        "type": "string",
                        "enum": ["add", "sub"],
                        "default": "add"
                    }
                }
            }
        }
    });

    let resultValue = compressorObj.compress(&schemaObj);

    assert_eq!(resultValue["function"]["name"], "calc");
    assert_eq!(resultValue["function"]["parameters"]["type"], "object");
    assert!(resultValue["function"]["parameters"]["required"].is_array());
    assert!(resultValue["function"]["parameters"]["properties"]["op"]["enum"].is_array());
    assert_eq!(
        resultValue["function"]["parameters"]["properties"]["op"]["default"],
        "add"
    );
}

#[test]
fn test_description_removal() {
    let compressorObj = SchemaCompressor::new();
    let long_desc = "A".repeat(500);
    let schemaObj = json!({
        "function": {
            "name": "test",
            "description": long_desc,
            "parameters": { "type": "object" }
        }
    });

    let resultValue = compressorObj.compress(&schemaObj);
    assert!(
        resultValue["function"].get("description").is_none(),
        "Description should be removed entirely"
    );
}

#[test]
fn test_titles_removed() {
    let compressorObj = SchemaCompressor::new();
    let schemaObj = json!({
        "function": {
            "name": "test",
            "title": "Should Go",
            "parameters": {
                "type": "object",
                "title": "Also Go",
                "properties": {
                    "x": {
                        "type": "string",
                        "title": "Gone Too"
                    }
                }
            }
        }
    });

    let resultValue = compressorObj.compress(&schemaObj);

    assert!(resultValue["function"].get("title").is_none());
    assert!(resultValue["function"]["parameters"].get("title").is_none());
    assert!(
        resultValue["function"]["parameters"]["properties"]["x"]
            .get("title")
            .is_none()
    );
}

#[test]
fn test_examples_removed() {
    let compressorObj = SchemaCompressor::new();
    let schemaObj = json!({
        "function": {
            "name": "test",
            "parameters": {
                "type": "object",
                "properties": {
                    "email": {
                        "type": "string",
                        "examples": ["a@b.com", "c@d.com"]
                    }
                }
            }
        }
    });

    let resultValue = compressorObj.compress(&schemaObj);
    assert!(
        resultValue
            .pointer("/function/parameters/properties/email")
            .unwrap()
            .get("examples")
            .is_none()
    );
}

#[test]
fn test_enum_values_preserved() {
    let compressorObj = SchemaCompressor::new();
    let schemaObj = json!({
        "function": {
            "name": "calculate",
            "parameters": {
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["add", "subtract", "multiply", "divide"]
                    }
                }
            }
        }
    });

    let resultValue = compressorObj.compress(&schemaObj);
    let opItem = resultValue
        .pointer("/function/parameters/properties/operation")
        .unwrap();
    assert!(opItem.get("enum").is_some());
    assert_eq!(opItem["enum"].as_array().unwrap().len(), 4);
}

#[test]
fn test_empty_input_no_panic() {
    let compressorObj = SchemaCompressor::new();

    // Empty object
    let resItem = compressorObj.compress(&json!({}));
    assert!(resItem.is_object());

    // Null
    let resItem = compressorObj.compress(&Value::Null);
    assert!(resItem.is_null());

    // Empty function wrapper
    let resItem = compressorObj.compress(&json!({"function": {}}));
    assert!(resItem["function"].is_object());
}

// ============================================================
// ResponseCompressor – basic functionality
// ============================================================

#[test]
fn test_response_long_strings_preserved() {
    // No truncation: long strings pass through verbatim.
    let compressor = ResponseCompressor::new();
    let responseValue = json!({
        "message": "This is a very long message that is preserved verbatim by the compressor"
    });

    let resultValue = compressor.compress(&responseValue);
    let messageVar = resultValue["message"].as_str().unwrap();
    assert_eq!(
        messageVar,
        "This is a very long message that is preserved verbatim by the compressor"
    );
}

#[test]
fn test_response_null_removal() {
    let compressorObj = ResponseCompressor::new();
    let responseValue = json!({
        "name": "test",
        "value": null,
        "count": 5
    });

    let resultValue = compressorObj.compress(&responseValue);
    let obj = resultValue.as_object().unwrap();
    assert!(obj.contains_key("name"));
    assert!(obj.contains_key("count"));
    assert!(!obj.contains_key("value"));
}

#[test]
fn test_response_drop_empty_values() {
    let compressorObj = ResponseCompressor::new();
    let responseValue = json!({
        "data": "important",
        "empty_str": "",
        "empty_arr": [],
        "null_val": null
    });

    let resultValue = compressorObj.compress(&responseValue);
    let obj = resultValue.as_object().unwrap();
    assert!(obj.contains_key("data"));
    assert!(!obj.contains_key("empty_str"));
    assert!(!obj.contains_key("empty_arr"));
    assert!(!obj.contains_key("null_val"));
}

#[test]
fn test_response_basic_object() {
    let compressorObj = ResponseCompressor::new();
    let responseValue = json!({
        "status": "success",
        "data": {
            "items": [
                {"id": 1, "name": "Item 1"},
                {"id": 2, "name": "Item 2"}
            ],
            "total": 2
        }
    });

    let resultValue = compressorObj.compress(&responseValue);
    assert!(resultValue.is_object());
    assert_eq!(resultValue["status"], "success");
}

// ============================================================
// Fixture-based tests
// ============================================================

#[test]
fn test_fixture_simple_calculator() {
    let schemaObj = load_schema("simple_calculator.json");
    let compressorObj = SchemaCompressor::new();
    let compressedText = compressorObj.compress(&schemaObj);

    assert!(compressedText.is_object());
    assert_eq!(compressedText["function"]["name"], "calculate");

    // Enum preserved
    let opItem = compressedText
        .pointer("/function/parameters/properties/operation")
        .unwrap();
    assert!(opItem.get("enum").is_some());
}

#[test]
fn test_fixture_hubspot_contact() {
    let schemaObj = load_schema("hubspot_contact.json");
    let compressorObj = SchemaCompressor::new();
    let compressed = compressorObj.compress(&schemaObj);

    assert!(compressed.is_object());

    // Structure preserved
    assert!(
        compressed
            .pointer("/function/parameters/properties")
            .is_some()
    );
    assert_eq!(compressed["function"]["name"], "create_or_update_contact");

    // Compression occurred
    let orig_len = serde_json::to_string(&schemaObj).unwrap().len();
    let comp_len = serde_json::to_string(&compressed).unwrap().len();
    assert!(
        comp_len < orig_len,
        "Should compress: original={}, compressed={}",
        orig_len,
        comp_len
    );

    // Enum preserved on lifecyclestage
    if let Some(ls) =
        compressed.pointer("/function/parameters/properties/properties/properties/lifecyclestage")
    {
        assert!(ls.get("enum").is_some(), "Enum should be preserved");
    }
}

#[test]
fn test_fixture_stripe_payment() {
    let schemaObj = load_schema("stripe_payment.json");
    let compressorObj = SchemaCompressor::new();
    let compressed = compressorObj.compress(&schemaObj);

    assert!(compressed.is_object());
    assert_eq!(compressed["function"]["name"], "create_payment_intent");

    let orig_len = serde_json::to_string(&schemaObj).unwrap().len();
    let compLenVal = serde_json::to_string(&compressed).unwrap().len();
    assert!(
        compLenVal < orig_len,
        "Should compress: original={}, compressed={}",
        orig_len,
        compLenVal
    );
}

#[test]
fn test_all_fixtures_produce_valid_json() {
    let compressorObj = SchemaCompressor::new();
    let files = [
        "simple_calculator.json",
        "hubspot_contact.json",
        "stripe_payment.json",
    ];

    for name in files {
        let schemaObj = load_schema(name);
        let compressed = compressorObj.compress(&schemaObj);

        // Must be valid JSON object
        assert!(compressed.is_object(), "{} should compress to object", name);

        // Serialization round-trip must succeed
        let json_str = serde_json::to_string(&compressed).unwrap();
        let reparsed: Value = serde_json::from_str(&json_str).unwrap();
        assert!(reparsed.is_object(), "{} round-trip failed", name);

        // Compression ratio > 0
        let origLenVal = serde_json::to_string(&schemaObj).unwrap().len();
        let comp_len = json_str.len();
        assert!(
            comp_len <= origLenVal,
            "{}: compressed ({}) should be <= original ({})",
            name,
            comp_len,
            origLenVal
        );
    }
}

#[test]
fn test_fixture_compression_ratio_benchmark() {
    let compressorObj = SchemaCompressor::new();
    let files = [
        "simple_calculator.json",
        "hubspot_contact.json",
        "stripe_payment.json",
    ];

    let mut total_orig = 0usize;
    let mut total_comp = 0usize;

    for name in files {
        let schemaObj = load_schema(name);
        let compressedText = compressorObj.compress(&schemaObj);

        let orig = serde_json::to_string(&schemaObj).unwrap().len();
        let comp = serde_json::to_string(&compressedText).unwrap().len();

        let saved = (1.0 - comp as f64 / orig as f64) * 100.0;
        println!(
            "{:<30} {} -> {} bytes ({:.1}% saved)",
            name, orig, comp, saved
        );

        total_orig += orig;
        total_comp += comp;
    }

    let avg_saved = (1.0 - total_comp as f64 / total_orig as f64) * 100.0;
    println!(
        "TOTAL: {} -> {} ({:.1}% saved)",
        total_orig, total_comp, avg_saved
    );

    // At minimum some compression should occur on complex schemas
    assert!(
        avg_saved >= 5.0,
        "Average compression should be >= 5%, got {:.1}%",
        avg_saved
    );
}
