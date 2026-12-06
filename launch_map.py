"""桌面快捷启动器：默认打开本地 Web 选点工作台，也支持 --cli 走终端交互。"""

from __future__ import annotations

import os
import subprocess
import sys
import traceback
import webbrowser
from pathlib import Path

sys.dont_write_bytecode = True

for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(errors="replace")
        except Exception:  # noqa: BLE001
            pass

IS_FROZEN = bool(getattr(sys, "frozen", False))
APP_DIR = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
SCRIPTS_DIR = BUNDLE_DIR / "scripts"
WEB_SCRIPT = SCRIPTS_DIR / "web_app.py"
BUILD_SCRIPT = SCRIPTS_DIR / "build_map.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def prompt_text(label: str, default: str = "", required: bool = False) -> str:
    """读取用户输入，支持默认值与必填校验。"""
    suffix = f" [默认: {default}]" if default else ""
    while True:
        val = input(f"{label}{suffix}: ").strip()
        if not val and default:
            return default
        if val or not required:
            return val
        print("  此项不能为空，请重新输入。")


def run_cli_interactive() -> int:
    print("=" * 56)
    print("  工程地震与活动断裂查询 - 终端快捷模式")
    print("  二次开发署名：香香鲜奶包")
    print("  提示：坐标默认按 WGS84 / CGCS2000 解析")
    print("=" * 56)
    print()

    city = prompt_text("请输入场地名或区/县名（如 唐山 / 长安区）", required=True)
    province = prompt_text("所属省份（可选，用于重名消歧，回车跳过）")
    lon = prompt_text("指定经度 WGS84/CGCS2000（支持十进制度或度分秒，回车自动按地名解析）")
    lat = ""
    coord_crs = "wgs84"
    if lon:
        lat = prompt_text("指定纬度 WGS84/CGCS2000", required=True)
        crs_c = prompt_text("输入坐标系 (1=WGS84/CGCS2000, 2=GCJ-02)", default="1")
        coord_crs = "gcj02" if crs_c == "2" else "wgs84"

    eq_radius = prompt_text("地震查询半径 (km)", default="150")
    flt_radius = prompt_text("全新世断裂核查半径 (km)", default="10")
    min_mag = prompt_text("最低震级 (M≥)", default="3.0")
    major_mag = prompt_text("历史强震阈值 (M≥)", default="4.7")
    start_year = prompt_text("起始年份", default="1900")

    out_dir = APP_DIR / "outputs" / f"{city}_map"
    build_argv = [
        city, "--mode", "engineering",
        "--eq-radius", eq_radius,
        "--fault-radius", flt_radius,
        "--min-mag", min_mag,
        "--major-mag", major_mag,
        "--start-year", start_year,
        "--offline", "--out", str(out_dir),
    ]
    if province:
        build_argv.extend(["--province", province])
    if lon and lat:
        build_argv.extend(["--lon", lon, "--lat", lat, "--coord-crs", coord_crs])

    print("\n正在查询数据并生成分布图...\n")
    if IS_FROZEN:
        import build_map as bm

        rc = bm.main(build_argv)
        if rc != 0:
            return rc
    else:
        cmd = [sys.executable, "-B", str(BUILD_SCRIPT), *build_argv]
        proc = subprocess.run(cmd, cwd=str(APP_DIR))
        if proc.returncode != 0:
            return proc.returncode

    html_files = sorted(out_dir.glob("*.html"))
    if html_files:
        target = html_files[0]
        print(f"\n[完成] 已生成: {target}")
        try:
            os.startfile(str(target))
        except OSError:
            webbrowser.open(target.as_uri())
    return 0


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--cli" in args:
        code = run_cli_interactive()
        input("\n按回车键退出...")
        return code

    if IS_FROZEN:
        import web_app

        return web_app.main(args)

    proc = subprocess.run([sys.executable, "-B", str(WEB_SCRIPT), *args], cwd=str(APP_DIR))
    return proc.returncode


if __name__ == "__main__":
    try:
        exit_code = main()
        if IS_FROZEN and exit_code:
            input("\n程序异常退出，按回车键关闭窗口...")
        sys.exit(exit_code)
    except KeyboardInterrupt:
        print("\n已退出。")
        sys.exit(0)
    except Exception:
        traceback.print_exc()
        if IS_FROZEN:
            input("\n启动失败，按回车键关闭窗口...")
        sys.exit(1)
