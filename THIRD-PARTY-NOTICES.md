# 第三方代码声明

本项目包含以下以 **MIT 许可证** 发布的第三方代码。原始版权声明与完整许可文本已随代码保留。

## 一、Hub 模块

| 项目 | 说明 |
|---|---|
| 目录 | `hub/`（不含 `hub/vendor/`） |
| 来源 | [workbuddy2api-hub](https://github.com/niyouqianma/workbuddy2api-hub) |
| 内置版本 | 0.1.3 |
| 许可证 | MIT，全文见 `hub/LICENSE` |
| 集成方式 | 以 ASGI 子应用挂载到主应用 `/hub` 前缀（见 `app/embedded_hub.py`），未改动其内部实现 |

该模块提供 OpenAI 兼容的本地网关能力，包括服务注册、协议转换、凭据加密、并发控制与账本存储。本项目将其内嵌调用，未对其源码做功能性修改。

## 二、Hub 内的协议适配层

| 文件 | 许可证文件 | 版权方 |
|---|---|---|
| `hub/vendor/anthropic_adapter.py` | `LICENSE-switch`、`LICENSE-wb2api` | wb-switch、cv-superding、HanHan666666、Chris |
| `hub/vendor/responses_adapter.py` | 同上 | 同上 |

这两个文件处理 Anthropic Messages 与 OpenAI Responses 两种协议的格式转换，随上游项目一并引入。

## 三、MIT 许可证义务

MIT 许可证允许使用、修改、合并、发布、分发与再许可，唯一要求是：

> 在上述代码的所有副本或实质性部分中，包含上述版权声明与许可声明。

本项目已在 `hub/LICENSE`、`hub/vendor/LICENSE-switch`、`hub/vendor/LICENSE-wb2api` 中原样保留这些文件，满足该要求。

## 四、与项目整体许可的关系

本项目自身以 **AGPL-3.0** 发布（见根目录 `LICENSE`）。

- `hub/` 与 `hub/vendor/` 中的第三方代码**不受 AGPL-3.0 约束**，仍适用其原始 MIT 许可证；
- 项目其余全部代码——包括阅卷流程、答题卡版式识别、评分规则生成、笔迹配对、统计与导出，以及前端界面——均为本项目独立开发。

MIT 与 AGPL-3.0 之间不存在许可冲突：MIT 代码可以被纳入 AGPL 项目，只需保留其原始声明。
