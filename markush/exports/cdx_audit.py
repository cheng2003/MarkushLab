"""Compare embedded chemical drawings with the molecules supplied before rendering."""
from rdkit import Chem

from markush.chem.depiction import FRAGMENT_CUT_FRACTION, prepare_substituent_depiction, substituent_variable_label


class DraftRenderingError(ValueError):
    """A draft cannot be rendered as requested."""


class DrawingIntegrityError(DraftRenderingError):
    """A content mismatch must never trigger a second render in another format."""


def _signature(mol):
    # Bond directions on wedges are relative to atom ordering. Compare the
    # resulting stereoisomer with the numbered external bonds in place.
    Chem.SanitizeMol(mol)
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    bonds = sorted((str(b.GetBondType()), b.IsInRing()) for b in mol.GetBonds())
    return (Chem.MolToSmiles(mol, isomericSmiles=True), mol.GetNumAtoms(), bonds, mol.GetRingInfo().NumRings())


def read_fragment(cdx, expected):
    """Restore port labels by the horizontal positions of the actual cut marks."""
    params = Chem.CDXMLParserParams()
    params.format = Chem.CDXMLFormat.CDX
    # Two anonymous ends can erase a stereocentre if sanitized before relabelling.
    params.sanitize = False
    try:
        actual, = Chem.MolsFromCDXML(cdx, params)
        _, marks = prepare_substituent_depiction(expected)
        if not actual.GetNumConformers():
            raise ValueError("缺少二维结构坐标")
        conf = actual.GetConformer()
        # RDKit parses the digits in an R1a nickname as map number 1. The
        # real internal map belongs to the labelled node, not to port 1.
        for parent in expected.GetAtoms():
            if name := substituent_variable_label(parent):
                child = actual.GetAtomWithIdx(parent.GetIdx())
                if (child.GetAtomicNum() or not child.HasProp("atomLabel")
                        or child.GetProp("atomLabel") != name):
                    raise ValueError("子变量标签或位置改变")
                child.SetAtomMapNum(parent.GetAtomMapNum())
        visible = []
        for atom in actual.GetAtoms():
            if atom.GetAtomicNum() or atom.GetAtomMapNum():
                continue
            if atom.GetDegree() != 1:
                raise ValueError("外接端不是单个连接点")
            x = conf.GetAtomPosition(atom.GetIdx()).x
            start = conf.GetAtomPosition(atom.GetNeighbors()[0].GetIdx()).x
            visible.append((start + (x-start)*FRAGMENT_CUT_FRACTION, atom.GetIdx()))
        visible.sort()
        if any(b[0]-a[0] < 1e-7 for a,b in zip(visible, visible[1:])):
            raise ValueError("连接端的左右顺序不明确")
        for (_, i), (port, end, start) in zip(visible, marks, strict=True):
            stub = actual.GetAtomWithIdx(i)
            stub.SetAtomMapNum(port)
            source = expected.GetAtomWithIdx(start)
            if not source.GetAtomicNum():
                continue  # A bare port-to-port bond is itself the value.
            bond, = stub.GetBonds()
            if bond.GetBondType() != Chem.BondType.SINGLE:
                raise ValueError("外部连接键未按单键绘制")
            original = expected.GetBondBetweenAtoms(start, end)
            if original.GetBondType() == Chem.BondType.SINGLE:
                continue
            # Verify the object as delivered, before restoring the real order
            # on this private readback copy for the full stereochemical audit.
            neighbour = bond.GetOtherAtom(stub)
            if not neighbour.GetNoImplicit() or neighbour.GetNumExplicitHs() != source.GetTotalNumHs():
                raise ValueError("外部连接位置的氢数未锁定或与原结构不符")
            bond.SetBondType(original.GetBondType())
        Chem.SetBondStereoFromDirections(actual)
        if _signature(actual) != _signature(Chem.Mol(expected)):
            raise ValueError("原子、键级、环、立体或端点不符")
        return actual
    except (ValueError, RuntimeError, IndexError, TypeError) as exc:
        raise DrawingIntegrityError("ChemDraw 片段回读与原结构或连接方向不一致，已停止导出。") from exc
