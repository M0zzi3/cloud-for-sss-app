import json
from fastapi.testclient import TestClient

from api.main import app as api_app
from api.main import handler

client = TestClient(api_app)


def test_api_health(aws_env):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
    assert resp.json()["service"] == "api"


def test_upload_success_stores_s3_and_dynamodb(aws_mocks):
    payload = b"Hello Cloud for SSS!"
    resp = client.post(
        "/upload",
        data={"filename": "notes.txt", "description": "Architecture notes"},
        files={"file": ("notes.txt", payload, "text/plain")},
    )

    assert resp.status_code == 201
    body = resp.json()
    assert body["filename"] == "notes.txt"
    assert body["description"] == "Architecture notes"
    assert body["size_bytes"] == len(payload)
    assert body["app_version"] == "test-sha-123"

    # Verify binary object in S3
    s3_obj = aws_mocks["s3"].get_object(Bucket=aws_mocks["bucket"], Key=body["s3_key"])
    assert s3_obj["Body"].read() == payload

    # Verify metadata in DynamoDB
    ddb_item = aws_mocks["table"].get_item(Key={"file_id": body["file_id"]})["Item"]
    assert ddb_item["filename"] == "notes.txt"
    assert ddb_item["description"] == "Architecture notes"


def test_upload_missing_description_returns_422(aws_mocks):
    resp = client.post(
        "/upload",
        data={"filename": "notes.txt"},
        files={"file": ("notes.txt", b"data", "text/plain")},
    )
    assert resp.status_code == 422


def test_upload_empty_file_returns_400(aws_mocks):
    resp = client.post(
        "/upload",
        data={"filename": "empty.txt", "description": "Empty payload"},
        files={"file": ("empty.txt", b"", "text/plain")},
    )
    assert resp.status_code == 400


def test_upload_oversized_file_returns_413(aws_mocks):
    oversized = b"x" * (5 * 1024 * 1024 + 1)
    resp = client.post(
        "/upload",
        data={"filename": "huge.bin", "description": "Too large"},
        files={"file": ("huge.bin", oversized, "application/octet-stream")},
    )
    assert resp.status_code == 413
    listed = aws_mocks["s3"].list_objects_v2(Bucket=aws_mocks["bucket"])
    assert listed.get("KeyCount", 0) == 0


def test_upload_sanitizes_path_traversal_filename(aws_mocks):
    resp = client.post(
        "/upload",
        data={"filename": "../../etc/evil file!.txt", "description": "Traversal check"},
        files={"file": ("evil.txt", b"safe content", "text/plain")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["filename"] == "evil_file_.txt"
    assert body["s3_key"] == f"uploads/{body['file_id']}/evil_file_.txt"
    assert ".." not in body["s3_key"]


def test_upload_compensates_s3_when_dynamodb_fails(aws_mocks, monkeypatch):
    monkeypatch.setenv("DDB_TABLE", "non-existent-table")

    resp = client.post(
        "/upload",
        data={"filename": "orphan.txt", "description": "Should roll back"},
        files={"file": ("orphan.txt", b"rollback test", "text/plain")},
    )
    assert resp.status_code == 502
    assert resp.json()["detail"] == "Failed to save file metadata."
    assert "non-existent-table" not in resp.json()["detail"]

    # Confirm the S3 bucket has zero orphaned objects
    listed = aws_mocks["s3"].list_objects_v2(Bucket=aws_mocks["bucket"])
    assert listed.get("KeyCount", 0) == 0


def test_lambda_mangum_handler_health(aws_env):
    # Simulates an actual AWS API Gateway HTTP API (v2.0) payload
    apigw_event = {
        "version": "2.0",
        "routeKey": "GET /health",
        "rawPath": "/health",
        "rawQueryString": "",
        "headers": {"host": "example.execute-api.eu-west-3.amazonaws.com"},
        "requestContext": {
            "http": {
                "method": "GET",
                "path": "/health",
                "protocol": "HTTP/1.1",
                "sourceIp": "127.0.0.1",
                "userAgent": "pytest",
            }
        },
        "isBase64Encoded": False,
    }

    response = handler(apigw_event, {})
    assert response["statusCode"] == 200
    body = json.loads(response["body"])
    assert body["status"] == "ok"
    assert body["service"] == "api"