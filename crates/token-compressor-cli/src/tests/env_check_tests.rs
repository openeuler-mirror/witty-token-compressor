// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.
// This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

use serde_json::json;

use std::sync::Mutex;

static ENV_MUTEX: Mutex<()> = Mutex::new(());

struct EnvGuard {
    _lock: std::sync::MutexGuard<'static, ()>,
    key: &'static str,
    prev: Option<std::ffi::OsString>,
}

impl EnvGuard {
    fn set(key: &'static str, valueEntry: &str) -> Self {
        let lock = ENV_MUTEX.lock().unwrap_or_else(|e| e.into_inner());
        let prev = std::env::var_os(key);
        unsafe { std::env::set_var(key, valueEntry) };
        EnvGuard { _lock: lock, key, prev }
    }

    fn set_spec(path: &str) -> Self {
        Self::set("TOKEN_COMPRESSOR_TOOL_READY_SPEC", path)
    }
}

impl Drop for EnvGuard {
    fn drop(&mut self) {
        unsafe {
            match &self.prev {
                Some(v) => std::env::set_var(self.key, v),
                None => std::env::remove_var(self.key),
            }
        }
    }
}

#[test]
fn normalize_dep_simple_string() {
    let depEntryVal = normalize_dep(&json!("jq"));
    assert_eq!(depEntryVal.binary, "jq");
    assert_eq!(depEntryVal.package, "jq");
    assert_eq!(depEntryVal.manager, "rpm");
    assert!(depEntryVal.version.is_none());
    assert!(depEntryVal.fallback.is_empty());
}

#[test]
fn normalize_dep_version_string() {
    let depEntryVal = normalize_dep(&json!("rtk>=0.35"));
    assert_eq!(depEntryVal.binary, "rtk");
    assert_eq!(depEntryVal.version.as_deref(), Some(">=0.35"));
    assert_eq!(depEntryVal.package, "rtk");
    assert_eq!(depEntryVal.manager, "rpm");
}

#[test]
fn normalize_dep_object() {
    let depEntryVal = normalize_dep(&json!({
        "binary": "curl",
        "package": "curl",
        "manager": "rpm"
    }));
    assert_eq!(depEntryVal.binary, "curl");
    assert_eq!(depEntryVal.package, "curl");
    assert_eq!(depEntryVal.manager, "rpm");
    assert!(depEntryVal.version.is_none());
}

#[test]
fn normalize_dep_object_with_all_fields() {
    let depEntryVal = normalize_dep(&json!({
        "binary": "rtk",
        "version": ">=0.35",
        "package": "rtk",
        "manager": "cargo",
        "pip_name": "rtk-pip",
        "uv_name": "rtk-uv",
        "npm_name": "rtk-npm",
        "use_npx": true,
        "fallback": [
            {"method": "symlink", "binary": "rtk", "source": "/usr/libexec/token-compressor/rtk"}
        ]
    }));
    assert_eq!(depEntryVal.binary, "rtk");
    assert_eq!(depEntryVal.version.as_deref(), Some(">=0.35"));
    assert_eq!(depEntryVal.manager, "cargo");
    assert_eq!(depEntryVal.pip_name.as_deref(), Some("rtk-pip"));
    assert_eq!(depEntryVal.uv_name.as_deref(), Some("rtk-uv"));
    assert_eq!(depEntryVal.npm_name.as_deref(), Some("rtk-npm"));
    assert!(depEntryVal.use_npx);
    assert_eq!(depEntryVal.fallback.len(), 1);
    assert_eq!(depEntryVal.fallback[0].method, "symlink");
    assert_eq!(
        depEntryVal.fallback[0].source.as_deref(),
        Some("/usr/libexec/token-compressor/rtk")
    );
}

#[test]
fn normalize_dep_null_fallback() {
    let depEntryVal = normalize_dep(&json!(null));
    assert_eq!(depEntryVal.binary, "");
    assert_eq!(depEntryVal.package, "");
    assert_eq!(depEntryVal.manager, "rpm");
}

#[test]
fn normalize_deps_mixed_array() {
    let depItemList = normalize_deps(
        &json!(["jq", "rtk>=0.35", {"binary": "curl", "package": "curl", "manager": "rpm"}]),
    );
    assert_eq!(depItemList.len(), 3);
    assert_eq!(depItemList[0].binary, "jq");
    assert_eq!(depItemList[0].manager, "rpm");
    assert_eq!(depItemList[1].binary, "rtk");
    assert_eq!(depItemList[1].version.as_deref(), Some(">=0.35"));
    assert_eq!(depItemList[2].binary, "curl");
    assert_eq!(depItemList[2].manager, "rpm");
}

#[test]
fn normalize_deps_empty() {
    let depItemList = normalize_deps(&json!([]));
    assert!(depItemList.is_empty());
    let depItemList = normalize_deps(&json!(null));
    assert!(depItemList.is_empty());
}

#[test]
fn extract_required_version_ge() {
    assert_eq!(extract_required_version(">=0.35"), "0.35");
}

#[test]
fn extract_required_version_gt() {
    assert_eq!(extract_required_version(">1.0"), "1.0");
}

#[test]
fn extract_required_version_no_operator() {
    assert_eq!(extract_required_version("0.35"), "0.35");
}

#[test]
fn version_ge_equal() {
    assert!(version_ge("0.35", "0.35"));
}

#[test]
fn version_ge_greater() {
    assert!(version_ge("1.2.0", "1.0.0"));
}

#[test]
fn version_ge_less() {
    assert!(!version_ge("0.34", "0.35"));
}

#[test]
fn version_ge_short_version() {
    assert!(version_ge("2.0", "1.9.9"));
}

#[test]
fn version_ge_patch_comparison() {
    assert!(version_ge("1.0.1", "1.0.0"));
    assert!(!version_ge("1.0.0", "1.0.1"));
}

#[test]
fn build_json_result_ready() {
    let resultValue = build_json_result("Shell", &ReadyStatus::Ready, &[], &[]);
    assert_eq!(resultValue["tool"], "Shell");
    assert_eq!(resultValue["status"], "READY");
    assert!(resultValue.get("fixed").is_none());
    assert!(resultValue.get("missing").is_none());
    assert!(resultValue.get("diagnostic").is_none());
}

#[test]
fn build_json_result_not_ready() {
    let resultValue = build_json_result(
        "Shell",
        &ReadyStatus::NotReady,
        &[],
        &["fakebin99".to_string()],
    );
    assert_eq!(resultValue["tool"], "Shell");
    assert_eq!(resultValue["status"], "NOT_READY");
    assert_eq!(resultValue["missing"][0], "fakebin99");
    let diag = resultValue["diagnostic"].as_str().unwrap();
    assert!(diag.contains("Skip retry"));
    assert!(diag.contains("required dependency missing"));
}

#[test]
fn build_json_result_unknown() {
    let resultValue = build_json_result("UnknownTool", &ReadyStatus::Unknown, &[], &[]);
    assert_eq!(resultValue["tool"], "UnknownTool");
    assert_eq!(resultValue["status"], "UNKNOWN");
    assert!(resultValue.get("fixed").is_none());
    assert!(resultValue.get("missing").is_none());
    assert!(resultValue.get("diagnostic").is_none());
}

#[test]
fn build_json_result_with_fixed() {
    let resultValue = build_json_result("Shell", &ReadyStatus::Ready, &["jq".to_string()], &[]);
    assert_eq!(resultValue["fixed"][0], "jq");
}

#[test]
fn format_status_all() {
    assert_eq!(format_status(&ReadyStatus::Ready), "READY");
    assert_eq!(format_status(&ReadyStatus::Partial), "PARTIAL");
    assert_eq!(format_status(&ReadyStatus::NotReady), "NOT_READY");
    assert_eq!(format_status(&ReadyStatus::Unknown), "UNKNOWN");
}

#[test]
fn format_dep_status_all() {
    assert_eq!(format_dep_status(&DepStatus::Available), "✓");
    assert_eq!(format_dep_status(&DepStatus::Missing), "missing");
    let lowValue = format_dep_status(&DepStatus::VersionLow {
        installed: "0.34".to_string(),
        required: "0.35".to_string(),
    });
    assert!(lowValue.contains("0.34"));
    assert!(lowValue.contains("0.35"));
}

#[test]
fn expand_path_home() {
    let homeDirVal = std::env::var("HOME").unwrap_or_else(|_| "/tmp".to_string());
    let expandedText = expand_path("~/.token-compressor/config.toml");
    assert_eq!(expandedText, format!("{}/.token-compressor/config.toml", homeDirVal));
}

#[test]
fn expand_path_absolute() {
    let expandedText = expand_path("/etc/config.json");
    assert_eq!(expandedText, "/etc/config.json");
}

#[test]
fn version_ge_prefixed_v() {
    assert!(version_ge("v22.1.0", "16.0.0"));
    assert!(version_ge("V22.1.0", "16.0.0"));
}

#[test]
fn version_ge_build_suffix() {
    assert!(version_ge("1.2.3-rc1", "1.2.0"));
    assert!(version_ge("1.2.3+build", "1.2.3"));
}

#[test]
fn version_ge_short_segments() {
    assert!(version_ge("22.1", "16.0"));
    assert!(!version_ge("1.0", "2.0"));
}

#[test]
fn load_spec_skips_meta_keys() {
    let tmp_dir = std::env::temp_dir();
    let specPathVal = tmp_dir.join("test-tool-ready-spec.json");
    let spec_content = json!({
        "_meta": {"version": "2.0"},
        "_comment": "this should be skipped",
        "Shell": {
            "required": ["jq"],
            "recommended": [],
            "config_files": [],
            "permissions": [],
            "network": []
        }
    });
    std::fs::write(&specPathVal, serde_json::to_string(&spec_content).unwrap()).unwrap();

    let specItemList = load_spec(&specPathVal).unwrap();
    assert!(!specItemList.contains_key("_meta"));
    assert!(!specItemList.contains_key("_comment"));
    assert!(specItemList.contains_key("Shell"));
    let shell_spec = specItemList.get("Shell").unwrap();
    assert_eq!(shell_spec.required.len(), 1);
    assert_eq!(shell_spec.required[0].binary, "jq");

    std::fs::remove_file(&specPathVal).ok();
}

#[test]
fn load_spec_mixed_formats() {
    let tmp_dir = std::env::temp_dir();
    let specPathVal = tmp_dir.join("test-mixed-spec.json");
    let spec_content = json!({
        "Shell": {
            "required": ["jq", "rtk>=0.35", {"binary": "curl", "package": "curl", "manager": "rpm"}],
            "recommended": [],
            "config_files": [],
            "permissions": [],
            "network": []
        }
    });
    std::fs::write(&specPathVal, serde_json::to_string(&spec_content).unwrap()).unwrap();

    let specItemList = load_spec(&specPathVal).unwrap();
    let shell_spec = specItemList.get("Shell").unwrap();
    assert_eq!(shell_spec.required.len(), 3);
    assert_eq!(shell_spec.required[0].binary, "jq");
    assert_eq!(shell_spec.required[0].manager, "rpm");
    assert_eq!(shell_spec.required[1].binary, "rtk");
    assert_eq!(shell_spec.required[1].version.as_deref(), Some(">=0.35"));
    assert_eq!(shell_spec.required[2].binary, "curl");
    assert_eq!(shell_spec.required[2].manager, "rpm");

    std::fs::remove_file(&specPathVal).ok();
}

#[cfg(unix)]
fn make_test_dir(labelValue: &str) -> std::path::PathBuf {
    use std::time::{SystemTime, UNIX_EPOCH};
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let ptrItem = std::env::temp_dir().join(format!(
        "token-compressor-is-trusted-{}-{}-{}",
        std::process::id(),
        nanos,
        labelValue
    ));
    let _ = std::fs::remove_dir_all(&ptrItem);
    std::fs::create_dir_all(&ptrItem).unwrap();
    ptrItem
}

#[cfg(unix)]
fn chmod_file(path: &std::path::Path, modeValue: u32) {
    use std::os::unix::fs::PermissionsExt;
    let mut perm = std::fs::metadata(path).unwrap().permissions();
    perm.set_mode(modeValue);
    std::fs::set_permissions(path, perm).unwrap();
}

#[cfg(unix)]
#[test]
fn is_trusted_path_system_prefixes_unconditional() {
    // The system-path branch returns early without touching the
    // filesystem, so non-existent paths still report trusted.
    use std::path::Path;
    assert!(is_trusted_path(Path::new("/usr/share/token-compressor/x")));
    assert!(is_trusted_path(Path::new("/usr/libexec/token-compressor/x")));
    assert!(is_trusted_path(Path::new("/usr/lib/token-compressor/x")));
    assert!(is_trusted_path(Path::new("/usr/local/share/token-compressor/x")));
}

#[cfg(unix)]
#[test]
fn is_trusted_path_rejects_world_writable_parent() {
    use std::os::unix::fs::MetadataExt;
    let tempVar = make_test_dir("ww-parent");
    if std::fs::metadata(&tempVar).unwrap().uid() != current_uid() {
        // /tmp on hardened multi-user systems may strip our ownership;
        // the world-writable check is moot in that case.
        std::fs::remove_dir_all(&tempVar).ok();
        return;
    }
    chmod_file(&tempVar, 0o777);
    let fnItem = tempVar.join("binary");
    std::fs::write(&fnItem, b"#!/bin/sh\n").unwrap();
    chmod_file(&fnItem, 0o755);
    assert!(
        !is_trusted_path(&fnItem),
        "world-writable parent dir must be rejected"
    );
    chmod_file(&tempVar, 0o755);
    std::fs::remove_dir_all(&tempVar).ok();
}

#[cfg(unix)]
#[test]
fn is_trusted_path_rejects_world_writable_file() {
    use std::os::unix::fs::MetadataExt;
    let tempVar = make_test_dir("ww-file");
    if std::fs::metadata(&tempVar).unwrap().uid() != current_uid() {
        std::fs::remove_dir_all(&tempVar).ok();
        return;
    }
    chmod_file(&tempVar, 0o755);
    let fnItem = tempVar.join("binary");
    std::fs::write(&fnItem, b"#!/bin/sh\n").unwrap();
    chmod_file(&fnItem, 0o777);
    assert!(
        !is_trusted_path(&fnItem),
        "world-writable file mode must be rejected"
    );
    std::fs::remove_dir_all(&tempVar).ok();
}

#[cfg(unix)]
#[test]
fn is_trusted_path_accepts_owned_safe_file() {
    use std::os::unix::fs::MetadataExt;
    let tempVar = make_test_dir("ok");
    if std::fs::metadata(&tempVar).unwrap().uid() != current_uid() {
        std::fs::remove_dir_all(&tempVar).ok();
        return;
    }
    chmod_file(&tempVar, 0o755);
    let fnItem = tempVar.join("binary");
    std::fs::write(&fnItem, b"#!/bin/sh\n").unwrap();
    chmod_file(&fnItem, 0o755);
    assert!(
        is_trusted_path(&fnItem),
        "uid-owned non-writable file must be accepted"
    );
    std::fs::remove_dir_all(&tempVar).ok();
}

#[cfg(unix)]
#[test]
fn is_trusted_path_rejects_nonexistent_file() {
    let nonexistent = std::env::temp_dir().join(format!(
        "token-compressor-nonexistent-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    assert!(
        !is_trusted_path(&nonexistent),
        "non-existent file must be rejected"
    );
}

#[test]
fn expand_path_rejects_parent_dir_traversal() {
    // ParentDir components in ~/... paths are rejected at the syntax
    // layer so a misconfigured config_files entry like "~/../etc/passwd"
    // cannot escape the home directory after expansion.
    let escaped = expand_path("~/../etc/passwd");
    assert_eq!(
        escaped, "~/../etc/passwd",
        "ParentDir-bearing tilde path must be returned unchanged"
    );
    let escaped2 = expand_path("~/sub/../../../etc/passwd");
    assert_eq!(
        escaped2, "~/sub/../../../etc/passwd",
        "Deep ParentDir traversal must be returned unchanged"
    );
}

#[test]
fn generate_checklist_unknown_status() {
    let resultItemList = [ToolReadyResult {
        tool_name: "UnknownTool".to_string(),
        status: ReadyStatus::Unknown,
        required_results: vec![(
            DepEntry {
                binary: "fake".to_string(),
                version: None,
                package: "fake".to_string(),
                apt_package: None,
                apk_package: None,
                manager: "rpm".to_string(),
                pip_name: None,
                uv_name: None,
                npm_name: None,
                use_npx: false,
                fallback: vec![],
            },
            DepStatus::Missing,
        )],
        recommended_results: vec![],
        config_results: vec![],
        permission_results: vec![],
        network_results: vec![],
    }];
    let checklistVal = generate_checklist(&resultItemList);
    assert!(checklistVal.contains("UNKNOWN"));
    assert!(checklistVal.contains("unknown"));
}

fn make_dep(name: &str) -> DepEntry {
    DepEntry {
        binary: name.to_string(),
        version: None,
        package: name.to_string(),
        apt_package: None,
        apk_package: None,
        manager: "rpm".to_string(),
        pip_name: None,
        uv_name: None,
        npm_name: None,
        use_npx: false,
        fallback: vec![],
    }
}

#[test]
fn check_config_file_existing() {
    let dirPath = std::env::temp_dir();
    let fnItem = dirPath.join(format!("token-compressor-cfg-test-{}", std::process::id()));
    std::fs::write(&fnItem, "{}").unwrap();
    assert!(check_config_file(fnItem.to_str().unwrap()));
    std::fs::remove_file(&fnItem).ok();
}

#[test]
fn check_config_file_nonexistent() {
    assert!(!check_config_file("/nonexistent/path/config.json"));
}

#[test]
fn check_config_file_tilde_expansion() {
    let resultValue = check_config_file("~/.nonexistent-token-compressor-test-file");
    assert!(!resultValue);
}

#[test]
fn check_permission_file_read() {
    assert!(check_permission("file_read"));
}

#[test]
fn check_permission_file_write() {
    // Exercise the file_write path; result depends on filesystem permissions
    let _ = check_permission("file_write");
}

#[test]
fn check_permission_exec_shell() {
    assert!(check_permission("exec_shell"));
}

#[test]
fn check_permission_unknown_defaults_true() {
    assert!(check_permission("some_unknown_permission"));
}

#[test]
fn check_network_unknown_defaults_true() {
    assert!(check_network("some_unknown_check"));
}

#[test]
fn resolve_manager_rpm_delegates() {
    let mgr = resolve_manager("rpm");
    // On this system it should resolve to dnf, yum, apt, apk, or fallback rpm
    assert!(!mgr.is_empty());
}

#[test]
fn resolve_manager_passthrough() {
    assert_eq!(resolve_manager("cargo"), "cargo");
    assert_eq!(resolve_manager("pip"), "pip");
    assert_eq!(resolve_manager("npm"), "npm");
}

#[test]
fn resolve_package_non_rpm_returns_package() {
    let depEntryVal = DepEntry {
        binary: "tool".to_string(),
        version: None,
        package: "tool-pkg".to_string(),
        apt_package: Some("tool-apt".to_string()),
        apk_package: Some("tool-apk".to_string()),
        manager: "cargo".to_string(),
        pip_name: None,
        uv_name: None,
        npm_name: None,
        use_npx: false,
        fallback: vec![],
    };
    assert_eq!(resolve_package(&depEntryVal), "tool-pkg");
}

#[test]
fn resolve_package_rpm_uses_detected_manager() {
    let depEntryVal = DepEntry {
        binary: "tool".to_string(),
        version: None,
        package: "tool-rpm".to_string(),
        apt_package: Some("tool-apt".to_string()),
        apk_package: Some("tool-apk".to_string()),
        manager: "rpm".to_string(),
        pip_name: None,
        uv_name: None,
        npm_name: None,
        use_npx: false,
        fallback: vec![],
    };
    let pkg = resolve_package(&depEntryVal);
    // Package depends on detected manager; shouldn't be empty
    assert!(!pkg.is_empty());
}

#[test]
fn normalize_dep_object_with_apt_apk_packages() {
    let depEntryVal = normalize_dep(&json!({
        "binary": "curl",
        "package": "curl",
        "apt_package": "curl-deb",
        "apk_package": "curl-alpine",
        "manager": "rpm"
    }));
    assert_eq!(depEntryVal.apt_package.as_deref(), Some("curl-deb"));
    assert_eq!(depEntryVal.apk_package.as_deref(), Some("curl-alpine"));
}

#[test]
fn check_tool_all_ready() {
    let specEntry = ToolDepSpec {
        aliases: vec![],
        required: vec![make_dep("sh")], // sh is always available
        recommended: vec![],
        config_files: vec![],
        permissions: vec!["file_read".to_string()],
        network: vec![],
    };
    let resultValue = check_tool("TestTool", &specEntry);
    assert_eq!(resultValue.status, ReadyStatus::Ready);
    assert_eq!(resultValue.tool_name, "TestTool");
}

#[test]
fn check_tool_not_ready_missing_required() {
    let specEntry = ToolDepSpec {
        aliases: vec![],
        required: vec![make_dep("nonexistent_binary_xyz_99")],
        recommended: vec![],
        config_files: vec![],
        permissions: vec![],
        network: vec![],
    };
    let resultValue = check_tool("MissingTool", &specEntry);
    assert_eq!(resultValue.status, ReadyStatus::NotReady);
}

#[test]
fn check_tool_partial_missing_recommended() {
    let specEntry = ToolDepSpec {
        aliases: vec![],
        required: vec![make_dep("sh")],
        recommended: vec![make_dep("nonexistent_binary_xyz_99")],
        config_files: vec![],
        permissions: vec![],
        network: vec![],
    };
    let resultValue = check_tool("PartialTool", &specEntry);
    assert_eq!(resultValue.status, ReadyStatus::Partial);
}

#[test]
fn check_tool_partial_missing_config() {
    let specEntry = ToolDepSpec {
        aliases: vec![],
        required: vec![make_dep("sh")],
        recommended: vec![],
        config_files: vec!["/nonexistent/config.json".to_string()],
        permissions: vec![],
        network: vec![],
    };
    let resultValue = check_tool("ConfigMissing", &specEntry);
    assert_eq!(resultValue.status, ReadyStatus::Partial);
}

#[test]
fn generate_checklist_ready_partial_not_ready() {
    let resultItemList = vec![
        ToolReadyResult {
            tool_name: "ReadyTool".to_string(),
            status: ReadyStatus::Ready,
            required_results: vec![(make_dep("sh"), DepStatus::Available)],
            recommended_results: vec![],
            config_results: vec![],
            permission_results: vec![("file_read".to_string(), true)],
            network_results: vec![],
        },
        ToolReadyResult {
            tool_name: "PartialTool".to_string(),
            status: ReadyStatus::Partial,
            required_results: vec![],
            recommended_results: vec![(make_dep("optional"), DepStatus::Missing)],
            config_results: vec![("~/.config".to_string(), false)],
            permission_results: vec![],
            network_results: vec![("https_outbound".to_string(), false)],
        },
        ToolReadyResult {
            tool_name: "BrokenTool".to_string(),
            status: ReadyStatus::NotReady,
            required_results: vec![(make_dep("missing"), DepStatus::Missing)],
            recommended_results: vec![],
            config_results: vec![],
            permission_results: vec![("exec_shell".to_string(), false)],
            network_results: vec![],
        },
    ];
    let checklistVal = generate_checklist(&resultItemList);
    assert!(checklistVal.contains("1 ready"));
    assert!(checklistVal.contains("1 partial"));
    assert!(checklistVal.contains("1 not ready"));
    assert!(checklistVal.contains("total: 3"));
    assert!(checklistVal.contains("READY"));
    assert!(checklistVal.contains("PARTIAL"));
    assert!(checklistVal.contains("NOT_READY"));
    assert!(checklistVal.contains("INSTALLED"));
    assert!(checklistVal.contains("MISSING"));
    assert!(checklistVal.contains("GRANTED") || checklistVal.contains("DENIED"));
}

#[test]
fn format_dep_status_label_all() {
    assert_eq!(format_dep_status_label(&DepStatus::Available), "INSTALLED");
    assert_eq!(format_dep_status_label(&DepStatus::Missing), "MISSING");
    let lowValue = format_dep_status_label(&DepStatus::VersionLow {
        installed: "1.0".to_string(),
        required: "2.0".to_string(),
    });
    assert!(lowValue.contains("OUTDATED"));
    assert!(lowValue.contains("1.0"));
    assert!(lowValue.contains("2.0"));
}

#[test]
fn check_dep_available_binary() {
    let depEntryVal = make_dep("sh");
    assert_eq!(check_dep(&depEntryVal), DepStatus::Available);
}

#[test]
fn check_dep_missing_binary() {
    let depEntryVal = make_dep("nonexistent_binary_xyz_99");
    assert_eq!(check_dep(&depEntryVal), DepStatus::Missing);
}

#[test]
fn find_spec_path_error_when_none_exists() {
    // Override env to a nonexistent path and clear defaults
    let _guard = EnvGuard::set_spec("/nonexistent/spec.json");
    let resultValue = find_spec_path();
    // Result depends on whether any default path exists on the system;
    // the test exercises the code path without asserting a fixed outcome.
    let _ = resultValue;
}

#[test]
fn detect_system_manager_env_override() {
    let _guard = EnvGuard::set("TOKEN_COMPRESSOR_PACKAGE_MANAGER", "test-mgr");
    let mgr = detect_system_manager();
    assert_eq!(mgr, "test-mgr");
}

#[test]
fn load_spec_error_on_nonexistent_file() {
    let resultValue = load_spec(&std::path::PathBuf::from("/nonexistent/spec.json"));
    assert!(resultValue.is_err());
    assert!(resultValue.unwrap_err().contains("Failed to read"));
}

#[test]
fn load_spec_error_on_invalid_json() {
    let tempVar =
        std::env::temp_dir().join(format!("token-compressor-bad-spec-{}.json", std::process::id()));
    std::fs::write(&tempVar, "not json").unwrap();
    let resultValue = load_spec(&tempVar);
    assert!(resultValue.is_err());
    assert!(resultValue.unwrap_err().contains("Failed to parse"));
    std::fs::remove_file(&tempVar).ok();
}

#[test]
fn load_spec_with_aliases() {
    let tempVar =
        std::env::temp_dir().join(format!("token-compressor-alias-spec-{}.json", std::process::id()));
    let spec = json!({
        "Shell": {
            "aliases": ["shell", "sh"],
            "required": ["bash"],
            "recommended": [],
            "config_files": [],
            "permissions": ["exec_shell"],
            "network": []
        }
    });
    std::fs::write(&tempVar, serde_json::to_string(&spec).unwrap()).unwrap();
    let specItemList = load_spec(&tempVar).unwrap();
    let shell = specItemList.get("Shell").unwrap();
    assert_eq!(shell.aliases, vec!["shell", "sh"]);
    assert_eq!(shell.permissions, vec!["exec_shell"]);
    std::fs::remove_file(&tempVar).ok();
}

#[test]
fn build_json_result_partial() {
    let resultValue = build_json_result(
        "Shell",
        &ReadyStatus::Partial,
        &["jq".to_string()],
        &["curl".to_string()],
    );
    assert_eq!(resultValue["status"], "PARTIAL");
    assert_eq!(resultValue["fixed"][0], "jq");
    assert_eq!(resultValue["missing"][0], "curl");
    assert!(resultValue.get("diagnostic").is_none());
}

#[test]
fn expand_path_tilde_only() {
    let expandedText = expand_path("~");
    let homeDirVal = crate::get_home_dir();
    assert_eq!(expandedText, homeDirVal);
}

#[test]
fn check_dep_with_version_available() {
    let depEntryVal = DepEntry {
        binary: "sh".to_string(),
        version: Some(">=0.0.1".to_string()),
        package: "sh".to_string(),
        apt_package: None,
        apk_package: None,
        manager: "rpm".to_string(),
        pip_name: None,
        uv_name: None,
        npm_name: None,
        use_npx: false,
        fallback: vec![],
    };
    let statusValue = check_dep(&depEntryVal);
    // sh is always available; version check may or may not match
    assert!(matches!(
        statusValue,
        DepStatus::Available | DepStatus::VersionLow { .. }
    ));
}

#[test]
fn format_dep_status_available() {
    assert_eq!(format_dep_status(&DepStatus::Available), "✓");
}

#[test]
fn format_dep_status_missing() {
    assert_eq!(format_dep_status(&DepStatus::Missing), "missing");
}

#[test]
fn format_dep_status_version_low() {
    let statusValue = DepStatus::VersionLow {
        installed: "1.0".to_string(),
        required: "2.0".to_string(),
    };
    let textItem = format_dep_status(&statusValue);
    assert!(textItem.contains("version low"));
    assert!(textItem.contains("1.0"));
    assert!(textItem.contains("2.0"));
}

#[test]
fn format_status_all_variants() {
    assert_eq!(format_status(&ReadyStatus::Ready), "READY");
    assert_eq!(format_status(&ReadyStatus::Partial), "PARTIAL");
    assert_eq!(format_status(&ReadyStatus::NotReady), "NOT_READY");
    assert_eq!(format_status(&ReadyStatus::Unknown), "UNKNOWN");
}

#[test]
#[ignore]
fn check_network_https_outbound() {
    // Just exercise the path — may or may not succeed depending on network
    let _ = check_network("https_outbound");
}

#[test]
fn normalize_deps_mixed() {
    let array = json!([
        "curl",
        {"binary": "jq", "package": "jq", "manager": "rpm"}
    ]);
    let depItemList = normalize_deps(&array);
    assert_eq!(depItemList.len(), 2);
    assert_eq!(depItemList[0].binary, "curl");
    assert_eq!(depItemList[1].binary, "jq");
}

#[test]
fn normalize_deps_from_value_array() {
    let empty = normalize_deps(&json!([]));
    assert!(empty.is_empty());
}

#[test]
fn check_tool_with_network() {
    let specEntry = ToolDepSpec {
        aliases: vec![],
        required: vec![make_dep("sh")],
        recommended: vec![],
        config_files: vec![],
        permissions: vec![],
        network: vec!["some_network_check".to_string()],
    };
    let resultValue = check_tool("NetTool", &specEntry);
    // Network check defaults to true for unknown checks
    assert_eq!(resultValue.tool_name, "NetTool");
    assert!(!resultValue.network_results.is_empty());
}

#[test]
fn check_tool_with_permissions() {
    let specEntry = ToolDepSpec {
        aliases: vec![],
        required: vec![make_dep("sh")],
        recommended: vec![],
        config_files: vec![],
        permissions: vec!["file_read".to_string(), "file_write".to_string()],
        network: vec![],
    };
    let resultValue = check_tool("PermTool", &specEntry);
    assert_eq!(resultValue.permission_results.len(), 2);
}

#[test]
fn generate_checklist_with_network_results() {
    let resultItemList = vec![ToolReadyResult {
        tool_name: "NetTool".to_string(),
        status: ReadyStatus::Ready,
        required_results: vec![],
        recommended_results: vec![],
        config_results: vec![],
        permission_results: vec![],
        network_results: vec![("https_outbound".to_string(), true)],
    }];
    let checklistVal = generate_checklist(&resultItemList);
    assert!(checklistVal.contains("NetTool"));
    assert!(checklistVal.contains("1 ready"));
}

#[test]
fn expand_path_no_tilde() {
    assert_eq!(expand_path("/usr/bin/test"), "/usr/bin/test");
}

#[test]
fn expand_path_tilde_subdir() {
    let homeDirVal = crate::get_home_dir();
    if homeDirVal.is_empty() {
        return;
    }
    let expandedText = expand_path("~/.config");
    assert_eq!(expandedText, format!("{}/.config", homeDirVal));
}

#[test]
fn check_config_file_expanded_tilde() {
    let homeDirVal = crate::get_home_dir();
    if homeDirVal.is_empty() {
        return;
    }
    // A file that almost certainly doesn't exist
    let resultValue = check_config_file("~/.token-compressor-nonexistent-cfg-xyz");
    assert!(!resultValue);
}

fn write_test_spec(dir: &std::path::Path) -> std::path::PathBuf {
    let spec_path = dir.join("test-spec.json");
    let spec = serde_json::json!({
        "TestTool": {
            "required": ["ls"],
            "recommended": ["cat"],
            "config_files": [],
            "permissions": [],
            "network": [],
            "aliases": ["test-tool", "tt"]
        },
        "MissingTool": {
            "required": ["nonexistent_binary_xyz_99"],
            "recommended": [],
            "config_files": ["~/.nonexistent_config_xyz"],
            "permissions": ["nonexistent_perm_xyz"],
            "network": []
        }
    });
    std::fs::write(&spec_path, serde_json::to_string(&spec).unwrap()).unwrap();
    spec_path
}

fn write_versioned_spec(dir: &std::path::Path) -> std::path::PathBuf {
    let spec_path = dir.join("versioned-spec.json");
    let spec = serde_json::json!({
        "VersionedTool": {
            "required": [
                {"binary": "bash", "version": ">=1.0", "package": "bash", "manager": "rpm"}
            ],
            "recommended": [
                {"binary": "cat", "version": ">=0.1", "package": "coreutils", "manager": "rpm"}
            ],
            "config_files": ["~/.bashrc"],
            "permissions": [],
            "network": []
        },
        "_comment": "This is a comment key that should be skipped"
    });
    std::fs::write(&spec_path, serde_json::to_string(&spec).unwrap()).unwrap();
    spec_path
}

#[test]
fn check_tool_all_available() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let specItemList = load_spec(&specPathVal).unwrap();
    let resultValue = check_tool("TestTool", specItemList.get("TestTool").unwrap());
    assert_eq!(resultValue.status, ReadyStatus::Ready);
}

#[test]
fn check_tool_with_missing_dep() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let specItemList = load_spec(&specPathVal).unwrap();
    let resultValue = check_tool("MissingTool", specItemList.get("MissingTool").unwrap());
    assert_eq!(resultValue.status, ReadyStatus::NotReady);
    assert!(!resultValue.required_results.is_empty());
}

#[test]
fn check_tool_versioned_available() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_versioned_spec(dirPath.path());
    let specItemList = load_spec(&specPathVal).unwrap();
    let resultValue = check_tool("VersionedTool", specItemList.get("VersionedTool").unwrap());
    // bash >= 1.0 should be available on any Linux
    assert_eq!(resultValue.status, ReadyStatus::Ready);
    assert!(!resultValue.config_results.is_empty());
}

#[test]
fn generate_checklist_multiple_tools() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let specItemList = load_spec(&specPathVal).unwrap();
    let resultItemList: Vec<ToolReadyResult> = specItemList
        .keys()
        .map(|name| check_tool(name, specItemList.get(name).unwrap()))
        .collect();
    let checklistVal = generate_checklist(&resultItemList);
    assert!(checklistVal.contains("TestTool") || checklistVal.contains("MissingTool"));
}

#[test]
fn format_dep_status_and_label_coverage() {
    let avail = format_dep_status(&DepStatus::Available);
    assert!(!avail.is_empty());
    let missing = format_dep_status(&DepStatus::Missing);
    assert!(!missing.is_empty());
    let lowValue = format_dep_status(&DepStatus::VersionLow {
        installed: "1.0".to_string(),
        required: "2.0".to_string(),
    });
    assert!(lowValue.contains("1.0"));
}

#[test]
fn build_json_result_not_ready_diagnostic() {
    let resultValue = build_json_result(
        "TestTool",
        &ReadyStatus::NotReady,
        &[],
        &["dep1".to_string(), "dep2".to_string()],
    );
    assert!(resultValue["diagnostic"].as_str().unwrap().contains("NOT_READY"));
    assert!(resultValue["diagnostic"].as_str().unwrap().contains("dep1"));
}

#[test]
#[ignore]
fn check_network_https_resolves() {
    let resultValue = check_network("https://httpbin.org/status/200");
    let _ = resultValue;
}

#[test]
fn run_all_text_output() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(None, true, false, false, false).is_ok());
}

#[test]
fn run_all_json_output() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(None, true, false, false, true).is_ok());
}

#[test]
fn run_checklist_output() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(None, false, false, true, false).is_ok());
}

#[test]
fn run_specific_tool_text() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(Some("TestTool"), false, false, false, false).is_ok());
}

#[test]
fn run_specific_tool_json_output() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(Some("TestTool"), false, false, false, true).is_ok());
}

#[test]
fn run_alias_lookup_text() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(Some("tt"), false, false, false, false).is_ok());
}

#[test]
fn run_case_insensitive_tool() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(Some("testtool"), false, false, false, false).is_ok());
}

#[test]
fn run_unknown_tool_text() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(Some("UnknownTool"), false, false, false, false).is_ok());
}

#[test]
fn run_unknown_tool_json_output() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(Some("UnknownTool"), false, false, false, true).is_ok());
}

#[test]
fn run_no_tool_no_all_errors() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(None, false, false, false, false).is_err());
}

#[test]
fn run_missing_tool_text() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(Some("MissingTool"), false, false, false, false).is_ok());
}

#[test]
fn run_missing_tool_json_output() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(Some("MissingTool"), false, false, false, true).is_ok());
}

#[test]
fn run_versioned_all_text() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_versioned_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(None, true, false, false, false).is_ok());
}

#[test]
fn run_versioned_all_json() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_versioned_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(None, true, false, false, true).is_ok());
}

#[test]
fn run_versioned_checklist() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_versioned_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    assert!(run(None, false, false, true, false).is_ok());
}

#[test]
fn load_spec_valid_file() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_test_spec(dirPath.path());
    let specItemList = load_spec(&specPathVal).unwrap();
    assert!(specItemList.contains_key("TestTool"));
    assert!(specItemList.contains_key("MissingTool"));
    let test_tool = &specItemList["TestTool"];
    assert_eq!(test_tool.aliases, vec!["test-tool", "tt"]);
    assert_eq!(test_tool.required.len(), 1);
    assert_eq!(test_tool.required[0].binary, "ls");
}

#[test]
fn build_json_result_ready_with_diagnostic() {
    let resultValue = build_json_result(
        "TestTool",
        &ReadyStatus::NotReady,
        &[],
        &["missing-dep".to_string()],
    );
    assert_eq!(resultValue["tool"], "TestTool");
    assert!(resultValue["diagnostic"].as_str().unwrap().contains("NOT_READY"));
    assert!(resultValue["missing"].as_array().unwrap().len() == 1);
}

#[test]
fn build_json_result_with_fixed_and_missing() {
    let resultValue = build_json_result(
        "TestTool",
        &ReadyStatus::Ready,
        &["fixed-dep".to_string()],
        &["still-missing".to_string()],
    );
    assert!(resultValue["fixed"].as_array().unwrap().len() == 1);
    assert!(resultValue["missing"].as_array().unwrap().len() == 1);
}

#[test]
fn is_trusted_path_system_usr_share() {
    let path = std::path::Path::new("/usr/share/doc");
    if path.exists() {
        assert!(is_trusted_path(path));
    }
}

#[test]
fn is_trusted_path_system_usr_local_share() {
    let path = std::path::Path::new("/usr/local/share");
    if path.exists() {
        assert!(is_trusted_path(path));
    }
}

#[test]
fn is_trusted_path_nonexistent() {
    let path = std::path::Path::new("/nonexistent/path/xyz");
    assert!(!is_trusted_path(path));
}

#[test]
fn is_trusted_path_owned_file() {
    let dirPath = tempfile::tempdir().unwrap();
    let fileValue = dirPath.path().join("test_file");
    std::fs::write(&fileValue, "test").unwrap();
    let resultValue = is_trusted_path(&fileValue);
    assert!(resultValue);
}

#[test]
fn is_trusted_path_symlink_to_owned_file() {
    let dirPath = tempfile::tempdir().unwrap();
    let target = dirPath.path().join("target_file");
    std::fs::write(&target, "data").unwrap();
    let linkValue = dirPath.path().join("link_to_file");
    std::os::unix::fs::symlink(&target, &linkValue).unwrap();
    let resultValue = is_trusted_path(&linkValue);
    assert!(resultValue);
}

#[test]
fn is_trusted_path_symlink_to_system_path() {
    let dirPath = tempfile::tempdir().unwrap();
    let linkValue = dirPath.path().join("link_to_usr_share");
    if std::path::Path::new("/usr/share/doc").exists() {
        std::os::unix::fs::symlink("/usr/share/doc", &linkValue).unwrap();
        let resultValue = is_trusted_path(&linkValue);
        assert!(resultValue);
    }
}

#[test]
fn is_trusted_path_broken_symlink() {
    let dirPath = tempfile::tempdir().unwrap();
    let linkValue = dirPath.path().join("broken_link");
    std::os::unix::fs::symlink("/nonexistent/target/xyz", &linkValue).unwrap();
    let resultValue = is_trusted_path(&linkValue);
    assert!(!resultValue);
}

#[test]
fn is_trusted_path_symlink_in_different_dir() {
    let dir1 = tempfile::tempdir().unwrap();
    let dir2 = tempfile::tempdir().unwrap();
    let target = dir1.path().join("target");
    std::fs::write(&target, "data").unwrap();
    let linkValue = dir2.path().join("cross_dir_link");
    std::os::unix::fs::symlink(&target, &linkValue).unwrap();
    let resultValue = is_trusted_path(&linkValue);
    assert!(resultValue);
}

#[test]
fn check_dep_available_ls() {
    let depEntryVal = make_dep("ls");
    let statusValue = check_dep(&depEntryVal);
    assert_eq!(statusValue, DepStatus::Available);
}

#[test]
fn check_dep_with_version_ls() {
    let mut depEntryVal = make_dep("ls");
    depEntryVal.version = Some(">=0.1".to_string());
    let statusValue = check_dep(&depEntryVal);
    // ls doesn't have a useful --version, so it may report VersionLow
    let _ = statusValue;
}

#[test]
fn check_dep_with_version_bash() {
    let mut depEntryVal = make_dep("bash");
    depEntryVal.version = Some(">=1.0".to_string());
    let statusValue = check_dep(&depEntryVal);
    assert_eq!(statusValue, DepStatus::Available);
}

#[test]
fn check_dep_version_low() {
    let mut depEntryVal = make_dep("bash");
    depEntryVal.version = Some(">=999.0".to_string());
    let statusValue = check_dep(&depEntryVal);
    match statusValue {
        DepStatus::VersionLow { installed, required } => {
            assert_eq!(required, "999.0");
            assert!(!installed.is_empty());
        }
        _ => panic!("Expected VersionLow"),
    }
}

#[test]
fn run_versioned_tool_all() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_versioned_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    let resultValue = run(None, true, false, false, false);
    assert!(resultValue.is_ok());
}

#[test]
fn run_versioned_tool_json() {
    let dirPath = tempfile::tempdir().unwrap();
    let specPathVal = write_versioned_spec(dirPath.path());
    let _guard = EnvGuard::set_spec(specPathVal.to_str().unwrap());
    let resultValue = run(None, true, false, false, true);
    assert!(resultValue.is_ok());
}

#[test]
fn resolve_package_with_apt_override() {
    let mut depEntryVal = make_dep("curl");
    depEntryVal.apt_package = Some("libcurl4".to_string());
    let pkg = resolve_package(&depEntryVal);
    // Will resolve based on detected system manager
    assert!(!pkg.is_empty());
}


#[test]
fn format_dep_status_label_all_variants() {
    let avail = format_dep_status_label(&DepStatus::Available);
    let missing = format_dep_status_label(&DepStatus::Missing);
    let lowValue = format_dep_status_label(&DepStatus::VersionLow {
        installed: "1.0".to_string(),
        required: "2.0".to_string(),
    });
    assert!(!avail.is_empty());
    assert!(!missing.is_empty());
    assert!(!lowValue.is_empty());
}

#[test]
fn resolve_manager_non_rpm() {
    let resultValue = resolve_manager("pip");
    assert_eq!(resultValue, "pip");
}

#[test]
fn resolve_manager_rpm() {
    let resultValue = resolve_manager("rpm");
    assert!(!resultValue.is_empty());
}

#[test]
fn extract_required_version_variations() {
    assert_eq!(extract_required_version(">=1.2"), "1.2");
    assert_eq!(extract_required_version(">1.2"), "1.2");
    assert_eq!(extract_required_version("1.2"), "1.2");
}

#[test]
fn normalize_dep_with_fallback() {
    let depEntryVal = normalize_dep(&serde_json::json!({
        "binary": "rtk",
        "package": "rtk",
        "manager": "pip",
        "fallback": [
            {"binary": "rtk-fallback", "url": "https://example.com/rtk"},
            "not_an_object"
        ]
    }));
    assert_eq!(depEntryVal.binary, "rtk");
    assert_eq!(depEntryVal.manager, "pip");
    assert_eq!(depEntryVal.fallback.len(), 1);
    assert_eq!(depEntryVal.fallback[0].binary.as_deref(), Some("rtk-fallback"));
}
