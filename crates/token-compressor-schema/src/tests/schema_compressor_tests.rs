// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.
// This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

use serde_json::json;

#[test]
fn test_descriptions_removed() {
    let compressor = SchemaCompressor::new();
    let schema = json!({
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

    let result = compressor.compress(&schema);

    assert!(result["function"].get("description").is_none());
    assert!(
        result["function"]["parameters"]["properties"]["param1"]
            .get("description")
            .is_none()
    );
    // name/type survive
    assert_eq!(result["function"]["name"], "test_func");
    assert_eq!(
        result["function"]["parameters"]["properties"]["param1"]["type"],
        "string"
    );
}

#[test]
fn test_protected_fields_preserved() {
    let compressor = SchemaCompressor::new();
    let schema = json!({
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

    let result = compressor.compress(&schema);

    // Verify protected fields are preserved
    assert_eq!(result["function"]["name"], "my_function");
    assert_eq!(result["function"]["parameters"]["type"], "object");
    assert!(result["function"]["parameters"]["required"].is_array());
    assert!(result["function"]["parameters"]["properties"]["field1"]["enum"].is_array());
    assert_eq!(
        result["function"]["parameters"]["properties"]["field1"]["default"],
        "a"
    );
    assert_eq!(
        result["function"]["parameters"]["properties"]["field1"]["const"],
        "fixed_value"
    );
}

#[test]
fn test_title_and_examples_removed() {
    let compressor = SchemaCompressor::new();
    let schema = json!({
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

    let result = compressor.compress(&schema);

    // Titles should be removed
    assert!(result["function"].get("title").is_none());
    assert!(result["function"]["parameters"].get("title").is_none());
    assert!(
        result["function"]["parameters"]["properties"]["field1"]
            .get("title")
            .is_none()
    );

    // Examples should be removed
    assert!(
        result["function"]["parameters"]["properties"]["field1"]
            .get("examples")
            .is_none()
    );
}

#[test]
fn test_empty_schema_no_panic() {
    let compressor = SchemaCompressor::new();

    // Empty object
    let result = compressor.compress(&json!({}));
    assert!(result.is_object());

    // Null
    let result = compressor.compress(&Value::Null);
    assert!(result.is_null());

    // Empty function
    let result = compressor.compress(&json!({"function": {}}));
    assert!(result["function"].is_object());
}

#[test]
fn test_nested_properties_recursive_compression() {
    let compressor = SchemaCompressor::new();
    let schema = json!({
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

    let result = compressor.compress(&schema);

    // Check nested titles are removed
    assert!(
        result["function"]["parameters"]["properties"]["level1"]
            .get("title")
            .is_none()
    );
    assert!(
        result["function"]["parameters"]["properties"]["level1"]
            .get("description")
            .is_none()
    );
    assert!(
        result["function"]["parameters"]["properties"]["level1"]["properties"]["level2"]
            .get("title")
            .is_none()
    );
    assert!(
        result["function"]["parameters"]["properties"]["level1"]["properties"]["level2"]
            ["properties"]["level3"]
            .get("title")
            .is_none()
    );

    // Check nested examples are removed
    assert!(
        result["function"]["parameters"]["properties"]["level1"]["properties"]["level2"]
            .get("examples")
            .is_none()
    );
}

#[test]
fn test_anyof_oneof_allof_compression() {
    let compressor = SchemaCompressor::new();
    let schema = json!({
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

    let result = compressor.compress(&schema);

    // Check anyOf items are compressed
    assert!(
        result["function"]["parameters"]["properties"]["field1"]["anyOf"][0]
            .get("title")
            .is_none()
    );
    assert!(
        result["function"]["parameters"]["properties"]["field1"]["anyOf"][0]
            .get("examples")
            .is_none()
    );

    // Check oneOf items are compressed
    assert!(
        result["function"]["parameters"]["properties"]["field2"]["oneOf"][0]
            .get("title")
            .is_none()
    );

    // Check allOf items are compressed
    assert!(
        result["function"]["parameters"]["properties"]["field3"]["allOf"][0]
            .get("title")
            .is_none()
    );
}

#[test]
fn max_depth_stops_recursion() {
    // Build a 100-level schema and verify with_max_depth bounds the
    // recursive descent — presentation fields below the limit must be left
    // untouched, presentation fields above must be removed.
    let compressor = SchemaCompressor::new().with_max_depth(5);
    let mut schema = json!({
        "type": "string",
        "description": "top level",
    });
    for _ in 0..100 {
        schema = json!({
            "type": "object",
            "description": "nested",
            "properties": {"nested": schema},
        });
    }
    let result = compressor.compress(&schema);
    // Top-level description (depth 0) must be removed.
    assert!(result.get("description").is_none());
    // Walk down 10 levels — well past max_depth — and confirm we still
    // see the original description (recursion stopped early, node kept as-is).
    let mut node = &result;
    for _ in 0..10 {
        node = &node["properties"]["nested"];
    }
    assert_eq!(node["description"], json!("nested"));
}

#[test]
fn builder_with_drop_descriptions_false_preserves() {
    let c = SchemaCompressor::new().with_drop_descriptions(false);
    let schema = json!({
        "function": {
            "name": "test",
            "description": "keep me",
            "parameters": {"type": "object", "properties": {}}
        }
    });
    let result = c.compress(&schema);
    assert_eq!(result["function"]["description"], "keep me");
}

#[test]
fn builder_with_drop_examples_false_preserves() {
    let c = SchemaCompressor::new().with_drop_examples(false);
    let schema = json!({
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
    let result = c.compress(&schema);
    assert!(
        result["function"]["parameters"]["properties"]["p"]
            .get("examples")
            .is_some()
    );
}

#[test]
fn builder_with_drop_titles_false_preserves() {
    let c = SchemaCompressor::new().with_drop_titles(false);
    let schema = json!({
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
    let result = c.compress(&schema);
    assert_eq!(result["function"]["title"], "Keep This");
    assert_eq!(result["function"]["parameters"]["title"], "Params");
}

#[test]
fn compress_direct_schema_no_function_wrapper() {
    let c = SchemaCompressor::new();
    let schema = json!({
        "type": "object",
        "title": "TopLevel",
        "description": "removed",
        "properties": {
            "name": {"type": "string", "title": "FieldTitle"}
        }
    });
    let result = c.compress(&schema);
    assert!(result.get("title").is_none());
    assert!(result.get("description").is_none());
    assert!(result["properties"]["name"].get("title").is_none());
}

#[test]
fn compress_direct_composition_without_type() {
    for keyword in ["anyOf", "oneOf", "allOf"] {
        let schema = json!({
            (keyword): [{"const": "value", "description": "branch docs"}],
            "examples": ["value"]
        });
        assert_eq!(
            SchemaCompressor::new().compress(&schema),
            json!({(keyword): [{"const": "value"}]})
        );
    }
}

#[test]
fn test_compress_parameters_with_nested_schema() {
    let compressor = SchemaCompressor::new();
    let schema = json!({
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
    let result = compressor.compress(&schema);
    let props = &result["function"]["parameters"]["properties"];
    assert!(props["config"].get("title").is_none());
    assert!(props["config"].get("examples").is_none());
    assert!(props["config"]["properties"]["nested"].get("title").is_none());
    assert!(
        props["config"]["properties"]["nested"]
            .get("description")
            .is_none()
    );
}
