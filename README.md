# Cloud for SSS - Application Repository (`cloud-for-sss-app`)

Python **3.12 + FastAPI** application codebase, automated **`pytest` + `moto`** test suite, and **Pipeline 2 (`app-deploy.yml`)** for the split-stack AWS file-sharing platform.

> **Strict Two-Repository Separation:** All Terraform infrastructure and Ansible server configuration live exclusively in [`M0zzi3/cloud-for-sss-infra`](https://github.com/M0zzi3/cloud-for-sss-infra). The two repositories are linked through immutable versioned S3 release artifacts (`releases/<version>/api.zip` and `app.tar.gz`) and the AWS SSM Parameter `/cloud-for-sss/active-app-version`.

---

## 1. Application Architecture & Cross-Repo Contract

```mermaid
flowchart LR
    Dev["Push to main (cloud-for-sss-app)"]
    P2["Pipeline 2 (app-deploy.yml)"]
    Test["pytest + moto (14 tests - hard gate)"]
    Pkg["Package api.zip (Linux py3.12) & app.tar.gz"]
    S3Art["S3 Artifacts Bucket (releases/sha-<short-sha>/)"]
    SSM["SSM Parameter (/cloud-for-sss/active-app-version)"]
    Lambda["AWS Lambda (cloud-for-sss-api - Serverless API)"]
    EC2["Multi-AZ EC2 ASG (Nginx + Uvicorn - Compute APP)"]

    Dev --> P2 --> Test -->|"Pass only"| Pkg
    Pkg --> S3Art
    Pkg --> SSM
    S3Art -->|"aws lambda update-function-code"| Lambda
    S3Art -->|"Keyless SSM Ansible (app-only refresh)"| EC2
```

### Repository Layout

```text
cloud-for-sss-app/
├── api/
│   ├── main.py                       # Serverless Upload API (FastAPI + Mangum -> S3 + DynamoDB)
│   └── requirements.txt              # Lean Lambda deps (fastapi, mangum, python-multipart; boto3 built-in)
├── app/
│   ├── main.py                       # Compute Web APP (FastAPI + Jinja2 -> DynamoDB + SigV4 pre-signed S3)
│   ├── requirements.txt              # EC2 venv deps (fastapi, uvicorn[standard], jinja2, boto3)
│   └── templates/index.html          # Responsive file repository UI + node/version footer
├── tests/
│   ├── conftest.py                   # Isolated moto S3 + DynamoDB fixtures & sys.path setup
│   ├── test_api.py                   # 8 Upload API + Mangum Lambda tests
│   └── test_app.py                   # 6 Web UI + SigV4 pre-signed download tests
├── requirements-dev.txt              # Test & local dev dependencies (pytest, httpx, moto)
└── .github/workflows/
    └── app-deploy.yml                # Pipeline 2: pytest gate -> build -> S3/SSM -> app-only rollout
```

---

## 2. Endpoint Specifications

### Serverless Upload API (`api/main.py` - API Gateway HTTP API + AWS Lambda)

| Method & Path  | Input                                                    | Behavior & Response                                                                                                                                                                                                                                                                                                                                                                |
| :------------- | :------------------------------------------------------- | :--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /health`  | -                                                        | Returns `200 OK`: `{"status": "ok", "service": "api", "version": "<APP_VERSION>"}`.                                                                                                                                                                                                                                                                                                |
| `POST /upload` | `multipart/form-data`: `file`, `filename`, `description` | Validates non-empty filename/description (`422`), non-empty file (`400`), max `5 MB` payload (`413`), sanitizes filename against path traversal (`uploads/<uuid4>/<sanitized>`), writes binary object to private S3, and writes metadata to DynamoDB (`201 Created`). If DynamoDB fails, executes a **compensating S3 `DeleteObject`** so orphaned files never accumulate (`502`). |

**Example Upload (`curl`):**

```bash
curl -i -X POST "<API_ENDPOINT_URL>/upload" \
  -F "filename=architecture-notes.txt" \
  -F "description=Cloud for SSS test upload" \
  -F "file=@README.md"
```

### Compute Web APP (`app/main.py` - ALB + Multi-AZ EC2 + Nginx + Uvicorn)

| Method & Path             | Behavior & Response                                                                                                                                                                                                                                                                 |
| :------------------------ | :---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /health`             | ALB Target Group health check. Returns `200 OK` with `status`, `service`, `version`, and serving EC2 `hostname`.                                                                                                                                                                    |
| `GET /`                   | Performs paginated DynamoDB `Scan`, sorts newest-first by `uploaded_at`, formats human-readable file sizes, and renders `templates/index.html` (showing each file's filename, description, size, UTC timestamp, Download link, serving EC2 hostname, and `APP_VERSION`).            |
| `GET /download/{file_id}` | Looks up `file_id` in DynamoDB (`404` if missing), generates a **300-second (5-minute) SigV4 regional S3 pre-signed URL** with `ResponseContentDisposition='attachment; filename="..."'`, and returns **`302 Found`** so the browser downloads directly from private S3 over HTTPS. |

### Shared Data Schema (`cloud-for-sss-files` DynamoDB Table)

- **Partition Key:** `file_id` (`S`, UUIDv4)
- **Attributes:** `filename` (`S`), `description` (`S`), `s3_key` (`S`, `uploads/<file_id>/<filename>`), `content_type` (`S`), `size_bytes` (`N`), `uploaded_at` (`S`, ISO-8601 UTC), `app_version` (`S`)

---

## 3. Runtime Configuration (Zero Hardcoded Secrets)

Both services read configuration exclusively from environment variables injected at runtime by Terraform (Lambda) and Ansible/systemd (EC2):

| Environment Variable | Used By  | Description                                                                  |
| :------------------- | :------- | :--------------------------------------------------------------------------- |
| `AWS_REGION`         | API, APP | AWS region (`eu-west-3`; automatically provided by AWS Lambda runtime).      |
| `UPLOADS_BUCKET`     | API, APP | Private S3 bucket name (`cloud-for-sss-uploads-<account-id>`).               |
| `DDB_TABLE`          | API, APP | DynamoDB metadata table name (`cloud-for-sss-files`).                        |
| `APP_VERSION`        | API, APP | Active release tag (`sha-<short-sha>`), exposed via `/health` and UI footer. |

AWS credentials are **never** stored on disk or in code-Lambda uses `cloud-for-sss-lambda-api-role` and EC2 instances use `cloud-for-sss-ec2-app-profile` over IMDSv2.

---

## 4. Local Development & Automated Testing

### Setup & Run Unit/Integration Tests (`pytest` + `moto`)

All 14 tests run completely offline in memory with mocked S3 and DynamoDB (`moto`)-zero real AWS calls required:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

pytest -v
```

**What the 14 tests cover:**

- **API (`tests/test_api.py` - 8 tests):** `/health`, happy-path upload persisting to both S3 & DynamoDB, `422` missing description, `400` empty file, `413` oversized (`> 5 MB`) guard, path-traversal filename sanitization (`../../etc/evil file!.txt`), `502` compensating S3 rollback on DynamoDB failure (zero orphan objects), and real API Gateway HTTP API v2.0 `Mangum` Lambda event invocation.
- **APP (`tests/test_app.py` - 6 tests):** `/health` (with `hostname`), empty-state HTML, newest-first sorted HTML rendering with formatted sizes, `302` redirect to regional SigV4 pre-signed S3 URL (`X-Amz-Algorithm=AWS4-HMAC-SHA256`, `X-Amz-Expires=300`, `response-content-disposition`), `404` for unknown `file_id`, and `500` when `UPLOADS_BUCKET` is unset.

### Run Locally with Uvicorn (Optional)

```bash
# Serverless Upload API (Swagger UI at http://127.0.0.1:8000/docs)
UPLOADS_BUCKET=cloud-for-sss-uploads-<account-id> DDB_TABLE=cloud-for-sss-files uvicorn api.main:app --reload --port 8000

# Web File Browser (UI at http://127.0.0.1:8001/)
UPLOADS_BUCKET=cloud-for-sss-uploads-<account-id> DDB_TABLE=cloud-for-sss-files uvicorn app.main:app --reload --port 8001
```

---

## 5. CI/CD - Pipeline 2 (`app-deploy.yml`)

Triggered on `push` / `pull_request` to `main` and `workflow_dispatch`:

1. **`test` Job (Hard Gate - runs on PRs & `main`):** Sets up Python `3.12` (matching AWS Lambda), installs `requirements-dev.txt`, and executes `pytest -v`. Any failing test blocks deployment.
2. **`deploy` Job (`needs: test`, `main` only):**
   - Packages Linux Python `3.12` wheels + `api/main.py` into `api.zip` and `app/` into `app.tar.gz`, tagged `sha-<short-sha>`.
   - Authenticates to AWS via **GitHub OIDC** (zero static AWS keys).
   - Uploads both artifacts to `s3://<ARTIFACTS_BUCKET>/releases/sha-<short-sha>/` and updates SSM `/cloud-for-sss/active-app-version`.
   - Performs an **app-only rollout** (never re-runs infrastructure Terraform, and safely skips live updates on Day-0 before `terraform apply` has provisioned Lambda/EC2):
     - **API:** `aws lambda update-function-code` (`--s3-bucket`/`--s3-key`) + `update-function-configuration` (`APP_VERSION`) + `tag-resource` (`AppVersion`).
     - **APP:** Sparse-checks out `ansible/` from `cloud-for-sss-infra` and executes the idempotent keyless SSM Ansible playbook to pull `app.tar.gz`, restart Uvicorn, and verify `/health` → `200 OK`.

### Required GitHub Actions Repository Variables (for a Fresh Account)

Configure these under **Settings → Secrets and variables → Actions → Variables** using the outputs from `cloud-for-sss-infra/bootstrap`:

- `AWS_REGION` (e.g., `eu-west-3`)
- `AWS_ROLE_ARN` (`arn:aws:iam::<your-account-id>:role/cloud-for-sss-github-oidc-role`)
- `ARTIFACTS_BUCKET` (`cloud-for-sss-artifacts-<your-account-id>`)
- `SSM_VERSION_PARAM` (`/cloud-for-sss/active-app-version`)
