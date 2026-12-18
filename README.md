# 阅卷工坊 · 全智能阅卷系统（原生桌面版）

[![Build](https://github.com/yandc1223/grading-workshop/actions/workflows/build-release.yml/badge.svg)](https://github.com/yandc1223/grading-workshop/actions/workflows/build-release.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)

面向教师的 Windows 阅卷工具。原生桌面界面基于 **PySide6 + Qt Quick/QML**，后端与内置模型网关在本机运行，支持 **本地阅卷** 和 **网阅模式**。

**当前版本：4.1.11** · 平台：Windows 10 / 11 (x64) · 许可证：AGPL-3.0 · 作者：严东晨

## 功能

| 模块 | 功能 |
|---|---|
| 本地阅卷 | 上传合并 PDF/答题卡照片，框选作答区，手动或 AI 识别；可提交学生姓名和学号名单自动核对并修正姓名；试评、批量评分、双评、人工改分、统计和 XLSX/PDF 导出 |
| 网阅模式 | 在网阅平台窗口上框选答案区、得分框（或打分按钮区）和提交位置；换卷只比较作答画面；试评不提交；真实 RPA 填分、提交和换卷检测 |
| 统计报告 | 本地统计、网阅统计、需复核项目、小题统计和逐份识别记录 |
| 模型设置 | OpenAI 兼容视觉模型，或内置 WorkBuddy Hub 扫码接入；支持并发、超时、输出上限等设置 |

## 界面预览

![网阅模式](docs/screenshot-online.png)

![本地阅卷](docs/screenshot-local.png)

![统计报告](docs/screenshot-report.png)

![超时收尾确认](docs/screenshot-finish.png)

## 下载与安装

到 [Releases](https://github.com/yandc1223/grading-workshop/releases) 下载 `GradingWorkshop-<版本号>.exe`，双击运行，无需安装 Python。发布附件和 `SHA256SUMS.txt` 由 GitHub Actions 从对应标签的源码构建。

```powershell
Get-FileHash .\GradingWorkshop-4.1.11.exe -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

程序和测试数据保存在程序同级的 `data/` 目录；运行时生成的项目、密钥和模型配置不会提交到仓库。

## 从源码运行

需要 Python 3.13 和 Windows 10/11 x64。建议在独立虚拟环境中：

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python main.py
```

也可运行 `run.ps1`（使用 `.venv` 或 `GRADER_PYTHON`）。如需让开发或测试使用独立数据目录：

```powershell
$env:GRADER_DATA_DIR = "$env:TEMP\grading-workshop-dev"
$env:GRADER_PORT = "0"
python main.py
```

## 自行打包

需要 .NET Framework 4.x 的 `csc.exe`（Windows 自带）；先安装依赖和 PyInstaller：

```powershell
pip install -r requirements.txt pyinstaller
python build_native.py
# 产物：dist\阅卷工坊.exe
```

GitHub Actions 的 `Build Windows Release` 工作流会在推送 `v*` 标签时构建单文件并发布 Release；手动触发只上传 Actions artifact。

## 网阅收尾（4.1.4）

批量提交后默认等待 **10 秒**仍未确认下一份新答卷时，程序弹出提示：

- **继续等待**：不结束本轮；仍未换卷则稍后再次提醒。
- **结束本次批阅**：最后一份纳入统计并标记为“人工确认收尾”；点击后还会再次核对画面，出现新答卷就继续批阅。
- 弹窗期间检测到新答卷会自动撤回提示；按 F8 中途停止仍为“待核对”，不会误算为已完成。

## 近期更新（4.1.5 – 4.1.11）

- **4.1.5**：网阅区域选择移除「换卷标识」，换卷改为只比较作答画面；原生框选工具栏改为与主界面一致的圆角卡片、靛蓝主色和悬停/按下/焦点反馈。
- **4.1.6**：本地阅卷选择题评分规则框按可用高度自适应收缩，「开始阅卷」按钮保留在首屏；进入手动框选前先清除当前题目的 AI 框选。
- **4.1.7 / 4.1.8**：选择题截图识别答案后同步生成并写入评分规则；手动粘贴答案改为「写入评分规则」一次完成校验与写入。
- **4.1.9 / 4.1.10**：「框选答案区域」按钮移入「区域选择」标题行右侧，统一为蓝紫色并优化布局。
- **4.1.11**：「开始阅卷」行新增「提交学生姓名和学号文件」，支持 Excel、CSV 和图片名单，学号一致或姓名相似度唯一最高时自动修正 AI 识别的姓名，拿不准的提示人工核对。

完整版本记录见 [CHANGELOG.md](CHANGELOG.md)。

## 测试

测试使用临时数据目录、模拟模型及离屏 Qt，不会调用真实付费模型或对真实平台提交。

```powershell
python test_finish_timeout.py
python test_finish_ui.py
python test_flow.py
python test_audit_perf.py
```

更多入口见 `test_*.py` 和 `smoke.py`。需要真实模型和平台的功能未包含在这些离线测试中。

## 目录结构

```
main.py                  # Qt 入口、本地 HTTP 桥、--check-native
app/                     # FastAPI 后端：本地阅卷、网阅 RPA、报告、模型客户端
hub/                     # 内置 WorkBuddy Hub（MIT；见 THIRD-PARTY-NOTICES.md）
qml/                     # Qt Quick/QML 页面与通用组件
build_native.py          # PyInstaller 单文件构建
requirements.txt
docs/                    # 界面截图
.github/workflows/       # GitHub Actions 自动构建
```

## 已知限制与数据边界

- 仅支持 Windows；网阅 RPA 依赖屏幕坐标和窗口位置，窗口、分辨率或缩放变化后请重新框选。
- 已知问题：网阅框选工具栏在左侧或上方扩展的副屏上可能不可见，关闭框选后大图与 GDI 资源释放偏慢，超大屏重绘开销偏高，详见更新日志 4.1.5 条目。
- 模型分数需要教师抽查；双评和置信度只用于辅助。
- 学生作答和模型密钥保存在本机 `data/`；如果模型配置为云端接口，作答图片会发送到该模型服务。
- 本轮发布未附带学生数据、密钥或本地测试 Hub 数据库。

## 许可证与第三方声明

项目自身源代码、QML 界面和文档以 **AGPL-3.0** 发布，见 [LICENSE](LICENSE) 与 [第三方代码声明](THIRD-PARTY-NOTICES.md)。`hub/` 与 `hub/vendor/` 的第三方代码沿用其 MIT 许可证，原始许可文本保留。

**作者**：严东晨
