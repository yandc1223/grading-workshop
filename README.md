# 阅卷工坊 · 全智能自动阅卷系统

[![Build](https://github.com/wdxydc-lgtm/grading-workshop/actions/workflows/build-release.yml/badge.svg)](https://github.com/wdxydc-lgtm/grading-workshop/actions/workflows/build-release.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![Downloads](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/wdxydc-lgtm/grading-workshop/main/metrics/badge.json)](https://github.com/wdxydc-lgtm/grading-workshop/releases)

> 面向中小学教师的本地优先全智能自动阅卷系统：导入答题卡 → 自动识别版式 → 用自然语言写评分规则 → 批量自动批改 → 导出留痕 PDF 与成绩 Excel。

**当前版本：2.1.7** · 平台：Windows 10 / 11 (x64) · 许可证：AGPL-3.0 · 作者：严东晨

阅卷工坊把「一个可离线部署的多模态模型」包装成教师可直接操作的自动阅卷台：答题卡切页、版式识别、作答区域定位、评分规则生成、批量判分与成绩统计全流程自动完成，教师只需在关键环节确认。所有项目数据保存在程序同级的 `data/` 目录，不经过任何中转服务器；模型只通过标准 OpenAI 兼容接口（`/v1/chat/completions`）调用，可指向本机 Ollama、局域网推理服务或你信任的云端服务。

---

## 下载趋势

![下载趋势](metrics/downloads.svg)

## 界面预览

**本地阅卷** —— 左侧项目与题目列表，中间答题卡预览与区域框选，右侧评分规则与批量控制。

![本地阅卷](docs/screenshot-local.png)

**网阅模式** —— 在已有网页阅卷系统中自动填写分数并提交，可先试运行不写入。

![网阅模式](docs/screenshot-rpa.png)

**统计报告** —— 班级均分、最高分、双评分歧项，一键导出批改留痕 PDF 与成绩统计 Excel。

![统计报告](docs/screenshot-report.png)

---

## 核心能力

1. **答题卡整体识别**：导入一份合并 PDF 或照片文件夹，自动切分页、识别答题卡版式与作答区域，也支持手动框选答案区、得分框、提交框。
2. **自然语言评分规则**：用中文描述给分要求（如「写出两点给 2 分，只写一点给 1 分」），「起草评分规则」会生成结构化规则；可随时修改、补充、展开查看。
3. **双评复核**：同一题两次识别结果不一致、或分差超过复核阈值时，自动标记为待复核，报告中标红提示人工核对。
4. **网阅模式（RPA）**：面向已有的网页阅卷系统，自动完成「定位答案 → 填分 → 提交 → 下一份」，支持批量参数设置、试运行（不写入）与 F8 紧急停止。
5. **成绩导出**：批改留痕 PDF（逐份逐题保留判分依据）与成绩统计 Excel（班级均分、逐份得分、排名、状态）。
6. **本地优先**：项目、图片、成绩全部落在本地磁盘，卸载即走，不产生云端副本。

---

## 快速开始

### 方式一：下载发布版（推荐给教师用户）

到 [Releases](../../releases) 下载 `GradingWorkshop-<版本号>.exe`，双击即可运行，无需安装 Python 或任何依赖。

发布包由 GitHub Actions 从对应 tag 的源码自动构建，**未附带任何学生数据或模型密钥**。下载后建议核对完整性：

```powershell
# PowerShell：比对输出与 SHA256SUMS.txt 中的值
Get-FileHash .\GradingWorkshop-2.1.7.exe -Algorithm SHA256
```

> 只从本仓库的 Releases 页面下载。其他渠道获取的同名文件无法保证未被篡改。

### 方式二：从源码运行

```bash
# 建议在虚拟环境中执行
python -m venv .venv
.venv\Scripts\activate

pip install -r requirements.txt
python desktop.py
```

程序会启动本地服务，并在独立的 Edge / Chrome 应用窗口中打开界面 —— 界面复用系统中已安装的浏览器，因此不额外捆绑 Chromium。

若只需后端调试，也可直接以服务方式启动，然后用浏览器访问：

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8765
# 打开 http://127.0.0.1:8765
```

### 方式三：自行打包为单文件 exe

```bash
python build_exe.py
# 产物：dist/阅卷工坊.exe
```

打包前请确认：

- 已安装 .NET Framework 4.x（脚本会调用 `csc.exe` 编译 `app/ScoreButtons.cs` 这一 UI 自动化辅助程序）；
- `web/favicon.ico` 与图标由脚本自动重绘生成，无需手工准备素材。

---

## 模型配置

程序只依赖 OpenAI 兼容协议，不绑定任何厂商。默认配置指向本机 Ollama：

```json
{
  "base_url": "http://127.0.0.1:11434/v1",
  "api_key": "local",
  "model": "qwen3-vl:8b",
  "timeout": 180,
  "concurrency": 2
}
```

选型要点（基于实测经验，非硬性要求）：

- **必须支持图像输入**。判分依据是作答区域的截图，纯文本模型无法工作。
- 手写体识别质量直接决定分数可信度，建议 7B 以上的视觉语言模型；对字迹潦草的班级，可适当提高 `dpi` 并降低 `concurrency`。
- `concurrency` 与显存成正比关系。单卡 8GB 显存建议保持 1–2，盲目提高会因显存不足退化为串行甚至请求失败。

配置会写入 `data/settings.json`，**该文件已被 `.gitignore` 排除**，请勿将其提交到公开仓库。

---

## 目录结构

```
grading-workshop/
├── app/                  # FastAPI 后端
│   ├── main.py           # 主路由：项目、题目、批改、导出
│   ├── grading.py        # 评分主流程与双评复核
│   ├── llm.py            # OpenAI 兼容多模态客户端
│   ├── rubric_chat.py    # 评分规则助手（/api/rubric）
│   ├── rpa_batch.py      # 网阅模式批量自动化（/api/rpa）
│   ├── card_layout.py    # 答题卡版式识别
│   ├── card_pairing.py   # 正反面/多页配对
│   ├── region_detection.py
│   ├── printed_card.py   # 印刷体识别
│   ├── score_panel.py    # 得分框与分数面板
│   ├── ScoreButtons.cs   # UI 自动化辅助（编译为 ScoreButtons.exe）
│   └── card_ocr.ps1      # Windows OCR 兜底
├── web/                  # 原生 JS 前端（无构建步骤）
├── desktop.py            # 桌面入口：拉起本地服务 + 应用窗口
├── build_exe.py          # PyInstaller 单文件打包脚本
├── requirements.txt
├── docs/                 # 界面截图
└── .github/workflows/
    └── build-release.yml # 自动构建与发布流程
```

---

## 自动构建

仓库配置了 GitHub Actions 流水线（`.github/workflows/build-release.yml`）：

- **推送 `v*` 标签**时，自动在 `windows-latest` 上编译 C# 辅助程序、打包单文件 exe、生成 `SHA256SUMS.txt`，并作为附件发布到对应的 Release；
- **手动触发**（Actions 页面 → Run workflow）只构建并上传 artifact，不发布 Release，用于验证改动；
- 产物文件名统一使用 ASCII（`GradingWorkshop-<版本>.exe`），避免不同系统间的文件名编码差异。

这套流程的价值在于**可验证性**：任何人都能确认 Release 中的 exe 确实由该 tag 的源码编译而来，而非他人二次打包。若你发现来源不明的「阅卷工坊」安装包，可用校验值比对识别。

运行时生成（均不入库）：`data/`（项目、图片、`settings.json`、`boot.log`）、`dist/`、`build/`。

---

## 隐私与数据

- 仓库与发布包中**不包含任何学生数据、成绩或学校信息**；`data/` 已在 `.gitignore` 中排除。
- 阅卷过程中，作答区域截图会发送到**你自己配置的模型服务**。若配置为云端服务，等同于把学生作答图片上传至该服务商 —— 涉及未成年人信息，请务必先确认合规要求，优先使用本地或校内自建推理服务。
- 本地服务默认仅监听 `127.0.0.1:8765`，不对局域网开放。

---

## 已知限制

- **仅支持 Windows**。窗口管理、UI 自动化与 OCR 兜底均依赖 Win32 API，未做跨平台适配。
- **网阅模式依赖屏幕坐标与窗口位置**。更换分辨率、缩放比例或浏览器窗口大小后，需重新框选答案区/得分框/提交框。
- **判分结果需人工抽查**。模型对手写体、图表题、开放性表述的判断存在波动，双评复核只能降低而非消除误判，最终成绩应由教师确认。
- 单机单进程设计，不支持多教师协同或集中式题库管理。

---

## 参与贡献

欢迎提交 Issue 反馈识别错误、版式兼容问题或功能建议。提 Issue 时请附上脱敏后的截图（遮盖姓名、学号、学校），并说明模型名称与版本、DPI 设置，这三点是定位问题的必要信息。

---

## 许可证

本项目采用 [GNU Affero General Public License v3.0](LICENSE)（AGPL-3.0）发布，版权所有 © 2026 严东晨。

这意味着：

- 你可以自由使用、修改、再分发本项目，包括用于商业目的；
- 但**任何分发或通过网络提供服务的修改版本，都必须以 AGPL-3.0 公开其完整源码**；
- 必须保留原作者署名与许可证声明。

AGPL-3.0 的「网络服务」条款（第 13 条）专门覆盖了「把程序部署成网站供他人使用」这种场景 —— 即使不分发安装包，只要通过网络对外提供服务，同样需要提供源码。

若你希望在闭源环境中集成本项目、或需要不受 AGPL 约束的商业授权，请通过 Issue 联系作者洽谈。

> 说明：作者原意为教育场景提供免费工具。选择 AGPL-3.0 是为了确保改进成果回馈社区，防止被闭源包装成商业产品转售。

---

**作者**：严东晨 · 由本人独立设计与开发
