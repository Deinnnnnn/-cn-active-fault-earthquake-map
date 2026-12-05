"""一键将本项目打包为 Windows 单文件独立启动器（SeismicFaultWorkbench.exe）。"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

ROOT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT_DIR / "scripts"
ENTRY_SCRIPT = ROOT_DIR / "launch_map.py"
TEMPLATE_HTML = SCRIPTS_DIR / "template.html"
EXE_NAME = "SeismicFaultWorkbench"


def build_pyinstaller_cmd(
    python_exe: str,
    dist_dir: Path,
    work_dir: Path,
    spec_dir: Path,
    name: str = EXE_NAME,
) -> list[str]:
    """构造 PyInstaller 单文件打包命令（显式携带 scripts 模块与 template.html）。"""
    sep = ";" if os.name == "nt" else ":"
    return [
        python_exe,
        "-B",
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--console",
        "--name",
        name,
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir),
        "--specpath",
        str(spec_dir),
        "--paths",
        str(SCRIPTS_DIR),
        "--add-data",
        f"{TEMPLATE_HTML}{sep}scripts",
        "--hidden-import",
        "web_app",
        "--hidden-import",
        "build_map",
        "--hidden-import",
        "boundary_datav",
        str(ENTRY_SCRIPT),
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="构建单文件独立 exe 启动器")
    ap.add_argument(
        "--dist-dir",
        default=str(ROOT_DIR),
        help="输出 exe 的目录（默认放在项目根目录，便于直接双击运行）",
    )
    ap.add_argument("--name", default=EXE_NAME, help="输出的 exe 文件名（不含扩展名）")
    args = ap.parse_args(argv)

    dist_dir = Path(args.dist_dir).resolve()
    dist_dir.mkdir(parents=True, exist_ok=True)

    check = subprocess.run(
        [sys.executable, "-B", "-c", "import PyInstaller"],
        capture_output=True,
        text=True,
    )
    if check.returncode != 0:
        print(
            "[error] 当前 Python 环境未安装 PyInstaller。\n"
            "请先安装：py -3.13 -m pip install pyinstaller",
            file=sys.stderr,
        )
        return 1

    with tempfile.TemporaryDirectory(prefix="seismic-exe-build-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        work_dir = tmp_path / "work"
        spec_dir = tmp_path / "spec"
        cmd = build_pyinstaller_cmd(
            sys.executable, dist_dir=dist_dir, work_dir=work_dir, spec_dir=spec_dir, name=args.name
        )
        print("开始打包:", " ".join(cmd))
        proc = subprocess.run(cmd, cwd=str(ROOT_DIR))
        if proc.returncode != 0:
            return proc.returncode

    suffix = ".exe" if os.name == "nt" else ""
    out_file = dist_dir / f"{args.name}{suffix}"
    if not out_file.is_file():
        print(f"[error] 未找到打包产物: {out_file}", file=sys.stderr)
        return 1

    size_mb = out_file.stat().st_size / (1024 * 1024)
    print(f"[done] 打包成功: {out_file} ({size_mb:.2f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
