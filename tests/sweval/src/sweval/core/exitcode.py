# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

"""CLI 统一退出码（与 任务集管理设计.md §4 一致）。"""

EXIT_OK = 0       # 成功（含"只有 WARN"的 checkout）
EXIT_FAIL = 1     # 一般失败 / 有 FAIL 项
EXIT_ARGS = 2     # 参数错误
EXIT_SHA256 = 3   # sha256 校验失败
EXIT_DISK = 4     # 磁盘空间不足
EXIT_NETWORK = 5  # 需要外网但不可达
