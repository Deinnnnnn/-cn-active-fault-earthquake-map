#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""区域地震与活动断裂工程查询工具 - 本地轻量 Web 工作台（零第三方依赖）。"""

from __future__ import annotations

import argparse
import datetime
import functools
import json
import mimetypes
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import boundary_datav  # noqa: E402
import build_map as bm  # noqa: E402

ROOT_DIR = bm.ROOT_DIR
OUTPUT_ROOT = os.path.join(ROOT_DIR, "outputs")
REPORT_TMPL_PATH = os.path.join(bm.DATA_DIR, "report_template.json")
_QUERY_LOCK = threading.Lock()
_FAULT_CACHE_LOCK = threading.Lock()
_FAULT_CACHE = {"mtime_ns": None, "size": None, "faults": None}


def get_cached_faults_wgs84():
    """带文件变更校验的断层库内存缓存，供选点地图快速裁剪参考断层。"""
    path = bm.LOCAL_FAULT_PATH
    if not os.path.isfile(path):
        with _FAULT_CACHE_LOCK:
            _FAULT_CACHE["mtime_ns"] = None
            _FAULT_CACHE["size"] = None
            _FAULT_CACHE["faults"] = None
        return None
    try:
        st = os.stat(path)
    except OSError:
        return None
    if st.st_size <= 1_000_000:
        return None
    with _FAULT_CACHE_LOCK:
        if (
            _FAULT_CACHE["faults"] is not None
            and _FAULT_CACHE["mtime_ns"] == st.st_mtime_ns
            and _FAULT_CACHE["size"] == st.st_size
        ):
            return _FAULT_CACHE["faults"]
        try:
            parsed = bm.parse_faults(path)
        except Exception:  # noqa: BLE001
            parsed = []
        valid = bool(parsed) and all(
            len(seg.get("coords") or []) >= 2
            and all(bm._is_valid_wgs84_coord(p[0], p[1]) for p in (seg.get("coords") or []))
            for seg in parsed
        )
        if not valid:
            _FAULT_CACHE["mtime_ns"] = None
            _FAULT_CACHE["size"] = None
            _FAULT_CACHE["faults"] = None
            return None
        _FAULT_CACHE["mtime_ns"] = st.st_mtime_ns
        _FAULT_CACHE["size"] = st.st_size
        _FAULT_CACHE["faults"] = parsed
        return parsed

DEFAULT_REPORT_NOTES = (
    "（1）根据“《工程勘察通用规范》GB 55017—2021 第 6.1.3 条：场地地震效应评价应在搜集场地地震历史资料和地质资料的基础上结合工程情况进行。”故勘察单位需开展“地震历史”调查。\n"
    "（2）根据“《工程场地地震安全性评价》GB 17741—2025 第5章节 区域地震活动性和地震构造评价 第 5.1.1 条：区域范围取对工程场地地震安全性评价有影响的范围,应不小于工程场地外延150km。”故历史地震的搜索范围限定在了150km。\n"
    "（3）根据“《工程场地地震安全性评价》GB 17741—2025 第5.2.1 b) 条：……震级大于或等于4.7（3/4）级破坏性地震事件……”故将历史强震定为4.7级。此外，“地震活动断层探察数据中心”亦采用该等级作为强震判定界限。"
)

DEFAULT_REPORT_BODY = (
    "根据{{统计口径}}，{{查询区域}}自{{统计开始时间}}至{{统计截止时间}}以来，"
    "历史上遭遇M≥{{搜索下限值}}级的有感地震共{{历史地震次数}}次，"
    "其中M≥{{强震阈值}}级的破坏性历史强震共{{历史强震次数}}次（最大震级M{{最大震级}}），详见下表。"
)


def build_report_source_info(source_status, eq_radius_km):
    """根据本次查询各数据源真实状态，构建报告统计口径与完整性提示。"""
    st = source_status or {}
    source_meta = [
        ("afdc", "地震活动断层探察数据中心（AFDC）"),
        ("usgs", "USGS"),
        ("cenc", "国家地震台网（CENC）"),
        ("local_csv", "导入官方地震目录"),
    ]
    ok_labels = []
    failed_details = []
    skipped_details = []

    for key, label in source_meta:
        item = st.get(key) or {}
        status = item.get("status")
        err = str(item.get("error") or "").strip()
        if status == "ok":
            ok_labels.append(label)
        elif status == "failed":
            failed_details.append("%s获取失败%s" % (label, ("（%s）" % err) if err else ""))
        elif status == "skipped":
            if key == "afdc":
                skipped_details.append("%s按查询起始年份跳过（仅覆盖1970年前）" % label)
            else:
                skipped_details.append("%s按查询规则跳过" % label)

    if len(ok_labels) >= 2:
        has_local = "导入官方地震目录" in ok_labels
        suffix = "地震目录融合统计" if has_local else "公开地震目录融合统计"
        caliber = "%s%s（场地外延%gkm半径范围内的天然构造地震）" % (
            "、".join(ok_labels), suffix, eq_radius_km
        )
    elif len(ok_labels) == 1:
        suffix = "统计" if ok_labels[0] == "导入官方地震目录" else "公开地震目录统计"
        caliber = "%s%s（场地外延%gkm半径范围内的天然构造地震）" % (
            ok_labels[0], suffix, eq_radius_km
        )
    else:
        caliber = "可用地震目录统计（本次目标地震目录均未成功获取，场地外延%gkm半径范围）" % eq_radius_km

    if failed_details:
        issues = failed_details + skipped_details
        ok_scope = "、".join(ok_labels) if ok_labels else "无可用地震目录"
        integrity_notice = (
            "【数据完整性提示：本次查询存在目录异常或未覆盖（%s），统计结果不完整，"
            "当前统计次数（含0次）仅反映已成功获取目录（%s）的命中情况，不可视为场地周边实际无历史地震。】"
            % ("；".join(issues), ok_scope)
        )
    elif skipped_details:
        ok_scope = "、".join(ok_labels) if ok_labels else "可用目录"
        integrity_notice = "【来源说明：%s；本次统计基于已成功查询的%s。】" % (
            "；".join(skipped_details), ok_scope
        )
    else:
        integrity_notice = ""

    return {
        "caliber": caliber,
        "integrity_notice": integrity_notice,
        "ok_sources": ok_labels,
        "failed_sources": failed_details,
        "skipped_sources": skipped_details,
        "incomplete": bool(failed_details),
    }


def load_report_template():
    """读取本地持久化的报告模板配置（缺失或异常时返回默认配置）。"""
    if os.path.exists(REPORT_TMPL_PATH):
        try:
            with open(REPORT_TMPL_PATH, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return {
                    "notes": str(data.get("notes") or DEFAULT_REPORT_NOTES),
                    "body": str(data.get("body") or DEFAULT_REPORT_BODY),
                }
        except Exception:  # noqa: BLE001
            pass
    return {"notes": DEFAULT_REPORT_NOTES, "body": DEFAULT_REPORT_BODY}


def save_report_template(notes, body):
    """保存报告模板配置至 data/report_template.json。"""
    os.makedirs(bm.DATA_DIR, exist_ok=True)
    payload = {
        "notes": str(notes if notes is not None else DEFAULT_REPORT_NOTES),
        "body": str(body if body is not None else DEFAULT_REPORT_BODY),
        "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(REPORT_TMPL_PATH, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return payload

WORKBENCH_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>区域地震与活动断裂工程查询工作台 · 香香鲜奶包</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
  :root{
    --bg:#080c13;
    --panel:#0e141f;
    --panel2:#131b28;
    --panel3:#182233;
    --line:rgba(148,179,214,.14);
    --line2:rgba(148,179,214,.08);
    --line-hi:rgba(56,189,248,.42);
    --fg:#eef4fb;
    --dim:#a9bbd0;
    --dim2:#72869d;
    --accent:#38bdf8;
    --accent-d:#2563eb;
    --amber:#f59e0b;
    --red:#f43f5e;
    --green:#34d399;
    --r:12px;
    --elev:0 16px 40px rgba(0,0,0,.52);
    --glass:linear-gradient(180deg,rgba(20,28,40,.92),rgba(11,16,24,.94));
  }
  *{box-sizing:border-box}
  html,body{
    margin:0;height:100%;
    font-family:"Microsoft YaHei","PingFang SC","Hiragino Sans GB",system-ui,-apple-system,sans-serif;
    background:var(--bg);color:var(--fg);overflow:hidden;
    -webkit-font-smoothing:antialiased;
  }

  /* 统一暗色滚动条 */
  ::-webkit-scrollbar{width:7px;height:7px}
  ::-webkit-scrollbar-track{background:transparent}
  ::-webkit-scrollbar-thumb{background:rgba(148,179,214,.18);border-radius:4px;border:1px solid transparent;background-clip:padding-box}
  ::-webkit-scrollbar-thumb:hover{background:rgba(148,179,214,.32);background-clip:padding-box}

  /* ============ 整体骨架 ============ */
  .wrap{display:flex;height:100%;width:100%}
  .side{
    width:316px;flex:0 0 316px;height:100%;overflow-y:auto;overflow-x:hidden;
    background:linear-gradient(180deg,#111824 0%,#0d131d 55%,#0a0f17 100%);
    border-right:1px solid var(--line);
    padding:0 0 18px;display:flex;flex-direction:column;gap:12px;
    box-shadow:10px 0 32px rgba(0,0,0,.38);z-index:20;
  }
  .side > *{flex:0 0 auto}
  .wrap.collapsed .side{display:none}
  .main{flex:1 1 auto;position:relative;display:flex;flex-direction:column;min-width:0;background:var(--bg)}

  /* ============ 左侧品牌页眉 ============ */
  .brand{
    position:relative;padding:14px 16px 13px;border-bottom:1px solid var(--line);
    background:linear-gradient(155deg,rgba(56,189,248,.11) 0%,rgba(56,189,248,.02) 60%,transparent 100%);
  }
  .brand:before{
    content:"";position:absolute;left:0;top:0;bottom:0;width:3px;
    background:linear-gradient(180deg,var(--accent),var(--accent-d));
  }
  .brand-top{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:4px}
  .eyebrow{
    font-size:10px;letter-spacing:1.8px;color:var(--accent);font-weight:700;
    text-transform:uppercase;opacity:.92;
  }
  .brand h1{margin:0;font-size:17px;font-weight:700;letter-spacing:.3px;color:#fff;line-height:1.3}
  .brand h1 em{font-style:normal;color:var(--accent)}
  .brand-sub{margin-top:4px;font-size:11.5px;color:var(--dim2);letter-spacing:.3px}
  .brand-sub b{color:var(--dim);font-weight:600}
  .side-body{padding:0 14px;display:flex;flex-direction:column;gap:11px}

  /* ============ 顶部导航栏 ============ */
  .topbar{
    height:50px;flex:0 0 50px;
    background:linear-gradient(180deg,#101723 0%,#0c111a 100%);
    border-bottom:1px solid var(--line);
    display:flex;align-items:center;justify-content:space-between;
    padding:0 14px;gap:12px;z-index:15;
  }
  .top-left{display:flex;align-items:center;gap:10px;min-width:0;flex:1}
  .top-pill{
    display:inline-flex;align-items:center;gap:7px;min-width:0;
    padding:5px 11px;border-radius:999px;
    background:rgba(255,255,255,.035);border:1px solid var(--line);
    font-size:12px;color:var(--dim);max-width:100%;
  }
  .top-pill .dot{
    width:7px;height:7px;border-radius:50%;flex:0 0 7px;
    background:var(--accent);box-shadow:0 0 8px var(--accent);
  }
  .top-pill .title{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#dbe7f4}

  /* 分段控制 Tabs */
  .tabs-wrap{display:flex;align-items:center;gap:8px;flex:0 0 auto}
  .seg-tabs{
    display:inline-flex;align-items:center;gap:3px;padding:3px;
    border-radius:10px;background:rgba(5,9,15,.65);border:1px solid var(--line);
  }
  .seg-tabs .tab-btn{
    display:inline-flex;align-items:center;gap:6px;
    font:inherit;font-size:12px;font-weight:500;
    padding:5px 11px;border-radius:7px;border:0;
    background:transparent;color:var(--dim);cursor:pointer;
    white-space:nowrap;transition:all .16s ease;
  }
  .seg-tabs .tab-btn .step-n{
    display:inline-flex;align-items:center;justify-content:center;
    width:16px;height:16px;border-radius:50%;font-size:10px;font-weight:700;
    background:rgba(255,255,255,.08);color:var(--dim);font-variant-numeric:tabular-nums;
  }
  .seg-tabs .tab-btn:hover:not(:disabled){color:#fff;background:rgba(255,255,255,.06)}
  .seg-tabs .tab-btn.on{
    background:linear-gradient(135deg,#38bdf8,#0ea5e9);color:#06121d;font-weight:700;
    box-shadow:0 2px 10px rgba(56,189,248,.32);
  }
  .seg-tabs .tab-btn.on .step-n{background:rgba(6,18,29,.22);color:#06121d}
  .seg-tabs .tab-btn:disabled{opacity:.38;cursor:not-allowed}

  /* ============ 按钮系统 ============ */
  .btn{
    display:inline-flex;align-items:center;justify-content:center;gap:6px;
    font:inherit;font-size:12px;font-weight:500;
    padding:7px 12px;border-radius:8px;
    border:1px solid var(--line);background:rgba(255,255,255,.05);
    color:var(--fg);cursor:pointer;white-space:nowrap;
    transition:all .16s ease;text-decoration:none;
  }
  .btn svg{width:14px;height:14px;flex:0 0 14px}
  .btn:hover:not(:disabled){border-color:var(--line-hi);background:rgba(56,189,248,.12);color:#fff}
  .btn:active:not(:disabled){transform:translateY(1px)}
  .btn:disabled{opacity:.45;cursor:not-allowed}
  .btn.sm{padding:5px 9px;font-size:11.5px;border-radius:7px}
  .btn.on{
    background:linear-gradient(135deg,#38bdf8,#0ea5e9);color:#06121d;
    border-color:transparent;font-weight:700;
  }
  .btn.on:hover:not(:disabled){filter:brightness(1.07);color:#06121d;background:linear-gradient(135deg,#38bdf8,#0ea5e9)}
  .btn.pri{
    width:100%;padding:11px 14px;font-size:13.5px;font-weight:700;letter-spacing:.3px;
    border:0;border-radius:10px;color:#fff;
    background:linear-gradient(135deg,#38bdf8 0%,#2563eb 100%);
    box-shadow:0 8px 22px rgba(37,99,235,.35),inset 0 1px 0 rgba(255,255,255,.22);
  }
  .btn.pri:hover:not(:disabled){filter:brightness(1.08);transform:translateY(-1px);box-shadow:0 10px 26px rgba(37,99,235,.46),inset 0 1px 0 rgba(255,255,255,.26)}
  .btn.pri:disabled{opacity:.72;cursor:wait;transform:none}
  .spinner{
    display:none;width:14px;height:14px;border-radius:50%;
    border:2px solid rgba(255,255,255,.32);border-top-color:#fff;
    animation:spin .75s linear infinite;
  }
  .btn.pri.loading .spinner{display:inline-block}
  .btn.pri.loading .btn-ico{display:none}
  @keyframes spin{to{transform:rotate(360deg)}}

  /* ============ 卡片与表单 ============ */
  .card{
    background:var(--panel2);border:1px solid var(--line);border-radius:var(--r);
    padding:12px 13px;box-shadow:0 6px 18px rgba(0,0,0,.22);
  }
  .ct{
    font-size:12.5px;font-weight:700;color:var(--fg);margin:0 0 10px;
    display:flex;align-items:center;justify-content:space-between;gap:6px;
  }
  .ct-l{display:flex;align-items:center;gap:6px;white-space:nowrap;flex-shrink:0}
  .ct-bar{width:3px;height:13px;border-radius:2px;background:linear-gradient(180deg,var(--accent),var(--accent-d))}
  .ct-step{
    font-size:10px;font-weight:700;color:var(--accent);
    padding:1px 6px;border-radius:999px;background:rgba(56,189,248,.12);
    border:1px solid rgba(56,189,248,.26);font-variant-numeric:tabular-nums;
  }
  .row{display:flex;gap:8px;margin-bottom:9px;align-items:flex-end}
  .row:last-child{margin-bottom:0}
  .col{flex:1;min-width:0}
  label{display:block;font-size:11.5px;color:var(--dim);margin-bottom:4px;font-weight:500}
  input[type=text],input[type=number],select{
    width:100%;height:34px;padding:0 10px;border-radius:8px;
    border:1px solid var(--line);background:rgba(7,11,18,.68);
    color:#fff;font:inherit;font-size:12.5px;outline:none;
    font-variant-numeric:tabular-nums;
    transition:border-color .15s,box-shadow .15s,background .15s;
  }
  input[type=text]::placeholder,input[type=number]::placeholder{color:var(--dim2)}
  input:focus,select:focus{
    border-color:var(--accent);background:rgba(10,18,30,.92);
    box-shadow:0 0 0 3px rgba(56,189,248,.14);
  }
  select option{background:#131b28;color:#fff}
  .row > .btn{height:34px;padding:0 11px}

  /* 带单位后缀的输入框 */
  .field-unit{position:relative}
  .field-unit input{padding-right:34px}
  .field-unit .u{
    position:absolute;right:9px;top:50%;transform:translateY(-50%);
    font-size:11px;color:var(--dim2);pointer-events:none;font-variant-numeric:tabular-nums;
  }

  /* 坐标显示条 */
  .coord-strip{
    display:flex;align-items:center;justify-content:space-between;gap:6px;
    padding:5px 9px;border-radius:8px;margin-top:2px;
    background:rgba(245,158,11,.08);border:1px solid rgba(245,158,11,.24);
  }
  .coord-bar{
    font-size:10.8px;color:#fcd34d;font-variant-numeric:tabular-nums;
    white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-weight:600;
  }
  .loc-pill{
    font-size:10.5px;padding:2px 7px;border-radius:999px;
    background:rgba(255,255,255,.06);border:1px solid var(--line);
    color:var(--dim);white-space:nowrap;
  }

  /* 自定义暗色文件上传区 */
  .file-drop{
    position:relative;display:flex;align-items:center;justify-content:space-between;gap:8px;
    padding:8px 10px;border-radius:8px;
    border:1px dashed rgba(148,179,214,.28);background:rgba(7,11,18,.52);
    cursor:pointer;transition:all .16s ease;
  }
  .file-drop:hover,.file-drop.drag{border-color:var(--accent);background:rgba(56,189,248,.08)}
  .file-drop input[type=file]{position:absolute;inset:0;opacity:0;cursor:pointer;width:100%;height:100%}
  .file-drop .fd-l{display:flex;align-items:center;gap:7px;min-width:0;font-size:11.5px;color:var(--dim)}
  .file-drop .fd-l svg{width:14px;height:14px;color:var(--accent);flex:0 0 14px}
  .file-drop .fd-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .file-drop.has-file{border-style:solid;border-color:rgba(52,211,153,.45);background:rgba(52,211,153,.07)}
  .file-drop.has-file .fd-name{color:var(--green);font-weight:600}
  .file-clear{
    position:relative;z-index:2;display:none;font:inherit;font-size:11px;
    padding:2px 7px;border-radius:6px;border:1px solid rgba(255,255,255,.15);
    background:rgba(255,255,255,.08);color:var(--dim);cursor:pointer;
  }
  .file-clear:hover{color:#fff;border-color:var(--red);background:rgba(244,63,94,.2)}
  .file-drop.has-file .file-clear{display:inline-flex}

  /* 状态栏 */
  .status{
    display:flex;align-items:flex-start;gap:8px;
    font-size:12px;line-height:1.55;padding:10px 11px;border-radius:10px;
    background:rgba(255,255,255,.035);border:1px solid var(--line);color:var(--dim);
    min-height:44px;overflow-wrap:break-word;word-break:break-word;
  }
  .status .sdot{
    width:8px;height:8px;border-radius:50%;flex:0 0 8px;margin-top:5px;
    background:var(--accent);box-shadow:0 0 8px rgba(56,189,248,.65);
  }
  .status.ok{border-color:rgba(52,211,153,.38);background:rgba(52,211,153,.07);color:#a7f3d0}
  .status.ok .sdot{background:var(--green);box-shadow:0 0 8px rgba(52,211,153,.7)}
  .status.err{border-color:rgba(244,63,94,.48);background:rgba(244,63,94,.09);color:#fecdd3}
  .status.err .sdot{background:var(--red);box-shadow:0 0 8px rgba(244,63,94,.75)}
  .status.busy .sdot{animation:pulseDot 1.1s ease-in-out infinite}
  @keyframes pulseDot{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.35;transform:scale(.75)}}

  /* 本地断层库卡片 */
  .db-card{
    background:rgba(255,255,255,.025);border:1px solid var(--line);border-radius:10px;
    padding:9px 11px;display:flex;align-items:center;justify-content:space-between;gap:8px;
  }
  .db-info{display:flex;align-items:center;gap:7px;min-width:0;font-size:11px;color:var(--dim2)}
  .db-info .db-dot{width:7px;height:7px;border-radius:50%;background:var(--dim2);flex:0 0 7px}
  .db-info.ready .db-dot{background:var(--green);box-shadow:0 0 6px rgba(52,211,153,.6)}
  .db-info span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

  /* 悬停提示气泡 */
  .htip{position:relative;display:inline-flex;align-items:center}
  .htip-tag{
    display:inline-flex;align-items:center;gap:3px;padding:2px 7px;border-radius:999px;
    font-size:10.5px;font-weight:600;color:#93e0ff;background:rgba(56,189,248,.10);
    border:1px solid rgba(56,189,248,.28);cursor:help;user-select:none;white-space:nowrap;
    transition:all .15s;
  }
  .htip-tag:hover{background:rgba(56,189,248,.2);border-color:rgba(56,189,248,.5)}
  .htip-pop{
    display:none;position:absolute;right:0;top:calc(100% + 6px);width:254px;z-index:120;
    padding:10px 12px;border-radius:10px;background:#151f2e;color:#e6edf5;
    border:1px solid rgba(56,189,248,.42);box-shadow:0 14px 32px rgba(0,0,0,.72);
    font-size:11.5px;line-height:1.62;font-weight:400;white-space:normal;
  }
  .htip:hover .htip-pop{display:block}

  details{margin-top:6px}
  details summary{
    cursor:pointer;font-size:11.5px;color:var(--dim2);user-select:none;
    padding:3px 0;transition:color .15s;
  }
  details summary:hover{color:var(--accent)}
  .muted{font-size:11.5px;color:var(--dim2)}

  /* ============ 视口区域 ============ */
  .viewbox{flex:1 1 auto;position:relative;min-height:0}
  #pickMap,#resultFrame,#reportPanel{position:absolute;inset:0;width:100%;height:100%;border:0}
  #resultFrame{display:none;background:#070a0f}
  #reportPanel{display:none;background:radial-gradient(circle at top right,rgba(56,189,248,.06),transparent 42%),var(--bg);overflow-y:auto;padding:22px 26px 40px}

  /* 选点地图浮层图例 + 精密靶点 */
  .pick-float{
    position:absolute;top:12px;right:14px;z-index:900;pointer-events:none;
    display:flex;flex-direction:column;gap:6px;align-items:flex-end;
  }
  .pick-legend{
    pointer-events:auto;background:var(--glass);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);
    border:1px solid var(--line);border-radius:10px;padding:7px 12px;
    box-shadow:var(--elev);display:flex;align-items:center;gap:10px;font-size:11.5px;color:var(--dim);
  }
  .pick-legend .pl-i{display:inline-flex;align-items:center;gap:6px;white-space:nowrap}
  .pick-legend .sw{width:14px;height:0;border-top:2px dashed #38bdf8}
  .pick-legend .sw.y{border-top-color:#f59e0b}
  .pick-legend .sep{width:1px;height:12px;background:var(--line)}
  .pl-btn{
    display:inline-flex;align-items:center;gap:6px;
    font:inherit;font-size:11.5px;font-weight:600;color:var(--dim);
    padding:3px 9px;border-radius:999px;border:1px solid var(--line);
    background:rgba(255,255,255,.05);cursor:pointer;white-space:nowrap;
    transition:all .15s ease;
  }
  .pl-btn:hover{border-color:var(--line-hi);color:#fff}
  .pl-btn .pl-dot{width:7px;height:7px;border-radius:50%;background:var(--dim2);transition:all .15s}
  .pl-btn.on{color:#fecdd3;background:rgba(244,63,94,.16);border-color:rgba(244,63,94,.48)}
  .pl-btn.on .pl-dot{background:#ff4d4f;box-shadow:0 0 8px rgba(255,77,79,.85)}
  .pick-sublegend{
    display:none;pointer-events:auto;background:var(--glass);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);
    border:1px solid var(--line);border-radius:8px;padding:5px 10px;
    box-shadow:var(--elev);font-size:11px;color:var(--dim);align-items:center;gap:10px;
  }
  .pick-sublegend.on{display:flex}
  .pick-sublegend .fsw{display:inline-block;width:14px;height:2.5px;border-radius:2px;vertical-align:middle;margin-right:5px}
  .pick-sublegend .fsw.qh{background:#ff4d4f;box-shadow:0 0 6px rgba(255,77,79,.6)}
  .pick-sublegend .fsw.oth{background:#f59e0b;opacity:.65}

  .site-pin{position:relative;width:36px;height:36px}
  .site-pin .ring{
    position:absolute;inset:2px;border-radius:50%;
    border:1.5px solid rgba(56,189,248,.85);
    box-shadow:0 0 14px rgba(56,189,248,.55);
    animation:pinPulse 2.4s ease-out infinite;
  }
  .site-pin .cross-h,.site-pin .cross-v{
    position:absolute;background:rgba(255,255,255,.85);
  }
  .site-pin .cross-h{left:6px;right:6px;top:50%;height:1px;transform:translateY(-.5px)}
  .site-pin .cross-v{top:6px;bottom:6px;left:50%;width:1px;transform:translateX(-.5px)}
  .site-pin .core{
    position:absolute;left:50%;top:50%;width:12px;height:12px;border-radius:50%;
    transform:translate(-50%,-50%);background:#38bdf8;
    border:2.5px solid #fff;box-shadow:0 0 0 3px rgba(56,189,248,.35),0 2px 8px rgba(0,0,0,.65);
  }
  @keyframes pinPulse{0%{transform:scale(.75);opacity:.9}70%{transform:scale(1.35);opacity:0}100%{transform:scale(1.35);opacity:0}}

  /* Leaflet 暗色微调 */
  .leaflet-bar a{background:#121a26!important;color:var(--fg)!important;border-color:var(--line)!important}
  .leaflet-bar a:hover{background:#1b2638!important;color:#fff!important}
  .leaflet-control-scale-line{
    background:rgba(12,17,26,.82)!important;color:#dbe7f4!important;
    border-color:rgba(255,255,255,.45)!important;backdrop-filter:blur(6px);
  }

  /* ============ 报告成果面板 ============ */
  .rp-wrap{max-width:1020px;margin:0 auto;display:flex;flex-direction:column;gap:16px}
  .rp-head{
    display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px;
    border-bottom:1px solid var(--line);padding-bottom:14px;
  }
  .rp-head h2{margin:0;font-size:18px;font-weight:700;color:#fff;display:flex;align-items:center;gap:8px}
  .rp-head h2:before{content:"";width:4px;height:18px;border-radius:2px;background:linear-gradient(180deg,var(--accent),var(--accent-d))}
  .rp-subtabs{
    display:inline-flex;gap:3px;padding:3px;border-radius:10px;
    background:rgba(5,9,15,.65);border:1px solid var(--line);
  }
  .rp-subtabs .btn{border:0;background:transparent;padding:6px 13px;border-radius:7px}
  .rp-subtabs .btn.on{background:linear-gradient(135deg,#38bdf8,#0ea5e9);color:#06121d}

  /* 4 格 KPI 结论条 */
  .rp-kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
  .rp-kpi{
    background:var(--panel2);border:1px solid var(--line);border-radius:11px;
    padding:11px 14px;display:flex;flex-direction:column;gap:4px;
  }
  .rp-kpi.hi{background:linear-gradient(135deg,rgba(56,189,248,.13),rgba(56,189,248,.02));border-color:rgba(56,189,248,.3)}
  .rp-kpi.am{background:linear-gradient(135deg,rgba(245,158,11,.13),rgba(245,158,11,.02));border-color:rgba(245,158,11,.32)}
  .rp-kpi.ok{background:linear-gradient(135deg,rgba(52,211,153,.11),rgba(52,211,153,.02));border-color:rgba(52,211,153,.32)}
  .rp-kpi.bad{background:linear-gradient(135deg,rgba(244,63,94,.14),rgba(244,63,94,.02));border-color:rgba(244,63,94,.38)}
  .rp-kpi .k{font-size:11px;color:var(--dim2)}
  .rp-kpi .v{font-size:20px;font-weight:700;color:#fff;font-variant-numeric:tabular-nums;line-height:1.15}
  .rp-kpi .v small{font-size:11.5px;font-weight:500;color:var(--dim);margin-left:4px}

  .rp-card{
    background:var(--panel);border:1px solid var(--line);border-radius:var(--r);
    padding:16px 18px;box-shadow:0 8px 24px rgba(0,0,0,.26);
  }
  .rp-card h3{
    margin:0 0 11px;font-size:14px;color:var(--fg);
    display:flex;align-items:center;justify-content:space-between;gap:8px;
  }
  .rp-card h3 .hl{display:inline-flex;align-items:center;gap:8px}
  .rp-card h3 .hl:before{content:"";width:3px;height:14px;border-radius:2px;background:linear-gradient(180deg,var(--accent),var(--accent-d))}
  .rp-card textarea{
    width:100%;min-height:112px;padding:11px 13px;border-radius:9px;
    border:1px solid var(--line);background:rgba(7,11,18,.72);color:#eef4fb;
    font:inherit;font-size:13px;line-height:1.75;resize:vertical;outline:none;
    transition:border-color .15s,box-shadow .15s;
  }
  .rp-card textarea:focus{border-color:var(--accent);box-shadow:0 0 0 3px rgba(56,189,248,.14)}
  .rp-actions{display:flex;flex-wrap:wrap;gap:8px;margin-top:11px;align-items:center}
  .rp-msg{font-size:12px;color:var(--green);font-weight:600}

  /* 交互式变量胶囊 */
  .rp-params{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:8px;margin-top:6px}
  .rp-param{
    background:rgba(255,255,255,.03);border:1px solid var(--line);border-radius:8px;
    padding:8px 10px;font-size:12px;display:flex;justify-content:space-between;align-items:center;gap:8px;
    cursor:pointer;transition:all .15s;
  }
  .rp-param:hover{border-color:var(--line-hi);background:rgba(56,189,248,.09);transform:translateY(-1px)}
  .rp-param code{color:#fcd34d;font-family:Consolas,"JetBrains Mono",monospace;font-size:12px;font-weight:600}
  .rp-param span{color:var(--dim);text-align:right;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:130px}

  .rp-tblwrap{max-height:360px;overflow-y:auto;border:1px solid var(--line);border-radius:9px;background:rgba(5,9,15,.45)}
  .rp-tbl{width:100%;border-collapse:collapse;font-size:12.5px}
  .rp-tbl th,.rp-tbl td{padding:8px 11px;border-bottom:1px solid rgba(148,179,214,.08);text-align:left;white-space:nowrap}
  .rp-tbl th{position:sticky;top:0;background:#151e2c;color:var(--dim);font-weight:600;z-index:2;font-size:11.5px}
  .rp-tbl td.n,.rp-tbl th.n{text-align:right;font-variant-numeric:tabular-nums}
  .rp-tbl tbody tr:nth-child(even){background:rgba(255,255,255,.018)}
  .rp-tbl tbody tr:hover{background:rgba(56,189,248,.09)}

  .rp-hintwrap{position:relative;display:inline-flex;align-self:flex-start}
  .rp-hinttag{
    display:inline-flex;align-items:center;gap:7px;padding:6px 12px;border-radius:8px;
    background:rgba(56,189,248,.09);border:1px solid rgba(56,189,248,.3);color:#9ee3ff;
    font-size:12px;font-weight:600;cursor:help;user-select:none;
  }
  .rp-hintpop{
    display:none;position:absolute;left:0;top:calc(100% + 6px);width:min(760px,82vw);
    z-index:50;padding:13px 15px;border-radius:10px;background:#151f2e;color:#e6edf3;
    border:1px solid rgba(56,189,248,.45);box-shadow:0 16px 40px rgba(0,0,0,.7);
    font-size:12.5px;line-height:1.78;white-space:pre-wrap;
  }
  .rp-hintwrap:hover .rp-hintpop{display:block}
  .rp-warnline{
    font-size:12px;color:#fcd34d;margin:0 0 10px;padding:8px 11px;border-radius:8px;
    background:rgba(245,158,11,.08);border:1px solid rgba(245,158,11,.25);line-height:1.55;
  }
  .rp-srcwarn{display:none;margin:0 0 10px;padding:9px 12px;border-radius:8px;font-size:12px;line-height:1.6}
  .rp-srcwarn.err{display:block;background:rgba(244,63,94,.13);border:1px solid rgba(244,63,94,.45);color:#fecdd3}
  .rp-srcwarn.info{display:block;background:rgba(245,158,11,.10);border:1px solid rgba(245,158,11,.35);color:#fde68a}

  /* 定位切换确认提示浮卡 */
  .geo-prompt{
    position:absolute;top:12px;left:50%;transform:translateX(-50%);z-index:2500;
    display:flex;align-items:center;gap:10px;max-width:min(460px,calc(100% - 28px));
    padding:8px 12px;border-radius:10px;
    background:linear-gradient(180deg,rgba(21,30,45,.97),rgba(12,18,28,.98));
    border:1px solid rgba(56,189,248,.52);
    box-shadow:0 18px 46px rgba(0,0,0,.68),0 0 0 1px rgba(56,189,248,.16);
    backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);
    cursor:default;
  }
  .geo-prompt[hidden]{display:none}
  .geo-prompt .gp-body{display:flex;align-items:center;gap:8px;min-width:0;font-size:12.5px;color:var(--fg);line-height:1.45}
  .geo-prompt .gp-dot{width:8px;height:8px;border-radius:50%;flex:0 0 8px;background:var(--accent);box-shadow:0 0 8px rgba(56,189,248,.85)}
  .geo-prompt .gp-text{overflow-wrap:anywhere}
  .geo-prompt .gp-btns{display:flex;align-items:center;gap:6px;flex:0 0 auto}

  /* Toast 轻提示 */
  .toast{
    position:fixed;right:20px;bottom:20px;z-index:3000;
    padding:10px 16px;border-radius:10px;font-size:12.5px;font-weight:600;
    background:linear-gradient(135deg,#0f2922,#102536);color:#ecfdf5;
    border:1px solid rgba(52,211,153,.65);box-shadow:0 14px 34px rgba(0,0,0,.68),0 0 0 1px rgba(52,211,153,.18);
    backdrop-filter:blur(10px);opacity:0;transform:translateY(10px);
    pointer-events:none;transition:all .22s ease;
  }
  .toast.show{opacity:1;transform:translateY(0)}

  @media (max-width:1100px){
    .rp-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}
  }
  @media (max-width:960px){
    .wrap{flex-direction:column}
    .side{width:100%;flex:0 0 auto;max-height:52%;border-right:0;border-bottom:1px solid var(--line)}
    .pick-legend .pl-tip,.pick-legend .sep.tip-sep{display:none}
  }
</style>
</head>
<body>
<div class="wrap">
  <aside class="side">
    <div class="brand">
      <div class="brand-top">
        <span class="eyebrow">Seismic &amp; Fault Workbench</span>
        <span class="htip">
          <span class="htip-tag">使用说明</span>
          <span class="htip-pop">岩土工程勘察资料收集工作台：支持卫星图点击/拖拽选点、区县定位或直接输入坐标（默认 WGS84 / CGCS2000）。</span>
        </span>
      </div>
      <h1>区域地震与<em>活动断裂</em>查询</h1>
      <div class="brand-sub">工程化改造 · <b>香香鲜奶包</b></div>
    </div>

    <div class="side-body">
      <div class="card">
        <div class="ct">
          <span class="ct-l"><span class="ct-bar"></span><span class="ct-step">01</span><span>场地定位</span></span>
          <span style="display:flex;align-items:center;gap:6px">
            <span class="loc-pill" id="locTag">未定位</span>
            <span class="htip">
              <span class="htip-tag">坐标说明</span>
              <span class="htip-pop"><b>坐标系提示：</b>工程图纸与 GPS 通常为 <b>WGS84 / CGCS2000</b>（默认）。若从高德/腾讯地图拾取，请选择 <b>GCJ-02</b> 自动纠偏。支持十进制度与度分秒（如 118°10'48.72"）。</span>
            </span>
          </span>
        </div>
        <div class="row">
          <div class="col"><label>区/县或城市（可省+空格）</label><input type="text" id="qPlace" placeholder="如：唐山 或 陕西 长安区"></div>
          <button type="button" class="btn" id="btnGeo">定位</button>
        </div>
        <div class="row">
          <div class="col"><label>场地名称</label><input type="text" id="siteName" placeholder="如：某工程场地"></div>
          <div style="width:138px"><label>坐标系</label>
            <select id="coordCrs" style="font-size:12px;padding:0 6px 0 8px">
              <option value="wgs84">WGS84/CGCS2000</option>
              <option value="gcj02">GCJ-02 (高德)</option>
            </select>
          </div>
        </div>
        <div class="row">
          <div class="col"><label>经度 (Lon)</label><input type="text" id="inLon" value="113.5250"></div>
          <div class="col"><label>纬度 (Lat)</label><input type="text" id="inLat" value="22.8010"></div>
          <button type="button" class="btn" id="btnPreview">预览</button>
        </div>
        <div class="coord-strip">
          <div class="coord-bar" id="coordHint" title="WGS84 坐标">113.52500°E, 22.80100°N</div>
          <span class="htip">
            <span class="htip-tag">选点提示</span>
            <span class="htip-pop" id="coordTipPop">可直接点击或拖动右侧卫星图靶点选点；底图 GCJ-02: 113.53020, 22.79811。</span>
          </span>
        </div>
        <details>
          <summary>高级：外部地理编码 Key（可选）</summary>
          <div class="row" style="margin-top:8px">
            <div style="width:94px"><select id="geoProv"><option value="">不使用</option><option value="tianditu">天地图</option><option value="amap">高德</option></select></div>
            <div class="col"><input type="text" id="geoKey" placeholder="个人 API Key"></div>
          </div>
        </details>
      </div>

      <div class="card">
        <div class="ct">
          <span class="ct-l"><span class="ct-bar"></span><span class="ct-step">02</span><span>查询参数设置</span></span>
        </div>
        <div class="row">
          <div class="col"><label>地震半径</label><div class="field-unit"><input type="number" id="eqRadius" value="150" min="10" max="1000" step="10"><span class="u">km</span></div></div>
          <div class="col"><label>断裂半径</label><div class="field-unit"><input type="number" id="fltRadius" value="10" min="1" max="100" step="1"><span class="u">km</span></div></div>
        </div>
        <div class="row">
          <div class="col"><label>最低震级</label><div class="field-unit"><input type="number" id="minMag" value="3.0" min="1.0" max="8.0" step="0.1"><span class="u">M≥</span></div></div>
          <div class="col"><label>强震阈值</label><div class="field-unit"><input type="number" id="majorMag" value="4.7" min="3.0" max="8.0" step="0.1"><span class="u">M≥</span></div></div>
        </div>
        <div class="row">
          <div class="col"><label>起始年份</label><input type="number" id="startYear" value="1900" min="-800" max="2026" step="1"></div>
          <div class="col"><label>截止日期</label><input type="text" id="endYear" placeholder="默认当前最新" title="留空表示取当前最新入库；或填年份如 2025"></div>
        </div>
        <div class="row" style="margin-top:4px">
          <div class="col">
            <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:4px">
              <label style="margin:0">本地地震目录 CSV（可选）</label>
              <span class="htip">
                <span class="htip-tag">说明</span>
                <span class="htip-pop">可导入国家地震科学数据中心（data.earthquake.cn）导出的 CSV 文件，系统将自动与在线目录融合去重。</span>
              </span>
            </div>
            <div class="file-drop" id="csvDrop">
              <input type="file" id="csvFile" accept=".csv,.txt">
              <div class="fd-l">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
                <span class="fd-name" id="csvFileName">点击或拖拽导入 CSV 目录</span>
              </div>
              <button type="button" class="file-clear" id="csvClearBtn">清除</button>
            </div>
          </div>
        </div>
      </div>

      <button type="button" class="btn pri" id="btnRun">
        <span class="spinner"></span>
        <svg class="btn-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
        <span id="btnRunText">开始查询并生成分布图</span>
      </button>

      <div class="status" id="statusBox">
        <span class="sdot"></span>
        <span id="statusText">准备就绪。本地断层库状态检查中…</span>
      </div>

      <div class="db-card">
        <div class="db-info" id="faultDbWrap">
          <span class="db-dot"></span>
          <span id="faultDbInfo">本地断层库：检查中…</span>
        </div>
        <button type="button" class="btn sm" id="btnUpdateFaults">在线更新</button>
      </div>
    </div>
  </aside>

  <main class="main">
    <div class="topbar">
      <div class="top-left">
        <button type="button" class="btn sm" id="btnToggleSide" title="收起或展开左侧参数栏">
          <svg id="sideIco" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="9" y1="3" x2="9" y2="21"/></svg>
          <span id="sideBtnText">收起参数栏</span>
        </button>
        <div class="top-pill">
          <span class="dot"></span>
          <span class="title" id="topTitle">选点模式：点击或拖动地图靶点，或输入区县/坐标定位</span>
        </div>
      </div>
      <div class="tabs-wrap">
        <div class="seg-tabs">
          <button type="button" class="tab-btn on" id="tabPick"><span class="step-n">1</span>选点地图</button>
          <button type="button" class="tab-btn" id="tabResult" disabled><span class="step-n">2</span>查询结果图件</button>
          <button type="button" class="tab-btn" id="tabReport" disabled><span class="step-n">3</span>生成报告成果</button>
        </div>
        <a class="btn sm" id="btnOpenNew" href="#" target="_blank" style="display:none">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
          <span>独立打开</span>
        </a>
      </div>
    </div>

    <div class="viewbox">
      <div class="geo-prompt" id="geoSwitchPrompt" hidden role="dialog" aria-label="切换显示中心提示">
        <div class="gp-body">
          <span class="gp-dot"></span>
          <span class="gp-text" id="geoPromptText">已定位至新区域，是否切换至选点地图查看新中心？</span>
        </div>
        <div class="gp-btns">
          <button type="button" class="btn sm on" id="btnGeoSwitchYes">是，切换</button>
          <button type="button" class="btn sm" id="btnGeoSwitchNo">否</button>
        </div>
      </div>

      <div id="pickMap">
        <div class="pick-float">
          <div class="pick-legend">
            <span class="pl-i"><span class="sw"></span><span id="lgEqR">地震圈 150 km</span></span>
            <span class="sep"></span>
            <span class="pl-i"><span class="sw y"></span><span id="lgFltR">断裂圈 10 km</span></span>
            <span class="sep tip-sep"></span>
            <span class="pl-i pl-tip">点击 / 拖拽靶点选点</span>
            <span class="sep"></span>
            <button type="button" class="pl-btn" id="btnToggleRefFaults" aria-pressed="false" title="默认关闭；开启后在底图叠加周边 180 km 活动断层参考线（不拦截点击选点）">
              <span class="pl-dot"></span>
              <span>断层参考</span>
            </button>
          </div>
          <div class="pick-sublegend" id="pickSubLegend">
            <span><i class="fsw qh"></i>全新世活动断裂 (Qh)</span>
            <span><i class="fsw oth"></i>其他时代 / 未定时代断裂</span>
          </div>
        </div>
      </div>

      <iframe id="resultFrame" title="查询结果地图"></iframe>

      <div id="reportPanel">
        <div class="rp-wrap">
          <div class="rp-head">
            <div>
              <h2>生成报告成果</h2>
              <div class="muted" style="margin-top:4px">直接生成可复制文本与历史强震精简表（不生成额外文档），并支持自定义保存模板</div>
            </div>
            <div class="rp-subtabs">
              <button type="button" class="btn on" id="rpTabOutput">成果文本与强震表</button>
              <button type="button" class="btn" id="rpTabTemplate">模板制定</button>
            </div>
          </div>

          <!-- 核心指标摘要条 -->
          <div class="rp-kpis" id="rpKpis">
            <div class="rp-kpi hi"><div class="k">历史地震总数</div><div class="v" id="kpiTotal">—</div></div>
            <div class="rp-kpi am"><div class="k">破坏性历史强震</div><div class="v" id="kpiMajor">—</div></div>
            <div class="rp-kpi" id="kpiFaultCard"><div class="k">全新世活动断裂核查</div><div class="v" id="kpiFault" style="font-size:16px">—</div></div>
            <div class="rp-kpi"><div class="k">历史最大震级</div><div class="v" id="kpiMaxMag">—</div></div>
          </div>

          <!-- 子视图 1：成果文本与历史强震表格 -->
          <div id="rpViewOutput" style="display:flex;flex-direction:column;gap:14px">
            <div class="rp-hintwrap">
              <div class="rp-hinttag">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>
                <span>规范依据与口径说明（悬停查看）</span>
              </div>
              <div class="rp-hintpop" id="rpNotesPop"></div>
            </div>

            <div class="rp-card">
              <h3><span class="hl">① 报告文本生成</span><span class="muted" id="rpSiteMeta"></span></h3>
              <div class="rp-srcwarn" id="rpSourceWarn"></div>
              <div class="rp-warnline" id="rpFaultHint">***提示：此处未包含活动断裂描述，请结合查询结果核实。</div>
              <textarea id="rpOutText" rows="5"></textarea>
              <div class="rp-actions">
                <button type="button" class="btn on" id="btnCopyReportText">
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
                  <span>一键复制文本到剪贴板</span>
                </button>
                <button type="button" class="btn" id="btnRegenReportText">按模板重新生成</button>
                <span class="rp-msg" id="rpCopyMsg"></span>
              </div>
            </div>

            <div class="rp-card">
              <h3><span class="hl">② 历史强震表格（6 列精简版）</span><span class="muted" id="rpMajorCnt">0 条</span></h3>
              <div class="rp-tblwrap">
                <table class="rp-tbl" id="rpMajorTable">
                  <thead><tr>
                    <th class="n">序号</th><th>日期</th><th class="n">震级</th>
                    <th class="n">纬度WGS84</th><th class="n">经度WGS84</th><th class="n">震中距km</th>
                  </tr></thead>
                  <tbody><tr><td colspan="6" class="muted" style="text-align:center;padding:18px">暂无数据</td></tr></tbody>
                </table>
              </div>
              <div class="rp-actions">
                <button type="button" class="btn on" id="btnExportMajorCsv6">
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
                  <span>导出强震 CSV（6列）</span>
                </button>
                <button type="button" class="btn" id="btnCopyMajorTable">一键复制表格（可粘贴至 Word/Excel）</button>
                <span class="rp-msg" id="rpTblMsg"></span>
              </div>
            </div>
          </div>

          <!-- 子视图 2：模板制定 -->
          <div id="rpViewTemplate" style="display:none;flex-direction:column;gap:16px">
            <div class="rp-card">
              <h3><span class="hl">① 说明（可编辑 / 保存）</span><span class="muted">规范依据与口径备忘</span></h3>
              <textarea id="rpTmplNotes" rows="7"></textarea>
            </div>

            <div class="rp-card">
              <h3><span class="hl">② 可用输出参数（点击插入下方模板）</span><span class="muted">系统自动按本次查询结果代入</span></h3>
              <div class="rp-params" id="rpParamList"></div>
            </div>

            <div class="rp-card">
              <h3><span class="hl">③ 输出文本内容模板（可编辑 / 保存）</span><span class="muted">使用上方 {{参数名}} 占位</span></h3>
              <textarea id="rpTmplBody" rows="4"></textarea>
              <div class="rp-actions">
                <button type="button" class="btn on" id="btnSaveTmpl">保存模板配置</button>
                <button type="button" class="btn" id="btnResetTmpl">恢复默认模板</button>
                <span class="rp-msg" id="rpSaveMsg"></span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </main>
</div>

<div class="toast" id="toastEl"></div>

<script>
// WGS84 <-> GCJ-02 与后端 build_map.py 保持一致
function outOfChina(lon, lat){ return lon < 72.004 || lon > 137.8347 || lat < 0.8293 || lat > 55.8271; }
function tLat(x, y){
  var r = (-100 + 2*x + 3*y + 0.2*y*y + 0.1*x*y + 0.2*Math.sqrt(Math.abs(x)));
  r += (20*Math.sin(6*x*Math.PI) + 20*Math.sin(2*x*Math.PI))*2/3;
  r += (20*Math.sin(y*Math.PI) + 40*Math.sin(y/3*Math.PI))*2/3;
  r += (160*Math.sin(y/12*Math.PI) + 320*Math.sin(y*Math.PI/30))*2/3;
  return r;
}
function tLon(x, y){
  var r = (300 + x + 2*y + 0.1*x*x + 0.1*x*y + 0.1*Math.sqrt(Math.abs(x)));
  r += (20*Math.sin(6*x*Math.PI) + 20*Math.sin(2*x*Math.PI))*2/3;
  r += (20*Math.sin(x*Math.PI) + 40*Math.sin(x/3*Math.PI))*2/3;
  r += (150*Math.sin(x/12*Math.PI) + 300*Math.sin(x/30*Math.PI))*2/3;
  return r;
}
function wgs2gcj(lon, lat){
  if(outOfChina(lon, lat)) return [lon, lat];
  var a=6378245.0, ee=0.00669342162296594323;
  var dLat=tLat(lon-105, lat-35), dLon=tLon(lon-105, lat-35);
  var rad=lat*Math.PI/180, magic=1-ee*Math.sin(rad)*Math.sin(rad), sq=Math.sqrt(magic);
  dLat=(dLat*180)/((a*(1-ee))/(magic*sq)*Math.PI);
  dLon=(dLon*180)/(a/sq*Math.cos(rad)*Math.PI);
  return [lon+dLon, lat+dLat];
}
function gcj2wgs(lon, lat){
  if(outOfChina(lon, lat)) return [lon, lat];
  var wLon=lon, wLat=lat;
  for(var i=0;i<10;i++){ var g=wgs2gcj(wLon,wLat); wLon=lon-(g[0]-wLon); wLat=lat-(g[1]-wLat); }
  return [wLon, wLat];
}

var toastTimer = null;
function showToast(msg){
  var el = document.getElementById('toastEl');
  if(!el) return;
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(function(){ el.classList.remove('show'); }, 2400);
}

var map = L.map('pickMap', {center:[22.798, 113.530], zoom:8});
L.tileLayer('https://webst0{s}.is.autonavi.com/appmaptile?style=6&x={x}&y={y}&z={z}', {subdomains:'1234', maxZoom:18}).addTo(map);
L.tileLayer('https://webst0{s}.is.autonavi.com/appmaptile?style=8&x={x}&y={y}&z={z}', {subdomains:'1234', maxZoom:18, opacity:0.5}).addTo(map);
L.control.scale({metric:true, imperial:false, position:'bottomleft'}).addTo(map);

var pinIcon = L.divIcon({
  className: '',
  html: '<div class="site-pin"><span class="ring"></span><span class="cross-h"></span><span class="cross-v"></span><span class="core"></span></div>',
  iconSize: [36, 36],
  iconAnchor: [18, 18]
});
var marker = L.marker([22.798, 113.530], {draggable:true, icon:pinIcon}).addTo(map);
var c150 = L.circle([22.798, 113.530], {radius:150000, color:'#38bdf8', weight:1.8, dashArray:'6,5', fillColor:'#38bdf8', fillOpacity:0.03, interactive:false}).addTo(map);
var c10  = L.circle([22.798, 113.530], {radius:10000,  color:'#f59e0b', weight:2.2, dashArray:'4,4', fillColor:'#f59e0b', fillOpacity:0.06, interactive:false}).addTo(map);

var curWgsLon = 113.5250, curWgsLat = 22.8010;
var faultPreviewLayer = L.layerGroup().addTo(map);
var refFaultsOn = false;
var refFaultCenter = null;
var refFaultRadius = null;
var refFaultReqSeq = 0;

function approxDistKm(lon1, lat1, lon2, lat2){
  var dx = (lon2 - lon1) * 111.3 * Math.cos(lat1 * Math.PI / 180);
  var dy = (lat2 - lat1) * 110.5;
  return Math.hypot(dx, dy);
}

function refreshRefFaults(force){
  if(!refFaultsOn) return;
  var radiusKm = Math.min(250, Math.max(180, (parseFloat(document.getElementById('eqRadius').value) || 150) + 30));
  if(
    !force
    && refFaultCenter
    && approxDistKm(refFaultCenter[0], refFaultCenter[1], curWgsLon, curWgsLat) < 60
    && (refFaultRadius !== null && radiusKm <= refFaultRadius)
  ){
    return;
  }
  var mySeq = ++refFaultReqSeq;
  fetch('/api/faults-preview?' + new URLSearchParams({
    lon: curWgsLon.toFixed(5), lat: curWgsLat.toFixed(5), radius: radiusKm
  })).then(function(r){ return r.json(); }).then(function(d){
    if(mySeq !== refFaultReqSeq || !refFaultsOn) return;
    if(!d.ok){
      refFaultsOn = false;
      var btn = document.getElementById('btnToggleRefFaults');
      if(btn){ btn.classList.remove('on'); btn.setAttribute('aria-pressed', 'false'); }
      var sub = document.getElementById('pickSubLegend');
      if(sub) sub.classList.remove('on');
      faultPreviewLayer.clearLayers();
      refFaultCenter = null;
      refFaultRadius = null;
      setStatus(d.error || '无法加载断层参考图层', 'err');
      return;
    }
    faultPreviewLayer.clearLayers();
    (d.faults || []).forEach(function(f){
      if(!f.coords || f.coords.length < 2) return;
      var lls = f.coords.map(function(p){ return [p[1], p[0]]; });
      var isQh = f.age_class === 'holocene';
      L.polyline(lls, {
        color: isQh ? '#ff4d4f' : '#f59e0b',
        weight: isQh ? 2.4 : 1.4,
        opacity: isQh ? 0.88 : 0.45,
        interactive: false
      }).addTo(faultPreviewLayer);
    });
    refFaultCenter = [curWgsLon, curWgsLat];
    refFaultRadius = radiusKm;
    showToast('已加载周边 ' + radiusKm + ' km 断层参考（' + (d.count || 0) + ' 段）');
  }).catch(function(e){
    if(mySeq !== refFaultReqSeq) return;
    setStatus('断层参考图层加载失败: ' + e, 'err');
  });
}

document.getElementById('btnToggleRefFaults').addEventListener('click', function(e){
  e.stopPropagation();
  refFaultsOn = !refFaultsOn;
  this.classList.toggle('on', refFaultsOn);
  this.setAttribute('aria-pressed', refFaultsOn ? 'true' : 'false');
  var sub = document.getElementById('pickSubLegend');
  if(sub) sub.classList.toggle('on', refFaultsOn);
  if(refFaultsOn){
    refreshRefFaults(true);
  } else {
    refFaultReqSeq++;
    faultPreviewLayer.clearLayers();
    refFaultCenter = null;
    refFaultRadius = null;
  }
});
(function(){
  var pf = document.querySelector('.pick-float');
  if(pf && L && L.DomEvent){
    L.DomEvent.disableClickPropagation(pf);
    L.DomEvent.disableScrollPropagation(pf);
  }
})();

function updatePreviewFromWgs(wLon, wLat, pan){
  curWgsLon = wLon; curWgsLat = wLat;
  var g = wgs2gcj(wLon, wLat);
  var ll = [g[1], g[0]];
  marker.setLatLng(ll);
  var eqKm = parseFloat(document.getElementById('eqRadius').value) || 150;
  var fltKm = parseFloat(document.getElementById('fltRadius').value) || 10;
  c150.setLatLng(ll).setRadius(eqKm * 1000);
  c10.setLatLng(ll).setRadius(fltKm * 1000);
  var lgEq = document.getElementById('lgEqR');
  var lgFlt = document.getElementById('lgFltR');
  if(lgEq) lgEq.textContent = '地震圈 ' + eqKm + ' km';
  if(lgFlt) lgFlt.textContent = '断裂圈 ' + fltKm + ' km';
  if(pan){
    if(activeTab === 'pick'){
      map.fitBounds(c150.getBounds(), {padding:[28,28]});
      pendingPickFit = false;
    } else {
      pendingPickFit = true;
    }
  }
  document.getElementById('coordHint').textContent =
    wLon.toFixed(5) + '°E, ' + wLat.toFixed(5) + '°N';
  var tipPop = document.getElementById('coordTipPop');
  if(tipPop) tipPop.textContent = '可直接点击或拖动右侧卫星图靶点选点；底图 GCJ-02: ' + g[0].toFixed(5) + ', ' + g[1].toFixed(5) + '。';
  if(refFaultsOn) refreshRefFaults(false);
}

function setInputsFromGcj(gLon, gLat){
  var w = gcj2wgs(gLon, gLat);
  var crs = document.getElementById('coordCrs').value;
  if(crs === 'gcj02'){
    document.getElementById('inLon').value = gLon.toFixed(6);
    document.getElementById('inLat').value = gLat.toFixed(6);
  } else {
    document.getElementById('inLon').value = w[0].toFixed(6);
    document.getElementById('inLat').value = w[1].toFixed(6);
  }
  document.getElementById('locTag').textContent = '地图手选点';
  updatePreviewFromWgs(w[0], w[1], false);
  setStatus('当前中心：地图手选点（WGS84: ' + w[0].toFixed(5) + ', ' + w[1].toFixed(5) + '），正在识别所在区县…', 'ok');
  reverseLocate(gLon, gLat, w[0], w[1]);
}

var revSeq = 0;
function reverseLocate(gLon, gLat, wLon, wLat){
  var mySeq = ++revSeq;
  fetch('/api/reverse-geocode?' + new URLSearchParams({
    lon: gLon.toFixed(6), lat: gLat.toFixed(6), crs: 'gcj02'
  })).then(function(r){ return r.json(); }).then(function(d){
    if(mySeq !== revSeq || !d.ok) return;
    var snEl = document.getElementById('siteName');
    var label = d.display_name || ('选点场地_' + wLon.toFixed(3) + '_' + wLat.toFixed(3));
    if(!snEl.value.trim() || snEl.value.trim() === lastAutoSiteName){
      snEl.value = label;
      lastAutoSiteName = label;
    }
    setStatus('当前中心：地图手选点（' + label + '，WGS84: ' + wLon.toFixed(5) + ', ' + wLat.toFixed(5) + '），将严格以此坐标展开计算。', 'ok');
  }).catch(function(){});
}

map.on('click', function(e){ setInputsFromGcj(e.latlng.lng, e.latlng.lat); });
marker.on('dragend', function(e){ var ll = e.target.getLatLng(); setInputsFromGcj(ll.lng, ll.lat); });

['eqRadius','fltRadius'].forEach(function(id){
  document.getElementById(id).addEventListener('change', function(){
    var ll = marker.getLatLng();
    var w = gcj2wgs(ll.lng, ll.lat);
    updatePreviewFromWgs(w[0], w[1], false);
  });
});

function setStatus(msg, cls){
  var box = document.getElementById('statusBox');
  box.className = 'status' + (cls ? ' '+cls : '');
  document.getElementById('statusText').textContent = msg;
}

function setSideCollapsed(collapsed){
  var wrap = document.querySelector('.wrap');
  wrap.classList.toggle('collapsed', collapsed);
  var t = document.getElementById('sideBtnText');
  if(t) t.textContent = collapsed ? '展开参数栏' : '收起参数栏';
  setTimeout(function(){ map.invalidateSize(); }, 60);
}

var activeTab = 'pick';
var pendingPickFit = false;

function switchTab(which, autoCollapse){
  activeTab = which;
  closeGeoSwitchPrompt();
  document.getElementById('tabPick').classList.toggle('on', which === 'pick');
  document.getElementById('tabResult').classList.toggle('on', which === 'result');
  document.getElementById('tabReport').classList.toggle('on', which === 'report');
  document.getElementById('pickMap').style.display = which === 'pick' ? 'block' : 'none';
  document.getElementById('resultFrame').style.display = which === 'result' ? 'block' : 'none';
  document.getElementById('reportPanel').style.display = which === 'report' ? 'block' : 'none';
  if(autoCollapse){
    if(which === 'result') setSideCollapsed(true);
    else if(which === 'pick') setSideCollapsed(false);
  }
  if(which === 'pick'){
    setTimeout(function(){
      map.invalidateSize();
      if(pendingPickFit){
        pendingPickFit = false;
        map.fitBounds(c150.getBounds(), {padding:[28,28]});
      }
    }, 60);
  }
}
document.getElementById('tabPick').addEventListener('click', function(){ switchTab('pick', true); });
document.getElementById('tabResult').addEventListener('click', function(){ switchTab('result', true); });
document.getElementById('tabReport').addEventListener('click', function(){ switchTab('report', false); });

// ---- 已出结果后重定位提示框（防遮挡结果图件：除是/否外任意点击即关闭） ----
var geoPromptEl = document.getElementById('geoSwitchPrompt');
var geoPromptTextEl = document.getElementById('geoPromptText');
var geoBtnYes = document.getElementById('btnGeoSwitchYes');
var geoBtnNo = document.getElementById('btnGeoSwitchNo');

function showGeoSwitchPrompt(placeLabel){
  if(!geoPromptEl) return;
  geoPromptTextEl.textContent = '已定位至「' + placeLabel + '」，是否切换至选点地图查看新中心？';
  geoPromptEl.hidden = false;
}
function closeGeoSwitchPrompt(){
  if(!geoPromptEl || geoPromptEl.hidden) return;
  geoPromptEl.hidden = true;
}

if(geoBtnYes){
  geoBtnYes.addEventListener('click', function(e){
    e.stopPropagation();
    closeGeoSwitchPrompt();
    switchTab('pick', false);
  });
}
if(geoBtnNo){
  geoBtnNo.addEventListener('click', function(e){
    e.stopPropagation();
    closeGeoSwitchPrompt();
  });
}
if(geoPromptEl){
  // 点击提示框内部除「是/否」按钮以外的任意位置均关闭
  geoPromptEl.addEventListener('pointerdown', function(e){
    if(e.target && (e.target.closest('#btnGeoSwitchYes') || e.target.closest('#btnGeoSwitchNo'))) return;
    closeGeoSwitchPrompt();
  });
}
document.addEventListener('pointerdown', function(e){
  if(!geoPromptEl || geoPromptEl.hidden) return;
  var t = e.target;
  if(t && (t.closest('#geoSwitchPrompt') || t.closest('#btnGeo') || t.closest('#qPlace') || t.closest('#btnPreview'))) return;
  closeGeoSwitchPrompt();
}, true);
document.addEventListener('keydown', function(e){
  if(e.key === 'Escape') closeGeoSwitchPrompt();
});
window.addEventListener('blur', function(){
  // 用户点击进入 iframe 内部时父窗口失焦，立刻收起提示以免遮挡图件
  setTimeout(closeGeoSwitchPrompt, 0);
});
document.getElementById('resultFrame').addEventListener('load', function(){
  try {
    var fdoc = this.contentWindow && this.contentWindow.document;
    if(fdoc){
      fdoc.addEventListener('pointerdown', closeGeoSwitchPrompt, true);
    }
  } catch(err){}
});

// ---- 生成报告成果模块 ----
var currentQueryData = null;
var reportTmpl = {notes: '', body: '', default_notes: '', default_body: ''};

function loadReportTemplate(){
  fetch('/api/report-template').then(function(r){ return r.json(); }).then(function(d){
    if(!d.ok) return;
    reportTmpl = d;
    document.getElementById('rpTmplNotes').value = d.notes || '';
    document.getElementById('rpNotesPop').textContent = d.notes || '';
    document.getElementById('rpTmplBody').value = d.body || '';
    renderReportView();
  }).catch(function(){});
}
loadReportTemplate();

function switchReportSub(sub){
  var isOut = sub === 'output';
  document.getElementById('rpTabOutput').classList.toggle('on', isOut);
  document.getElementById('rpTabTemplate').classList.toggle('on', !isOut);
  document.getElementById('rpViewOutput').style.display = isOut ? 'flex' : 'none';
  document.getElementById('rpViewTemplate').style.display = isOut ? 'none' : 'flex';
}
document.getElementById('rpTabOutput').addEventListener('click', function(){ switchReportSub('output'); });
document.getElementById('rpTabTemplate').addEventListener('click', function(){ switchReportSub('template'); });

function renderTemplateText(tmplStr, vars){
  var out = String(tmplStr || '');
  Object.keys(vars || {}).forEach(function(k){
    out = out.split('{{' + k + '}}').join(String(vars[k]));
  });
  return out;
}

function insertAtCursor(el, text){
  if(!el) return;
  var s = el.selectionStart != null ? el.selectionStart : el.value.length;
  var e = el.selectionEnd != null ? el.selectionEnd : el.value.length;
  el.value = el.value.slice(0, s) + text + el.value.slice(e);
  el.focus();
  el.selectionStart = el.selectionEnd = s + text.length;
}

function renderReportView(){
  if(!currentQueryData) return;
  var vars = currentQueryData.report_vars || {};
  var tmplBody = document.getElementById('rpTmplBody').value || reportTmpl.body || '';
  var outText = renderTemplateText(tmplBody, vars);
  var srcInfo = currentQueryData.report_source_info || {};
  var notice = String(srcInfo.integrity_notice || vars['数据完整性提示'] || '').trim();
  if(notice && outText.indexOf(notice) < 0){
    outText = outText.replace(/\s+$/, '') + '\n' + notice;
  }
  document.getElementById('rpOutText').value = outText;
  document.getElementById('rpSiteMeta').textContent = (vars['查询区域'] || '') + ' · M≥' + (vars['强震阈值'] || '4.7');

  // 更新 4 格 KPI 摘要条
  document.getElementById('kpiTotal').innerHTML = (vars['历史地震次数'] != null ? vars['历史地震次数'] : '—') + '<small>次 (M≥' + (vars['搜索下限值'] || '3') + ')</small>';
  document.getElementById('kpiMajor').innerHTML = (vars['历史强震次数'] != null ? vars['历史强震次数'] : '—') + '<small>次 (M≥' + (vars['强震阈值'] || '4.7') + ')</small>';
  document.getElementById('kpiMaxMag').innerHTML = (vars['最大震级'] && vars['最大震级'] !== '—') ? ('M ' + vars['最大震级']) : '—';

  var fa = currentQueryData.fault_assessment || {};
  var fr = currentQueryData.fault_radius || fa.radius_km || 10;
  var fCard = document.getElementById('kpiFaultCard');
  var fVal = document.getElementById('kpiFault');
  if(fa.status === 'failed'){
    fCard.className = 'rp-kpi bad';
    fVal.textContent = '断层库加载失败';
  } else if(fa.detected && fa.holocene_count > 0){
    fCard.className = 'rp-kpi bad';
    fVal.textContent = '检出 ' + fa.holocene_count + ' 条 (' + fr + 'km)';
  } else {
    fCard.className = 'rp-kpi ok';
    fVal.textContent = '未检出 (' + fr + 'km)';
  }
  fCard.title = '定位精度提示：以当前选定坐标为中心计算最短水平距离。若 10–20 km 内存在活动断裂，请在「选点地图」通过卫星图手动精确定点或输入图纸坐标复核。';

  var swEl = document.getElementById('rpSourceWarn');
  if(swEl){
    if(notice){
      swEl.className = 'rp-srcwarn ' + (srcInfo.incomplete ? 'err' : 'info');
      swEl.textContent = notice;
    } else {
      swEl.className = 'rp-srcwarn';
      swEl.textContent = '';
    }
  }

  var hintEl = document.getElementById('rpFaultHint');
  if(hintEl){
    if(fa.status === 'failed'){
      hintEl.textContent = '***提示：此处未包含活动断裂描述；本次活动断裂数据加载失败，请自行核查。';
    } else if(fa.detected && fa.holocene_count > 0){
      hintEl.textContent = '***提示：此处未包含活动断裂描述；当前 ' + fr + ' km 核查范围内存在 ' + fa.holocene_count + ' 条全新世活动断裂，请自行获取断裂名称与量取距离。';
    } else {
      var uCnt = fa.uncertain_count || 0;
      hintEl.textContent = '***提示：此处未包含活动断裂描述；当前 ' + fr + ' km 核查范围内未检出全新世活动断裂'
        + (uCnt > 0 ? ('（另有 ' + uCnt + ' 条时代不明确断裂，建议人工核对）。') : '。');
    }
  }

  // 渲染可点击插入的参数胶囊
  var pOrder = [
    ['查询区域', '简洁地名'],
    ['统计开始时间', '查询起始年份'],
    ['搜索下限值', '历史地震最低震级'],
    ['历史地震次数', 'M≥搜索下限值总次数'],
    ['历史强震次数', 'M≥强震阈值次数'],
    ['强震阈值', '默认 4.7（GB 17741—2025）'],
    ['查询半径', '地震搜索半径 (km)'],
    ['统计截止时间', '本次查询截止时间'],
    ['最大震级', '范围内历史最大震级'],
    ['统计口径', '自动按本次数据源生成'],
    ['数据完整性提示', '目录异常或跳过时的自动提示'],
    ['中心坐标', '场地 WGS84 坐标']
  ];
  var pHtml = pOrder.map(function(item){
    var k = item[0], desc = item[1];
    var v = (vars[k] != null && vars[k] !== '') ? vars[k] : '—';
    return '<div class="rp-param" data-token="{{' + k + '}}" title="' + desc + '（点击插入模板光标处）"><code>{{' + k + '}}</code><span>' + String(v).replace(/</g,'&lt;') + '</span></div>';
  }).join('');
  var pListEl = document.getElementById('rpParamList');
  pListEl.innerHTML = pHtml;
  pListEl.querySelectorAll('.rp-param').forEach(function(el){
    el.addEventListener('click', function(){
      var tk = this.getAttribute('data-token') || '';
      insertAtCursor(document.getElementById('rpTmplBody'), tk);
      showToast('已插入变量 ' + tk);
    });
  });

  // 渲染 6 列历史强震精简表格
  var majors = currentQueryData.major_quakes || [];
  document.getElementById('rpMajorCnt').textContent = majors.length + ' 条（M≥' + (vars['强震阈值'] || '4.7') + '）';
  var tbody = document.querySelector('#rpMajorTable tbody');
  if(!majors.length){
    tbody.innerHTML = '<tr><td colspan="6" class="muted" style="text-align:center;padding:18px">范围内无满足条件的强震记录</td></tr>';
  } else {
    tbody.innerHTML = majors.map(function(q, i){
      return '<tr><td class="n">' + (i+1) + '</td><td>' + q.date + '</td><td class="n"><b>' + Number(q.mag).toFixed(1) + '</b></td>'
        + '<td class="n">' + Number(q.lat_wgs84).toFixed(4) + '</td><td class="n">' + Number(q.lon_wgs84).toFixed(4) + '</td>'
        + '<td class="n">' + Number(q.dist_km).toFixed(1) + '</td></tr>';
    }).join('');
  }
}

function copyTextSafe(text, msgEl, okTip){
  function done(){
    msgEl.textContent = okTip;
    showToast(okTip);
    setTimeout(function(){ msgEl.textContent = ''; }, 2600);
  }
  if(navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(text).then(done).catch(function(){ fallbackCopy(text, done); });
  } else {
    fallbackCopy(text, done);
  }
}
function fallbackCopy(text, cb){
  var ta = document.createElement('textarea');
  ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
  document.body.appendChild(ta); ta.select();
  try { document.execCommand('copy'); } catch(e){}
  document.body.removeChild(ta);
  if(cb) cb();
}

document.getElementById('btnCopyReportText').addEventListener('click', function(){
  copyTextSafe(document.getElementById('rpOutText').value, document.getElementById('rpCopyMsg'), '已复制文本到剪贴板');
});
document.getElementById('btnRegenReportText').addEventListener('click', function(){
  renderReportView();
  document.getElementById('rpCopyMsg').textContent = '已按当前模板重新生成';
  showToast('已按当前模板重新生成');
  setTimeout(function(){ document.getElementById('rpCopyMsg').textContent = ''; }, 2000);
});

document.getElementById('btnExportMajorCsv6').addEventListener('click', function(){
  if(!currentQueryData) return;
  var majors = currentQueryData.major_quakes || [];
  var rows = ['序号,日期,震级,纬度WGS84,经度WGS84,震中距km'];
  majors.forEach(function(q, i){
    rows.push([i+1, q.date, Number(q.mag).toFixed(1), Number(q.lat_wgs84).toFixed(6), Number(q.lon_wgs84).toFixed(6), Number(q.dist_km).toFixed(1)].join(','));
  });
  var blob = new Blob(['\ufeff' + rows.join('\r\n')], {type:'text/csv;charset=utf-8'});
  var u = URL.createObjectURL(blob);
  var a = document.createElement('a');
  a.href = u; a.download = (currentQueryData.site_name || '场地') + '_历史强震表_wgs84.csv';
  document.body.appendChild(a); a.click();
  setTimeout(function(){ document.body.removeChild(a); URL.revokeObjectURL(u); }, 400);
  showToast('已导出强震 CSV（6列）');
});

document.getElementById('btnCopyMajorTable').addEventListener('click', function(){
  if(!currentQueryData) return;
  var majors = currentQueryData.major_quakes || [];
  var rows = ['序号\t日期\t震级\t纬度WGS84\t经度WGS84\t震中距km'];
  majors.forEach(function(q, i){
    rows.push([i+1, q.date, Number(q.mag).toFixed(1), Number(q.lat_wgs84).toFixed(4), Number(q.lon_wgs84).toFixed(4), Number(q.dist_km).toFixed(1)].join('\t'));
  });
  copyTextSafe(rows.join('\n'), document.getElementById('rpTblMsg'), '已复制 6 列表格（可直接粘贴到 Word / Excel）');
});

document.getElementById('btnSaveTmpl').addEventListener('click', function(){
  var notes = document.getElementById('rpTmplNotes').value;
  var body = document.getElementById('rpTmplBody').value;
  fetch('/api/report-template', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({notes: notes, body: body})
  }).then(function(r){ return r.json(); }).then(function(d){
    if(!d.ok){ document.getElementById('rpSaveMsg').textContent = '保存失败: ' + d.error; return; }
    reportTmpl.notes = d.notes; reportTmpl.body = d.body;
    document.getElementById('rpNotesPop').textContent = d.notes || '';
    renderReportView();
    document.getElementById('rpSaveMsg').textContent = '模板与说明已保存';
    showToast('模板与说明已保存');
    setTimeout(function(){ document.getElementById('rpSaveMsg').textContent = ''; }, 2400);
  });
});

document.getElementById('btnResetTmpl').addEventListener('click', function(){
  document.getElementById('rpTmplNotes').value = reportTmpl.default_notes || '';
  document.getElementById('rpTmplBody').value = reportTmpl.default_body || '';
  document.getElementById('btnSaveTmpl').click();
});
document.getElementById('btnToggleSide').addEventListener('click', function(){
  var wrap = document.querySelector('.wrap');
  setSideCollapsed(!wrap.classList.contains('collapsed'));
});

function loadStatus(){
  fetch('/api/status').then(function(r){return r.json();}).then(function(d){
    var wrap = document.getElementById('faultDbWrap');
    if(d.fault_db && d.fault_db.exists){
      wrap.classList.add('ready');
      document.getElementById('faultDbInfo').textContent = '断层库已就绪（' + (d.fault_db.updated_at || '未知时间') + '）';
      setStatus('本地断层库已就绪（' + (d.fault_db.updated_at || '') + '），定位后可直接点击查询（约 3–6 秒）。', 'ok');
    } else {
      wrap.classList.remove('ready');
      document.getElementById('faultDbInfo').textContent = '断层库未下载（首次自动拉取）';
      setStatus('本地尚未保存断层库，首次查询或点击下方「在线更新」将自动下载。', '');
    }
  }).catch(function(e){ setStatus('无法获取状态: '+e, 'err'); });
}
loadStatus();

document.getElementById('btnPreview').addEventListener('click', function(){
  closeGeoSwitchPrompt();
  fetch('/api/parse-coord', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({
      lon: document.getElementById('inLon').value,
      lat: document.getElementById('inLat').value,
      coord_crs: document.getElementById('coordCrs').value
    })
  }).then(function(r){return r.json();}).then(function(d){
    if(!d.ok){ setStatus('坐标错误：' + d.error, 'err'); return; }
    document.getElementById('locTag').textContent = '指定坐标';
    updatePreviewFromWgs(d.lon, d.lat, true);
    setStatus('已定位至 WGS84 (' + d.lon.toFixed(5) + ', ' + d.lat.toFixed(5) + ')', 'ok');
    if(currentQueryData && activeTab !== 'pick'){
      showGeoSwitchPrompt('指定坐标 ' + d.lon.toFixed(4) + ', ' + d.lat.toFixed(4));
    }
  });
});

var lastAutoSiteName = '';
var geoSeq = 0;
document.getElementById('btnGeo').addEventListener('click', function(){
  var q = document.getElementById('qPlace').value.trim();
  closeGeoSwitchPrompt();
  if(!q){ setStatus('请输入区/县或城市名，如「唐山」或「陕西 长安区」', 'err'); return; }
  var mySeq = ++geoSeq;
  var parts = q.split(/\s+/);
  var prov = parts.length > 1 ? parts[0] : '';
  var city = parts.length > 1 ? parts.slice(1).join(' ') : parts[0];
  setStatus('正在解析地名「' + q + '」…', 'busy');
  fetch('/api/geocode?' + new URLSearchParams({
    city: city, province: prov,
    provider: document.getElementById('geoProv').value,
    key: document.getElementById('geoKey').value.trim()
  })).then(function(r){return r.json();}).then(function(d){
    if(mySeq !== geoSeq) return;
    if(!d.ok){ setStatus('地名解析失败：' + d.error, 'err'); return; }
    document.getElementById('coordCrs').value = 'wgs84';
    document.getElementById('inLon').value = d.lon.toFixed(6);
    document.getElementById('inLat').value = d.lat.toFixed(6);
    var snEl = document.getElementById('siteName');
    if(!snEl.value.trim() || snEl.value.trim() === lastAutoSiteName){
      snEl.value = d.display_name;
      lastAutoSiteName = d.display_name;
    }
    document.getElementById('locTag').textContent = (d.method && d.method.indexOf('区县') >= 0) ? '区县中心' : d.method;
    updatePreviewFromWgs(d.lon, d.lat, true);
    var msg = '已跳转至 ' + d.display_name + ' 中心（WGS84: ' + d.lon.toFixed(5) + ', ' + d.lat.toFixed(5) + '）；若周边存在活动断裂，请在地图手动点选精确场地';
    if(d.ambiguous_note) msg += '｜' + d.ambiguous_note;
    setStatus(msg, 'ok');
    if(currentQueryData && activeTab !== 'pick'){
      showGeoSwitchPrompt(d.display_name);
    }
  }).catch(function(e){
    if(mySeq !== geoSeq) return;
    setStatus('解析请求出错: '+e, 'err');
  });
});

document.getElementById('qPlace').addEventListener('keydown', function(e){
  if(e.key === 'Enter'){ e.preventDefault(); document.getElementById('btnGeo').click(); }
});

document.getElementById('btnUpdateFaults').addEventListener('click', function(){
  var btn = this;
  btn.disabled = true;
  setStatus('正在从镜像在线更新 CN-faults.gmt（约 7.6 MB，需 30–60 秒）…', 'busy');
  fetch('/api/update-faults', {method:'POST'}).then(function(r){return r.json();}).then(function(d){
    btn.disabled = false;
    if(!d.ok){ setStatus('断层库更新失败：' + d.error, 'err'); return; }
    loadStatus();
    if(refFaultsOn) refreshRefFaults(true);
    showToast('本地活动断层库更新完成');
  }).catch(function(e){ btn.disabled = false; setStatus('更新请求出错: '+e, 'err'); });
});

var csvBase64 = null;
var csvSeq = 0;
var csvReader = null;
var csvPending = false;
var csvReadPromise = null;
var csvCancelPending = null;
var csvDrop = document.getElementById('csvDrop');
var csvInput = document.getElementById('csvFile');
var csvNameEl = document.getElementById('csvFileName');
function handleCsvFile(f){
  var mySeq = ++csvSeq;
  if(csvCancelPending){
    var cancelFn = csvCancelPending;
    csvCancelPending = null;
    cancelFn('superseded');
  }
  if(csvReader){
    try { csvReader.abort(); } catch(e){}
    csvReader = null;
  }
  csvBase64 = null;
  if(!f){
    csvPending = false;
    csvReadPromise = null;
    csvDrop.classList.remove('has-file');
    csvNameEl.textContent = '点击或拖拽导入 CSV 目录';
    return;
  }
  csvPending = true;
  csvDrop.classList.add('has-file');
  csvNameEl.textContent = '正在读取：' + f.name;
  var rd = new FileReader();
  csvReader = rd;
  csvReadPromise = new Promise(function(resolve){
    var settled = false;
    function finish(ok, errMsg){
      if(settled) return;
      settled = true;
      if(mySeq === csvSeq) csvCancelPending = null;
      resolve({ok: ok, seq: mySeq, error: errMsg || ''});
    }
    csvCancelPending = function(reason){ finish(false, reason || 'aborted'); };
    rd.onload = function(){
      if(mySeq !== csvSeq){ finish(false, 'stale'); return; }
      csvReader = null;
      csvPending = false;
      csvBase64 = rd.result;
      csvDrop.classList.add('has-file');
      csvNameEl.textContent = f.name;
      finish(true, '');
    };
    rd.onerror = function(){
      if(mySeq !== csvSeq){ finish(false, 'stale'); return; }
      csvReader = null;
      csvPending = false;
      csvBase64 = null;
      csvDrop.classList.remove('has-file');
      csvNameEl.textContent = '点击或拖拽导入 CSV 目录';
      setStatus('本地 CSV 读取失败，请重新选择文件。', 'err');
      finish(false, 'CSV 文件读取失败');
    };
    rd.onabort = function(){
      if(mySeq === csvSeq){
        csvReader = null;
        csvPending = false;
        csvBase64 = null;
      }
      finish(false, 'aborted');
    };
    rd.readAsDataURL(f);
  });
}
function waitUntilCsvSettled(){
  if(!csvPending || !csvReadPromise){
    return Promise.resolve({ok: true, seq: csvSeq, error: ''});
  }
  return csvReadPromise.then(function(rdRes){
    if(csvPending && csvReadPromise) return waitUntilCsvSettled();
    return rdRes;
  });
}
csvInput.addEventListener('change', function(e){
  handleCsvFile(e.target.files && e.target.files[0]);
});
document.getElementById('csvClearBtn').addEventListener('click', function(e){
  e.preventDefault(); e.stopPropagation();
  csvInput.value = '';
  handleCsvFile(null);
});
['dragenter','dragover'].forEach(function(ev){
  csvDrop.addEventListener(ev, function(e){ e.preventDefault(); csvDrop.classList.add('drag'); });
});
['dragleave','drop'].forEach(function(ev){
  csvDrop.addEventListener(ev, function(e){ e.preventDefault(); csvDrop.classList.remove('drag'); });
});
csvDrop.addEventListener('drop', function(e){
  var f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
  if(f) handleCsvFile(f);
});

document.getElementById('btnRun').addEventListener('click', function(){
  var btn = this;
  btn.disabled = true;
  btn.classList.add('loading');
  document.getElementById('btnRunText').textContent = csvPending ? '正在读取 CSV…' : '正在查询与制图…';
  setStatus(csvPending ? '正在等待本地 CSV 读取完成，随后开始查询…' : '正在查询地震目录与判别全新世活动断裂，请稍候…', 'busy');
  waitUntilCsvSettled().then(function(rdRes){
    if(rdRes && rdRes.seq === csvSeq && !rdRes.ok && rdRes.error && rdRes.error !== 'stale' && rdRes.error !== 'aborted' && rdRes.error !== 'superseded'){
      btn.disabled = false;
      btn.classList.remove('loading');
      document.getElementById('btnRunText').textContent = '开始查询并生成分布图';
      setStatus('查询中止：' + rdRes.error, 'err');
      return;
    }
    document.getElementById('btnRunText').textContent = '正在查询与制图…';
    setStatus('正在查询地震目录与判别全新世活动断裂，请稍候…', 'busy');
    var payload = {
      site_name: document.getElementById('siteName').value.trim() || document.getElementById('qPlace').value.trim() || '工程场地',
      lon: document.getElementById('inLon').value.trim(),
      lat: document.getElementById('inLat').value.trim(),
      coord_crs: document.getElementById('coordCrs').value,
      eq_radius: parseFloat(document.getElementById('eqRadius').value) || 150,
      fault_radius: parseFloat(document.getElementById('fltRadius').value) || 10,
      min_mag: parseFloat(document.getElementById('minMag').value) || 3.0,
      major_mag: parseFloat(document.getElementById('majorMag').value) || 4.7,
      start_year: parseInt(document.getElementById('startYear').value, 10) || 1900,
      end_year: document.getElementById('endYear').value.trim(),
      csv_data_url: csvBase64
    };
    return fetch('/api/query', {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)
    }).then(function(r){return r.json();}).then(function(d){
      btn.disabled = false;
      btn.classList.remove('loading');
      document.getElementById('btnRunText').textContent = '开始查询并生成分布图';
      if(!d.ok){ setStatus('查询失败：' + d.error, 'err'); return; }
      var fa = d.fault_assessment || {};
      var fmsg = fa.status === 'failed' ? '断层库加载失败' : (fa.detected ? ('检出 ' + fa.holocene_count + ' 条全新世活动断裂') : '未检出全新世活动断裂');
      var srcInfo = d.report_source_info || {};
      var warnParts = [];
      if(srcInfo.failed_sources && srcInfo.failed_sources.length) warnParts = warnParts.concat(srcInfo.failed_sources);
      if(fa.status === 'failed') warnParts.push('活动断层库加载失败');
      var statusMsg = '查询完成！地震(M≥'+d.min_mag+') ' + d.total + ' 次｜强震(M≥'+d.major_mag+') ' + d.major_count + ' 次｜' + fmsg;
      if(warnParts.length){
        setStatus(statusMsg + '｜注意：' + warnParts.join('；'), 'err');
      } else {
        setStatus(statusMsg, 'ok');
      }
      currentQueryData = d;
      renderReportView();
      var fr = document.getElementById('resultFrame');
      fr.src = d.preview_url;
      document.getElementById('tabResult').disabled = false;
      document.getElementById('tabReport').disabled = false;
      var openA = document.getElementById('btnOpenNew');
      openA.href = d.preview_url; openA.style.display = 'inline-flex';
      document.getElementById('topTitle').textContent = '成果图件：' + d.site_name + '（WGS84 ' + d.center_wgs84[0].toFixed(5) + ', ' + d.center_wgs84[1].toFixed(5) + '）';
      switchTab('result', true);
      showToast('分布图与报告成果已生成');
    });
  }).catch(function(e){
    btn.disabled = false;
    btn.classList.remove('loading');
    document.getElementById('btnRunText').textContent = '开始查询并生成分布图';
    setStatus('请求异常: '+e, 'err');
  });
});

updatePreviewFromWgs(113.5250, 22.8010, false);
</script>
</body>
</html>
"""


class WorkbenchHandler(BaseHTTPRequestHandler):
    """本地工作台 HTTP 请求处理器。"""

    def log_message(self, fmt, *args):  # noqa: D401
        pass  # 保持终端输出简洁

    def _send_json(self, obj, code=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_html(self, html_text, code=200):
        raw = html_text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/":
            return self._send_html(WORKBENCH_HTML)

        if path == "/api/status":
            exists = (
                os.path.exists(bm.LOCAL_FAULT_PATH)
                and os.path.getsize(bm.LOCAL_FAULT_PATH) > 1_000_000
                and bm.validate_fault_db(bm.LOCAL_FAULT_PATH)[0]
            )
            meta = bm.get_fault_db_meta() or {}
            return self._send_json({
                "ok": True,
                "fault_db": {
                    "exists": exists,
                    "updated_at": meta.get("updated_at", ""),
                    "size_bytes": meta.get("size_bytes", 0),
                },
            })

        if path == "/api/report-template":
            cur = load_report_template()
            return self._send_json({
                "ok": True,
                "notes": cur["notes"],
                "body": cur["body"],
                "default_notes": DEFAULT_REPORT_NOTES,
                "default_body": DEFAULT_REPORT_BODY,
            })

        if path == "/api/faults-preview":
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                lon_v = float((qs.get("lon") or ["113.525"])[0])
                lat_v = float((qs.get("lat") or ["22.801"])[0])
                if not bm._is_valid_wgs84_coord(lon_v, lat_v):
                    return self._send_json({"ok": False, "error": "坐标超出有效 WGS84 范围"}, code=400)
                raw_rad = float((qs.get("radius") or ["180"])[0])
                if not bm.math.isfinite(raw_rad):
                    raw_rad = 180.0
                rad_v = min(250.0, max(20.0, raw_rad))
                allf = get_cached_faults_wgs84()
                if allf is None:
                    return self._send_json({
                        "ok": False,
                        "need_download": True,
                        "error": "本地断层库尚未下载，请先点击左下角「在线更新」或执行一次查询。",
                    })
                clipped = bm.clip_faults(allf, lon_v, lat_v, rad_v)
                out_faults = []
                for f in clipped:
                    pts = f.get("coords") or []
                    if len(pts) < 2:
                        continue
                    gcj_pts = bm.to_gcj_list(pts)
                    out_faults.append({
                        "name": f.get("name") or "未命名断裂",
                        "age_class": bm.classify_fault_age(f.get("age"), f.get("age_des")),
                        "coords": [[round(p[0], 5), round(p[1], 5)] for p in gcj_pts],
                    })
                return self._send_json({
                    "ok": True,
                    "count": len(out_faults),
                    "faults": out_faults,
                })
            except Exception as exc:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(exc)}, code=400)

        if path == "/api/reverse-geocode":
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                lon_v = float((qs.get("lon") or [""])[0])
                lat_v = float((qs.get("lat") or [""])[0])
                crs_v = ((qs.get("crs") or ["gcj02"])[0]).strip().lower()
                if crs_v != "gcj02":
                    lon_v, lat_v = bm.to_gcj02(lon_v, lat_v)
                hit = boundary_datav.nearest_district_by_coords(lon_v, lat_v)
                if hit:
                    p_short = bm.norm_prov(hit["province"])
                    n_short = hit["name"]
                    disp = ("%s·%s" % (p_short, n_short)) if p_short else n_short
                    qplace = ("%s %s" % (p_short, n_short)).strip()
                    return self._send_json({"ok": True, "display_name": disp, "qplace": qplace, "adcode": hit["adcode"]})
                return self._send_json({"ok": True, "display_name": "", "qplace": ""})
            except Exception as exc:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(exc)}, code=400)

        if path == "/api/geocode":
            qs = urllib.parse.parse_qs(parsed.query)
            city = (qs.get("city") or [""])[0].strip()
            province = (qs.get("province") or [""])[0].strip() or None
            provider = (qs.get("provider") or [""])[0].strip() or None
            api_key = (qs.get("key") or [""])[0].strip() or None
            try:
                lon, lat, disp, prov = bm.geocode_city(city, province, provider, api_key)
                method = ("%s地理编码" % ("高德" if provider == "amap" else "天地图")) if (provider and api_key) else "DataV 区县索引"
                ambiguous_note = ""
                if method == "DataV 区县索引" and not province:
                    try:
                        idx = boundary_datav.ensure_index()
                        cands = boundary_datav.resolve_adcode(city, None, None, None, idx)
                        if len(cands) > 1:
                            c_names = [
                                "%s·%s" % (bm.norm_prov(boundary_datav._province_name(idx, c["adcode"])), c["name"])
                                for c in cands[:4]
                            ]
                            ambiguous_note = "发现重名区县（%s），可在名称前加省份消歧" % "、".join(c_names)
                    except Exception:  # noqa: BLE001
                        pass
                return self._send_json({
                    "ok": True, "lon": lon, "lat": lat,
                    "display_name": disp, "province": prov, "method": method,
                    "ambiguous_note": ambiguous_note,
                })
            except Exception as exc:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(exc)}, code=400)

        if path.startswith("/out/"):
            rel = urllib.parse.unquote(path[5:]).lstrip("/\\")
            full = os.path.abspath(os.path.join(OUTPUT_ROOT, rel))
            if not full.startswith(os.path.abspath(OUTPUT_ROOT)) or not os.path.isfile(full):
                self.send_error(404)
                return
            ctype, _ = mimetypes.guess_type(full)
            data = open(full, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", (ctype or "application/octet-stream") + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        self.send_error(404)

    def do_POST(self):  # noqa: N802
        path = urllib.parse.urlparse(self.path).path

        if path == "/api/parse-coord":
            try:
                body = self._read_json_body()
                lon, lat = bm.normalize_input_center(
                    body.get("lon"), body.get("lat"), body.get("coord_crs", "wgs84"))
                return self._send_json({"ok": True, "lon": lon, "lat": lat})
            except Exception as exc:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(exc)}, code=400)

        if path == "/api/report-template":
            try:
                body = self._read_json_body()
                saved = save_report_template(body.get("notes"), body.get("body"))
                return self._send_json({"ok": True, "notes": saved["notes"], "body": saved["body"]})
            except Exception as exc:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(exc)}, code=400)

        if path == "/api/update-faults":
            try:
                with _QUERY_LOCK:
                    bm.fetch_fault_db(update=True, use_local=True)
                return self._send_json({"ok": True, "meta": bm.get_fault_db_meta()})
            except BaseException as exc:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(exc)}, code=500)

        if path == "/api/query":
            tmp_csv = None
            try:
                body = self._read_json_body()
                site_name = (body.get("site_name") or "工程场地").strip()
                safe_site = re.sub(r'[\\/:*?"<>|\s]+', "_", site_name)
                stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                folder = "%s_%s" % (stamp, safe_site[:24])
                out_dir = os.path.join(OUTPUT_ROOT, folder)
                os.makedirs(out_dir, exist_ok=True)

                csv_data_url = body.get("csv_data_url")
                if csv_data_url and "," in csv_data_url:
                    import base64
                    b64 = csv_data_url.split(",", 1)[1]
                    fd, tmp_csv = tempfile.mkstemp(suffix=".csv", prefix="local_eq_")
                    os.close(fd)
                    with open(tmp_csv, "wb") as fh:
                        fh.write(base64.b64decode(b64))

                end_y_raw = str(body.get("end_year") or "").strip()
                end_year = int(end_y_raw) if end_y_raw else None

                argv = [
                    site_name,
                    "--mode", "engineering",
                    "--lon", str(body.get("lon") or ""),
                    "--lat", str(body.get("lat") or ""),
                    "--coord-crs", str(body.get("coord_crs") or "wgs84"),
                    "--eq-radius", str(body.get("eq_radius") or 150),
                    "--fault-radius", str(body.get("fault_radius") or 10),
                    "--min-mag", str(body.get("min_mag") or 3.0),
                    "--major-mag", str(body.get("major_mag") or 4.7),
                    "--start-year", str(body.get("start_year") or 1900),
                    "--offline",
                    "--out", out_dir,
                ]
                if end_year is not None:
                    argv.extend(["--end-year", str(end_year)])
                if tmp_csv:
                    argv.extend(["--extra-quakes", tmp_csv])

                args = bm.parse_args(argv)
                with _QUERY_LOCK:
                    res = bm.run_pipeline(args)

                html_name = os.path.basename(res["html_path"])
                preview_url = "/out/%s/%s" % (
                    urllib.parse.quote(folder), urllib.parse.quote(html_name))
                meta = res["eng_meta"]
                stats = res["stats"]
                major_mag = float(meta["major_mag"])
                major_list = [q for q in res["quakes"] if float(q["mag"]) >= major_mag]
                major_list.sort(key=lambda q: q.get("time") or 0, reverse=True)
                major_rows = []
                for q in major_list:
                    w = q.get("wgs84")
                    if not (w and len(w) == 2):
                        wx, wy = bm.gcj02_to_wgs84(q["lon"], q["lat"])
                        w = [wx, wy]
                    t = q.get("time")
                    ds = bm.ms_to_dt(t).strftime("%Y-%m-%d") if t is not None else "—"
                    major_rows.append({
                        "date": ds,
                        "mag": q["mag"],
                        "lat_wgs84": round(float(w[1]), 6),
                        "lon_wgs84": round(float(w[0]), 6),
                        "dist_km": q["dist_km"],
                    })

                st = meta.get("source_status") or {}
                src_info = build_report_source_info(st, meta["eq_radius_km"])
                caliber = src_info["caliber"]
                end_disp = meta.get("end_date") or datetime.datetime.now().strftime("%Y-%m-%d")
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(end_disp)):
                    end_cn = "%s年%d月" % (end_disp[:4], int(end_disp[5:7]))
                else:
                    end_cn = "%s年" % end_disp

                report_vars = {
                    "查询区域": meta["site_name"],
                    "统计开始时间": "%s年" % meta["start_year"],
                    "统计截止时间": end_cn,
                    "查询半径": "%g" % meta["eq_radius_km"],
                    "搜索下限值": "%g" % meta["min_mag"],
                    "强震阈值": "%g" % major_mag,
                    "历史地震次数": stats["total"],
                    "历史强震次数": stats["major_count"],
                    "最大震级": ("%.1f" % stats["max_mag"]) if stats["max_mag"] is not None else "—",
                    "统计口径": caliber,
                    "数据完整性提示": src_info["integrity_notice"],
                    "中心坐标": "%.5f°E, %.5f°N" % (meta["center_wgs84"][0], meta["center_wgs84"][1]),
                }
                return self._send_json({
                    "ok": True,
                    "preview_url": preview_url,
                    "site_name": meta["site_name"],
                    "center_wgs84": meta["center_wgs84"],
                    "total": stats["total"],
                    "major_count": stats["major_count"],
                    "min_mag": meta["min_mag"],
                    "major_mag": meta["major_mag"],
                    "fault_radius": meta["fault_radius_km"],
                    "fault_assessment": meta.get("fault_assessment"),
                    "source_status": st,
                    "report_source_info": src_info,
                    "major_quakes": major_rows,
                    "report_vars": report_vars,
                })
            except BaseException as exc:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(exc)}, code=400)
            finally:
                if tmp_csv and os.path.exists(tmp_csv):
                    try:
                        os.remove(tmp_csv)
                    except OSError:
                        pass

        self.send_error(404)


def pick_free_port(preferred=8765):
    for port in (preferred, 0):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
        except OSError:
            continue
    return 8765


def main(argv=None):
    ap = argparse.ArgumentParser(description="启动工程地震与活动断裂查询本地 Web 工作台")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)

    os.makedirs(OUTPUT_ROOT, exist_ok=True)
    port = pick_free_port(args.port)
    srv = ThreadingHTTPServer(("127.0.0.1", port), WorkbenchHandler)
    url = "http://127.0.0.1:%d/" % port
    print("=" * 56)
    print("  区域地震与活动断裂工程查询工作台已启动")
    print("  二次开发署名: 香香鲜奶包")
    print("  访问地址: %s" % url)
    print("  关闭本窗口即可停止服务 (Ctrl+C 退出)")
    print("=" * 56)
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止。")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
