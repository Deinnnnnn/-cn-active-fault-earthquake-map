"""桌面快捷启动器：默认打开本地 Web 选点工作台，也支持 --cli 走终端交互。"""

from __future__ import annotations

import os
import subprocess
import sys
import webbrowser
from pathlib import Path

sys.dont_write_bytecode = True

ROOT_DIR = Path(__file__).resolve().parent
WEB_SCRIPT = ROOT_DIR / "scripts" / "web_app.py"
BUILD_SCRIPT = ROOT_DIR / "scripts" / "build_map.py"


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

    out_dir = ROOT_DIR / "outputs" / f"{city}_map"
    cmd = [
        sys.executable, "-B", str(BUILD_SCRIPT),
        city, "--mode", "engineering",
        "--eq-radius", eq_radius,
        "--fault-radius", flt_radius,
        "--min-mag", min_mag,
        "--major-mag", major_mag,
        "--start-year", start_year,
        "--offline", "--out", str(out_dir),
    ]
    if province:
        cmd.extend(["--province", province])
    if lon and lat:
        cmd.extend(["--lon", lon, "--lat", lat, "--coord-crs", coord_crs])

    print("\n正在查询数据并生成分布图...\n")
    proc = subprocess.run(cmd, cwd=str(ROOT_DIR))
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


def main() -> int:
    if "--cli" in sys.argv:
        code = run_cli_interactive()
        input("\n按回车键退出...")
        return code

    proc = subprocess.run([sys.executable, "-B", str(WEB_SCRIPT)], cwd=str(ROOT_DIR))
    return proc.returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已退出。")
        sys.exit(0)
