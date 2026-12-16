import os
import socket
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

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
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to query DynamoDB: {exc}",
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