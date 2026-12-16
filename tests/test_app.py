from fastapi.testclient import TestClient

from app.main import app as web_app

client = TestClient(web_app)


def test_app_health(aws_env):
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["service"] == "app"
    assert "hostname" in body


def test_list_files_empty_state(aws_mocks):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "No files have been uploaded yet" in resp.text


def test_list_files_renders_sorted_html(aws_mocks):
    table = aws_mocks["table"]
    table.put_item(
        Item={
            "file_id": "id-older",
            "filename": "first.pdf",
            "description": "Older document",
            "s3_key": "uploads/id-older/first.pdf",
            "size_bytes": 1024,
            "uploaded_at": "2026-12-01T10:00:00+00:00",
        }
    )
    table.put_item(
        Item={
            "file_id": "id-newer",
            "filename": "second.pdf",
            "description": "Newer document",
            "s3_key": "uploads/id-newer/second.pdf",
            "size_bytes": 2048,
            "uploaded_at": "2026-12-15T12:00:00+00:00",
        }
    )

    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text
    assert "first.pdf" in html
    assert "second.pdf" in html
    assert "Newer document" in html
    assert "2.0 KB" in html
    assert html.index("second.pdf") < html.index("first.pdf")