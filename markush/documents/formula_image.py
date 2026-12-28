from markush.errors import InvalidInput
import base64
import io
import re
from time import monotonic

from PIL import Image, ImageOps, UnidentifiedImageError

from markush.agents.providers import workbuddy_sdk
from markush.infrastructure.ai_preview import checkpoint, set_stage
from markush.chemistry import atom_variable_positions, core_site_labels, draft_smiles_molecule, validated_formula_smiles


IMAGE_LIMIT = 8 * 1024 * 1024
FORMULA_IMAGE_MODEL = "deepseek-v4.1-flash"


def _normalize_x_site_tokens(smiles, x_sites):
    """Map model-emitted [X1]/[X2] shorthand onto mapped scaffold atoms when editing X-site formulas."""
    if not isinstance(smiles, str) or x_sites <= 0:
        return smiles
    text = smiles
    for number in range(1, x_sites + 1):
        # Skip if a non-dummy mapped atom for this X site is already present.
        if re.search(rf"\[(?!\*|X{number}\b)[^\[\]]*:{number}\]", text):
            continue
        token = rf"\[X{number}(?::{number})?\]"
        text = re.sub(rf"={token}", f"=[O:{number}]", text)
        text = re.sub(rf"c\({token}\)", f"[cH:{number}]", text)
        text = re.sub(token, f"[cH:{number}]", text)
    return text


def recognize_formula_image(data, x_sites):
    set_stage("local")
    if not data or len(data) > IMAGE_LIMIT:
        raise InvalidInput("请选择一张不超过 8 MB 的 PNG 或 JPEG 图片。")
    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG")) as image:
            if image.width * image.height > 20_000_000 or getattr(image, "is_animated", False):
                raise InvalidInput("请裁剪为一张清晰的静态通式图后重试。")
            image = ImageOps.exif_transpose(image).convert("RGBA")
            white = Image.new("RGBA", image.size, "white")
            white.alpha_composite(image)
            clean = white.convert("RGB")
            clean.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError):
        raise InvalidInput("无法打开图片，请使用 PNG 或 JPEG 格式。") from None
    buffer = io.BytesIO()
    clean.save(buffer, format="PNG")
    prompt = (
        "识别这张图中的单个化学通式，完整保留每个环的环大小、杂原子、键型、所有取代基位置、图上明确的立体化学和变量编号，不要遗漏任何变量。"
        "R1 或 R¹ 等标签写成 [*:1]，R3a、R3b、Y1 等自定义末端变量写成 [R3a]、[R3b]、[Y1]。"
        "连续相连的变量按从母核到末端的连接顺序直连（如 R3-R5-R3b 写成 [*:3][*:5][R3b]）。不要根据图外文字扩展结构。"
        "图有多式或无法辨认时令 smiles 为空；若有可核对的草图，列出不确定的位置。"
        '\n只输出 JSON {"smiles":"通式SMILES","uncertainties":["需要复核的位置"]}。'
    )
    if x_sites:
        prompt += (
            f"编辑的通式含骨架原子变量 X1 到 X{x_sites}："
            "标在芳环骨架内的 Xn 写为带映射的 [cH:n]；"
            "标在环外双键（如 =Xn）的 Xn 写为带映射的基准原子（如 =[O:n]）；"
            "标在非芳环单键骨架的 Xn 写为 [C:n]。禁止把 Xn 写成 [*:n] 或 [Xn]。"
        )
    images = [{"label": "待识别的通式图", "data": base64.b64encode(buffer.getvalue()).decode("ascii")}]
    checkpoint()
    try:
        result, _ = workbuddy_sdk.complete(
            prompt, model=FORMULA_IMAGE_MODEL, timeout=90, images=images, thinking="disabled",
            profile="image", priority=workbuddy_sdk.PRIORITY_INTERACTIVE, deadline=monotonic() + 90, retries=0,
        )
        checkpoint()
        output = workbuddy_sdk.parse_json(result)
    except workbuddy_sdk.WorkBuddySDKError as exc:
        raise InvalidInput(str(exc)) from exc
    smiles = output.get("smiles") if isinstance(output, dict) else None
    if isinstance(smiles, str) and x_sites:
        smiles = _normalize_x_site_tokens(smiles, x_sites)
    mol = draft_smiles_molecule(smiles) if isinstance(smiles, str) else None
    if mol is None or not mol.GetNumAtoms():
        raise InvalidInput("未识别出可编辑的通式。请裁剪到单个通式并使用清晰图片。")
    present_x = []
    missing_x = []
    if x_sites:
        seen = {}
        for atom in mol.GetAtoms():
            number = atom.GetAtomMapNum()
            if atom.GetAtomicNum() and 1 <= number <= x_sites:
                if number in seen:
                    raise InvalidInput(f"识别结果中 X{number} 重复定义，请裁剪清晰原图重试。")
                seen[number] = atom
        present_x = [f"X{number}" for number in range(1, x_sites + 1) if number in seen]
        missing_x = [f"X{number}" for number in range(1, x_sites + 1) if number not in seen]
        if not missing_x:
            atom_variable_positions(mol, x_sites, drawing=True)
    smiles = validated_formula_smiles(mol, x_sites)
    labels = [*present_x, *core_site_labels(mol).values()]
    raw_warnings = output.get("uncertainties")
    if not isinstance(raw_warnings, list):
        raw_warnings = []
    warnings = [item.strip()[:160] for item in raw_warnings[:8] if isinstance(item, str) and item.strip()]
    if missing_x:
        warnings.insert(
            0,
            f"图片中未含原通式的 {'、'.join(missing_x)}；已先载入画布，可在下方一键补标 X 位，或直接保存改用普通通式重拆。",
        )
    return {"smiles": smiles, "variables": labels, "warnings": warnings}
