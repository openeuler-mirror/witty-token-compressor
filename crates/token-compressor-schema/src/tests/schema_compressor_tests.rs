// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.
// This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

use serde_json::json;

#[test]
fn test_descriptions_removed() {
    let compressorObj = SchemaCompressor::new();
    let schemaObj = json!({
        "function": {
            "name": "test_func",
            "description": "This description is removed entirely — never truncated.",
            "parameters": {
                "type": "object",
                "properties": {
                    "param1": {
                        "type": "string",
                        "description": "Parameter descriptions are removed too."
                    }
                }
            }
        }
    });

    let resultValue = compressorObj.compress(&schemaObj);

    assert!(resultValue["function"].get("description").is_none());
    assert!(
        resultValue["function"]["parameters"]["properties"]["param1"]
            .get("description")
            .is_none()
    );
    // name/type survive
    assert_eq!(resultValue["function"]["name"], "test_func");
    assert_eq!(
        resultValue["function"]["parameters"]["properties"]["param1"]["type"],
        "string"
    );
}

#[test]
fn test_protected_fields_preserved() {
    let compressorObj = SchemaCompressor::new();
    let schemaObj = json!({
        "function": {
            "name": "my_function",
            "parameters": {
                "type": "object",
                "required": ["field1"],
                "properties": {
                    "field1": {
                        "type": "string",
                        "enum": ["a", "b", "c"],
                        "default": "a",
                        "const": "fixed_value"
                    }
                }
            }
        }
    });

    let resultValue = compressorObj.compress(&schemaObj);

    // Verify protected fields are preserved
    assert_eq!(resultValue["function"]["name"], "my_function");
    assert_eq!(resultValue["function"]["parameters"]["type"], "object");
    assert!(resultValue["function"]["parameters"]["required"].is_array());
    assert!(resultValue["function"]["parameters"]["properties"]["field1"]["enum"].is_array());
    assert_eq!(
        resultValue["function"]["parameters"]["properties"]["field1"]["default"],
        "a"
    );
    assert_eq!(
        resultValue["function"]["parameters"]["properties"]["field1"]["const"],
        "fixed_value"
    );
}

#[test]
fn test_title_and_examples_removed() {
    let compressorObj = SchemaCompressor::new();
    let schemaObj = json!({
        "function": {
            "name": "test",
            "title": "Test Function Title",
            "parameters": {
                "type": "object",
                "title": "Parameters Title",
                "properties": {
                    "field1": {
                        "type": "string",
                        "title": "Field Title",
                        "examples": ["example1", "example2"]
                    }
                }
            }
        }
    });

    let resultValue = compressorObj.compress(&schemaObj);

    // Titles should be removed
    assert!(resultValue["function"].get("title").is_none());
    assert!(resultValue["function"]["parameters"].get("title").is_none());
    assert!(
        resultValue["function"]["parameters"]["properties"]["field1"]
            .get("title")
            .is_none()
    );

    // Examples should be removed
    assert!(
        resultValue["function"]["parameters"]["properties"]["field1"]
            .get("examples")
            .is_none()
    );
}

#[test]
fn test_empty_schema_no_panic() {
    let compressorObj = SchemaCompressor::new();

    // Empty object
    let resultValue = compressorObj.compress(&json!({}));
    assert!(resultValue.is_object());

    // Null
    let resultValue = compressorObj.compress(&Value::Null);
    assert!(resultValue.is_null());

    // Empty function
    let resultValue = compressorObj.compress(&json!({"function": {}}));
    assert!(resultValue["function"].is_object());
}

#[test]
fn test_nested_properties_recursive_compression() {
    let compressorObj = SchemaCompressor::new();
    let schemaObj = json!({
        "function": {
            "name": "nested_test",
            "parameters": {
                "type": "object",
                "properties": {
                    "level1": {
                        "type": "object",
                        "title": "Level 1 Title",
                        "description": "Level 1 description removed.",
                        "properties": {
                            "level2": {
                                "type": "object",
                                "title": "Level 2 Title",
                                "examples": ["ex1"],
                                "properties": {
                                    "level3": {
                                        "type": "string",
                                        "title": "Level 3 Title"
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    });

    let resultValue = compressorObj.compress(&schemaObj);

    // Check nested titles are removed
    assert!(
        resultValue["function"]["parameters"]["properties"]["level1"]
            .get("title")
            .is_none()
    );
    assert!(
        resultValue["function"]["parameters"]["properties"]["level1"]
            .get("description")
            .is_none()
    );
    assert!(
        resultValue["function"]["parameters"]["properties"]["level1"]["properties"]["level2"]
            .get("title")
            .is_none()
    );
    assert!(
        resultValue["function"]["parameters"]["properties"]["level1"]["properties"]["level2"]
            ["properties"]["level3"]
            .get("title")
            .is_none()
    );

    // Check nested examples are removed
    assert!(
        resultValue["function"]["parameters"]["properties"]["level1"]["properties"]["level2"]
            .get("examples")
            .is_none()
    );
}

#[test]
fn test_anyof_oneof_allof_compression() {
    let compressorObj = SchemaCompressor::new();
    let schemaObj = json!({
        "function": {
            "name": "combo_test",
            "parameters": {
                "type": "object",
                "properties": {
                    "field1": {
                        "anyOf": [
                            {"type": "string", "title": "String Option", "examples": ["ex"]},
                            {"type": "number", "title": "Number Option"}
                        ]
                    },
                    "field2": {
                        "oneOf": [
                            {"type": "boolean", "title": "Bool Option"}
                        ]
                    },
                    "field3": {
                        "allOf": [
                            {"type": "object", "title": "Obj Option"}
                        ]
                    }
                }
            }
        }
    });

    let resultValue = compressorObj.compress(&schemaObj);

    // Check anyOf items are compressed
    assert!(
        resultValue["function"]["parameters"]["properties"]["field1"]["anyOf"][0]
            .get("title")
            .is_none()
    );
    assert!(
        resultValue["function"]["parameters"]["properties"]["field1"]["anyOf"][0]
            .get("examples")
            .is_none()
    );

    // Check oneOf items are compressed
    assert!(
        resultValue["function"]["parameters"]["properties"]["field2"]["oneOf"][0]
            .get("title")
            .is_none()
    );

    // Check allOf items are compressed
    assert!(
        resultValue["function"]["parameters"]["properties"]["field3"]["allOf"][0]
            .get("title")
            .is_none()
    );
}

#[test]
fn max_depth_stops_recursion() {
    // Build a 100-level schema and verify with_max_depth bounds the
    // recursive descent — presentation fields below the limit must be left
    // untouched, presentation fields above must be removed.
    let compressorObj = SchemaCompressor::new().with_max_depth(5);
    let mut schemaObj = json!({
        "type": "string",
        "description": "top level",
    });
    for _ in 0..100 {
        schemaObj = json!({
            "type": "object",
            "description": "nested",
            "properties": {"nested": schemaObj},
        });
    }
    let resultValue = compressorObj.compress(&schemaObj);
    // Top-level description (depth 0) must be removed.
    assert!(resultValue.get("description").is_none());
    // Walk down 10 levels — well past max_depth — and confirm we still
    // see the original description (recursion stopped early, node kept as-is).
    let mut node = &resultValue;
    for _ in 0..10 {
        node = &node["properties"]["nested"];
    }
    assert_eq!(node["description"], json!("nested"));
}

#[test]
fn builder_with_drop_descriptions_false_preserves() {
    let currItem = SchemaCompressor::new().with_drop_descriptions(false);
    let schemaObj = json!({
        "function": {
            "name": "test",
            "description": "keep me",
            "parameters": {"type": "object", "properties": {}}
        }
    });
    let resultValue = currItem.compress(&schemaObj);
    assert_eq!(resultValue["function"]["description"], "keep me");
}

#[test]
fn builder_with_drop_examples_false_preserves() {
    let currItem = SchemaCompressor::new().with_drop_examples(false);
    let schemaObj = json!({
        "function": {
            "name": "test",
            "parameters": {
                "type": "object",
                "properties": {
                    "p": {"type": "string", "examples": ["a", "b"]}
                }
            }
        }
    });
    let resultValue = currItem.compress(&schemaObj);
    assert!(
        resultValue["function"]["parameters"]["properties"]["p"]
            .get("examples")
            .is_some()
    );
}

#[test]
fn builder_with_drop_titles_false_preserves() {
    let currItem = SchemaCompressor::new().with_drop_titles(false);
    let schemaObj = json!({
        "function": {
            "name": "test",
            "title": "Keep This",
            "parameters": {
                "type": "object",
                "title": "Params",
                "properties": {}
            }
        }
    });
    let resultValue = currItem.compress(&schemaObj);
    assert_eq!(resultValue["function"]["title"], "Keep This");
    assert_eq!(resultValue["function"]["parameters"]["title"], "Params");
}

#[test]
fn compress_direct_schema_no_function_wrapper() {
    let currItem = SchemaCompressor::new();
    let schemaObj = json!({
        "type": "object",
        "title": "TopLevel",
        "description": "removed",
        "properties": {
            "name": {"type": "string", "title": "FieldTitle"}
        }
    });
    let resultValue = currItem.compress(&schemaObj);
    assert!(resultValue.get("title").is_none());
    assert!(resultValue.get("description").is_none());
    assert!(resultValue["properties"]["name"].get("title").is_none());
}

#[test]
fn test_compress_parameters_with_nested_schema() {
    let compressorObj = SchemaCompressor::new();
    let schemaObj = json!({
        "function": {
            "name": "test",
            "parameters": {
                "type": "object",
                "properties": {
                    "config": {
                        "type": "object",
                        "title": "Config Title",
                        "examples": ["ex1"],
                        "properties": {
                            "nested": {
                                "type": "string",
                                "title": "Nested Title",
                                "description": "removed too"
                            }
                        }
                    }
                }
            }
        }
    });
    let resultValue = compressorObj.compress(&schemaObj);
    let props = &resultValue["function"]["parameters"]["properties"];
    assert!(props["config"].get("title").is_none());
    assert!(props["config"].get("examples").is_none());
    assert!(props["config"]["properties"]["nested"].get("title").is_none());
    assert!(
        props["config"]["properties"]["nested"]
            .get("description")
            .is_none()
    );
}
