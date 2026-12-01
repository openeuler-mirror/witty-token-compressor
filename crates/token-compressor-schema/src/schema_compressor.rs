// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.
// This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

use serde_json::Value;

/// SchemaCompressor compresses OpenAI Function Calling schemas by REMOVING
/// (never truncating) redundant presentation fields — descriptions, titles
/// and examples — so only the semantically load-bearing parts remain
/// (name / type / required / enum / structure). Removal is idempotent and
/// lossless with respect to call semantics: a schema compressed this way
/// defines the same function signature.
pub struct SchemaCompressor {
    drop_descriptions: bool,
    drop_examples: bool,
    drop_titles: bool,
    max_depth: usize,
}

impl Default for SchemaCompressor {
    fn default() -> Self {
        Self {
            drop_descriptions: true,
            drop_examples: true,
            drop_titles: true,
            // Bound recursion to keep deeply-nested or pathological schemas
            // (e.g. attacker-crafted ~1000-level JSON) from blowing the stack.
            // Schemas tolerate more depth than runtime responses because
            // OpenAPI/JSON-Schema definitions legitimately stack anyOf /
            // oneOf / allOf branches several layers deep. 32 keeps a wide
            // safety margin below the ~1024-frame default stack while leaving
            // real schemas intact. This is only a traversal guard — nodes
            // beyond this depth keep their original shape, nothing is
            // truncated or replaced.
            max_depth: 32,
        }
    }
}

impl SchemaCompressor {
    /// Create a new SchemaCompressor with default settings
    pub fn new() -> Self {
        Self::default()
    }

    /// Set whether to drop descriptions from schema
    pub fn with_drop_descriptions(mut self, drop: bool) -> Self {
        self.drop_descriptions = drop;
        self
    }

    /// Set whether to drop examples from schema
    pub fn with_drop_examples(mut self, drop: bool) -> Self {
        self.drop_examples = drop;
        self
    }

    /// Set whether to drop titles from schema
    pub fn with_drop_titles(mut self, drop: bool) -> Self {
        self.drop_titles = drop;
        self
    }

    /// Set the maximum recursion depth for nested schemas
    pub fn with_max_depth(mut self, depth: usize) -> Self {
        self.max_depth = depth;
        self
    }

    /// Compress an OpenAI Function Calling schema
    pub fn compress(&self, tool: &Value) -> Value {
        let original_text = serde_json::to_string(tool).unwrap_or_default();

        let mut result = tool.clone();

        // Check if this is a function wrapper or direct schema
        if let Some(function) = result.get_mut("function") {
            self.strip_presentation(function);

            // Compress parameters
            if let Some(params) = function.get_mut("parameters") {
                self.compress_json_schema(params, 1);
            }
        } else {
            // Direct schema (no function wrapper)
            self.strip_presentation(&mut result);

            // Compress parameters if present
            if let Some(params) = result.get_mut("parameters") {
                self.compress_json_schema(params, 1);
            }

            // If this looks like a JSON Schema itself, compress it recursively
            if ["type", "properties", "anyOf", "oneOf", "allOf"]
                .iter()
                .any(|key| result.get(*key).is_some())
            {
                self.compress_json_schema(&mut result, 0);
            }
        }

        // Compare with original to see if anything actually changed
        let compressed_text = serde_json::to_string(&result).unwrap_or_default();
        if original_text == compressed_text {
            return tool.clone(); // Return original if no change
        }

        result
    }

    /// Remove presentation-only fields (description/title) from one node.
    fn strip_presentation(&self, node: &mut Value) {
        let Some(obj) = node.as_object_mut() else {
            return;
        };
        if self.drop_descriptions {
            obj.remove("description");
        }
        if self.drop_titles {
            obj.remove("title");
        }
    }

    /// Recursively compress a JSON Schema
    pub fn compress_json_schema(&self, schema: &mut Value, depth: usize) {
        // Stack-overflow guard for pathological schemas. Beyond max_depth we
        // stop descending — the deepest nodes keep their original shape, which
        // is acceptable since this path is best-effort token reduction.
        // Use `>` (not `>=`) so a node at depth==max_depth is still processed,
        // only its grandchildren (depth+1 > max_depth) are skipped.
        if depth > self.max_depth {
            return;
        }

        let Some(obj) = schema.as_object_mut() else {
            return;
        };

        // Remove description if configured
        if self.drop_descriptions {
            obj.remove("description");
        }

        // Remove title if configured
        if self.drop_titles {
            obj.remove("title");
        }

        // Remove examples if configured
        if self.drop_examples {
            obj.remove("examples");
        }

        // Recursively compress properties (for object types)
        #[allow(clippy::collapsible_if)]
        if let Some(properties) = obj.get_mut("properties") {
            if let Some(props_obj) = properties.as_object_mut() {
                for (_key, prop_schema) in props_obj.iter_mut() {
                    self.compress_json_schema(prop_schema, depth + 1);
                }
            }
        }

        // Recursively compress items (for array types)
        if let Some(items) = obj.get_mut("items") {
            self.compress_json_schema(items, depth + 1);
        }

        // Handle anyOf
        #[allow(clippy::collapsible_if)]
        if let Some(any_of) = obj.get_mut("anyOf") {
            if let Some(arr) = any_of.as_array_mut() {
                for item in arr.iter_mut() {
                    self.compress_json_schema(item, depth + 1);
                }
            }
        }

        // Handle oneOf
        #[allow(clippy::collapsible_if)]
        if let Some(one_of) = obj.get_mut("oneOf") {
            if let Some(arr) = one_of.as_array_mut() {
                for item in arr.iter_mut() {
                    self.compress_json_schema(item, depth + 1);
                }
            }
        }

        // Handle allOf
        #[allow(clippy::collapsible_if)]
        if let Some(all_of) = obj.get_mut("allOf") {
            if let Some(arr) = all_of.as_array_mut() {
                for item in arr.iter_mut() {
                    self.compress_json_schema(item, depth + 1);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    include!("tests/schema_compressor_tests.rs");
}
