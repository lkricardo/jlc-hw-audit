# 开源硬件发布前审查 Agent

> 嘉立创EDA AI生态热身赛 · 工具生态赛道（tool-ecosystem）参赛作品
> 话题：#嘉立创EDA AI生态热身赛　|　截止：2027-02-12

一个**零依赖（仅 Python 标准库）**的发布前静态审查工具：把硬件项目文件夹交给它，
它自动核对 BOM、位号、3D 模型、许可证与发布文档，输出带严重度分级的
Markdown + JSON 报告，帮开源硬件作者在发布前拦住最常见的翻车点——
BOM 缺型号没法买、位号重复贴错件、没写许可证别人不敢用、用了停产料复现不了。

## 快速开始

要求：Python 3.10+，无需安装任何第三方包。

```bash
# 审查自己的项目（从嘉立创EDA 导出 BOM 为 CSV 放进项目文件夹即可）
python3 hw_audit.py <你的项目文件夹> --out-dir reports

# 跑自带示例：合格项目应 PASS 满分，问题项目应 FAIL 并列出全部问题
python3 hw_audit.py samples/good-project   --out-dir examples/good-project
python3 hw_audit.py samples/flawed-project --out-dir examples/flawed-project

# 自动化测试（9 个用例）
python3 -m unittest discover -s tests -v
```

实测结果（2026-12-25 本机运行）：

| 示例 | 结论 | 评分 | error | warning | info | 退出码 |
|---|---|---|---|---|---|---|
| `samples/good-project` | PASS ✅ | 100/100 | 0 | 0 | 1（许可证识别为 MIT） | 0 |
| `samples/flawed-project` | FAIL ❌ | 0/100 | 8 | 15 | 0 | 1 |

示例报告已生成在 `examples/good-project/` 与 `examples/flawed-project/`
（各含 `audit-report.md` 与 `audit-report.json`），可直接打开对照。

## 检查项一览

| 类别 | 检查内容 | 代码 | 严重度 |
|---|---|---|---|
| BOM 完整性 | 找不到 BOM CSV | `BOM_MISSING` | error |
| BOM 完整性 | 缺必需列（位号/MPN/封装/数量） | `BOM_COLUMN_MISSING` | error |
| BOM 完整性 | 某行缺 MPN 制造商型号 | `MPN_MISSING` | error |
| BOM 完整性 | 某行缺封装 footprint | `FOOTPRINT_MISSING` | error |
| BOM 完整性 | 数量缺失 / 不是正整数 | `QTY_MISSING` / `QTY_INVALID` | error |
| BOM 完整性 | 位号个数与 qty 不一致 | `QTY_MISMATCH` | warning |
| 位号重复 | 同一位号出现多次 / 位号为空 | `DESIGNATOR_DUPLICATE` / `DESIGNATOR_MISSING` | error |
| 3D 模型 | 无 3D 模型列 / 某行缺引用 | `MODEL3D_COLUMN_MISSING` / `MODEL3D_MISSING` | warning |
| 3D 模型 | 引用指向不存在的文件 | `MODEL3D_FILE_NOT_FOUND` | warning |
| 许可证 | 无 LICENSE / 内容过短 / 无法识别 | `LICENSE_MISSING` / `LICENSE_EMPTY` / `LICENSE_UNRECOGNIZED` | error / warning / warning |
| 发布文档 | 无 README / 过短 / 缺章节 | `README_MISSING` / `README_TOO_SHORT` / `README_SECTION_MISSING` | error / warning / warning |
| 发布文档 | 无 CHANGELOG / 发布说明 | `RELEASE_DOC_MISSING` | warning |
| 停产风险 | obsolete / EOL / discontinued / 停产 | `OBSOLETE_RISK` | error |
| 停产风险 | NRND / not recommended / 不推荐 / last time buy | `OBSOLETE_RISK` | warning |

每条发现包含：代码、严重度（severity）、类别、位置（文件:行号）、问题说明与修复建议。

**评分与退出码**：100 分起扣，error −15、warning −5、info −1（许可证识别成功不扣分），
最低 0 分。结论 PASS（无 error 无 warning）/ WARN（仅 warning）/ FAIL（有 error）。
退出码：`0` 无 error；`1` 有 error（加 `--strict` 时有 warning 也为 1，可接 CI 门禁）；
`2` 参数或路径错误。

## BOM 格式说明

- 自动定位 BOM：优先文件名含 `bom` 的 `.csv`，否则找表头含位号列的 CSV（递归查找）。
- 表头中英文别名均可：`Designator/位号`、`MPN/型号/料号`、`Footprint/Package/封装`、
  `Qty/Quantity/数量`、`3D Model/模型`、`Description/描述/状态` 等。
- 位号一格多值用逗号分隔（如 `"R1,R2,R3,R4"`），工具会逐个查重并与 qty 对账。
- 编码兼容 UTF-8（含 BOM）与 GB18030，分隔符兼容逗号与分号，适配国内 EDA 导出习惯。
- 3D 模型引用写相对路径（如 `models/R_0603.step`）时会核对文件真实存在。

## 验收表

| # | 需求 | 实现方式 | 证据（文件/命令） | 状态 |
|---|---|---|---|---|
| 1 | BOM CSV 完整性：缺 MPN/footprint/qty 检出 | `hw_audit.py:audit_bom` 逐行校验，含数量正整数校验 | `samples/flawed-project/bom.csv` → 报告含 `MPN_MISSING`/`FOOTPRINT_MISSING`/`QTY_MISSING`/`QTY_INVALID`；测试 `test_bom_completeness_findings` | ✅ 通过 |
| 2 | 位号重复检出 | 位号拆分后计数查重，另查位号为空与 qty 对账 | flawed 报告 `DESIGNATOR_DUPLICATE`（R1 出现 2 次）；测试 `test_duplicate_designator_and_qty_mismatch` | ✅ 通过 |
| 3 | 3D 模型引用缺失检出 | 查 3D 列存在性、逐行引用、相对路径文件存在性 | flawed 报告 `MODEL3D_MISSING`×4、`MODEL3D_FILE_NOT_FOUND`×3；测试 `test_model3d_and_license_and_docs` | ✅ 通过 |
| 4 | LICENSE 文件存在性检查 | 根目录查 LICENSE/COPYING，验非空并识别 MIT/Apache/GPL/BSD/CERN-OHL | good 报告 `LICENSE_OK`（MIT）；flawed 报告 `LICENSE_MISSING` | ✅ 通过 |
| 5 | README/发布文档检查 | 查 README 存在、长度、四大章节（介绍/硬件/使用/许可证），查 CHANGELOG/发布说明 | flawed 报告 `README_TOO_SHORT`+`README_SECTION_MISSING`×4+`RELEASE_DOC_MISSING` | ✅ 通过 |
| 6 | 停产风险关键词标记 | 中英关键词表分级匹配（英文词边界防误伤），扫 BOM 整行 | flawed 报告 `OBSOLETE_RISK` error（obsolete/停产）+ warning（NRND）；测试 `test_obsolete_risk_flagged_with_severity` | ✅ 通过 |
| 7 | 输出 Markdown + JSON 报告带 severity | `render_markdown` + JSON 序列化，含评分/结论/统计 | `examples/*/audit-report.md` 与 `audit-report.json`；测试 `test_markdown_and_json_report_content` | ✅ 通过 |
| 8 | 合格 + 问题双示例项目 | `samples/good-project`（PASS 100 分）、`samples/flawed-project`（FAIL，8 error/15 warning） | 上文实测结果表；`examples/` 下两份报告 | ✅ 通过 |
| 9 | ≥3 个自动化测试且全部通过 | unittest 共 9 个用例：双样本结论、六类检查、报告内容、CLI 退出码、缺 BOM | `python3 -m unittest discover -s tests -v` → `Ran 9 tests ... OK` | ✅ 通过 |
| 10 | 仅用 Python 标准库、零安装 | 仅 import argparse/csv/json/re/collections/dataclasses/datetime/pathlib | `hw_audit.py` 文件头 import 清单 | ✅ 通过 |
| 11 | 3 分钟演示脚本 | 分镜时间轴 + 旁白稿 + 每步命令与预期输出 | `docs/demo-script.md` | ✅ 完成 |
| 12 | MIT 许可证 | 标准 MIT 全文 | 根目录 `LICENSE` | ✅ 完成 |

## 项目结构

```
jlc-repo/
├── hw_audit.py                  # 审查工具本体（单文件，标准库）
├── README.md                    # 本文件
├── LICENSE                      # MIT
├── docs/
│   └── demo-script.md           # 3 分钟演示脚本（旁白+命令）
├── samples/
│   ├── good-project/            # 合格示例：BOM/LICENSE/README/CHANGELOG/3D 引用齐全
│   └── flawed-project/          # 问题示例：故意埋入 8 类典型问题
├── examples/                    # 两份示例的审查报告（md + json）
└── tests/
    └── test_hw_audit.py         # 9 个自动化测试
```

## 设计说明与边界

- **为什么做静态审查**：发布前问题大多是"文件层"问题（缺型号、缺许可证、位号重复），
  不需要打开 EDA 就能拦住；工具可进 CI，作者每次改 BOM 自动把关。
- **停产风险是关键词提示**，不是器件数据库查询：命中后需人工核对厂商生命周期公告；
  后续可对接立创商城器件状态做在线核验。
- **3D 模型只核对引用与文件存在性**，不做结构干涉仿真；示例中 `.step` 为占位文件，
  真实项目应放入厂商模型。
- **后续规划**：嘉立创EDA 扩展内一键审查、Gerber/坐标文件完整性检查、
  BOM 与原理图网表交叉核对、报告中英双语。

## 许可证

MIT，见 `LICENSE`。示例项目同样以 MIT 发布，可自由复用为自己项目的发布模板。
