import logging
import os
import re
import uuid
from datetime import datetime, timezone

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, File, Form, HTTPException, UploadFile, status
from mangum import Mangum

logger = logging.getLogger(__name__)

MAX_FILE_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB (safe under Lambda 6 MB sync limit)

app = FastAPI(title="Cloud for SSS Upload API", version="1.0.0")


def _get_config() -> dict[str, str]:
    return {
        "region": os.environ.get("AWS_REGION", "eu-west-3"),
        "uploads_bucket": os.environ.get("UPLOADS_BUCKET", ""),
        "ddb_table": os.environ.get("DDB_TABLE", "cloud-for-sss-files"),
        "app_version": os.environ.get("APP_VERSION", "local-dev"),
    }


def _sanitize_filename(raw_name: str) -> str:
    base = os.path.basename(raw_name.strip())
    sanitized = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    return sanitized or "unnamed_file"


@app.get("/health")
def health() -> dict[str, str]:
    cfg = _get_config()
    return {"status": "ok", "service": "api", "version": cfg["app_version"]}


@app.post("/upload", status_code=status.HTTP_201_CREATED)
async def upload_file(
    file: UploadFile = File(...),
    filename: str = Form(...),
    description: str = Form(...),
) -> dict:
    cfg = _get_config()
    if not cfg["uploads_bucket"]:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Server misconfiguration: UPLOADS_BUCKET is not set.",
        )

    clean_filename = _sanitize_filename(filename)
    clean_description = description.strip()
    if not filename.strip() or not clean_description:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Both filename and description must be non-empty.",
        )

    content = await file.read()
    size_bytes = len(content)
    if size_bytes == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty.",
        )
    if size_bytes > MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds maximum allowed size of {MAX_FILE_SIZE_BYTES} bytes.",
        )

    file_id = str(uuid.uuid4())
    s3_key = f"uploads/{file_id}/{clean_filename}"
    content_type = file.content_type or "application/octet-stream"
    uploaded_at = datetime.now(timezone.utc).isoformat()

    s3 = boto3.client("s3", region_name=cfg["region"])
    dynamodb = boto3.resource("dynamodb", region_name=cfg["region"])
    table = dynamodb.Table(cfg["ddb_table"])

    # 1. Upload binary object to private S3 bucket
    try:
        s3.put_object(
            Bucket=cfg["uploads_bucket"],
            Key=s3_key,
            Body=content,
            ContentType=content_type,
        )
    except (BotoCoreError, ClientError) as exc:
        logger.exception("Failed to store uploaded file in S3 (key=%s)", s3_key)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to store uploaded file.",
        ) from exc

    # 2. Record metadata in DynamoDB (with compensating S3 delete on failure)
    record = {
        "file_id": file_id,
        "filename": clean_filename,
        "description": clean_description,
        "s3_key": s3_key,
        "content_type": content_type,
        "size_bytes": size_bytes,
        "uploaded_at": uploaded_at,
        "app_version": cfg["app_version"],
    }

    try:
        table.put_item(Item=record)
    except (BotoCoreError, ClientError) as exc:
        logger.exception("Failed to save file metadata to DynamoDB (file_id=%s)", file_id)
        try:
            s3.delete_object(Bucket=cfg["uploads_bucket"], Key=s3_key)
        except (BotoCoreError, ClientError):
            logger.exception("Compensating S3 delete failed (key=%s)", s3_key)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to save file metadata.",
        ) from exc

    return record


# AWS Lambda entrypoint (API Gateway HTTP API v2)
handler = Mangum(app, lifespan="off")