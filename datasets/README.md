# Molecule datasets

Raw `id,SMILES` inputs used for MarkushLab testing. The CSV files preserve the
original input strings; the unique counts below are for review only.

| File | Input IDs | Unique canonical structures | Unspecified stereo |
| --- | ---: | ---: | ---: |
| `HZX_146.csv` | 146 | 145 | 11 |
| `example_43.csv` | 43 | 41 | 1 |
| `example_66.csv` | 66 | 66 | 7 |

`example_43.csv` contains two duplicate structure pairs:

- `16-1` / `18-1`
- `17-1` / `19-1`

The HZX set has 146 input IDs, not 143.

The three CSV files above contain no patent text, claims, PDFs, project records,
or account data.

## Colleague project exports

`colleague_projects/` contains per-project input workbooks exported from the live
workbench on 2026-12-17, 2026-12-28 and 2026-12-29. They contain raw `编号` and
`SMILES` inputs only. Some files are retained snapshots from projects that are
no longer active. See [`colleague_projects/README.md`](colleague_projects/README.md)
for the file list and notes.
