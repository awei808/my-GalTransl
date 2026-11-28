#!/usr/bin/env python3.12
"""
GalTransl Windows 发布版构建脚本

一键构建整个桌面可发行版本，产出含前端 + 后端的便携版目录及 zip 压缩包。

用法:
  python build_release_py312.py                # 构建全部
  python build_release_py312.py --skip-fe      # 跳过前端构建（可复用已有 exe）
  python build_release_py312.py --skip-be      # 跳过后端构建
  python build_release_py312.py --clean        # 构建前清理旧产物
  python build_release_py312.py --no-zip       # 不创建 zip 压缩包
  python build_release_py312.py --no-smoke     # 跳过构建后后端冒烟测试
  python build_release_py312.py --allow-incomplete  # 允许产物缺失仍继续（默认缺失即失败；
                                                    # 冒烟里的内容校验不受它放行，需 --no-smoke）
  python build_release_py312.py --no-deps-cache     # 禁用 venv 依赖缓存（强制重建）

产出目录:
  release/
    GalTransl_{version}_win/
      GalTransl Desktop.exe          # Tauri 前端 exe
      backend/galtransl_backend.exe  # Python 后端 (PyInstaller)
      backend/galtransl_mcp.exe      # MCP 服务 (PyInstaller，外部 agent 接入)
      plugins/                       # 插件目录（仅运行所需文件）
      Dict/                          # 字典
      translation_guidelines/        # 翻译规范文件
      guides/                        # 使用指南（帮助菜单的内容载体）
      skills/                        # MCP 约束文档（instructions 点名的 SKILL.md）
      res/                           # 运行时资源
    GalTransl_{version}_win.zip       # 便携版压缩包
    GalTransl_{version}_mcp.zip       # 独立 MCP 服务包（exe + 约束文档 + 公共字典）
    GalTransl_{version}_skill.zip     # Agent Skill 包（galtransl-mcp/SKILL.md）
    GalTransl_{version}_dsh-preset.zip  # dsh 预设 bundle（路径改为打包版占位符）
    GalTransl_{version}_preset-plain.zip  # 预设明文包（供其他 Agent 自行改写适配）

说明:
  本脚本产出的是便携版（zip），不产出 MSI/NSIS 安装包。
  如需安装包，请另行使用 Tauri bundle 产物。
  构建完成后会对后端 exe 做一次冒烟测试（从发布根目录为 cwd 启动，
  探测 HTTP 服务是否可响应），并对 MCP exe 做一次 initialize 握手冒烟，
  确保「能构建、能运行」。
  除主发布包外，另产出四个外置 Agent 相关包：MCP 服务包、Skill 包、
  dsh 预设 bundle、预设明文包（面向其他支持自定义预设的 Agent）。
"""

import argparse
import ast
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

# 中文 Windows 下 stdout/stderr 默认 GBK，打印非 ASCII 字符（如 ✓、中文）会
# 触发 UnicodeEncodeError。强制以 UTF-8 输出，避免构建脚本自身崩溃。
#
# ⚠️ 下方两句是模块级副作用：导入本模块即改写调用方 stdio 编码，测试勿直接 import。
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

# ─── 日志 ───────────────────────────────────────────────
# 统一走 logging：控制台（按级别着色，配合 UTF-8 输出）与文件（固定 UTF-8 纯文本）双写。
# 颜色仅由控制台 Formatter 注入，消息本体始终为纯文本，避免 ANSI 转义混入日志文件。
# 层级约定：
#   DEBUG   命令细节、中间产物路径、依赖扫描结果
#   INFO    构建阶段进度、产物位置
#   OK      成功信息（自定义 25，介于 INFO 与 WARNING 之间，控制台映射为绿色）
#   WARNING 可继续的降级（如显式跳过某组件、复用缓存）
#   ERROR   阻断性失败（会导致退出）
#   CRITICAL 环境不可用（缺 Python 版本 / 关键工具）
OK = 25
logging.addLevelName(OK, "OK")
LOG = logging.getLogger("build_release")

_LEVEL_COLORS = {
    logging.DEBUG: "\033[37m",
    logging.INFO: "\033[36m",
    OK: "\033[32m",
    logging.WARNING: "\033[33m",
    logging.ERROR: "\033[31m",
    logging.CRITICAL: "\033[31;1m",
}


class _ColorFormatter(logging.Formatter):
    """控制台专用：按级别给整行加 ANSI 颜色。"""

    def format(self, record: logging.LogRecord) -> str:
        msg = super().format(record)
        color = _LEVEL_COLORS.get(record.levelno)
        if color:
            return f"{color}{msg}\033[0m"
        return msg


def _setup_logging(log_file: Path) -> None:
    LOG.setLevel(logging.DEBUG)
    # 文件：固定 UTF-8 纯文本，无 ANSI 颜色，避免中文 Windows 编码与乱码
    file_fmt = logging.Formatter("[%(levelname)s] %(message)s")
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(file_fmt)
    LOG.addHandler(fh)
    # 控制台：stdout 已 reconfigure 为 UTF-8，可安全输出 ANSI 颜色
    console_fmt = _ColorFormatter("[%(levelname)s] %(message)s")
    sh = logging.StreamHandler(sys.stdout)
    sh.setLevel(logging.INFO)
    sh.setFormatter(console_fmt)
    LOG.addHandler(sh)


def log_info(msg: str):
    LOG.info(msg)


def log_ok(msg: str):
    LOG.log(OK, msg)


def log_warn(msg: str):
    LOG.warning(msg)


def log_err(msg: str):
    LOG.error(msg)


def log_debug(msg: str):
    LOG.debug(msg)

# ─── 配置 ───────────────────────────────────────────────

ROOT = Path(__file__).resolve().parent
DESKTOP_DIR = ROOT / "desktop"
TAURI_DIR = DESKTOP_DIR / "src-tauri"
TAURI_RELEASE = TAURI_DIR / "target" / "release"
RELEASE_DIR = ROOT / "release"
PLUGINS_DIR = ROOT / "plugins"
DICT_DIR = ROOT / "Dict"
GUIDELINES_DIR = ROOT / "translation_guidelines"
GUIDES_DIR = ROOT / "guides"
# MCP 约束文档：run_mcp_server 下发的 instructions 末句点名 skills/galtransl-mcp/SKILL.md，
# 不随包分发等于让外接 agent 拿着一条读不到的路径（构建完整性校验与此处配对）
SKILLS_DIR = ROOT / "skills"
# 官方 dsh 预设 bundle（与其 README / package.json 一起作为独立包分发）
DSH_PRESET_DIR = ROOT / "agents" / "dsh-preset"
RES_DIR = ROOT / "res"

BACKEND_ENTRY = ROOT / "run_backend.py"
BACKEND_DIST_NAME = "galtransl_backend"
MCP_ENTRY = ROOT / "run_mcp_server.py"
MCP_DIST_NAME = "galtransl_mcp"
VENV_DIR = ROOT / ".venv-build"

# 后端 PyInstaller --add-data 需要收集的运行时数据文件扩展名白名单。
# 仅收集白名单类型（纯数据，非编译扩展——编译扩展应由 PyInstaller 二进制
# 收集，add-data 对 import 无效），避免把超大/无关文件打入 onefile 导致体积失控。
DATA_FILE_EXTS = {".json", ".yaml", ".yml", ".txt", ".xlsx", ".csv", ".xml"}

# 冒烟测试：后端启动就绪等待超时（秒）
BACKEND_BOOT_TIMEOUT = 30
# MCP 冒烟：initialize 握手单次预算。全新 exe 首次运行含 onefile 解压与 Defender
# 首扫，实测可超 20s（热启动 ~7s），故单次放宽到 60s，超时后热启动重试一次
MCP_SMOKE_TIMEOUT = 60


def get_version() -> str:
    """从 GalTransl/__init__.py 读取版本号（正则容错单/双引号、空白）。

    解析失败或未找到时返回空串，由调用方决定是否阻断，避免静默回退 0.0.0。
    """
    init_py = ROOT / "GalTransl" / "__init__.py"
    text = init_py.read_text(encoding="utf-8")
    m = re.search(r'^\s*GALTRANSL_VERSION\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
    return m.group(1) if m else ""


def get_frontend_version() -> str:
    """从 tauri.conf.json 读取前端版本，用于与后端版本一致性校验。"""
    conf = TAURI_DIR / "tauri.conf.json"
    try:
        m = re.search(r'"version"\s*:\s*"([^"]+)"', conf.read_text(encoding="utf-8"))
        return m.group(1) if m else ""
    except OSError:
        return ""


def get_pkg_json_version() -> str:
    """从 desktop/package.json 读取项目版本，用于与后端版本一致性校验。"""
    try:
        data = json.loads((DESKTOP_DIR / "package.json").read_text(encoding="utf-8"))
        return str(data.get("version") or "")
    except (OSError, ValueError):
        return ""


def get_lock_versions() -> list[str]:
    """从 desktop/package-lock.json 读取项目版本，共两处：顶层 version 与 packages[""].version。

    npm 不会自动同步项目自身 version（lock 历史上曾整体落后于 package.json），
    故两处都需参与一致性校验。返回按 [顶层, packages[""]] 顺序的列表，
    字段缺失以空串占位；解析失败或文件缺失返回空列表，由调用方决定告警口径。
    """
    try:
        data = json.loads((DESKTOP_DIR / "package-lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    top = str(data.get("version") or "")
    packages = data.get("packages")
    root_pkg = packages.get("") if isinstance(packages, dict) else None
    inner = str(root_pkg.get("version") or "") if isinstance(root_pkg, dict) else ""
    return [top, inner]


VERSION = get_version()
BUILD_NAME = f"GalTransl_{VERSION}_win"
BUILD_DIR = RELEASE_DIR / BUILD_NAME
ZIP_NAME = f"{BUILD_NAME}.zip"
# 外置 Agent 相关包：与主包同目录、各自独立 zip
AGENT_ZIP_PREFIX = f"GalTransl_{VERSION}"
MCP_ZIP_NAME = f"{AGENT_ZIP_PREFIX}_mcp.zip"
SKILL_ZIP_NAME = f"{AGENT_ZIP_PREFIX}_skill.zip"
DSH_ZIP_NAME = f"{AGENT_ZIP_PREFIX}_dsh-preset.zip"
PLAIN_PRESET_ZIP_NAME = f"{AGENT_ZIP_PREFIX}_preset-plain.zip"

# dsh 预设里的 MCP 命令必须是绝对路径；发布包无法预知用户安装位置，
# 故生成物写占位符，由 README 指引用户替换为自己的程序根。
PACKAGED_MCP_EXE_HINT = "C:/GalTransl/backend/galtransl_mcp.exe"
PACKAGED_ROOT_HINT = "C:/GalTransl"
PACKAGED_PRESET_NOTE = (
    "# 【打包版说明】本包不含 tools/build_dsh_preset.py 生成脚本。\n"
    "# 请按 INSTALL-PACKAGED.md 手改本文件每条预设的 command/args/cwd；\n"
    "# 若 galtransl.preset.yml 与 cordis.patch.yml 都要用，请手工保持一致。\n"
)


def _resolve_windows_cmd(args: list[str]) -> list[str]:
    """Windows 下解析可执行命令（npx/npm 等 .cmd 批处理）。

    subprocess.run 的列表模式不经过 shell，CreateProcess 只执行 PE 可执行文件，
    无法直接运行 npx.cmd/npm.cmd。此处用 shutil.which 定位命令：
      - 命中 .cmd/.bat 时，包装为 [cmd.exe, /c, ...原参数]（保留列表传参避免引号问题）
      - 否则原样返回（如 python.exe/pip.exe/cargo.exe 带明确扩展名或为 PE）
    """
    if os.name != "nt" or not args:
        return args
    first = args[0]
    # 已含路径分隔符或已有扩展名 → 视为完整可执行文件，直接返回
    if os.path.sep in first or os.path.altsep in first or os.path.splitext(first)[1]:
        return args
    full = shutil.which(first)
    if full and full.lower().endswith((".cmd", ".bat")):
        return [os.environ.get("COMSPEC", "cmd.exe"), "/c"] + list(args)
    return args


def run(
    args: list[str] | str,
    cwd: Path | None = None,
    check: bool = True,
    env: dict | None = None,
) -> int:
    """执行命令并实时输出。

    优先以列表形式传参（避免 shell=True 的引号/路径拼接问题）。
    传入字符串时仍走 shell（用于必须依赖 shell 解释的少数场景）。

    Windows 下列表模式会自动把 npx/npm 等 .cmd 命令包装为 cmd /c 执行。

    env: 额外注入到子进程的环境变量（会与当前 os.environ 合并）。
    """
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    if isinstance(args, str):
        log_info(args)
        result = subprocess.run(args, shell=True, cwd=cwd or ROOT, env=run_env)
    else:
        cmd = _resolve_windows_cmd(args)
        cmd_str = " ".join(str(a) for a in cmd)
        log_info(cmd_str)
        result = subprocess.run(cmd, cwd=cwd or ROOT, env=run_env)
    if check and result.returncode != 0:
        log_err(f"命令失败 (exit code {result.returncode}): {result}")
        sys.exit(1)
    return result.returncode


def copy_dir_filtered(src: Path, dst: Path, extra_ignore: tuple[str, ...] = ()):
    """复制目录，过滤 __pycache__、.pyc 及额外忽略模式。

    extra_ignore: 追加的 shutil.ignore_patterns 模式（如插件裁剪用）。
    """
    patterns = ("__pycache__", "*.pyc") + tuple(extra_ignore)
    shutil.copytree(
        str(src), str(dst),
        ignore=shutil.ignore_patterns(*patterns),
        dirs_exist_ok=True,
    )


# ─── 查找构建产物 ─────────────────────────────────────────

def find_frontend_exe() -> Path | None:
    """查找编译好的前端 exe"""
    candidates = [
        TAURI_RELEASE / "GalTransl Desktop.exe",
        TAURI_RELEASE / "galtransl-desktop.exe",
    ]
    for p in candidates:
        if p.exists():
            return p
    return None


def backend_exe_name() -> str:
    return f"{BACKEND_DIST_NAME}.exe"


def find_backend_exe() -> Path | None:
    """查找 PyInstaller 打包好的后端 exe（当前为 --onefile 单文件产物）"""
    p = ROOT / "dist" / backend_exe_name()
    return p if p.exists() else None


def mcp_exe_name() -> str:
    return f"{MCP_DIST_NAME}.exe"


def find_mcp_exe() -> Path | None:
    """查找 PyInstaller 打包好的 MCP 服务 exe（--onefile 单文件产物）"""
    p = ROOT / "dist" / mcp_exe_name()
    return p if p.exists() else None


# ─── 清理 ───────────────────────────────────────────────

# 清理目标及用途说明（--clean 显式触发，删除前打印清单便于确认）
_CLEAN_TARGETS = [
    (lambda: RELEASE_DIR, "发布产物目录 (release/)"),
    (lambda: DESKTOP_DIR / "dist", "前端 vite 产物 (desktop/dist)"),
    (lambda: ROOT / "dist", "PyInstaller 临时产物 (dist/)"),
    (lambda: ROOT / "build", "PyInstaller 工作目录 (build/)"),
    (lambda: VENV_DIR, "构建虚拟环境 (.venv-build)"),
]


def clean():
    log_warn("清理旧构建产物（仅删除下列构建相关目录）:")
    for getter, desc in _CLEAN_TARGETS:
        d = getter()
        if d.exists():
            log_warn(f"  - {d}  ({desc})")
    for getter, _ in _CLEAN_TARGETS:
        d = getter()
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
            log_info(f"  删除 {d}")
    log_ok("清理完成")


# ─── 前端构建 (Tauri) ────────────────────────────────────

def build_frontend():
    log_info("═══ 构建前端 (Tauri Desktop) ═══")

    if not (DESKTOP_DIR / "node_modules").exists():
        log_info("安装前端依赖 (npm install)...")
        run(["npm", "install"], cwd=DESKTOP_DIR)

    # 检查是否有 Rust 工具链
    has_rust = _check_tool("cargo")

    if has_rust:
        # tauri.conf.json 已配置 beforeBuildCommand="npm run build"，tauri build
        # 会自动执行 vite 构建，此处无需再手动跑一次 npm run build，避免重复构建。
        log_info("编译 Tauri 桌面应用 (tauri build)...")
        run(["npx", "tauri", "build", "--no-bundle"], cwd=DESKTOP_DIR)

        exe = find_frontend_exe()
        if not exe:
            log_err("前端 exe 未找到，检查以下路径:")
            for p in [TAURI_RELEASE / "GalTransl Desktop.exe", TAURI_RELEASE / "galtransl-desktop.exe"]:
                log_err(f"  {p} (exists={p.exists()})")
            sys.exit(1)
        log_ok(f"前端 exe: {exe}")
        return exe
    else:
        log_warn("未检测到 Rust 工具链，跳过 Tauri 编译。")
        log_warn("请安装 Rust: https://rustup.rs")
        return None


# ─── 后端构建 (PyInstaller) ──────────────────────────────

def _check_tool(name: str) -> bool:
    """检查命令是否可用（如 cargo）。失败返回 False，不抛异常。"""
    try:
        subprocess.run([name, "--version"], capture_output=True, check=True)
        return True
    except (OSError, subprocess.CalledProcessError):
        return False


def _venv_uptodate(deps_hash: str) -> bool:
    """判断构建 venv 是否与当前依赖状态匹配（P2-3 增量缓存）。"""
    marker = VENV_DIR / ".deps_hash"
    if not (VENV_DIR / "Scripts" / "python.exe").exists():
        return False
    try:
        return marker.read_text(encoding="utf-8").strip() == deps_hash
    except OSError:
        return False


def _deps_hash() -> str:
    """对 requirements.txt 内容做稳定摘要，用于判断依赖是否变化。"""
    req = ROOT / "requirements.txt"
    try:
        data = req.read_text(encoding="utf-8")
    except OSError:
        data = ""
    return f"{len(data)}:{hashlib.sha256(data.encode('utf-8')).hexdigest()[:16]}"


def scan_data_files(pkg_dir: Path) -> list[Path]:
    """递归扫描包目录下 PyInstaller 需要收集的数据文件（P0-2）。

    仅收集 DATA_FILE_EXTS 白名单内的文件，排除 __pycache__。
    返回绝对路径列表，供 --add-data 使用。
    """
    found: list[Path] = []
    for f in pkg_dir.rglob("*"):
        if not f.is_file():
            continue
        if "__pycache__" in f.parts:
            continue
        if f.suffix.lower() in DATA_FILE_EXTS:
            found.append(f)
    return found


def _collect_data_args() -> list[str]:
    """生成 PyInstaller --add-data 参数列表。

    PyInstaller 的 --add-data 格式为 "源路径;目标目录"（Windows 用分号分隔）。
    用列表传参避免引号问题；同时打印收集清单以便排查（DEBUG 级）。

    只收集 GalTransl 包内运行时数据文件；res/ 为前端资源，后端通过 cwd 相对
    定位（发布根目录下已复制），无需打进 onefile，避免体积冗余。
    """
    args: list[str] = []
    src = ROOT / "GalTransl"
    if not src.exists():
        return args
    files = scan_data_files(src)
    for f in files:
        # 目标目录：相对 _MEIPASS 顶层，保持与包内相对路径结构一致
        rel = f.relative_to(ROOT)
        args.append(f"--add-data={f};{rel.parent}")
        log_debug(f"  收集数据文件: {rel}")
    if files:
        log_info(f"后端数据文件收集: {len(files)} 个 (GalTransl)")
    return args


def build_backend(no_deps_cache: bool = False):
    log_info("═══ 构建后端 (PyInstaller) ═══")

    # 虚拟环境路径
    venv_python = VENV_DIR / "Scripts" / "python.exe"
    venv_pip = VENV_DIR / "Scripts" / "pip.exe"

    # P2-3 增量缓存：依赖未变且 venv 存在则复用，避免每次全量重建（极慢）
    deps = _deps_hash()
    if not no_deps_cache and _venv_uptodate(deps):
        log_warn("构建 venv 与依赖一致，复用已有虚拟环境（如需强制重建用 --no-deps-cache）")
    else:
        # 强制清理旧 venv，避免复用半失败残留触发外部删除钩子（fail-closed）
        if VENV_DIR.exists():
            shutil.rmtree(VENV_DIR, ignore_errors=True)
        log_info("创建构建虚拟环境...")
        run([sys.executable, "-m", "venv", str(VENV_DIR), "--clear"])
        # 注入 PYTHONUTF8=1：requirements.txt 含 UTF-8 中文注释，中文 Windows
        # 下 pip 默认以 GBK 读取会触发 UnicodeDecodeError，强制 UTF-8 模式可根治。
        utf8_env = {"PYTHONUTF8": "1"}
        log_info("安装构建工具 (PyInstaller)...")
        # typer 是 mcp 的可选依赖：build_mcp 的 --collect-submodules=mcp 会导入
        # mcp.cli，其顶层 import typer；裸装 mcp 时缺失会导致 MCP exe 打包失败
        run([str(venv_pip), "install", "pyinstaller", "typer"], env=utf8_env)
        log_info("安装全量运行时依赖 (requirements.txt)...")
        run([str(venv_pip), "install", "-r", str(ROOT / "requirements.txt")], env=utf8_env)
        VENV_DIR.mkdir(exist_ok=True)
        (VENV_DIR / ".deps_hash").write_text(deps, encoding="utf-8")

    # 扫描插件的隐式导入（yapsy 动态加载 plugins/*.py，需单独收集）
    auto_hidden = []
    if PLUGINS_DIR.exists():
        auto_hidden = scan_plugin_hidden_imports()
        if auto_hidden:
            log_info(f"插件依赖: {', '.join(auto_hidden)}")

    # 收集 GalTransl 顶层包：--paths 显式加入 ROOT 搜索路径 + --collect-submodules
    # 递归收集整包，一次性覆盖 Backend/Frontend/yapsy 等子模块。
    collect_args = [f"--paths={ROOT}", "--collect-submodules=GalTransl"]
    hidden_args = [f"--hidden-import={m}" for m in sorted(set(auto_hidden))]
    data_args = _collect_data_args()
    log_info(f"后端打包收集策略: {' '.join(collect_args)}")

    # 执行 PyInstaller（用列表传参，规避 shell 引号问题）
    cmd = (
        [str(venv_python), "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile"]
        + [f"--name={BACKEND_DIST_NAME}"]
        + collect_args
        + hidden_args
        + data_args
        + ["--distpath", str(ROOT / "dist"), "--workpath", str(ROOT / "build")]
        + [str(BACKEND_ENTRY)]
    )
    run(cmd)

    exe = find_backend_exe()
    if not exe:
        log_err(f"后端 exe 未找到 (dist/{backend_exe_name()})")
        sys.exit(1)
    log_ok(f"后端 exe: {exe}")
    return exe


def build_mcp():
    """用同一构建 venv 打包 MCP 服务 exe（外部 agent 以 stdio 方式接入用）。

    复用 build_backend 建立的 .venv-build（requirements.txt 已含 mcp），把 mcp SDK 与
    GalTransl 工具层一并打进单文件 exe，使打包版用户无需自备 Python 环境即可接入。
    """
    log_info("═══ 构建 MCP 服务 (PyInstaller) ═══")

    venv_python = VENV_DIR / "Scripts" / "python.exe"
    if not venv_python.exists():
        log_err(f"构建 venv 不存在: {venv_python}（请先执行后端构建）")
        sys.exit(1)
    if not MCP_ENTRY.exists():
        log_err(f"MCP 入口缺失: {MCP_ENTRY}")
        sys.exit(1)

    # mcp SDK 含动态导入（server.stdio / streamable_http 等），与 mcp_types 一并整包收集；
    # GalTransl 工具层同样整包收集，避免手工列表与包结构脱节。
    collect_args = [
        f"--paths={ROOT}",
        "--collect-submodules=GalTransl",
        "--collect-submodules=mcp",
        "--collect-submodules=mcp_types",
    ]
    # 工具层在函数内延迟导入的第三方依赖，显式补 hidden-import
    hidden_args = [
        f"--hidden-import={m}" for m in ("openpyxl", "yaml", "orjson", "requests")
    ]

    cmd = (
        [str(venv_python), "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile"]
        + [f"--name={MCP_DIST_NAME}"]
        + collect_args
        + hidden_args
        + ["--distpath", str(ROOT / "dist"), "--workpath", str(ROOT / "build")]
        + [str(MCP_ENTRY)]
    )
    run(cmd)

    exe = find_mcp_exe()
    if not exe:
        log_err(f"MCP exe 未找到 (dist/{mcp_exe_name()})")
        sys.exit(1)
    log_ok(f"MCP exe: {exe}")
    return exe


# ─── 组装发布目录 ────────────────────────────────────────

# 插件目录裁剪：仅复制运行所需文件，剔除源码级/编译中间产物，避免体积膨胀与源码泄露
PLUGIN_IGNORE = (".pyx", ".pxd", ".pxi", ".c", ".h", "*.pyx", "*.pxd", "*.pxi", "*test*", "__tests__")


def assemble_release(
    frontend_exe: Path | None,
    backend_exe: Path | None,
    mcp_exe: Path | None = None,
    allow_incomplete: bool = False,
):
    log_info("═══ 组装发布包 ═══")

    if BUILD_DIR.exists():
        # 兜底：旧 backend.exe 可能仍被占用（上一轮进程未退出），先尝试结束
        # 相关进程再删目录。taskkill 匹配不到时返回非零，故 check=False 忽略。
        subprocess.run(
            ["taskkill", "/F", "/IM", backend_exe_name()],
            shell=False, capture_output=True, check=False,
        )
        shutil.rmtree(BUILD_DIR, ignore_errors=True)
        if BUILD_DIR.exists():
            # rmtree 可能因文件被占用而静默失败（ignore_errors=True），
            # 残留目录会阻塞后续复制。此处显式重试一次并如实警告。
            log_warn(f"发布目录删除未完全完成，尝试二次清理: {BUILD_DIR}")
            subprocess.run(
                ["taskkill", "/F", "/IM", backend_exe_name()],
                shell=False, capture_output=True, check=False,
            )
            shutil.rmtree(BUILD_DIR, ignore_errors=True)
    # exist_ok=True：即使上方删除未完全成功也允许继续（残留文件由后续 copy 覆盖）
    BUILD_DIR.mkdir(parents=True, exist_ok=True)

    missing: list[str] = []
    if frontend_exe and frontend_exe.exists():
        shutil.copy2(frontend_exe, BUILD_DIR / "GalTransl Desktop.exe")
        log_ok(f"前端 exe -> GalTransl Desktop.exe")
    else:
        log_warn("前端 exe 缺失，已跳过")
        missing.append("前端 exe (GalTransl Desktop.exe)")

    if backend_exe and backend_exe.exists():
        be_dir = BUILD_DIR / "backend"
        be_dir.mkdir(exist_ok=True)
        shutil.copy2(backend_exe, be_dir / backend_exe_name())
        log_ok(f"后端 -> backend/{backend_exe_name()}")
    else:
        log_warn("后端 exe 缺失，已跳过")
        missing.append(f"后端 exe (backend/{backend_exe_name()})")

    # MCP 服务（外部 agent 接入）：与后端同目录，便于客户端直接指向 backend/galtransl_mcp.exe
    if mcp_exe and mcp_exe.exists():
        be_dir = BUILD_DIR / "backend"
        be_dir.mkdir(exist_ok=True)
        shutil.copy2(mcp_exe, be_dir / mcp_exe_name())
        log_ok(f"MCP 服务 -> backend/{mcp_exe_name()}")
    else:
        log_warn("MCP 服务 exe 缺失，已跳过")
        missing.append(f"MCP 服务 exe (backend/{mcp_exe_name()})")

    # 插件（P1-4：裁剪源码级文件）
    if PLUGINS_DIR.exists():
        copy_dir_filtered(PLUGINS_DIR, BUILD_DIR / "plugins", extra_ignore=PLUGIN_IGNORE)
        log_ok("插件 -> plugins/（已裁剪源码级文件）")
    else:
        missing.append("plugins/ 目录")

    # 字典
    if DICT_DIR.exists():
        copy_dir_filtered(DICT_DIR, BUILD_DIR / "Dict")
        log_ok("字典 -> Dict/")
    else:
        missing.append("Dict/ 目录")

    # 翻译指南
    if GUIDELINES_DIR.exists():
        copy_dir_filtered(GUIDELINES_DIR, BUILD_DIR / "translation_guidelines")
        log_ok("指南 -> translation_guidelines/")

    # 使用指南（帮助菜单「翻译指南」的内容载体）
    if GUIDES_DIR.exists():
        copy_dir_filtered(GUIDES_DIR, BUILD_DIR / "guides")
        log_ok("使用指南 -> guides/")
    else:
        missing.append("guides/ 目录")

    # MCP 约束文档（instructions 点名的 skills/galtransl-mcp/SKILL.md，接入 agent 的完整契约）
    if SKILLS_DIR.exists():
        copy_dir_filtered(SKILLS_DIR, BUILD_DIR / "skills")
        log_ok("MCP 约束文档 -> skills/")
    else:
        missing.append("skills/ 目录")

    # 资源
    if RES_DIR.exists():
        copy_dir_filtered(RES_DIR, BUILD_DIR / "res")
        log_ok("资源 -> res/")

    # P0-4 产物完整性校验（fail-closed）：缺失关键组件默认阻断，显式降级才放行
    if missing and not allow_incomplete:
        log_err("以下关键组件缺失，发布包不完整，构建中止（可用 --allow-incomplete 显式降级）:")
        for m in missing:
            log_err(f"  - {m}")
        sys.exit(1)

    log_ok(f"发布包: {BUILD_DIR}")


# ─── 压缩 ───────────────────────────────────────────────

def create_zip():
    log_info("═══ 创建压缩包 ═══")
    zip_path = RELEASE_DIR / ZIP_NAME
    if zip_path.exists():
        zip_path.unlink()
    shutil.make_archive(
        str(zip_path.with_suffix("")),
        "zip",
        root_dir=str(RELEASE_DIR),
        base_dir=BUILD_NAME,
    )
    log_ok(f"压缩包: {zip_path}")


# ─── 外置 Agent 包（MCP / Skill / dsh 预设 / 预设明文） ─────

def _collect_dir_entries(
    src_dir: Path,
    root: str | None = None,
    transform: dict[str, Callable[[str], str]] | None = None,
) -> list[tuple[str, Path | str]]:
    """收集目录下的文件为 zip 条目；transform 可按相对路径改写文本内容。"""
    entries: list[tuple[str, Path | str]] = []
    for path in sorted(src_dir.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        rel = path.relative_to(src_dir).as_posix()
        arcname = f"{root}/{rel}" if root else rel
        if transform and rel in transform:
            entries.append((arcname, transform[rel](path.read_text(encoding="utf-8"))))
        else:
            entries.append((arcname, path))
    return entries


def _write_zip_file(zip_path: Path, entries: list[tuple[str, Path | str]]) -> None:
    """把「条目名 + 源文件路径/文本」写入 zip（文本固定 UTF-8、LF）。"""
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for arcname, payload in entries:
            if isinstance(payload, Path):
                zf.write(payload, arcname)
            else:
                zf.writestr(arcname, payload.replace("\r\n", "\n").encode("utf-8"))


def _rewrite_mcp_client_config(text: str) -> str:
    """把 dsh 预设 mcp-galtransl 行的源码路径改写为打包版占位路径。

    dsh 的 subprocess provider 要求 command/cwd 是绝对路径，发布包无法预知
    用户安装位置，故生成物使用显式占位符，由 README 指引替换。预设文件含多条
    预设（每条一个 `- id: preset-*` 条目、各带一个 mcp 块），**每一处**
    `- id: mcp-galtransl` 块都要改写；块外内容（persona、其它工具行）原样保留。

    完整性校验用两个**互相独立**的口径：
    - 期望块数来自预设条目数（`- id: preset-*`），与 mcp 块识别互不依赖，
      否则「块被写成带引号/多空格导致漏识别」这类错误会自证通过；
    - 每个 mcp 块内 command/args/cwd 各恰好 1 次，避免跨块汇总掩盖某块的残缺。
    """
    lines = text.replace("\r\n", "\n").splitlines()
    # 行识别放在函数内：该函数会被发布打包测试单独 exec，不依赖模块级常量。
    # 容忍引号与多余空格——格式写错时要报错，不能静默漏改后把源码路径打进包里。
    block_id_re = re.compile(r"^-\s*id:\s*['\"]?mcp-galtransl['\"]?\s*$")
    preset_id_re = re.compile(r"^-\s*id:\s*['\"]?preset-[\w-]*['\"]?\s*$")
    out: list[str] = []
    in_block = False
    blocks = 0
    block_indent = 0
    args_indent = 0
    skip_args = False
    seen: dict[str, int] = {}

    def _flush_block() -> None:
        """按块校验必填键，缺一即拒收（块序号从 1 起，便于定位是哪条预设）。"""
        for key in ("command", "args", "cwd"):
            if seen.get(key, 0) != 1:
                raise ValueError(
                    f"第 {blocks} 个 mcp-galtransl 块的 {key} 出现 {seen.get(key, 0)} 次"
                    "（每块应恰好 1 次），拒绝生成不完整预设"
                )

    for line in lines:
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" "))

        # 块内正文
        if in_block and not (stripped.startswith("- id:") and indent <= block_indent):
            # args 列表项：同级 `- `（生成物）或更深缩进（真相源）都属于 args 的值
            if skip_args and (stripped.startswith("- ") or indent > args_indent):
                continue
            skip_args = False

            if re.match(r"^\s*command\s*:", line):
                out.append(" " * indent + f"command: '{PACKAGED_MCP_EXE_HINT}'")
                seen["command"] = seen.get("command", 0) + 1
                continue
            if re.match(r"^\s*args\s*:", line):
                out.append(" " * indent + "args: []")
                seen["args"] = seen.get("args", 0) + 1
                args_indent = indent
                skip_args = True
                continue
            if re.match(r"^\s*cwd\s*:", line):
                out.append(" " * indent + f"cwd: '{PACKAGED_ROOT_HINT}'")
                seen["cwd"] = seen.get("cwd", 0) + 1
                continue
            out.append(line)
            continue

        # 块结束（下一个同/更浅缩进的 - id:）
        if in_block:
            _flush_block()
            in_block = False
            skip_args = False
            seen = {}

        out.append(line)
        if block_id_re.match(stripped):
            in_block = True
            blocks += 1
            block_indent = indent

    if in_block:
        _flush_block()

    expected = sum(1 for line in lines if preset_id_re.match(line.strip()))
    if not blocks:
        raise ValueError("预设里找不到 - id: mcp-galtransl 块")
    if blocks != expected:
        raise ValueError(
            f"mcp-galtransl 块数 {blocks} 与预设条目数 {expected} 不符"
            "（每条预设应恰好一个 MCP 客户端，且不得漏写或多写），拒绝生成"
        )
    return "\n".join(out) + "\n"


def _mcp_package_readme() -> str:
    return f"""# GalTransl MCP 服务（独立包）

本包提供 GalTransl 的 MCP 服务单文件 exe，外部 Agent 可直接以 stdio 接入，
**不需要**用户自备 Python 或 `mcp` 包。

## 目录

- `backend/galtransl_mcp.exe`：MCP 服务本体
- `skills/galtransl-mcp/SKILL.md`：接入 Agent 的行为契约（H 门禁、写边界、路径白名单等；随包提供时）
- `Dict/`：公共字典（`search_dict` 的 `include_common` 会读取；随包提供时）
- `translation_guidelines/`：翻译规范文件（随包提供时）
- `README.md`：本文件

## 客户端配置

把 `<解压目录>` 替换为本包解压后的绝对路径（Windows 路径含反斜杠时 JSON 里要写双反斜杠）：

```json
{{
  "mcpServers": {{
    "galtransl": {{
      "type": "stdio",
      "command": "<解压目录>/backend/galtransl_mcp.exe",
      "args": []
    }}
  }}
}}
```

- Claude Desktop：并入 `claude_desktop_config.json` 的 `mcpServers` 后重启客户端。
- 其他客户端：按各自的 MCP 配置格式并入同一条 `galtransl` 条目。

## 能力边界

- 只读检索直接读取项目目录，不需要 GalTransl 后端在运行。
- 任务状态、模型探测、提交/停止任务需要 GalTransl 后端在运行。
- 写工具只能改项目内指定产物；完整约束见 `skills/galtransl-mcp/SKILL.md`，
  接入 Agent 必须先读该文档。
"""


def _skill_package_readme() -> str:
    return f"""# GalTransl MCP Skill

本包只含 Agent Skill 文档（`SKILL.md`），不含 MCP 服务本体。

## 安装

1. 先按 `{MCP_ZIP_NAME}` 的 README 配置 galtransl MCP 服务。
2. 把整个 `galtransl-mcp/` 目录放进你的 Agent 的 skills 目录
   （例如 Claude Code 的 `~/.claude/skills/` 或项目内 `.claude/skills/`），
   确保最终路径为 `.../skills/galtransl-mcp/SKILL.md`。
3. 新开会话，让 Agent 在涉及 GalTransl 项目时先读该技能。
"""


def _dsh_package_readme() -> str:
    return f"""# dsh 预设包（打包版）

本目录是可直接安装的 dsh bundle，内容来自官方预设；其中 MCP 连接已由
**源码模式的 venv + run_mcp_server.py** 改为**打包版 exe 的占位路径**。

## 安装前必须改路径

打开 `galtransl.preset.yml`，把**每条预设**（`galtransl-coder` 与 `galtransl`）
的 `mcp-galtransl` 行三项都改成你的程序根：

```yaml
command: '{PACKAGED_MCP_EXE_HINT}'   # 改成 <程序根>/backend/galtransl_mcp.exe
args: []
cwd: '{PACKAGED_ROOT_HINT}'          # 改成 <程序根>
```

走「直接并入 profile patch」方案时，`cordis.patch.yml` 里同样要逐条改。

> `command` 含路径分隔符时必须是绝对路径，相对路径会被 dsh 拒绝。

## 安装

- A（推荐）：dsh 设置 → 插件 → 安装本地插件，选择解压后的本目录；
  或让 agent 执行 `plugin_manager` 的 `install_bundle` 指向本目录。
- B：把 `galtransl.preset.yml` 放到 `$DSH_HOME\\profiles\\`，按 `README.md` 写 include 行；
  或把 `cordis.patch.yml` 的 `- insert:` 段并入 profile patch。

装完新开会话，在 Agent 预设选择器里二选一：
`GalTransl Coder`（翻译 + 程序员，可读写文件、可主动给程序建议）或
`GalTransl 翻译助手`（只做翻译，不主动给程序建议，无文件/Shell/网页工具）。
完整说明见本目录 `README.md`。
本包不需要 Python 环境。

> 本包不含 `tools/build_dsh_preset.py` 与回归测试。`galtransl.preset.yml` 与
> `cordis.patch.yml` 是同一内容的两种形态：只改你实际使用的那一份即可
> （bundle 或直接并入 patch 用 `cordis.patch.yml`，include 用 `galtransl.preset.yml`）。
> 若两份都要用，请手工保持各条预设的 `mcp-galtransl` 三行一致。
"""


def _plain_preset_package_readme() -> str:
    return f"""# GalTransl Agent 预设（明文）

本包面向**不使用 dsh**、但支持自定义预设/系统提示词的其他 Agent。
它只提供明文，不绑定任何 Agent 的清单格式，请让你的 Agent 自行改写。

## 目录

- `galtransl.preset.yml`：预设真相源（两条预设：`galtransl-coder` 翻译 + 程序员 / `galtransl` 纯翻译助手；含 persona 系统提示词 + MCP 连接 + 工具边界）
- `skills/galtransl-mcp/SKILL.md`：MCP 工具契约（硬性约束、H 门禁、路径白名单）
- `README.md`：本文件

## 用法（把下面这段交给你的 Agent）

> 请读取本目录的 `galtransl.preset.yml` 与 `skills/galtransl-mcp/SKILL.md`，
> 把其中的预设改写为你的 Agent 的自定义预设/系统提示词格式。该文件含**两条预设**：
> `galtransl-coder`（翻译助手 + 程序员，额外给通用文件读写工具）与
> `galtransl`（纯翻译助手，只给 MCP 工具）；按用户需要改写其中一条或两条都改写。要求：
> 1. 保留 persona 段落中的全部硬性约束与 H 内容处理规则，不得放宽；
> 2. 保留 MCP 服务 `galtransl` 的 stdio 连接配置：`command` 指向你的 GalTransl
>    程序根下的 `backend/galtransl_mcp.exe`（源码环境则指向
>    `venv\\Scripts\\python.exe`，`args` 指向 `run_mcp_server.py`），`cwd` 指向程序根；
> 3. 改写 `galtransl`（纯翻译助手）时，工具面只保留 GalTransl MCP 工具
>    （及你的 Agent 必需的交互工具），不要额外赋予文件读写、Shell、网页抓取等能力；
> 4. 输出一份可直接导入你的 Agent 的预设文件，并说明安装位置。
>
> `galtransl.preset.yml` 里的 `command`/`cwd` 是占位路径（`{PACKAGED_ROOT_HINT}`），
> 改写时必须替换为你本机的实际路径。
"""


def _packaged_dsh_readme(text: str) -> str:
    """在仓库版 README 前加「打包版覆盖说明」，压过后文的源码维护指引。"""
    return (
        "> **打包版覆盖说明（优先于下文）**：本包不含 `tools/build_dsh_preset.py` 与回归测试；\n"
        "> 下文「请勿手改」「重跑脚本」等说法仅适用于源码仓库。本包请按 `INSTALL-PACKAGED.md`\n"
        "> 修改实际使用的那份 YAML；两份都要用时请手工保持一致。\n\n"
        + text
    )


def _create_mcp_package(zip_path: Path, mcp_exe: Path, skills_dir: Path | None) -> None:
    if not mcp_exe.is_file():
        raise FileNotFoundError(f"MCP 服务 exe 缺失: {mcp_exe}")
    root = zip_path.stem
    entries: list[tuple[str, Path | str]] = [
        (f"{root}/backend/{mcp_exe.name}", mcp_exe),
        (f"{root}/README.md", _mcp_package_readme()),
    ]
    if skills_dir and skills_dir.is_dir():
        entries += _collect_dir_entries(skills_dir, root=f"{root}/skills")
    for name, src in (("Dict", DICT_DIR), ("translation_guidelines", GUIDELINES_DIR)):
        if src.is_dir():
            entries += _collect_dir_entries(src, root=f"{root}/{name}")
    _write_zip_file(zip_path, entries)
    log_debug(f"MCP 包条目数: {len(entries)}")


def _create_skill_package(zip_path: Path, skills_dir: Path) -> None:
    # 技能目录本身即安装单元：解压到 skills/ 下正好是 skills/galtransl-mcp/
    skill_dir = skills_dir / "galtransl-mcp"
    if not (skill_dir / "SKILL.md").is_file():
        raise FileNotFoundError(f"Skill 文档缺失: {skill_dir / 'SKILL.md'}")
    entries = _collect_dir_entries(skill_dir, root="galtransl-mcp")
    entries.append(("galtransl-mcp/README.md", _skill_package_readme()))
    _write_zip_file(zip_path, entries)
    log_debug(f"Skill 包条目数: {len(entries)}")


def _create_dsh_package(zip_path: Path, preset_dir: Path, skills_dir: Path | None) -> None:
    root = "galtransl-dsh-preset"
    for name in ("galtransl.preset.yml", "cordis.patch.yml", "package.json"):
        if not (preset_dir / name).is_file():
            raise FileNotFoundError(f"dsh 预设包必需文件缺失: {preset_dir / name}")

    def _packaged_yaml(text: str) -> str:
        return PACKAGED_PRESET_NOTE + "\n" + _rewrite_mcp_client_config(text)

    rewrite = {
        "galtransl.preset.yml": _packaged_yaml,
        "cordis.patch.yml": _packaged_yaml,
        "README.md": _packaged_dsh_readme,
    }
    entries = _collect_dir_entries(preset_dir, root=root, transform=rewrite)
    entries.append((f"{root}/INSTALL-PACKAGED.md", _dsh_package_readme()))
    if skills_dir and skills_dir.is_dir():
        entries += _collect_dir_entries(skills_dir, root=f"{root}/skills")
    _write_zip_file(zip_path, entries)
    log_debug(f"dsh 预设包条目数: {len(entries)}")


def _create_plain_preset_package(
    zip_path: Path, preset_dir: Path, skills_dir: Path | None
) -> None:
    root = "galtransl-preset-plain"
    source = preset_dir / "galtransl.preset.yml"
    if not source.is_file():
        raise FileNotFoundError(f"预设真相源缺失: {source}")
    entries: list[tuple[str, Path | str]] = [
        (f"{root}/galtransl.preset.yml", _rewrite_mcp_client_config(
            source.read_text(encoding="utf-8")
        )),
        (f"{root}/README.md", _plain_preset_package_readme()),
    ]
    if skills_dir and skills_dir.is_dir():
        entries += _collect_dir_entries(skills_dir, root=f"{root}/skills")
    _write_zip_file(zip_path, entries)
    log_debug(f"预设明文包条目数: {len(entries)}")


def build_agent_packages(mcp_exe: Path | None, allow_incomplete: bool = False) -> list[Path]:
    """构建四个外置 Agent 相关包；返回实际生成的 zip 路径列表。"""
    log_info("═══ 构建外置 Agent 包（MCP / Skill / dsh 预设 / 预设明文） ═══")

    skill_file = SKILLS_DIR / "galtransl-mcp" / "SKILL.md"
    dsh_required = [
        DSH_PRESET_DIR / "galtransl.preset.yml",
        DSH_PRESET_DIR / "cordis.patch.yml",
        DSH_PRESET_DIR / "package.json",
    ]
    skills_ready = skill_file.is_file()
    dsh_ready = DSH_PRESET_DIR.is_dir() and all(p.is_file() for p in dsh_required)
    plain_ready = (DSH_PRESET_DIR / "galtransl.preset.yml").is_file()

    missing: list[str] = []
    if not mcp_exe or not mcp_exe.is_file():
        missing.append(f"MCP 服务 exe (dist/{mcp_exe_name()})")
    if not skills_ready:
        missing.append("skills/galtransl-mcp/SKILL.md")
    if not DICT_DIR.is_dir():
        missing.append("Dict/ 目录")
    if not DSH_PRESET_DIR.is_dir():
        missing.append("agents/dsh-preset/ 目录")
    else:
        for required in dsh_required:
            if not required.is_file():
                missing.append(f"agents/dsh-preset/{required.name}")

    if missing and not allow_incomplete:
        log_err("以下外置 Agent 包所需组件缺失，构建中止（可用 --allow-incomplete 显式降级）:")
        for item in missing:
            log_err(f"  - {item}")
        sys.exit(1)
    for item in missing:
        log_warn(f"缺失 {item}，相关外置 Agent 包将跳过或降级")

    built: list[Path] = []
    if mcp_exe and mcp_exe.is_file():
        path = RELEASE_DIR / MCP_ZIP_NAME
        _create_mcp_package(path, mcp_exe, SKILLS_DIR if skills_ready else None)
        built.append(path)
        log_ok(f"MCP 包: {path}")
    else:
        log_warn("MCP 服务 exe 缺失，跳过 MCP 包")

    if skills_ready:
        path = RELEASE_DIR / SKILL_ZIP_NAME
        _create_skill_package(path, SKILLS_DIR)
        built.append(path)
        log_ok(f"Skill 包: {path}")
    else:
        log_warn("skills/galtransl-mcp/SKILL.md 缺失，跳过 Skill 包")

    if dsh_ready:
        path = RELEASE_DIR / DSH_ZIP_NAME
        _create_dsh_package(path, DSH_PRESET_DIR, SKILLS_DIR if skills_ready else None)
        built.append(path)
        log_ok(f"dsh 预设包: {path}")
    else:
        log_warn("agents/dsh-preset/ 必需文件缺失，跳过 dsh 预设包")

    if plain_ready:
        path = RELEASE_DIR / PLAIN_PRESET_ZIP_NAME
        _create_plain_preset_package(
            path, DSH_PRESET_DIR, SKILLS_DIR if skills_ready else None
        )
        built.append(path)
        log_ok(f"预设明文包: {path}")
    else:
        log_warn("agents/dsh-preset/galtransl.preset.yml 缺失，跳过预设明文包")

    return built


# ─── 后端冒烟测试 ────────────────────────────────────────

def _pick_free_port() -> int:
    """返回一个当前空闲的 TCP 端口，降低冒烟测试端口冲突概率。"""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def smoke_test_backend() -> bool:
    """从发布根目录为 cwd 启动后端 exe，探测 HTTP 服务是否可响应。

    后端通过 cwd 相对定位 plugins/ 等资源（已确认前端启动后端时 cwd=发布根目录）。
    启动成功且 GET / 返回 200 视为通过；否则返回 False。
    """
    log_info("═══ 后端冒烟测试 ═══")
    exe = BUILD_DIR / "backend" / backend_exe_name()
    if not exe.exists():
        log_warn("后端 exe 不在发布目录，跳过冒烟测试")
        return True

    port = _pick_free_port()
    proc = None
    try:
        proc = subprocess.Popen(
            [str(exe), "--host", "127.0.0.1", "--port", str(port)],
            cwd=str(BUILD_DIR),  # 以发布根目录为 cwd，验证资源定位契约
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        # 轮询等待服务就绪
        deadline = time.time() + BACKEND_BOOT_TIMEOUT
        while time.time() < deadline:
            if proc.poll() is not None:
                log_err(f"后端进程提前退出 (exit={proc.returncode})，冒烟失败")
                return False
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", timeout=2
                ) as resp:
                    if resp.status == 200:
                        log_ok(f"后端冒烟通过 (HTTP 200, port {port})")
                        return True
            except Exception:
                time.sleep(0.5)
        log_err(f"后端冒烟超时（{BACKEND_BOOT_TIMEOUT}s 内未就绪）")
        return False
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def expected_mcp_tool_count() -> int:
    """从工具定义派生工具数，供冒烟测试比对（避免把数字写死而随版本过时）。

    用源码 AST 取值而非 import：构建脚本跑在系统 Python 下，未必装齐
    `GalTransl.mcp_tools` 的运行时依赖；AST 只读字面量，无副作用。
    只读工具是 `MCP_TOOL_DEFS = [...]`（带类型注解，故为 AnnAssign），
    写工具另在 `_WRITE_TOOL_DEFS` 里定义后经 `.extend` 追加，两者都要计入。
    """
    source = ROOT / "GalTransl" / "mcp_tools.py"
    if not source.exists():
        return 0
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except Exception as exc:
        log_warn(f"解析 mcp_tools.py 失败，跳过工具数比对: {exc}")
        return 0

    def _name_of(node: ast.AST) -> str:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign):
            target = node.target
        else:
            return ""
        return target.id if isinstance(target, ast.Name) else ""

    lists: Dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.List):
            name = _name_of(node)
            if name:
                lists[name] = len(node.value.elts)

    total = lists.get("MCP_TOOL_DEFS", 0)
    # 只认**模块级直接语句**形态的 `MCP_TOOL_DEFS.extend(<字面量列表名>)`。
    # 用 tree.body 而非 ast.walk：嵌在循环/条件里的 extend 执行次数不定，字数算不准。
    extend_targets: List[str] = []
    for node in tree.body:
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr == "extend"
            and isinstance(node.value.func.value, ast.Name)
            and node.value.func.value.id == "MCP_TOOL_DEFS"
            and node.value.args
            and isinstance(node.value.args[0], ast.Name)
        ):
            extend_targets.append(node.value.args[0].id)

    # 一致性哨兵：任何非「字面量 + 单个模块级 extend(字面量)」的写法（`+=`、append、
    # 循环内 extend、推导式等）都会让推算**偏低**，此时宁可返回 0（= 跳过比对）也不能
    # 拿错值去判构建成败——用猜出来的数字报"工具数过时"比不检查更糟。
    allowed_extends = {
        id(node.value)
        for node in tree.body
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
        and node.value.func.attr == "extend"
        and isinstance(node.value.func.value, ast.Name)
        and node.value.func.value.id == "MCP_TOOL_DEFS"
        and node.value.args
        and isinstance(node.value.args[0], ast.Name)
    }
    if len(extend_targets) > 1 or any(name not in lists for name in extend_targets):
        log_warn("mcp_tools.py 的工具追加写法无法可靠派生工具数，跳过比对")
        return 0
    for node in ast.walk(tree):
        if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            if node.target.id == "MCP_TOOL_DEFS":
                log_warn("mcp_tools.py 用了 `+=` 追加工具，无法可靠派生工具数，跳过比对")
                return 0
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("append", "insert", "extend") and isinstance(node.func.value, ast.Name):
                if node.func.value.id == "MCP_TOOL_DEFS" and id(node) not in allowed_extends:
                    log_warn("mcp_tools.py 的工具追加不是模块级 extend(字面量)，无法可靠派生工具数，跳过比对")
                    return 0
    # 名字存在但不是字面量列表（如推导式/条件构造）时，lists 里不会有它
    if "MCP_TOOL_DEFS" not in lists:
        log_warn("mcp_tools.py 的 MCP_TOOL_DEFS 不是字面量列表，无法派生工具数，跳过比对")
        return 0
    return total + sum(lists[name] for name in extend_targets)


def _check_instructions_doc_ships(instructions: str) -> bool:
    """校验 instructions 点名的文档确实随包分发（返回 False 即阻断构建）。

    冒烟以发布根目录为 cwd 启动 MCP（见 `smoke_test_mcp` 的 `cwd=BUILD_DIR`），
    故文案里的相对路径就是「发布根目录下」的路径：文案点名而包里没有，
    等于给外接 agent 一条读不到的路径（0.6.0 曾如此：skills/ 未随包复制）。
    """
    # 路径字符集限定 ASCII：`\w` 是 Unicode 感知的，会把「程序目录下skills/…」里的中文一起吃进来
    referenced = re.findall(r"[A-Za-z0-9_./-]*skills/[A-Za-z0-9_./-]+\.md", instructions)
    if not referenced:
        log_warn("instructions 未点名 skills 文档路径，跳过随包校验（口径变化时同步本检查）")
        return True
    base = BUILD_DIR.resolve()
    for rel in referenced:
        target = (base / rel).resolve()
        # 越界（前导 / 或 ../）与「只是个同名目录」都不算随包分发，分别报错便于定位
        if target == base or not target.is_relative_to(base):
            log_err(f"MCP 冒烟失败：instructions 点名的 {rel} 越出发布目录（随包分发缺失）")
            return False
        if not target.is_file():
            log_err(f"MCP 冒烟失败：instructions 点名的 {rel} 在发布目录里不是文件（随包分发缺失）")
            return False
    return True


def smoke_test_mcp() -> bool:
    """用 stdio 发一次 initialize，验证 MCP exe 能完成协议握手。

    写入请求后主动关闭 stdin：stdio 传输以 EOF 表示会话结束，服务端处理完队列中的
    请求即退出，故可直接用 communicate 收集响应（无需读线程 + 超时兜底）。
    握手超时按热启动重试一次：首次运行含 onefile 解压与 Defender 首扫开销
    （理由详见 MCP_SMOKE_TIMEOUT 注释）。
    """
    log_info("═══ MCP 服务冒烟测试 ═══")
    exe = BUILD_DIR / "backend" / mcp_exe_name()
    if not exe.exists():
        log_warn("MCP exe 不在发布目录，跳过冒烟测试")
        return True

    request = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "build-smoke", "version": "1.0"},
        },
    }) + "\n"
    proc = None
    out = ""
    try:
        for attempt in (1, 2):
            proc = subprocess.Popen(
                [str(exe)],
                cwd=str(BUILD_DIR),  # 与后端一致：以发布根目录为 cwd 验证资源定位
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            try:
                proc.stdin.write(request)
                proc.stdin.flush()
                time.sleep(0.3)  # 给服务端读取的时间，避免关闭 stdin 过快导致请求丢失
                proc.stdin.close()
                out, _ = proc.communicate(timeout=MCP_SMOKE_TIMEOUT)
                break
            except subprocess.TimeoutExpired:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()  # 回收子进程，避免残留
                if attempt == 1:
                    # 系统级开销导致的误报，热启动重试排除
                    log_warn("MCP 冒烟首次超时（疑似新 exe 解压/首扫开销），热启动重试一次")
                    continue
                log_err("MCP 冒烟失败：热启动重试后握手仍超时")
                return False
        lines = (out or "").strip().splitlines()
        if not lines:
            log_err("MCP 冒烟失败：无响应输出")
            return False
        payload = json.loads(lines[0])
        # 先看 JSON-RPC 层错误：否则服务端回 error 时 result 为空，
        # 会被下面误报成「缺少 tools 能力」，掩盖真因（如协议版本不支持）
        rpc_error = payload.get("error")
        if rpc_error:
            log_err(
                f"MCP 冒烟失败：initialize 返回 JSON-RPC 错误 "
                f"[{rpc_error.get('code')}] {rpc_error.get('message')}"
            )
            return False
        result = payload.get("result") or {}
        if "tools" not in (result.get("capabilities") or {}):
            log_err(f"MCP 冒烟失败：响应缺少 tools 能力 → {lines[0][:200]}")
            return False
        # 约束文案是 agent 侧安全契约的一部分（写工具边界/H 门禁/路径白名单），
        # 打包版漏带会让外接 agent 失去这些提示，故与握手一并断言
        instructions = result.get("instructions") or ""
        if not instructions.strip():
            log_err("MCP 冒烟失败：initialize 未回带 instructions（约束文案丢失）")
            return False
        # instructions 里的工具数若与实际定义脱节，会让 agent 误判自身能力
        expected_count = expected_mcp_tool_count()
        if not expected_count:
            # 派生失败时不阻断构建（可能只是 mcp_tools.py 结构变了），但要显式告警，
            # 否则这条比对会静默失效而没人发现
            log_warn("无法从 mcp_tools.py 派生工具数，跳过 instructions 工具数比对")
        elif not re.search(rf"（\s*{expected_count}\s*个工具", instructions):
            # 用「（N 个工具」这一具体格式，而非宽松的「N 个」子串：
            # 后者下 expected=11 会命中「11 个只读」而误判通过
            log_err(
                f"MCP 冒烟失败：instructions 未声明 {expected_count} 个工具（口径过时）"
                f" → {instructions[:120]}"
            )
            return False
        if not _check_instructions_doc_ships(instructions):
            return False
        log_ok(
            f"MCP 冒烟通过 (protocolVersion={result.get('protocolVersion')}, "
            f"instructions={len(instructions)} 字)"
        )
        return True
    except Exception as exc:
        log_err(f"MCP 冒烟异常: {type(exc).__name__}: {exc}")
        return False
    finally:
        if proc and proc.poll() is None:
            proc.kill()


# ─── 扫描插件隐式导入 ────────────────────────────────────

def scan_plugin_hidden_imports() -> list[str]:
    """扫描 plugins/*.py 中的第三方 import"""
    stdlib = set(getattr(sys, "stdlib_module_names", ()))
    stdlib.update({"__future__", "typing_extensions"})
    skip_roots = {"GalTransl", "plugins"}
    discovered: set[str] = set()

    for py_file in PLUGINS_DIR.rglob("*.py"):
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level and node.level > 0:
                    continue
                if not node.module:
                    continue
                names = [node.module]
            else:
                continue
            for name in names:
                root = name.split(".", 1)[0]
                if not root or root in skip_roots or root in stdlib:
                    continue
                discovered.add(root)
    return sorted(discovered)


# ─── 预检 (preflight) ───────────────────────────────────

def preflight(args) -> None:
    """构建前集中校验环境与参数，一次性报出缺失项（P2-1 / P1-2 / P2-4）。"""
    problems: list[str] = []

    # Python 版本要求：项目统一使用 3.12+
    if sys.version_info < (3, 12):
        # 打印实际命中的解释器路径，便于排查 py 启动器/shebang 选错版本的环境歧义
        log_debug(f"当前解释器: {sys.executable} (Python {sys.version_info.major}.{sys.version_info.minor})")
        problems.append(
            f"需要 Python 3.12+（当前 {sys.version_info.major}.{sys.version_info.minor}），"
            f"实际解释器: {sys.executable}，"
            f"请用 `py -3.12 build_release_py312.py` 运行"
        )

    # 后端版本解析（P1-2）：解析失败即阻断，避免静默产出 GalTransl__win
    if not VERSION:
        problems.append("无法从 GalTransl/__init__.py 解析 GALTRANSL_VERSION，请检查格式")

    # 参数互斥（P2-4）：同时跳过前后端且无既有产物会产生空壳包
    if args.skip_fe and args.skip_be:
        problems.append("--skip-fe 与 --skip-be 不能同时使用（会产出空壳包）")

    # 关键工具/依赖预检（P2-1）
    if not args.skip_be and not (ROOT / "requirements.txt").exists():
        problems.append("缺少 requirements.txt")
    if not args.skip_be and not (ROOT / "run_mcp_server.py").exists():
        problems.append("缺少 run_mcp_server.py（MCP 服务入口）")
    if not args.skip_fe:
        if not (DESKTOP_DIR / "package.json").exists():
            problems.append("缺少 desktop/package.json")
        if not _check_tool("cargo"):
            log_warn("未检测到 Rust/cargo 工具链，前端将无法编译（若已有 exe 可加 --skip-fe）")

    if problems:
        log_err("构建前置检查未通过:")
        for p in problems:
            log_err(f"  - {p}")
        sys.exit(1)

    # 前后端版本一致性（P1-2）：不一致时警告，便于发现双版本失配
    fe_ver = get_frontend_version()
    if fe_ver and fe_ver != VERSION:
        log_warn(f"前后端版本不一致: 后端 v{VERSION} vs 前端 v{fe_ver}（发布包名以后端为准）")

    # package.json / package-lock.json 版本漂移（P1-2 补充）：同为警告级，不阻断。
    # lock 的项目版本分顶层与 packages[""] 两处，两处齐全且均与后端一致才算通过
    pkg_ver = get_pkg_json_version()
    if pkg_ver and pkg_ver != VERSION:
        log_warn(f"前后端版本不一致: 后端 v{VERSION} vs desktop/package.json v{pkg_ver}")

    lock_vers = get_lock_versions()
    if len(lock_vers) != 2 or not all(lock_vers):
        log_warn('desktop/package-lock.json 项目版本字段缺失或解析失败（应含顶层与 packages[""] 两处 version）')
    elif any(v != VERSION for v in lock_vers):
        log_warn(f"前后端版本不一致: 后端 v{VERSION} vs desktop/package-lock.json v{'/'.join(lock_vers)}")


# ─── 主流程 ─────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="GalTransl 发布版构建脚本")
    parser.add_argument("--skip-fe", action="store_true", help="跳过前端构建")
    parser.add_argument("--skip-be", action="store_true", help="跳过后端构建")
    parser.add_argument("--clean", action="store_true", help="构建前清理")
    parser.add_argument("--no-zip", action="store_true", help="不创建 zip")
    parser.add_argument("--no-smoke", action="store_true", help="跳过构建后后端冒烟测试")
    parser.add_argument("--allow-incomplete", action="store_true", help="允许产物不完整仍继续")
    parser.add_argument("--no-deps-cache", action="store_true", help="禁用 venv 依赖缓存（强制重建）")
    args = parser.parse_args()

    # 日志初始化：写入 release/logs/build_<时间戳>.log
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    log_dir = RELEASE_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    _setup_logging(log_dir / f"build_{ts}.log")

    log_info(f"GalTransl v{VERSION} 发布版构建")
    log_info(f"输出目录: {RELEASE_DIR}")
    log_info(f"构建日志: {log_dir / f'build_{ts}.log'}")

    # 集中预检（环境/版本/参数）
    preflight(args)

    if args.clean:
        clean()

    # 前端
    if not args.skip_fe:
        frontend_exe = build_frontend()
    else:
        frontend_exe = find_frontend_exe()
        if frontend_exe:
            log_info(f"已有前端 exe: {frontend_exe}")
        else:
            log_warn("未找到前端 exe（产物将不完整，组装阶段会拦截）")

    # 后端
    if not args.skip_be:
        backend_exe = build_backend(no_deps_cache=args.no_deps_cache)
    else:
        backend_exe = find_backend_exe()
        if not backend_exe:
            log_err("跳过后端但未找到已有 exe")
            sys.exit(1)
        log_info(f"已有后端 exe: {backend_exe}")

    # MCP 服务（外部 agent 接入）：复用后端构建 venv
    if not args.skip_be:
        mcp_exe = build_mcp()
    else:
        mcp_exe = find_mcp_exe()
        if mcp_exe:
            log_info(f"已有 MCP exe: {mcp_exe}")
        else:
            log_warn("跳过构建但未找到 MCP exe（产物将不完整，组装阶段会拦截）")

    # 组装 + 完整性校验（P0-4）
    assemble_release(frontend_exe, backend_exe, mcp_exe, allow_incomplete=args.allow_incomplete)

    # 后端冒烟测试（P0-1）：确保产物可运行
    if not args.no_smoke and backend_exe and not smoke_test_backend():
        log_err("后端冒烟测试失败：产物可能无法运行")
        sys.exit(1)

    # MCP 冒烟测试：确保 exe 能完成 MCP 协议握手
    if not args.no_smoke and mcp_exe and not smoke_test_mcp():
        log_err("MCP 冒烟测试失败：产物可能无法运行")
        sys.exit(1)

    # 压缩 + 外置 Agent 包
    agent_zip_paths: list[Path] = []
    if not args.no_zip:
        create_zip()
        agent_zip_paths = build_agent_packages(
            mcp_exe, allow_incomplete=args.allow_incomplete
        )

    log_ok("构建完成!")
    log_info(f"   发布目录: {BUILD_DIR}")
    if not args.no_zip:
        log_info(f"   主压缩包: {RELEASE_DIR / ZIP_NAME}")
        for path in agent_zip_paths:
            log_info(f"   Agent 包: {path}")

    # 清理 PyInstaller 临时产出（P1-3：仅本次构建产生的 dist/build）
    # 本次构建一定生成了 ROOT/dist 与 ROOT/build；skip-be 复用 exe 时不清理 dist。
    if not args.skip_be:
        for tmp_dir in [ROOT / "dist", ROOT / "build"]:
            if tmp_dir.exists():
                shutil.rmtree(tmp_dir)
                log_info(f"清理临时目录: {tmp_dir}")


if __name__ == "__main__":
    main()
