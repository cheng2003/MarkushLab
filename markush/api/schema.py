"""Stable API component keys, independent of the real Python module names."""
from fastapi import FastAPI


_NAMES = {
    "markush__api__design_comparison__Selection": "markush__workspace_compare__Selection",
    "markush__substituents__review__assignments__Target": "markush__workspace_assignments__Target",
    "markush__substituents__review__cut_preview__Target": "markush__workspace_cut__Target",
    "markush__substituents__review__handlers__Selection": "markush__workspace_review__Selection",
}


def _rename_refs(node, refs):
    if isinstance(node, dict):
        if isinstance(node.get("$ref"), str) and node["$ref"] in refs:
            node["$ref"] = refs[node["$ref"]]
        for item in node.values():
            _rename_refs(item, refs)
    elif isinstance(node, list):
        for item in node:
            _rename_refs(item, refs)


class WorkspaceAPI(FastAPI):
    def openapi(self):
        if self.openapi_schema is None:
            schema = super().openapi()
            models = schema.get("components", {}).get("schemas", {})
            prefix = "#/components/schemas/"
            refs = {}
            for name, public in _NAMES.items():
                if name in models:
                    if public in models:
                        raise RuntimeError("duplicate OpenAPI component")
                    models[public] = models.pop(name)
                    refs[prefix + name] = prefix + public
            _rename_refs(schema, refs)
        return self.openapi_schema
