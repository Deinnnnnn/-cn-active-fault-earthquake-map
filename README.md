# cn-engineering-seismic-fault-workbench · 工程周边 历史地震与活动断裂查询工作台

> [!TIP]
> **只想直接使用软件？直接下载单个 `.exe` 即可，不用下载整个源码仓库！**
>
> 如果你不打算修改代码或二次开发，**无需克隆/下载本仓库源码，也无需安装 Python**：
> - 前往 **[Releases 下载页](https://github.com/Deinnnnnn/-cn-active-fault-earthquake-map/releases/latest)**（或点此直链下载：**[SeismicFaultWorkbench.exe](https://github.com/Deinnnnnn/-cn-active-fault-earthquake-map/releases/latest/download/SeismicFaultWorkbench.exe)**，约 9.7 MB）。
> - 该单个 `.exe` 已完整打包全部前后端程序与 Python 运行环境，放入任意文件夹**直接双击即可运行**（首次查询会自动在同级目录创建 `data/` 与 `outputs/`）。

> **前置提示（Vibe Coding 生成声明）**
>
> 本项目的二次开发与工程化改造主要通过 **Vibe Coding**（AI 辅助编程）协作生成并经单元测试验证。尽管已针对关键算法与边界条件编写了 236 项自动化测试，正式工程应用前仍请务必结合规范与专业判断复核输出结果。

> **项目来源与二次开发说明**
>
> 本项目基于开源项目 **[chwang9/cn-active-fault-earthquake-map](https://github.com/chwang9/cn-active-fault-earthquake-map)**（`v1.4.0` / commit `77654b5`，城市活动断层与历史地震可视化）进行二次开发与工程化改造（二次开发署名：**香香鲜奶包**）。  
> 面向**岩土工程勘察与场地地震资料初筛**场景（参考《工程勘察通用规范》GB 55017—2021 第 6.1.3 条、《工程场地地震安全性评价》GB 17741—2025 第 5.1.1 条及第 5.2.1 b) 条），将原“按行政区划裁剪的城市展示工具”扩展为**零第三方 Python 依赖的本地 Web 选点工作台 + 多源地震融合 + 全新世断裂距精确评估 + 报告文本/表格生成工具**。

## 使用界面
<img width="2552" height="1284" alt="image" src="https://github.com/user-attachments/assets/3f7fe07a-9ced-4a1c-9b5c-dad85fb9e812" />
<img width="2552" height="1284" alt="image" src="https://github.com/user-attachments/assets/6a0d9fdb-bcb7-4653-a59f-1c228926dd88" />




## 核心特性与工程口径

- **零第三方依赖**：后端完全基于 Python 3 标准库（`http.server`、`concurrent.futures`、`urllib.request`、`json`、`csv`、`math`），前端基于原生 HTML/CSS/JS + Leaflet 1.9.4。
- **双模式兼容**：
  - **工程模式（`--mode engineering`，默认）**：严格以场地定位坐标为圆心，分别按地震半径（默认 `150 km`）与断裂核查半径（默认 `10 km`）查询统计，**不受行政区划边界限制**（行政边界仅作参考底图）。
  - **城市模式（`--mode city`）**：完整保留上游项目的市域行政边界收敛与断层裁剪能力。
- **多方式场地定位与坐标系统一**：
  - 支持**区/县或城市名定位**（阿里 DataV 全国 3,238 条行政区划索引，可选配置天地图 / 高德个人地理编码 Key）、**直接输入经纬度**（支持十进制度与度分秒，如 `118°10'48.72"E`）以及**高德卫星底图点击/拖拽选点**（自动反查所属省市区县）。
  - 输入默认按 **WGS84 / CGCS2000** 解析（可选 `GCJ-02` 自动纠偏）；所有空间距离与半径筛选均在**未抽稀的 WGS84 坐标**上完成，仅叠加高德卫星底图时转为 `GCJ-02`，导出 GeoJSON / CSV 时再逆回 `WGS84`。
- **多源历史地震自动融合与本地 CSV 导入**：
  - 并发融合 **地震活动断层探察数据中心（AFDC，1900–1969 官方强震）** + **USGS FDSNWS（1900–查询当日）** + **国家地震台网 CENC（Wolfx 近期速报）** + **用户导入本地官方目录 CSV**（兼容 `data.earthquake.cn` 等常见中英文表头，支持单列 `发震时间` 及 `发震日期 + 发震时间` 组合，拒绝 `updated_at` / `update_date` 等元数据列误匹配）。
  - 按 **`LOCAL_CSV > AFDC > CENC > USGS`** 权威优先级去重：同源按稳定事件 ID 去重，跨源按时空震级容差 1-to-1 配对，自动剔除爆破/矿震等非天然事件。
  - 双口径同步统计：**`M ≥ min_mag`**（默认 `3.0`）总数与 **`M ≥ major_mag`**（默认 `4.7`）破坏性历史强震数量及明细。
- **全新世活动断裂精确判别与本地持久化**：
  - 自动将 `CN-faults.gmt`（CAFDv2023，全国 10,534 段）持久化至 `data/` 目录并校验有效断层段与坐标范围，避免重复拉取大文件（支持界面/CLI 手动更新）。
  - 在未抽稀 WGS84 局部椭球切平面上计算点到折线最短水平距离（`point_to_polyline_min_dist_km`），准确捕捉“两端点在圆外但线段擦边横穿 10 km 圆”的断裂；仅将 `Qh*` 判为全新世活动断裂，对时代不明（空值、`Q`、`?`）给出单独提示供人工核对。
- **故障防静默归零与报告成果生成**：
  - 各数据源状态独立记录于 `source_status`；任一目录或断层库加载失败时，图件、工作台状态栏与报告正文均显式告警，**严禁将失败或缺失显示为“0 次地震”或“未检出活动断裂”**。
  - 工作台内置 **「生成报告成果」** 模块：支持规范依据与正文模板编辑持久化（`data/report_template.json`）、一键复制工程正文、导出/复制 6 列历史强震简表（`序号、日期、震级、纬度WGS84、经度WGS84、震中距km`）。
  - 交互图件支持 `GeoJSON`（逐要素保留 `source` 与动态 `metadata.sources`）、`CSV`、强震明细 `CSV` 与 `@media print` PDF 打印摘要（打印时自动展开默认折叠的查询口径与来源详情）。

---

## 快速开始

### 方式 A：Windows 免安装一键启动（`.exe` 启动器，普通用户推荐）

**如果只是日常使用（非二次开发），只需要这 1 个 `.exe` 文件即可，不需要下载仓库里的任何源码文件：**

1. 前往本仓库 **[Releases 页面](https://github.com/Deinnnnnn/-cn-active-fault-earthquake-map/releases/latest)**（或直接下载 **[SeismicFaultWorkbench.exe](https://github.com/Deinnnnnn/-cn-active-fault-earthquake-map/releases/latest/download/SeismicFaultWorkbench.exe)**，约 9.7 MB，已内置完整程序本体与独立 Python 运行时，**无需安装 Python**）。
2. 将 `SeismicFaultWorkbench.exe` 放到任意新建文件夹中，**直接双击运行**即可自动启动本地 Web 工作台并在浏览器打开界面。
3. 首次运行/查询会在 `.exe` 同级目录自动创建 `data/`（持久化断层库与报告模板）与 `outputs/`（生成的地图与结果文件）；关闭黑色控制台窗口即停止服务。
4. 如需以终端交互模式运行，可在同级目录终端执行 `.\SeismicFaultWorkbench.exe --cli`。

---

### 方式 B：从源码运行（Python 3.10+）

#### 环境要求

- **Python**：3.10+（已在 Windows `Python 3.13.15` 验证，命令示例使用 `py -3.13` 或 `python`；Linux / macOS 可使用 `python3 -B`）
- **第三方包**：无（纯标准库；建议加上 `-B` 参数以防生成 `__pycache__`）

#### 获取代码

```bash
git clone https://github.com/Deinnnnnn/-cn-active-fault-earthquake-map.git
cd -cn-active-fault-earthquake-map
```

#### 1. 启动本地 Web 工作台

```bash
py -3.13 -B launch_map.py
# 或直接启动服务端并指定端口 / 不自动打开浏览器：
py -3.13 -B scripts/web_app.py --port 8765 --no-browser
```

启动后默认监听 `127.0.0.1:8765`（端口占用时自动分配空闲端口），打开浏览器即可使用：
- **选点地图**：默认定位广州南沙区（WGS84 `113.5250, 22.8010`），支持点击/拖拽选点、区县检索、输入坐标与度分秒、上传本地 CSV、在线更新断层库；
- **查询结果图件**：展示双查询圈（150 km / 10 km）、强震分层、10 km 全新世断裂高亮与最短距离标注，支持交互筛选、导出与打印 PDF；
- **生成报告成果**：自动填充工程报告文本与 6 列历史强震表，可自定义保存模板。

### 2. 终端交互模式

```bash
py -3.13 -B launch_map.py --cli
```

### 3. 命令行直接出图（CLI）

```bash
# 工程模式（默认：150 km 地震、10 km 全新世断裂、1900 年至今、M≥3.0 / 强震 M≥4.7）
py -3.13 -B scripts/build_map.py 唐山 --province 河北 --lon 118.1802 --lat 39.6309 --offline --out ./outputs/tangshan

# 纯区县名定位 + 导入国家地震科学数据中心 CSV + 生成单文件自包含 HTML
py -3.13 -B scripts/build_map.py 长安区 --province 陕西 --extra-quakes ./my_catalog.csv --standalone --out ./outputs/changan

# 强制在线更新本地断层库
py -3.13 -B scripts/build_map.py 广州 --update-faults --out ./outputs/guangzhou

# 回退到原项目「城市行政边界」模式
py -3.13 -B scripts/build_map.py 合肥 --province 安徽 --mode city --out ./outputs/hefei_city
```

#### 主要 CLI 参数

| 参数 | 默认值 | 说明 |
|---|---|---|
| `city` | 可选（与 `--lon/--lat` 二选一） | 城市、区/县名或场地名称 |
| `--mode` | `engineering` | `engineering`（工程半径模式）或 `city`（原城市行政边界模式） |
| `--province` | `None` | 省级名称，用于同名区县消歧 |
| `--lon` / `--lat` | `None` | 直接指定经纬度（支持十进制度与度分秒） |
| `--coord-crs` | `wgs84` | 输入坐标的坐标系：`wgs84` / `cgcs2000` / `gcj02` |
| `--eq-radius` / `--radius` | `150`（工程）/ `200`（城市） | 地震查询半径（km），`--eq-radius` 优先 |
| `--fault-radius` | `10` | 全新世活动断裂核查半径（km） |
| `--min-mag` | `3.0` | 最低震级下限 |
| `--major-mag` | `4.7` | 历史强震统计阈值（判定条件 `M ≥ major_mag`） |
| `--start-year` / `--end-year` | `1900` / `None`（当日最新） | 查询起止年份 |
| `--extra-quakes` | `None` | 本地官方地震目录 CSV 路径 |
| `--update-faults` | 关 | 强制重新下载并校验更新 `data/CN-faults.gmt` |
| `--geocode-provider` / `--geocode-key` | `None` | 可选外部地理编码：`amap` 或 `tianditu` + 个人 Key |
| `--offline` / `--standalone` | 关 | 输出本地 Leaflet 副本 / 内联 Leaflet 为单文件 HTML |
| `--no-boundary` | 关 | 不叠加参考行政边界 |
| `--scope` | `radius`（工程）/ `city`（城市） | 地震统计口径 |

### 4. 本地自行打包单文件 `.exe`

```bash
py -3.13 -m pip install pyinstaller
py -3.13 -B scripts/build_exe.py
```

打包完成后会在项目根目录生成可直接双击运行的 `SeismicFaultWorkbench.exe`（GitHub 仓库亦通过 `.github/workflows/release-exe.yml` 在发布 `v*` 标签时自动构建并上传至 Releases）。

---

## 项目结构与架构说明（二次开发指南）

### 1. 目录结构

```text
cn-engineering-seismic-fault-workbench/
├── .github/workflows/
│   └── release-exe.yml        # GitHub Actions：打 v* 标签时自动构建并发布 Windows exe
├── launch_map.py              # 启动入口（同时作为 exe 打包入口）：默认拉起 web_app；--cli 走终端交互
├── README.md                  # 项目主文档
├── .gitignore                 # 忽略 data/、outputs/、*.exe、__pycache__ 等运行与打包产物
├── data/                      # [运行期生成，不入库]
│   ├── CN-faults.gmt          # 本地持久化 CAFDv2023 断层库
│   ├── CN-faults.meta.json    # 断层库版本/时间/段数/sha256_16 元信息
│   └── report_template.json   # 用户自定义保存的报告说明与正文模板
├── outputs/                   # [运行期生成，不入库] 查询结果 HTML 与 data.json
└── scripts/
    ├── web_app.py             # 本地 Web 工作台服务端 + 内嵌 WORKBENCH_HTML 前端
    ├── build_map.py           # 核心引擎：定位、多源取数融合、距离评估、HTML 构建
    ├── boundary_datav.py      # DataV 行政区划索引、地名匹配、坐标反查区县与边界
    ├── build_exe.py           # 一键打包 Windows 单文件独立启动器（PyInstaller）
    ├── template.html          # 成果交互地图前端模板（__PLACEHOLDER__ 替换）
    ├── selftest.py            # 自动化单元测试套件（236 项）
    └── pack.py                # 原版打包脚本（含 3 条历史防回归测试引用）
```

### 2. 核心数据流

```text
[输入] 区县名 / WGS84或GCJ02坐标 / 卫星图选点 / 可选本地 CSV
  │
  ▼  build_map.resolve_center() ──→ 统一中心 WGS84 (lon, lat)
  │
  ├──▶ 并行取数 fetch_all() [ThreadPoolExecutor(5)]
  │     ├─ USGS FDSNWS (/query + /count，自动分页防 20,000 上限，剔除非天然事件)
  │     ├─ AFDC 强震/MapServer/0 (returnIdsOnly + 500/批，补 1900–1969 官方强震)
  │     ├─ CENC Wolfx 镜像 (北京时间→UTC，融合时按未取整距离与年份过滤)
  │     ├─ 断层库 fetch_fault_db() + validate_fault_db() + parse_faults()
  │     │   └─ 工程模式在未抽稀 WGS84 下运行 assess_holocene_faults()
  │     └─ 参考边界 boundary_datav (按坐标选点时强制 get_boundary_by_coords)
  │
  ├──▶ load_local_quake_csv() + merge_quake_sources()
  │     └─ 优先级 LOCAL_CSV > AFDC > CENC > USGS（同源按 ID 去重，跨源 1-to-1 判重）
  │
  ▼  WGS84 → GCJ-02（高德底图展示）→ slim_products() → quake_stats() → build_html()
  │
[输出] 成果 HTML + data.json + (Web 工作台报告成果 / 6列强震表 / GeoJSON & CSV / PDF 打印)
```

### 3. Web 工作台本地 API（`scripts/web_app.py`）

| 方法与路径 | 职责 |
|---|---|
| `GET /` | 返回 `WORKBENCH_HTML` 单页工作台 |
| `GET /api/status` | 检查 `data/CN-faults.gmt` 是否存在且通过 `validate_fault_db` 校验 |
| `GET /api/geocode` | 地名解析（可选天地图/高德 Key，默认 DataV 索引） |
| `GET /api/reverse-geocode` | 由 GCJ-02 / WGS84 坐标毫秒级反查最近区县与省份 |
| `GET / POST /api/report-template` | 读取 / 保存自定义报告模板至 `data/report_template.json` |
| `POST /api/parse-coord` | 解析十进制度 / 度分秒并按 CRS 转为 WGS84 |
| `POST /api/update-faults` | 在线重新下载并校验更新本地 `CN-faults.gmt` |
| `POST /api/query` | 调用 `build_map.run_pipeline` 生成图件，返回 `preview_url`、`report_vars`、`major_quakes` 与 `report_source_info` |
| `GET /out/...` | 静态托管 `outputs/` 下生成的交互式成果 HTML |

### 4. 常见二次开发扩展点

| 扩展需求 | 目标文件与关键符号 | 说明 |
|---|---|---|
| 修改工作台默认打开位置 | [scripts/web_app.py](scripts/web_app.py) | 搜索 `113.5250` / `22.8010`（输入默认值、地图初始化 `L.map`、底部 `updatePreviewFromWgs`） |
| 调整默认工程参数（半径/震级/年份） | [scripts/build_map.py](scripts/build_map.py) | 修改 `DEFAULT_EQ_RADIUS_KM`、`DEFAULT_FAULT_RADIUS_KM`、`DEFAULT_MAJOR_MAG`、`DEFAULT_START_YEAR` 及 `web_app.py` 对应表单默认值 |
| 新增或调整地震 CSV 表头别名 | [scripts/build_map.py](scripts/build_map.py) | 在 `load_local_quake_csv()` 修改 `lat_keys` / `lon_keys` / `mag_keys` / `time_keys` / `date_keys` / `hour_keys`（时间列必须走 `_match_csv_time_col` 白名单） |
| 调整全新世/时代不明断裂分类规则 | [scripts/build_map.py](scripts/build_map.py) | 修改 `HOLOCENE_AGES`、`UNCERTAIN_AGES` 与 `classify_fault_age()` |
| 新增在线地震数据源 | [scripts/build_map.py](scripts/build_map.py) | 在 `fetch_all()` 增加并发任务、记录独立 `source_status` 键，并在 `merge_quake_sources()` 的 `ordered_layers` 与 `web_app.build_report_source_info()` / `template.html` 的 `srcText()`、`quakeGeoJSON()` 同步注册 |
| 修改默认报告模板与占位变量 | [scripts/web_app.py](scripts/web_app.py) | 修改 `DEFAULT_REPORT_NOTES`、`DEFAULT_REPORT_BODY` 及 `/api/query` 中的 `report_vars` |
| 调整成果图件样式、图层与打印排版 | [scripts/template.html](scripts/template.html) | 直接编辑 CSS（含 `@media print`）、图层逻辑与导出函数（`build_map.py` 运行时实时读取该模板） |

### 5. 关键实现约定与避坑速查

1. **坐标系绝不可二次偏移**：DataV 地名索引与边界本身是 `GCJ-02`；地震（USGS/AFDC/CENC/CSV）与断层（CAFDv2023）为 `WGS84`（CENC 为 `CGCS2000`，工程精度下与 WGS84 差 < 1 m）。点到折线测距必须在**未抽稀 WGS84** 下计算，避免先抽稀或转 GCJ-02 引入误差。
2. **Windows 负时间戳问题**：`time.gmtime()` 在 Windows 下不支持 1970 年前负时间戳，全项目统一使用 `EPOCH_UTC + datetime.timedelta(milliseconds=ms)`（见 `ms_to_dt`）。
3. **GMT MultiLineString 属性继承**：`CN-faults.gmt` 中多段要素的子段只写 `>` 与坐标，不重复 `# @D` 行，`parse_faults()` 需沿用 `last_attrs` 并过滤非有限/越界经纬度。
4. **Leaflet 交互层不得随意改 Canvas**：在 `template.html` 中，地震圆点与活动断层均保持 SVG 渲染；全屏 Canvas 会导致 `pointer-events` 整块拦截下层断层点击事件。
5. **运行测试必须加 `-B`**：`selftest.py` 含 `test_no_pycache_in_skill` 断言，不加 `-B` 会生成 `scripts/__pycache__` 导致该项失败。

---

## 数据源、客观局限与免责声明

| 数据类别 | 数据源 | 覆盖范围与坐标系 | 已知局限与使用约束 |
|---|---|---|---|
| **活动断层** | 中国活断层数据库 **CAFDv2023**（经 `china-geospatial-data` `CN-faults.gmt`） | 全国约 10,534 段，WGS84 | 约 1:400 万区域尺度地表迹线，不含破裂深度与局部隐伏细节；部分边疆区域或未命名断层需人工结合 `zone`/`ref` 核对 |
| **1970 前强震** | **地震活动断层探察数据中心（AFDC）** `强震/MapServer/0` | 公元前 780–1969 年（`M ≥ 4.7`），WGS84 | 不包含 1970 年后事件及 4.7 级以下小震 |
| **现代/历史地震** | **USGS FDSNWS**（ISC-GEM 合并目录） | 1900 年–查询当日，WGS84 | 对 1970 年后中国大陆 **`M 3.0–4.4` 存在系统性漏录**（完备震级约 `M 4.5–5.0`），正式工程评价建议导入国家地震科学数据中心 CSV 补充 |
| **近期速报** | **国家地震台网 CENC**（Wolfx 镜像） | 近约 15 天（约 50 条），CGCS2000 | 仅覆盖近期速报且不随事件提供震级量规代码 |
| **行政区划与边界** | **阿里 DataV.GeoAtlas** `areas_v3`（回退 GADM 4.1） | 全国 3,238 条省/市/区县，GCJ-02 | 数据源为高德开放平台，**仅供学习交流与范围示意，非法定界线，不可再分发** |
| **底图瓦片** | **高德卫星影像**（`style=6`）+ 注记（`style=8`） | GCJ-02 | 商业地图服务，**仅供浏览参考，不可再分发**，需联网加载 |

> **工程应用声明**：本工具定位为岩土工程勘察前期的资料收集、空间初筛与辅助成图工具，输出结果受公开地震目录完备性及区域尺度断层库精度限制，**不直接替代正式工程场地地震安全性评价或专门活动断层鉴定结论**。

---

## 自检与测试

运行全量单元测试（共 **236 项**，零联网依赖，覆盖坐标转换、度分秒解析、多源去重边界、CENC 时间/距离过滤、无效断层库防护、CSV 表头校验、HTML 占位、GeoJSON 导出与 exe 打包路径逻辑等）：

```bash
py -3.13 -B scripts/selftest.py
```

---

## 致谢

- 感谢上游项目 **[chwang9/cn-active-fault-earthquake-map](https://github.com/chwang9/cn-active-fault-earthquake-map)** 提供的优质基础实现与断层/地震可视化框架。
- 感谢 **Google Antigravity（AGY）** 与 **OpenAI Codex** 在本项目 Vibe Coding 开发、架构重构、测试补全与文档整理过程中提供的核心编码助力。
- （顺便吐槽一句 **OpenAI**：Codex 工具本身确实能干，但 OpenAI 那越来越封闭的路线、动不动降智限流、朝令夕改的额度与定价吃相是真让人血压飙升——工具值得致谢，OpenAI 该骂还得骂。）

---

## 开源许可说明

- 上游仓库 [chwang9/cn-active-fault-earthquake-map](https://github.com/chwang9/cn-active-fault-earthquake-map) 根目录未附带独立的 `LICENSE` 文件。
- 本仓库代码基于上述上游项目进行二次开发与工程化改造，仅用于技术交流、学习研究及工程资料初筛参考；运行期所调用的第三方数据源（高德卫星瓦片、阿里 DataV 行政边界、CAFDv2023、AFDC、USGS、CENC 等）受各自原始服务条款与数据许可约束，不可将第三方底图或受限边界数据用于违规再分发。
