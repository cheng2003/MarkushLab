"""Shared workflow fixtures and assertions."""
import io
import time
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject


HEADERS = {"X-Markush-Request": "1"}


PASSWORD = "synthetic-test-account-56"


CORE = "[*:1]c1nccc([*:2])c1"


GROUP = {
    "name": "式 I", "core": CORE,
    "assignments": {"1": ["F[*:1]", "C[*:2]"], "2": ["F[*:1]", "CC[*:2]"], "3": ["Cl[*:1]", "C[*:2]"]},
    "combinations": None,
}


def pdf(text):
    writer = PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    n = NameObject
    page[n("/Resources")] = DictionaryObject({n("/Font"): DictionaryObject({n("/F1"): DictionaryObject({
        n("/Type"): n("/Font"), n("/Subtype"): n("/Type1"), n("/BaseFont"): n("/Helvetica")
    })})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 14 Tf 32 740 Td (" + text.encode("ascii") + b") Tj ET")
    page[n("/Contents")] = writer._add_object(stream)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def login(client, username):
    assert client.post("/api/login", json={"username": username, "password": PASSWORD}).status_code == 200


def good(response):
    assert response.is_success, response.text
    return response.json()


def wait_job(client, project, job_id, *, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = good(client.get(f"{project}/jobs/{job_id}"))
        if value["status"] in {"done", "failed"}:
            assert value["status"] == "done", value
            return value["result"]
        time.sleep(.05)
    raise AssertionError("后台任务未完成")


def upload(client, project, kind, text):
    item = good(client.post(project + "/documents", data={"kind": kind, "title": kind, "tags": "pyridine"},
                            files={"file": ("synthetic.pdf", pdf(text), "application/pdf")}))
    if item.get("job_id"):
        wait_job(client, project, item["job_id"])
    return item["document_id"]
