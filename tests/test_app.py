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


def test_download_redirects_to_sigv4_presigned_url(aws_mocks):
    s3_key = "uploads/file-123/report.pdf"
    aws_mocks["s3"].put_object(
        Bucket=aws_mocks["bucket"],
        Key=s3_key,
        Body=b"%PDF-1.4 fake pdf payload",
        ContentType="application/pdf",
    )
    aws_mocks["table"].put_item(
        Item={
            "file_id": "file-123",
            "filename": "report.pdf",
            "description": "Quarterly report",
            "s3_key": s3_key,
            "size_bytes": 25,
            "uploaded_at": "2026-12-16T18:00:00+00:00",
        }
    )

    resp = client.get("/download/file-123", follow_redirects=False)
    assert resp.status_code == 302

    location = resp.headers["location"]
    assert location.startswith(f"https://{aws_mocks['bucket']}.s3.eu-west-3.amazonaws.com/")
    assert s3_key in location
    assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in location
    assert "X-Amz-Signature=" in location
    assert "X-Amz-Expires=300" in location
    assert "response-content-disposition=" in location
    assert "report.pdf" in location


def test_download_unknown_file_returns_404(aws_mocks):
    resp = client.get("/download/does-not-exist", follow_redirects=False)
    assert resp.status_code == 404


def test_download_missing_bucket_env_returns_500(aws_mocks, monkeypatch):
    monkeypatch.delenv("UPLOADS_BUCKET", raising=False)
    resp = client.get("/download/file-123", follow_redirects=False)
    assert resp.status_code == 500