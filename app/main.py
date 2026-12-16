import logging
import os
import re
import socket
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

logger = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
PRESIGNED_URL_TTL_SECONDS = 300  # 5 minutes

app = FastAPI(title="Cloud for SSS File Browser", version="1.0.0")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _get_config() -> dict[str, str]:
    return {
        "region": os.environ.get("AWS_REGION", "eu-west-3"),
        "uploads_bucket": os.environ.get("UPLOADS_BUCKET", ""),
        "ddb_table": os.environ.get("DDB_TABLE", "cloud-for-sss-files"),
        "app_version": os.environ.get("APP_VERSION", "local-dev"),
    }


def _format_size(num_bytes: int | float) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} GB"


@app.get("/health")
def health() -> dict[str, str]:
    cfg = _get_config()
    return {
        "status": "ok",
        "service": "app",
        "version": cfg["app_version"],
        "hostname": socket.gethostname(),
    }


@app.get("/", response_class=HTMLResponse)
def list_files(request: Request) -> HTMLResponse:
    cfg = _get_config()
    dynamodb = boto3.resource("dynamodb", region_name=cfg["region"])
    table = dynamodb.Table(cfg["ddb_table"])

    items: list[dict] = []
    try:
        response = table.scan()
        items.extend(response.get("Items", []))
        while "LastEvaluatedKey" in response:
            response = table.scan(ExclusiveStartKey=response["LastEvaluatedKey"])
            items.extend(response.get("Items", []))
    except (BotoCoreError, ClientError) as exc:
        logger.exception("Failed to list files from DynamoDB")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to load file listing.",
        ) from exc

    items.sort(key=lambda x: x.get("uploaded_at", ""), reverse=True)
    for item in items:
        item["formatted_size"] = _format_size(item.get("size_bytes", 0))

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "files": items,
            "app_version": cfg["app_version"],
            "hostname": socket.gethostname(),
        },
    )


def _safe_disposition_filename(raw_name: str) -> str:
    base = os.path.basename(raw_name.strip())
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    return cleaned or "download"


@app.get("/download/{file_id}")
def download_file(file_id: str) -> RedirectResponse:
    cfg = _get_config()
    if not cfg["uploads_bucket"]:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Server misconfiguration: UPLOADS_BUCKET is not set.",
        )

    dynamodb = boto3.resource("dynamodb", region_name=cfg["region"])
    table = dynamodb.Table(cfg["ddb_table"])

    try:
        response = table.get_item(Key={"file_id": file_id})
    except (BotoCoreError, ClientError) as exc:
        logger.exception("Failed to look up file metadata in DynamoDB (file_id=%s)", file_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to look up file metadata.",
        ) from exc

    item = response.get("Item")
    if not item or not item.get("s3_key"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File not found.",
        )

    safe_filename = _safe_disposition_filename(item.get("filename", "download"))
    s3 = boto3.client(
        "s3",
        region_name=cfg["region"],
        endpoint_url=f"https://s3.{cfg['region']}.amazonaws.com",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "virtual"},
        ),
    )

    try:
        presigned_url = s3.generate_presigned_url(
            ClientMethod="get_object",
            Params={
                "Bucket": cfg["uploads_bucket"],
                "Key": item["s3_key"],
                "ResponseContentDisposition": f'attachment; filename="{safe_filename}"',
            },
            ExpiresIn=PRESIGNED_URL_TTL_SECONDS,
        )
    except (BotoCoreError, ClientError) as exc:
        logger.exception("Failed to generate S3 pre-signed download URL (file_id=%s)", file_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to generate download link.",
        ) from exc

    return RedirectResponse(url=presigned_url, status_code=status.HTTP_302_FOUND)