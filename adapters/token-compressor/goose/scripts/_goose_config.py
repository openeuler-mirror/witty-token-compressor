#!/usr/bin/env python3
# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# witty-token-compressor is licensed under MIT LICENSE.
# See LICENSE file for more details.

"""_goose_config.py — safe, idempotent editor for goose's config.yaml.

Used by install.sh / uninstall.sh so the adapter never hand-edits YAML with
sed. Every mutation is: read -> backup (once per invocation) -> modify ->
atomic write. Unknown keys are preserved verbatim; nothing else in the file is
touched.

Subcommands
    show                                   dump the token-compressor-relevant parts
    enable-plugin   <plugin_dir>           plugins: {<dir>: {enabled: true}}
    disable-plugin  <plugin_dir>           plugins: {<dir>: {enabled: false}}
    remove-plugin   <plugin_dir>           drop the entry entirely
    set-extension   <name> <cmd> [args..]  extensions: {<name>: {...stdio...}}
    remove-extension <name>                drop the entry entirely

Exit codes: 0 ok, 1 error (nothing written), 2 usage.
"""
import os
import shutil
import sys
import tempfile
import time

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.stderr.write("[token-compressor] PyYAML is required to edit goose config.yaml\n")
    sys.exit(1)


def config_path():
    d = os.environ.get("GOOSE_CONFIG_DIR") or os.path.expanduser("~/.config/goose")
    return os.path.join(d, "config.yaml")


def load(path):
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def backup(path):
    if not os.path.exists(path):
        return None
    bak = "%s.bak-token-compressor-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
    shutil.copy2(path, bak)
    return bak


def save(path, data):
    """Atomic write: temp file in the same dir, then os.replace."""
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".config.yaml.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            yaml.safe_dump(data, fh, default_flow_style=False, sort_keys=False,
                           allow_unicode=True)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def mutate(path, fn):
    data = load(path)
    bak = backup(path)
    changed = fn(data)
    if changed:
        save(path, data)
    return changed, bak


# --- plugin registration ---------------------------------------------------
def cmd_plugin(action, plugin_dir):
    path = config_path()

    def fn(data):
        plugins = data.get("plugins")
        if not isinstance(plugins, dict):
            plugins = {} if plugins is None else plugins
        if action == "remove":
            if plugin_dir not in plugins:
                return False
            plugins.pop(plugin_dir)
        else:
            cur = plugins.get(plugin_dir)
            want = {"enabled": action == "enable"}
            if isinstance(cur, dict) and cur == want:
                return False
            plugins[plugin_dir] = want
        if plugins:
            data["plugins"] = plugins
        else:
            data.pop("plugins", None)
        return True

    changed, bak = mutate(path, fn)
    print("[token-compressor] plugins.%s -> %s (%s)" %
          (plugin_dir, action, "updated" if changed else "already correct"))
    if bak:
        print("[token-compressor]   backup: %s" % bak)
    return 0


# --- MCP extension registration -------------------------------------------
def cmd_set_extension(name, cmd, args, envs):
    path = config_path()

    def fn(data):
        ext = data.get("extensions")
        if not isinstance(ext, dict):
            ext = {}
        want = {
            "enabled": True,
            "type": "stdio",
            "name": name,
            "display_name": "TokenCompressor",
            "description": "Retrieve stashed token-compressor payloads via the "
                           "token_compressor_retrieve tool",
            "cmd": cmd,
            "args": list(args),
            "timeout": 300,
            "bundled": False,
            "envs": dict(envs),
        }
        if ext.get(name) == want:
            data["extensions"] = ext
            return False
        ext[name] = want
        data["extensions"] = ext
        return True

    changed, bak = mutate(path, fn)
    print("[token-compressor] extensions.%s -> %s %s (%s)" %
          (name, cmd, " ".join(args), "updated" if changed else "already correct"))
    if bak:
        print("[token-compressor]   backup: %s" % bak)
    return 0


def cmd_remove_extension(name):
    path = config_path()

    def fn(data):
        ext = data.get("extensions")
        if not isinstance(ext, dict) or name not in ext:
            return False
        ext.pop(name)
        if ext:
            data["extensions"] = ext
        else:
            data.pop("extensions", None)
        return True

    changed, bak = mutate(path, fn)
    print("[token-compressor] extensions.%s removed (%s)" %
          (name, "done" if changed else "was not present"))
    if bak and changed:
        print("[token-compressor]   backup: %s" % bak)
    return 0


def cmd_show():
    path = config_path()
    data = load(path)
    print("config: %s%s" % (path, "" if os.path.exists(path) else "  (absent)"))
    plugins = data.get("plugins") or {}
    print("plugins:")
    if not plugins:
        print("  (none)")
    for k, v in plugins.items():
        if "token-compressor" in str(k):
            print("  %s -> %s" % (k, v))
    ext = (data.get("extensions") or {}).get("token-compressor")
    print("extensions.token-compressor:")
    if ext:
        print("  cmd: %s %s" % (ext.get("cmd"), " ".join(ext.get("args") or [])))
        print("  enabled: %s" % ext.get("enabled"))
    else:
        print("  (not registered)")
    providers = data.get("providers") or {}
    print("active_provider: %s" % data.get("active_provider"))
    print("providers: %s" % ", ".join(sorted(providers)) or "(none)")
    return 0


def main(argv):
    if len(argv) < 2:
        sys.stderr.write(__doc__)
        return 2
    op = argv[1]
    try:
        if op == "show":
            return cmd_show()
        if op in ("enable-plugin", "disable-plugin", "remove-plugin"):
            if len(argv) != 3:
                raise ValueError("need <plugin_dir>")
            return cmd_plugin(op.split("-")[0], os.path.abspath(os.path.expanduser(argv[2])))
        if op == "set-extension":
            if len(argv) < 4:
                raise ValueError("need <name> <cmd> [args..]")
            name, cmd = argv[2], argv[3]
            rest = argv[4:]
            args, envs = [], {}
            i = 0
            while i < len(rest):
                if rest[i] == "--env" and i + 1 < len(rest):
                    k, _, v = rest[i + 1].partition("=")
                    envs[k] = v
                    i += 2
                else:
                    args.append(rest[i])
                    i += 1
            return cmd_set_extension(name, cmd, args, envs)
        if op == "remove-extension":
            if len(argv) != 3:
                raise ValueError("need <name>")
            return cmd_remove_extension(argv[2])
        raise ValueError("unknown subcommand: %s" % op)
    except ValueError as exc:
        sys.stderr.write("[token-compressor] usage error: %s\n" % exc)
        return 2
    except Exception as exc:  # never leave a half-written config behind
        sys.stderr.write("[token-compressor] config edit failed (unchanged): %r\n" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
