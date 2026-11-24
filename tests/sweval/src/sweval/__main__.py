# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""支持 `python3 -m sweval` 直接运行（pip 未安装时可用 PYTHONPATH 跑同一份源码）。"""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
