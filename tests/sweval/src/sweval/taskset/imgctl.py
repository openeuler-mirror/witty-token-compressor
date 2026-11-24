# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

"""docker 子进程封装（pull / save / load / inspect / ps / rm / rmi）。

dockerctl.py 更名重写而来（任务集管理重构 §6.1）：
- 新增 pull（进度 stdout 直通 + 失败按 stderr 网络分类）/ save_image
  （-o 临时文件 + os.replace 原子落盘）/ load_from_tar（--input 直读
  池 tar；只管 load 成败，tag 断言归命令层策略）；
- 退役 bundle 流式 load（tar -xOf | docker load）与 conda 导出线
  （detect_conda / export_env / export_testbed_overlay）——环境随容器
  整体交付，不再在宿主机重建环境。

铁律（§7.5）：
- 镜像指纹一律 `docker image inspect --format '{{.Id}}'`：RepoDigests 在
  `docker load` 出来的镜像上为空，【禁止】使用。
- rmi 只对精确镜像名，【禁止】docker image prune（会误删他人在用镜像）。

错误体系：ImageError(TasksetError) 走 CLI 统一捕获路径；NetError
(ImageError) 对应 EXIT_NETWORK（rc=5），由命令层/cli 捕获时单独映射。
"""
import json
import logging
import os
import tarfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..core import paths, subproc
from .schema import TasksetError

_INSPECT_TIMEOUT_S = 30
_IMAGES_TIMEOUT_S = 30
_LOAD_TIMEOUT_S = 7200      # 3~4G tar load，分钟级 IO
_PS_TIMEOUT_S = 30
_RM_TIMEOUT_S = 60
_RMI_TIMEOUT_S = 600
_PULL_TIMEOUT_S = 3600      # 大镜像 pull
_SAVE_TIMEOUT_S = 3600      # 3~4G save

# pull 失败 stderr 命中即判为网络不可达（EXIT_NETWORK）；其余按一般失败。
# 后若干项为本机真实采样（内网直连被断）与代理常见错误补充：
# EOF / TLS handshake timeout / no such host（DNS）/ proxyconnect（代理
# 连不上）/ connection reset / client.timeout exceeded
_NET_HINTS = ("no route to host", "connection refused", "network is unreachable",
              "i/o timeout", "tls handshake", "context deadline exceeded",
              "cannot resolve", "temporary failure", "network error",
              "eof", "connection reset", "no such host", "proxyconnect",
              "bad gateway", "client.timeout exceeded")


class ImageError(TasksetError):
    """镜像操作一般失败（CLI 统一按 TasksetError 体系捕获）。"""


class NetError(ImageError):
    """疑似外网不可达（pull 失败且 stderr 命中网络特征；EXIT_NETWORK）。"""


def image_id(image: str,
             logger: Optional[logging.Logger] = None) -> Optional[str]:
    """镜像存在则返回其精确 ID（sha256:...），否则 None。

    指纹铁律：只认 `{{.Id}}`，禁 RepoDigests（docker load 镜像上为空）。
    """
    res = subproc.run(["docker", "image", "inspect", "--format", "{{.Id}}",
                       image],
                      timeout=_INSPECT_TIMEOUT_S, logger=logger)
    if res.rc != 0 or res.timed_out:
        return None
    return res.stdout.strip() or None


def image_exists(image: str,
                 logger: Optional[logging.Logger] = None) -> bool:
    return image_id(image, logger) is not None


def list_images(logger: Optional[logging.Logger] = None) -> Optional[List[str]]:
    """本地 swebench 任务镜像名单（`{{.Repository}}:{{.Tag}}` 原样）。

    形态与 index entry.image 一致（含 :latest 后缀，不剥——剥了会把全部
    正常镜像误判为孤儿）。docker 不可用返回 None（调用方按「环境不满足」
    WARN，不算 FAIL）。`<none>` 悬空行过滤。
    """
    res = subproc.run(["docker", "images", "swebench/sweb.eval.*",
                       "--format", "{{.Repository}}:{{.Tag}}"],
                      timeout=_IMAGES_TIMEOUT_S, logger=logger)
    if res.rc != 0 or res.timed_out:
        return None
    return [ln.strip() for ln in res.stdout.splitlines()
            if ln.strip() and "<none>" not in ln]


def _net_classify(image: str, stderr_head: str) -> ImageError:
    """pull 失败文本分级：命中网络特征 → NetError（rc=5），否则 ImageError。"""
    low = stderr_head.lower()
    for hint in _NET_HINTS:
        if hint in low:
            return NetError("docker pull 失败（疑似外网不可达）：%s\n  %s"
                            % (image, stderr_head[:160]))
    return ImageError("docker pull 失败（%s）：%s" % (image, stderr_head[:160]))


def pull(image: str,
         logger: Optional[logging.Logger] = None) -> None:
    """docker pull（--platform linux/amd64，幂等：本地已有则刷新）。

    进度走 stdout 直通调用方终端（pass_stdout）；错误走 stderr 捕获供
    失败分类。失败抛 NetError/ImageError，不返回 rc——调用方免二次判错。
    """
    res = subproc.run(["docker", "pull", "--platform", "linux/amd64", image],
                      timeout=_PULL_TIMEOUT_S, pass_stdout=True,
                      logger=logger)
    if res.rc == 0 and not res.timed_out:
        return
    head = res.stderr.strip()[:200]
    if res.timed_out:
        head = "超时（>%ds）后中断；%s" % (_PULL_TIMEOUT_S, head)
    raise _net_classify(image, head)


def save_image(image: str, tar_path: Path,
               logger: Optional[logging.Logger] = None) -> bool:
    """docker save -o <tmp> 后 os.replace 原子落盘到 tar_path。

    tmp 与目标同目录（同一文件系统，replace 保证原子）；失败/超时清残留
    tmp，不留半成品 tar 污染池目录（「目录即清单」：在场的 .tar 必须
    完整）。
    """
    paths.ensure(tar_path.parent)
    tmp_path = tar_path.with_name("%s.tmp-%d" % (tar_path.name, os.getpid()))
    try:
        res = subproc.run(["docker", "save", "-o", str(tmp_path), image],
                          timeout=_SAVE_TIMEOUT_S, logger=logger)
        if res.rc != 0 or res.timed_out or not tmp_path.is_file():
            if logger is not None:
                logger.error("docker save 失败 rc=%d timed_out=%s",
                             res.rc, res.timed_out)
            return False
        os.replace(tmp_path, tar_path)
        return True
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def load_from_tar(tar_path: Path,
                  logger: Optional[logging.Logger] = None) -> bool:
    """`docker load --input <池 tar>` 直读文件加载。

    只报 load 本身成败（rc / 超时，stderr 已记日志）；镜像名/tag 断言
    归命令层——tar 内镜像名是否等于数据集期望属激活策略（换包拒绝），
    在此区分「load 失败」与「换包」两种失败模式。
    """
    res = subproc.run(["docker", "load", "--input", str(tar_path)],
                      timeout=_LOAD_TIMEOUT_S, logger=logger)
    if res.rc != 0 or res.timed_out:
        if logger is not None:
            logger.error("docker load 失败 rc=%d timed_out=%s stderr=%s",
                         res.rc, res.timed_out, res.stderr)
        return False
    return True


def tar_image_info(tar_path: Path) -> Optional[Dict[str, Any]]:
    """池 tar 离线解析（不启动 docker）：{"image_id": str, "tags": [str]}。

    读 manifest.json 的 Config / RepoTags：config blob 按内容寻址命名
    （OCI 布局 blobs/sha256/<hex>；旧版 <hex>.json），其摘要即镜像 ID，
    与 `docker image inspect {{.Id}}` 实测等价（c11 实证：add 实测指纹 ==
    tar 派生指纹）。manifest 缺失/多镜像/结构异常/文件损坏一律返回
    None——调用方按「校验失败」处理，绝不猜。
    """
    try:
        with tarfile.open(str(tar_path), "r:*") as tf:
            member = tf.extractfile("manifest.json")
            if member is None:
                return None
            manifest = json.loads(member.read().decode("utf-8"))
        if not isinstance(manifest, list) or len(manifest) != 1:
            return None
        cfg = str(manifest[0].get("Config") or "")
        tags = [str(t) for t in (manifest[0].get("RepoTags") or [])]
        hex_id = cfg.rsplit("/", 1)[-1]
        if hex_id.endswith(".json"):
            hex_id = hex_id[:-len(".json")]
        if hex_id.startswith("sha256:"):
            hex_id = hex_id[len("sha256:"):]
        if len(hex_id) != 64 \
                or any(c not in "0123456789abcdef" for c in hex_id):
            return None
        return {"image_id": "sha256:" + hex_id, "tags": tags}
    except (OSError, tarfile.TarError, ValueError, KeyError, TypeError):
        return None


def containers_by_ancestor(image: str,
                           logger: Optional[logging.Logger] = None
                           ) -> List[str]:
    """以 <image> 为祖先的残留容器 ID 列表（docker ps -a --filter）。"""
    res = subproc.run(["docker", "ps", "-a", "--filter",
                       "ancestor=%s" % image, "-q"],
                      timeout=_PS_TIMEOUT_S, logger=logger)
    if res.rc != 0 or res.timed_out:
        return []
    return res.stdout.split()


def rm_container(container_id: str,
                 logger: Optional[logging.Logger] = None) -> bool:
    res = subproc.run(["docker", "rm", "-f", container_id],
                      timeout=_RM_TIMEOUT_S, logger=logger)
    return res.rc == 0 and not res.timed_out


def rmi(image: str,
        logger: Optional[logging.Logger] = None) -> bool:
    """docker rmi（精确镜像名，禁 prune）。镜像本就不存在视为成功（幂等）。"""
    res = subproc.run(["docker", "rmi", image],
                      timeout=_RMI_TIMEOUT_S, logger=logger)
    if res.rc == 0 and not res.timed_out:
        return True
    if "no such image" in res.stderr.lower():
        return True
    return False


def remove_image_fully(image: str,
                       logger: Optional[logging.Logger] = None) -> bool:
    """回收镜像：先删以它为祖先的残留容器，再 rmi；幂等。

    release（流程 C.2+C.4）与 activate 中止清理共用。
    """
    for cid in containers_by_ancestor(image, logger):
        rm_container(cid, logger)
    return rmi(image, logger)
