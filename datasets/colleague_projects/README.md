# Colleague project exports

Raw molecule inputs exported from the live MarkushLab workbench. Each workbook
has one sheet (`分子清单`) with two text columns:

- `编号`: the identifier as imported.
- `SMILES`: the original, uncanonicalized SMILES string as imported.

Row order is preserved. Values are not rewritten or cleaned, so an import may
still report invalid or unspecified-stereo inputs.

## Current project exports (as of 2026-12-29)

| File | Source project | Rows | Exported |
| --- | --- | ---: | --- |
| `MLLT_9.xlsx` | MLLT | 9 | 2026-12-17 |
| `艾斯隆_637.xlsx` | 艾斯隆 | 637 | 2026-12-17 |
| `项目A_3.xlsx` | 项目A | 3 | 2026-12-17 |
| `1_30.xlsx` | 1 | 30 | 2026-12-17 |
| `EGFR_434.xlsx` | EGFR | 434 | 2026-12-28 |
| `L_Patent_72.xlsx` | L Patent | 72 | 2026-12-28 |
| `测试105_105.xlsx` | 测试105 | 105 | 2026-12-29 |
| `测试化合物-RAD51-H2_48.xlsx` | 测试化合物-RAD51-H2 | 48 | 2026-12-29 |

HZX, HZX2, hzx2, and project 146 share the 146-row dataset already stored as
`datasets/HZX_146.csv`. test1 and project 66 share the 66-row dataset stored as
`datasets/example_66.csv`. Those files are not duplicated here as Excel
workbooks. `示例1-HZX` is empty and has no molecule inputs.

## Earlier project snapshots

| File | Source project | Rows | Exported |
| --- | --- | ---: | --- |
| `TREM2_13.xlsx` | TREM2 | 13 | 2026-12-17 |
| `EGFR_542.xlsx` | EGFR (earlier project) | 542 | 2026-12-17 |

These source projects are no longer active in the workbench; the input snapshots
are retained for history.

These workbooks contain only molecule inputs; no patent text, claims, or account
data are included.
