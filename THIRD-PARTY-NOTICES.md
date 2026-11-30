# 第三方代码声明

本项目的 `hub/vendor/` 目录包含以下以 **MIT 许可证** 发布的第三方代码。这些文件的原始版权声明与完整许可证文本已随代码保留在同目录下。

| 文件 | 许可证文件 | 版权方 |
|---|---|---|
| `hub/vendor/anthropic_adapter.py` | `LICENSE-switch` / `LICENSE-wb2api` | wb-switch、cv-superding、HanHan666666、Chris |
| `hub/vendor/responses_adapter.py` | `LICENSE-switch` / `LICENSE-wb2api` | 同上 |

## MIT 许可证义务

分发本软件或其衍生作品时，须：

1. 在上述文件的副本中保留原有版权声明；
2. 保留完整的 MIT 许可证文本（`LICENSE-switch`、`LICENSE-wb2api`）。

本项目已在 `hub/vendor/` 中原样保留上述许可证文件，满足该要求。

## 与项目整体许可的关系

本项目自身以 **AGPL-3.0** 发布（见根目录 `LICENSE`）。`hub/vendor/` 中的第三方代码**不受 AGPL-3.0 约束**，仍适用其原始 MIT 许可证。两者互不替代。

## 说明

`hub/vendor/` 仅包含协议适配层（Anthropic Messages 协议与 OpenAI Responses 协议的转换）。项目其余全部代码——包括阅卷流程、答题卡识别、评分规则、笔迹配对、统计导出以及 `hub/` 下除 `vendor/` 外的模块——均为本项目独立开发。
