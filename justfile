# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# witty-token-compressor is licensed under MIT LICENSE.
# See LICENSE file for more details.
# This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

# TokenCompressor build orchestration
# Usage: just build             (setup rtk + build CLI & rtk)
#        just setup-rtk         (clone + patch rtk only)
#        just build-toon        (install toon binary)
#        just build-all         (CLI + rtk + toon)
#        just package-opencode  (copy binaries into the opencode adapter + checksums)

rtk_tag      := "v0.43.0"
toon_ver     := "0.5.0"
rtk_dir      := "third_party/rtk"
patch_dir    := "third_party/patches"
opencode_dir := "adapters/token-compressor/opencode"

# Default: list available recipes
default:
    @just --list

# Clone rtk from GitHub and apply token-compressor patches
setup-rtk:
    @if [ ! -f {{rtk_dir}}/Cargo.toml ]; then \
        echo "Cloning rtk {{rtk_tag}} from GitHub..."; \
        git clone --depth 1 --branch {{rtk_tag}} \
            https://github.com/rtk-ai/rtk.git {{rtk_dir}}; \
        echo "Applying token-compressor stats patch..."; \
        patch --forward -p1 --no-backup-if-mismatch \
            -d {{rtk_dir}} < {{patch_dir}}/rtk-token-compressor-stats.patch && \
        echo "Applying pytest error report patch..."; \
        patch --forward -p1 --no-backup-if-mismatch \
            -d {{rtk_dir}} < {{patch_dir}}/rtk-pytest-error-report.patch && \
        echo "rtk setup complete."; \
    else \
        echo "rtk already set up ({{rtk_dir}}/Cargo.toml exists)."; \
    fi

# Remove cloned rtk directory (use when switching versions or re-patching)
clean-rtk:
    rm -rf {{rtk_dir}}
    @echo "rtk directory removed. Run 'just setup-rtk' to re-clone."

# Build token-compressor (requires setup-rtk for rtk binary)
build: setup-rtk
    cargo build --release
    cargo build --release --manifest-path {{rtk_dir}}/Cargo.toml

# Build toon (standalone binary, installed via cargo install)
build-toon:
    cargo install toon-format --version {{toon_ver}} --locked

# Build everything (token-compressor + rtk + toon)
build-all: build build-toon

# Copy built binaries into the opencode adapter and regenerate checksums.
# Community flow:  just build-all && just package-opencode
#                  && cd adapters/token-compressor/opencode && ./install.sh
package-opencode: build
    mkdir -p {{opencode_dir}}/bin
    cp target/release/token-compressor {{opencode_dir}}/bin/token-compressor-v1
    cp {{rtk_dir}}/target/release/rtk {{opencode_dir}}/bin/rtk
    chmod 755 {{opencode_dir}}/bin/token-compressor-v1 {{opencode_dir}}/bin/rtk
    # checksums.sha256 is consumed by uninstall.sh (ownership verification)
    cd {{opencode_dir}} && sha256sum \
        bin/token-compressor-v1 bin/rtk \
        plugin/token-compressor-v1.plugin.ts plugin/tool_categories.json \
        plugin/schema_demo.plugin.ts > checksums.sha256
    @echo "opencode adapter packaged -> {{opencode_dir}}/bin/ + checksums.sha256"

# Run token-compressor crate tests (rtk excluded — vendored third-party)
test: setup-rtk
    cargo test -p token-compressor-cli -p token-compressor-schema -p token-compressor-stats -p token-compressor-text

# Clean build artifacts
clean:
    cargo clean --release

# Verify all binaries are built
verify: build-all
    @echo ""
    @echo "=== Verification ==="
    target/release/token-compressor --version || echo "token-compressor: FAILED"
    {{rtk_dir}}/target/release/rtk --version || echo "rtk: FAILED"
    toon --version || echo "toon: FAILED"
