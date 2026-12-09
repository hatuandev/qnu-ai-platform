"""Portable OCR bundle (.zip) v2 export and source_sha256-pinned import roundtrip tests."""

from __future__ import annotations

import io
import json
import zipfile

from tests.integration.knowledge_support import (
    EDITOR,
    as_actor,
    create_collection,
    upload_source,
    workspace_with_editor,
)
from tests.integration.ocr_support import (
    FakeJobQueue,
    execute_now,
    real_pdf,
    runs_url,
    use_queue,
)


def _upload_without_auto_ocr(client, ws_id: str, col_id: str, payload: bytes, filename: str, key: str):
    resp = upload_source(
        client,
        ws_id,
        col_id,
        payload=payload,
        filename=filename,
        idempotency_key=key,
        auto_extract=False,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_ocr_bundle_v2_roundtrip_preserves_raw_and_reviewed_text_across_workspaces(client):
    payload = real_pdf(["Khoi nghiep urom tao 2026"])

    # 1. "Local" workspace: upload -> OCR -> manual spelling fix (urom -> uom) -> export bundle (.zip)
    ws_local = workspace_with_editor(client, "bundle-local")
    as_actor(EDITOR)
    col_local = create_collection(client, ws_local["id"], "Local Col")
    queue = FakeJobQueue()
    use_queue(queue)
    local_body = upload_source(
        client,
        ws_local["id"],
        col_local["id"],
        payload=payload,
        filename="doc.pdf",
        idempotency_key="bundle-local-up",
        auto_extract=True,
    )
    assert local_body.status_code == 201, local_body.text
    local_data = local_body.json()
    local_run = local_data["source"]["processing"]
    assert execute_now(client, local_run["id"]).status == "completed"
    local_run_url = (
        runs_url(
            ws_local["id"],
            col_local["id"],
            local_data["source"]["id"],
            local_data["revision"]["id"],
        )
        + "/"
        + local_run["id"]
    )

    # Save a spelling edit on local (creates TextVersion v1)
    review_before = client.get(local_run_url + "/text-review")
    assert review_before.status_code == 200, review_before.text
    rev_doc = review_before.json()
    unit = next(u for u in rev_doc["units"] if "urom" in u["text"])
    edited_text = unit["text"].replace("urom", "ươm")
    saved = client.post(
        local_run_url + "/text-review",
        json={
            "expected_version": rev_doc["version"],
            "expected_sha256": rev_doc["canonical_sha256"],
            "changes": [
                {
                    "evidence_id": unit["evidence_id"],
                    "before": unit["text"],
                    "after": edited_text,
                }
            ],
        },
        headers={"Idempotency-Key": "bundle-local-edit-1"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] == 1

    # Export .zip bundle from local
    exported = client.get(local_run_url + "/bundle")
    assert exported.status_code == 200, exported.text
    bundle_bytes = exported.content
    with zipfile.ZipFile(io.BytesIO(bundle_bytes), "r") as zf:
        names = set(zf.namelist())
        assert {"manifest.json", "document.json", "document.md", "reviewed_document.json", "reviewed_document.md"} <= names
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["bundle_format"] == "qnu.ocr-bundle/v2"
        assert manifest["has_reviewed_text"] is True
        assert manifest["reviewed_version"] == 1
        assert "urom" in zf.read("document.md").decode("utf-8")
        assert "ươm" in zf.read("reviewed_document.md").decode("utf-8")

    # 2. "Server" workspace: upload exact same PDF (auto_extract=False, NO OCR!) -> import bundle
    ws_server = workspace_with_editor(client, "bundle-server")
    as_actor(EDITOR)
    col_server = create_collection(client, ws_server["id"], "Server Col")
    server_data = _upload_without_auto_ocr(
        client, ws_server["id"], col_server["id"], payload, "doc.pdf", "bundle-server-up"
    )
    server_runs_base = runs_url(
        ws_server["id"],
        col_server["id"],
        server_data["source"]["id"],
        server_data["revision"]["id"],
    )
    imported = client.post(
        server_runs_base + "/import-bundle",
        files={"file": ("doc-ocr-bundle.zip", bundle_bytes, "application/zip")},
        headers={"Idempotency-Key": "bundle-server-import-1"},
    )
    assert imported.status_code == 201, imported.text
    imp = imported.json()
    assert imp["run"]["status"] == "completed"
    assert imp["imported_reviewed_text"] is True
    assert imp["text_version"] == 1

    imported_run_url = f"{server_runs_base}/{imp['run']['id']}"
    # Raw OCR document on server preserves immutable original text AND has rebound identity
    server_raw_doc = client.get(imported_run_url + "/document").json()
    assert server_raw_doc["identity"]["workspace_id"] == ws_server["id"]
    assert server_raw_doc["identity"]["source_id"] == server_data["source"]["id"]
    assert server_raw_doc["identity"]["run_id"] == imp["run"]["id"]
    assert "urom" in client.get(imported_run_url + "/markdown").text

    # Text review on server already has the imported reviewed text ("ươm")
    server_review = client.get(imported_run_url + "/text-review")
    assert server_review.status_code == 200, server_review.text
    assert server_review.json()["version"] == 1
    assert any("ươm" in u["text"] for u in server_review.json()["units"])

    # 3. Security: importing onto a DIFFERENT PDF must fail with 409 bundle_source_mismatch
    other_data = _upload_without_auto_ocr(
        client,
        ws_server["id"],
        col_server["id"],
        real_pdf(["Completely different source document 2026"]),
        "other.pdf",
        "bundle-server-other",
    )
    other_runs_base = runs_url(
        ws_server["id"],
        col_server["id"],
        other_data["source"]["id"],
        other_data["revision"]["id"],
    )
    mismatch = client.post(
        other_runs_base + "/import-bundle",
        files={"file": ("doc-ocr-bundle.zip", bundle_bytes, "application/zip")},
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["code"] == "bundle_source_mismatch"

    # 4. Security: tampered document.json fails with 422 bundle_integrity_failed
    tampered_buf = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(bundle_bytes), "r") as zin,
        zipfile.ZipFile(tampered_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout,
    ):
        for name in zin.namelist():
            data = zin.read(name)
            if name == "document.json":
                data = data.replace(b"urom", b"hack")
            zout.writestr(name, data)
    tampered = client.post(
        server_runs_base + "/import-bundle",
        files={"file": ("tampered.zip", tampered_buf.getvalue(), "application/zip")},
    )
    assert tampered.status_code == 422
    assert tampered.json()["code"] == "bundle_integrity_failed"

    # 5. Security: zip-slip traversal fails with 422 bundle_invalid
    slip_buf = io.BytesIO()
    with zipfile.ZipFile(slip_buf, "w") as zslip:
        zslip.writestr("../evil.txt", b"boom")
    slip = client.post(
        server_runs_base + "/import-bundle",
        files={"file": ("slip.zip", slip_buf.getvalue(), "application/zip")},
    )
    assert slip.status_code == 422
    assert slip.json()["code"] == "bundle_invalid"
