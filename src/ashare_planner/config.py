"""配置加载与基础校验（骨架）。

后续步骤将补充：
    - 合并 config.local.yaml / 环境变量覆盖
    - Pydantic 或 dataclass 强类型校验
    - 阈值范围检查（如止损必须为负、分批比例之和为 1）
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import yaml


def is_frozen() -> bool:
    """是否运行在 PyInstaller 等打包后的可执行文件中。"""
    return bool(getattr(sys, "frozen", False))


def _onefile_extract_dir() -> Path | None:
    """PyInstaller onefile 解包出的临时目录（_MEIPASS）；onedir 模式下为 _internal 目录。"""
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass).resolve() if meipass else None


def _is_onedir() -> bool:
    """onedir 打包：exe 所在目录下存在 _internal 目录。"""
    if not is_frozen():
        return False
    return (Path(sys.executable).resolve().parent / "_internal").is_dir()


def _writable_dir(path: Path) -> bool:
    """检查目录是否可写（只读目录/受保护目录返回 False）。"""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write_test_{os.getpid()}.tmp"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def runtime_root() -> Path:
    """运行时根目录（配置、data、logs 的基准目录）。

    - 源码运行：项目根目录（src/ashare_planner/config.py 向上三级）；
    - PyInstaller onedir：exe 所在目录；若该目录不可写（例如放在 Program Files），
      自动改用 %LOCALAPPDATA%\\ASharePlanner 作为数据目录；
    - PyInstaller onefile：exe 所在目录（便于用户编辑旁边配置）；
      但数据目录（data/logs）通过 data_root() 判断可写性，必要时同样回退到 LOCALAPPDATA。
    """
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def data_root() -> Path:
    """可写数据目录：优先使用 exe 同级目录；不可写时回退到 %LOCALAPPDATA%\\ASharePlanner。

    说明：onefile 模式下 sys.executable 指向 exe 本身，而 _MEIPASS 是临时解包目录（程序退出即删除），
    绝不可把用户数据写进 _MEIPASS。
    """
    base = runtime_root()
    if not is_frozen():
        return base
    if _writable_dir(base):
        return base
    fallback = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "ASharePlanner"
    _writable_dir(fallback)
    return fallback


PROJECT_ROOT = runtime_root()
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.yaml"
REQUIRED_SECTIONS = (
    "app",
    "data_sources",
    "universe",
    "screener",
    "trade_planner",
    "tracker",
    "storage",
)


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """读取 YAML 配置并返回字典；缺失必需区块时抛出 ValueError。

    打包运行时查找顺序：
        1. 命令行显式 --config 指定的路径（不存在则报错，不静默回退）；
        2. exe 同级的 config.yaml（用户可直接编辑）；
        3. 数据目录（data_root）下的 config.yaml（exe 同级不可写时的回退位置）；
        4. 打包内置的默认 config.yaml（释放到数据目录，方便用户直接修改）。
    """
    if path is not None:
        cfg_path = Path(path)
        with cfg_path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    else:
        cfg_path = _resolve_config_path()
        with cfg_path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"配置根节点必须是映射: {cfg_path}")
    missing = [s for s in REQUIRED_SECTIONS if s not in data]
    if missing:
        raise ValueError(f"配置缺少必需区块: {missing}")
    return data


def _resolve_config_path() -> Path:
    """按优先级定位配置文件；冻结环境下缺失时从内置默认配置释放一份。"""
    candidates = [DEFAULT_CONFIG_PATH]
    if is_frozen():
        candidates.append(data_root() / "config.yaml")
    for cand in candidates:
        if cand.exists():
            return cand
    if is_frozen():
        bundled = _bundled_default_config()
        if bundled is not None:
            target = data_root() / "config.yaml"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(bundled.read_bytes())
            return target
    return DEFAULT_CONFIG_PATH


def _bundled_default_config() -> Path | None:
    """PyInstaller 打包进 exe 的默认 config.yaml 路径（仅冻结环境有效）。"""
    if not is_frozen():
        return None
    base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    candidate = base / "config.yaml"
    return candidate if candidate.exists() else None
