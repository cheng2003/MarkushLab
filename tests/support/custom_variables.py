"""Shared custom variables fixtures and assertions."""
import re
from markush.chemistry import CUSTOM_SITE_AAM_OFFSET


def _replace_v3000_rgroup(molfile, r_number, custom_label, *, preserve_port=True):
    """Simulate Editor.jsx converting R<r_number> into a custom variable alias on V3000."""
    lines = molfile.splitlines()
    out = []
    for line in lines:
        if f"RGROUPS=(1 {r_number})" in line:
            aam = CUSTOM_SITE_AAM_OFFSET + r_number if preserve_port else 0
            line = re.sub(r"\s+RGROUPS=\(1 \d+\)", "", line)
            line = re.sub(
                r'^(M  V30 \d+ )R#(\s+-?\d+(?:\.\d+)?\s+-?\d+(?:\.\d+)?\s+-?\d+(?:\.\d+)?\s+)\d+',
                rf'\g<1>"{custom_label}"\g<2>{aam}',
                line,
            )
        out.append(line)
    return "\n".join(out)
