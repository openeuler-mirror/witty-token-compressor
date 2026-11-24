# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

"""子进程统一封装。所有外部命令（docker/git/tar/sha256sum/swebench/opencode/
token-compressor-v1/rtk）唯一入口。

约束（M0 §5）：
- 一律传 argv 列表，禁 shell=True（prompt 与路径含空格/引号/中文）。
- env 是增量覆盖：dict(os.environ) 后 update，不丢 PATH/HOME。
- timeout 到期 kill 并回收，timed_out=True，不抛异常。
- stdout_file/stderr_file 给出时直重定向文件句柄，不经 Python 内存。
- pass_stdout 给出时 stdout 继承调用方终端（进度直通；stderr 照常捕获，
  供失败分类——docker pull 类命令：进度走 stdout、错误走 stderr）。
- stdin_text 与 stdin_file 互斥；都不给时显式 DEVNULL（R9 根因）。
- rc != 0 或超时时，stderr 全文以 ERROR 级写入 logger（不截断）。
"""
import logging
import os
import shlex
import subprocess
import time
from dataclasses import dataclass
from typing import IO, Any, Dict, List, Optional, Sequence


@dataclass
class ProcResult:
    rc: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool


def _normalize_argv(argv: Sequence[Any]) -> List[str]:
    if isinstance(argv, (str, bytes)) or not isinstance(argv, (list, tuple)):
        raise TypeError("argv 必须是 list/tuple（禁 shell 字符串）: %r" % (argv,))
    out = []
    for item in argv:
        if isinstance(item, bytes):
            out.append(item.decode("utf-8", errors="replace"))
        else:
            out.append(str(item))
    return out


def _decode(data: Optional[bytes]) -> str:
    if data is None:
        return ""
    return data.decode("utf-8", errors="replace")


def run(argv: Sequence[Any], cwd: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
        timeout: Optional[float] = None,
        stdin_text: Optional[str] = None,
        stdin_file: Optional[str] = None,
        stdout_file: Optional[str] = None,
        stderr_file: Optional[str] = None,
        pass_stdout: bool = False,
        logger: Optional[logging.Logger] = None) -> ProcResult:
    argv = _normalize_argv(argv)
    if stdin_text is not None and stdin_file is not None:
        raise ValueError("stdin_text 与 stdin_file 互斥")

    in_handle = None  # type: Optional[IO[Any]]
    out_handle = None  # type: Optional[IO[Any]]
    err_handle = None  # type: Optional[IO[Any]]
    try:
        if stdin_file is not None:
            in_handle = open(stdin_file, "rb")
            stdin_arg = in_handle
        elif stdin_text is not None:
            stdin_arg = subprocess.PIPE
        else:
            stdin_arg = subprocess.DEVNULL  # 不给 stdin 必须 DEVNULL

        if stdout_file is not None:
            out_handle = open(stdout_file, "wb")
            stdout_arg = out_handle
        elif pass_stdout:
            stdout_arg = None  # 继承调用方终端（进度直通）
        else:
            stdout_arg = subprocess.PIPE
        if stderr_file is not None:
            err_handle = open(stderr_file, "wb")
            stderr_arg = err_handle
        else:
            stderr_arg = subprocess.PIPE

        run_env = dict(os.environ)
        if env:
            run_env.update(env)

        start = time.monotonic()
        try:
            proc = subprocess.Popen(
                argv, cwd=cwd, env=run_env,
                stdin=stdin_arg, stdout=stdout_arg, stderr=stderr_arg)
        except FileNotFoundError:
            result = ProcResult(127, "", "可执行文件不存在: %s" % argv[0],
                                time.monotonic() - start, False)
            _log_failure(logger, result, argv)
            return result
        except PermissionError as e:
            result = ProcResult(126, "", "不可执行: %s" % e,
                                time.monotonic() - start, False)
            _log_failure(logger, result, argv)
            return result

        payload = None if stdin_text is None else stdin_text.encode("utf-8")
        timed_out = False
        try:
            stdout_b, stderr_b = proc.communicate(input=payload, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            stdout_b, stderr_b = proc.communicate()

        result = ProcResult(
            rc=proc.returncode if proc.returncode is not None else -1,
            stdout="" if out_handle is not None else _decode(stdout_b),
            stderr="" if err_handle is not None else _decode(stderr_b),
            duration_s=time.monotonic() - start,
            timed_out=timed_out,
        )
        if result.rc != 0 or result.timed_out:
            _log_failure(logger, result, argv)
        return result
    finally:
        for handle in (in_handle, out_handle, err_handle):
            if handle is not None:
                handle.close()


def _log_failure(logger: Optional[logging.Logger], result: ProcResult,
                 argv: List[str]) -> None:
    """rc!=0/超时：argv 与 stderr 全文透传进日志，不截断。"""
    if logger is None:
        return
    try:
        cmdline = shlex.join(argv)
    except Exception:
        cmdline = " ".join(argv)
    logger.error(
        "子进程失败 rc=%d timed_out=%s cmd=%s\nstderr: %s",
        result.rc, result.timed_out, cmdline, result.stderr)
