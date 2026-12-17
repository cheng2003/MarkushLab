# Colleague project exports

Raw molecule inputs exported from the live MarkushLab workbench on 2026-12-17.
Each workbook has one sheet (`分子清单`) with two text columns:

- `编号`: the identifier as imported.
- `SMILES`: the original, uncanonicalized SMILES string as imported.

Row order is preserved. These six workbooks are distinct active colleague
projects; duplicate project copies, empty projects, and inputs already covered
by the example files in the parent directory are omitted. Values are not
rewritten or cleaned, so an import may still report invalid or
unspecified-stereo inputs.

| File | Source project | Rows |
| --- | --- | ---: |
| `MLLT_9.xlsx` | MLLT | 9 |
| `艾斯隆_637.xlsx` | 艾斯隆 | 637 |
| `项目A_3.xlsx` | 项目A | 3 |
| `1_30.xlsx` | 1 | 30 |
| `TREM2_13.xlsx` | TREM2 | 13 |
| `EGFR_542.xlsx` | EGFR | 542 |

These workbooks contain only molecule inputs; no patent text, claims, or account
data are included.
