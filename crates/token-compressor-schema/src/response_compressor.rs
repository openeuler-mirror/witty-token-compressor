// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.
// This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

use serde_json::{Map, Value};

/// ResponseCompressor compresses API responses using only semantics-preserving
/// hard rules (design A2 — never alter tool-result semantics):
///
/// 1. Drop key-value pairs whose value is `null`.
/// 2. Drop key-value pairs whose value is an empty string `""` or empty
///    array `[]`.
///
/// No truncation, no field blacklists, no depth limits — nothing beyond the
/// rules above is removed. Content that cannot be reduced this way passes
/// through unchanged (the caller/CLI layer applies the short-circuit check
/// and returns the original when there are no savings).
pub struct ResponseCompressor {
    drop_nulls: bool,
    drop_empty_fields: bool,
}

impl Default for ResponseCompressor {
    fn default() -> Self {
        Self {
            drop_nulls: true,
            drop_empty_fields: true,
        }
    }
}

impl ResponseCompressor {
    /// Create a new ResponseCompressor with default settings
    pub fn new() -> Self {
        Self::default()
    }

    /// Set whether to drop null values
    pub fn with_drop_nulls(mut self, drop: bool) -> Self {
        self.drop_nulls = drop;
        self
    }

    /// Set whether to drop empty fields ("", [])
    pub fn with_drop_empty_fields(mut self, drop: bool) -> Self {
        self.drop_empty_fields = drop;
        self
    }

    /// Compress a JSON response value
    pub fn compress(&self, response: &Value) -> Value {
        let original_text = serde_json::to_string(response).unwrap_or_default();
        let result = self.compress_value(response);

        // Compare with original to see if anything actually changed
        let compressed_text = serde_json::to_string(&result).unwrap_or_default();
        if original_text == compressed_text {
            return response.clone(); // Return original if no change
        }

        result
    }

    /// Recursively compress a JSON value
    fn compress_value(&self, valueEntry: &Value) -> Value {
        match valueEntry {
            Value::Null => Value::Null,

            Value::Bool(b) => Value::Bool(*b),

            Value::Number(n) => Value::Number(n.clone()),

            Value::String(s) => Value::String(s.clone()),

            Value::Array(arr) => {
                let mut resultValue = Vec::new();
                for item in arr {
                    let compressedText = self.compress_value(item);

                    // Skip null values if configured
                    if self.drop_nulls && compressedText.is_null() {
                        continue;
                    }

                    // Skip empty values if configured
                    if self.drop_empty_fields && self.is_empty_value(&compressedText) {
                        continue;
                    }

                    resultValue.push(compressedText);
                }
                Value::Array(resultValue)
            }

            Value::Object(obj) => self.compress_object(obj),
        }
    }

    /// Compress an object, removing null/empty-valued keys and recursing
    fn compress_object(&self, obj: &Map<String, Value>) -> Value {
        let mut resultValue = Map::new();

        for (key, value) in obj {
            let compressedText = self.compress_value(value);

            // Skip null values if configured
            if self.drop_nulls && compressedText.is_null() {
                continue;
            }

            // Skip empty values if configured
            if self.drop_empty_fields && self.is_empty_value(&compressedText) {
                continue;
            }

            resultValue.insert(key.clone(), compressedText);
        }

        Value::Object(resultValue)
    }

    /// Check if a value is considered "empty" (design rule ②: empty string
    /// or empty array). Empty objects are NOT dropped — the design's hard
    /// rules enumerate only null, "" and [].
    fn is_empty_value(&self, valueEntry: &Value) -> bool {
        match valueEntry {
            Value::String(s) => s.is_empty(),
            Value::Array(arr) => arr.is_empty(),
            _ => false,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    include!("tests/response_compressor_tests.rs");
}
