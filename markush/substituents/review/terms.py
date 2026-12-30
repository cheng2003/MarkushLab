"""Shared wording and connection order for a term and its independent source check."""
from markush.chemistry import LINKED_R_VALUE, fragment_endpoint_order
from markush.substituents.notation import _direction_note, _linked_figure_order, short_skeletal_name


SPECIAL = {"absent": "条件性不存在", "hydrogen": "氢", "single_bond": "单键直连",
           "double_bond": "双键直连", "triple_bond": "三键直连", "repeat_zero": "重复次数为 0",
           "unresolved": "未识别"}


def value_text(term):
    if term["kind"] == "fragment" and not term.get("ring"):
        if len(term.get('slots', term.get('sites', ()))) > 1 and LINKED_R_VALUE.fullmatch(term['term']):
            return None  # An additional external site must keep its own destination.
        return short_skeletal_name(term["value"])
    if term["kind"] == "atom":
        return term["value"]
    if term["kind"] == "absent":
        return "条件性不存在（" + term.get("condition", "上级条件待核对") + "）"
    return SPECIAL.get(term["kind"])


def connection_directions(term, labels, layout):
    if term["kind"] != "fragment":
        return [], ""
    prefix = term["term"].partition("=")[0]
    try:
        order = fragment_endpoint_order(term["value"])
        if prefix in layout:
            extra = [int(slot[1:]) for slot in term["slots"] if slot != prefix]
            names = _linked_figure_order(term["value"], layout[prefix], extra, labels)
            return order, "" if value_text(term) else _direction_note(names)
        if len(order) > 1:
            names = [labels[n] for n in order]
            return order, "" if value_text(term) else _direction_note(names)
        return order, ""
    except (KeyError, ValueError, RuntimeError):
        return [], "连接顺序尚未核实"
