# Health Insurance Policy RAG

[![CI](https://github.com/thimmareddygt7/RAG_BASE_INSURANCE/actions/workflows/ci.yml/badge.svg)](https://github.com/thimmareddygt7/RAG_BASE_INSURANCE/actions/workflows/ci.yml)
![Python 3.11](https://img.shields.io/badge/python-3.11-blue.svg)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)
![Qdrant](https://img.shields.io/badge/Qdrant-hybrid%20dense%20%2B%20BM25-dc244c.svg)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)

Ask plain-English questions about health insurance policy documents and get answers with a **document name and page number**, or a clear "not in the documents" when the answer is missing. The project focuses on the hard parts of real-world RAG: messy PDFs, access control, citation checking, versioned documents and honest measurement.

> **Demo only, not insurance advice.** This is a technical demonstration. It does not provide medical, legal or insurance advice. Check official policy documents with a licensed representative.

## Status & Key Results

- **Implemented, unit-tested & deployable:** Full end-to-end pipeline (PyMuPDF parsing, Tesseract OCR, layout chunking, Qdrant dense + BM25 hybrid search, cross-encoder reranking, citation verification, refusal calibration, JWT role-based access control, incremental indexing, FastAPI backend with rate limits & streaming upload validation, Streamlit UI). Unit tests run offline with deterministic stand-ins.
- **All 5 stages evaluated (`openai/gpt-oss-20b`, zero model drift):**
  - **Hybrid search alone (`stage3_hybrid`) made things worse:** Main accuracy fell from **92.2% to 78.9%** (*p* = 0.002), and Blind accuracy fell from **84.8% to 60.9%** (*p* = 0.007).
  - **The cross-encoder reranker (`stage4_rerank`) fixed it:** On the 71-question Blind set, `hit@1` rose from **52.2% to 84.8%**, `MRR` rose from **0.679 to 0.913** (*p* < 0.001), correct answers rose from **60.9% to 91.3%**, and false refusals dropped from **32.4% to 2.7%** (Main set: **93.3%** accuracy, **98.9% hit@5**).
  - **Why OCR (`stage6_ocr_tables`) shows no overall accuracy gain:** The synthetic corpus has **only one scanned page** (`SPECIAL_RIDER_SCANNED`), so OCR cannot demonstrate a broad gain over Stage 4 on this dataset. Because Stages 5 and 6 did not beat Stage 4, **`stage4_rerank`** is deployed by default.
  - Full tables, 95% confidence intervals, McNemar tests, and failure modes are in [`docs/results.md`](docs/results.md), [`eval/results/REPORT.md`](eval/results/REPORT.md), and [`eval/results/REPORT_blind.md`](eval/results/REPORT_blind.md).
- **Corpus scale & retrieval caveat:** The benchmark corpus is small — **5 documents** total (4 customer-facing PDFs across **19 pages** + 1 Markdown agent guide), producing **19 chunks** (**18** customer-visible) at Stages 2–4, **53** at Stage 5, and **49** at Stage 6. Because `top_k = 5` fetches 5 of 18 customer chunks (~28% of the customer corpus) in Stages 2–4, high absolute `hit@5` (98.9%–100%) is expected; the informative metrics are **`hit@1`**, **`MRR`**, and relative deltas across stages.
- **Benchmark provenance & judge audit (what is and is not verified independently):**
  - All 100 main and 71 blind gold rows ship as `status=drafted` in git (enforced by unit tests). During evaluation, `scripts/check_gold_evidence.py --write-verified --ocr` verifies that each row's `evidence_text` appears on the named PDF page — it does **not** independently verify every `gold_answer`, which still requires a manual read-through of the PDFs.
  - Judge agreement on `stage4_rerank` is **20/20** (`100%`, 95% CI 84–100%, [`eval/audit/stage4_rerank_audit.md`](eval/audit/stage4_rerank_audit.md)), checked interactively with AI assistance (not an independent blind human audit). Re-running `scripts/audit_sample.py` with independent human verdicts would strengthen this evidence.
- **Synthetic corpus + scoped private uploads:** The shipped corpus (`AGENT_GUIDE_FAKE` + 4 generated PDFs) is fictional so no proprietary insurer data is in git. When uploads are enabled (disabled in read-only public demo mode), only `agent` and `admin` roles may upload PDFs, each upload is scoped strictly to the uploader's own group, and is labeled **unverified**.

## Try it in two minutes, no API key

```bash
pip install pyyaml
python scripts/demo_offline.py
```
This asks the same questions as a policyholder, an agent and an admin against a synthetic two-version policy and a fake agent guide. The policyholder is refused the agent-only answer, and the agent gets it with a citation. It uses stand-in components, so it demonstrates access control and citations, not language-model quality.

## What makes this project different

- **Permissions inside the search query.** The user's group comes from a signed token, never the request body. The filter runs in the vector store, so restricted text never reaches the reranker, the prompt or the answer. 8 permission cases (canary string, prompt injection, forged group) pass with 0 leaks on the synthetic corpus, and a sabotage test proves the leak detector can fail.
- **Citations are checked, not trusted.** Every `[DOC_ID p.N]` marker is verified against the page text the model saw: the page must have been retrieved, every number in the claim must appear on it, and enough content words must match.
- **Refuses instead of guessing.** A calibrated score threshold and the model's own refusal both lead to "not in the documents".
- **Honest measurement.** One change per stage with the models and question set locked, counts with 95% confidence intervals, exact McNemar tests between stages, and a refusal threshold calibrated on a separate split.
- **Incremental indexing and versions.** Files are hashed, unchanged ones skipped, and changed ones replace only their own chunks. A config change reindexes automatically. Old policy versions are hidden by default and searchable on request.
- **Reproducible and tidy.** One `docker compose up`, SHA-256-verified document downloads, no documents in git, secret scanning, non-root containers.

## Architecture

```mermaid
flowchart LR
    U[User login] -->|JWT with group| API[FastAPI]
    API --> S[Qdrant hybrid search<br/>dense + BM25, RRF<br/>filter: allowed_groups, latest version]
    S --> R[Cross-encoder reranker]
    R --> L[Groq LLM, context only]
    L --> C[Citation check]
    C --> A[Answer + document + page<br/>or: not in the documents]
```

More in [`docs/architecture.md`](docs/architecture.md), with the reasoning for each choice in [`docs/decisions.md`](docs/decisions.md).

## The five measured stages

| Stage | Change | Main Correct | Main hit@5 | Blind Correct | Blind MRR | p50 total ms (Main) |
|---|---|---|---|---|---|---|
| **2** | Vector search, fixed-size chunks (baseline) | 92.2% (83/90) | 98.9% | 84.8% (39/46) | 0.793 | 8039 ms |
| **3** | + BM25 sparse search fused with RRF | 78.9% (71/90) | 93.3% | 60.9% (28/46) | 0.679 | 7424 ms |
| **4** | + Cross-encoder reranker | **93.3%** (84/90) | 98.9% | **91.3%** (42/46) | **0.913** | 8379 ms |
| **5** | + Section-aware chunking (tables whole, headings) | **93.3%** (84/90) | 98.9% | 87.0% (40/46) | 0.906 | 6743 ms |
| **6** | + OCR for scanned pages, PDF tables, column order | 86.7% (78/90) | **100.0%** | 84.8% (39/46) | 0.851 | **6420 ms** |

Select `RAG_STAGE=stage4_rerank` (best measured accuracy on both benchmarks; deployed default). Full 95% confidence intervals and McNemar p-values are in [`docs/results.md`](docs/results.md); methodology is in [`docs/evaluation_plan.md`](docs/evaluation_plan.md).

## Stack

| Layer | Choice |
|---|---|
| API | Python 3.11, FastAPI, JWT (PyJWT), stdlib scrypt |
| LLM and judge | Groq, `openai/gpt-oss-20b` (fixed; no silent fallback, see `llm.allow_fallback`) |
| Embeddings | `BAAI/bge-small-en-v1.5` (384 dimensions, CPU) |
| Vector store | Qdrant `v1.12.5`, dense and sparse vectors in one collection |
| Reranker | `cross-encoder/ms-marco-MiniLM-L-6-v2` |
| Parsing | PyMuPDF (text, tables, page rendering), Tesseract OCR |
| UI | Streamlit |
| Tooling | Docker Compose, pytest, ruff, GitHub Actions, pre-commit with gitleaks |

## Quickstart (real models)

Shortcut: `python scripts/run_everything.py` runs the checks in order and stops where a person must decide (reading the gold answers, confirming the unanswerable questions, filling the judge audit). Add `--dry-run` to see the plan. The manual steps are below.

```bash
cp .env.example .env                 # add your Groq key and a random AUTH_SECRET_KEY
docker compose up -d qdrant          # Qdrant (the API and UI also start with `docker compose up`)
python scripts/generate_sample_pdfs.py                 # writes the fictional PDFs to data/raw/
python scripts/check_gold_evidence.py --write-verified --ocr   # confirm evidence is on the stated pages
python scripts/run_eval_all.py                         # five stages, with integrity checks
python scripts/audit_sample.py create --stage stage4_rerank    # then fill in the CSV yourself
```
Read the "Run integrity" table in `eval/results/REPORT.md` before trusting any number. A harder companion benchmark is `data/gold/gold_questions_blind.csv` (run it with `--gold data/gold/gold_questions_blind.csv --tag blind`).
Without Docker: `pip install -r requirements-dev.txt`, then `make test`, `make lint`, `make validate-gold`.

## Live Deployment & Two Access Modes

| Mode | URL | Users Available | Capabilities |
|---|---|---|---|
| **Public Demo (AWS EC2, Read-Only)** | `http://13.239.137.215:8501` | `alice` (`policyholder`), `bob` (`agent`) | Q&A + RBAC + citations (`PUBLIC_DEMO_READONLY=1`; uploads & admin mutations disabled) |
| **Local Full Mode (`docker compose up`)** | `http://localhost:8501` | `alice`, `bob`, **`carol` (`admin`)** | Full Q&A, **PDF Upload** (`bob`/`carol`), and **Admin Panel** (reindex & delete) |

- **Deployed stage:** `stage4_rerank` (hybrid dense + BM25 search with RRF and cross-encoder reranking — highest measured accuracy on both main and blind benchmarks)
- **Public AWS caveat:** `http://13.239.137.215:8501` runs over plain HTTP on a bare IP while the EC2 instance is running — attach a domain + HTTPS via Nginx/Certbot before real use; FastAPI stays internal on `127.0.0.1` so it does not clash with port `8000`.
- **Public demo password:** `demo-password` for `alice` and `bob` only. Admin login `carol` uses a private `ADMIN_PASSWORD` in `.env` on EC2, while all 3 users (`alice`, `bob`, `carol`) work in one click locally at `http://localhost:8501`.

### Deploy your own copy on AWS EC2

1. Launch an **Ubuntu 24.04 LTS** **`t3.medium`** (2 vCPU, 4 GB RAM, 30 GB gp3) EC2 instance with inbound ports **`22`** and **`8501`** (or **`80`/`443`** with Nginx; keep `6333` and `8000`/`8001` closed publicly).
2. Connect via SSH / EC2 Instance Connect and run:
   ```bash
   git clone https://github.com/thimmareddygt7/RAG_BASE_INSURANCE.git
   cd RAG_BASE_INSURANCE
   export GROQ_API_KEY="your_groq_api_key"
   bash deploy/ec2_setup.sh
   ```
See [`docs/aws_ec2_deploy.md`](docs/aws_ec2_deploy.md) for the full AWS Console walkthrough, Nginx reverse proxy ([`deploy/nginx.conf`](deploy/nginx.conf)), and HTTPS instructions.

## API

| Endpoint | Who | Purpose |
|---|---|---|
| `GET /health` | anyone | Liveness, stage, mode, and `readonly` flag |
| `POST /auth/login` | anyone (rate-limited) | Returns a signed JWT (`carol` blocked/private in public demo) |
| `GET /documents` | signed in | Documents visible to your group (flags unverified uploads) |
| `POST /ask` | signed in (rate-limited) | Answer with verified citations and sources |
| `POST /upload` | `agent` or `admin` (non-readonly, rate-limited) | Stream-checked `%PDF-` upload (<=50 MB), scoped to uploader's group, labeled unverified |
| `POST /admin/reindex` | `admin` (non-readonly) | Incremental reindex of the official corpus (`sources.csv`) |
| `DELETE /admin/documents/{doc_id}` | `admin` (non-readonly) | Delete a document and its chunks from Qdrant |

## Repository layout

```
app/        config, auth, API, pipeline, ingest/, search/, store/, answer/
eval/       metrics, judge, runner, report, calibration, permission tests, stages.yaml
scripts/    generate_sample_pdfs, check_gold_evidence, build_blind_gold, audit_sample, run_eval_all,
            validate_gold, download, sync_index, demo_offline, make_demo_users
deploy/     EC2 Docker setup script (ec2_setup.sh) and Nginx reverse proxy config (nginx.conf)
data/       gold/ (questions, blind questions, sources, permission tests), synthetic/ (offline demo)
docs/       architecture, evaluation plan, data rules, decisions, results, runbook, demo script, AWS guide
tests/      unit tests
ui/         Streamlit app (Q&A, PDF upload, and Admin Panel tabs)
.github/    CI workflow (ci.yml)
```

## Data and legal

Only public documents are used and none are committed. `scripts/download.py` rebuilds the corpus from source links and skips any document whose license has not been checked. See [`docs/data.md`](docs/data.md).

## Limitations

- The benchmark has about a hundred questions, so gaps of a few points are noise. Reports show confidence intervals for this reason.
- Answer and judge use the same model, which can bias scoring. Audit a sample by hand (`scripts/audit_sample.py`) and report the agreement with its confidence interval.
- The main gold set names the product and version in almost every question, so retrieval looks easy. The blind set removes those hints.
- The refusal threshold is only fitted when the calibration split has at least 5 answerable and 5 unanswerable questions. Otherwise the model's own refusal is used.
- The corpus is 5 generated/synthetic documents (4 PDFs / 19 pages + 1 Markdown guide; **19 chunks** in Stages 2–4, **53** in Stage 5, **49** in Stage 6, and only **one scanned page**), so `hit@5` is easy on the small corpus and the OCR stage cannot show a broad gain over Stage 4.
- Table extraction from PDFs depends on PyMuPDF and may fail on complex layouts. Test it on your documents first.
- Demo accounts only, plain HTTP on the bare-IP demo, and in-memory per-process rate limiting (resets on restart and treats a reverse proxy as a single client IP unless proxy headers are trusted). Real production use requires HTTPS, a user database, Redis-backed rate limiting, and audit logs.
- Hosted model names can be retired. Recheck `config.yaml` before reruns.
- English-language documents only.

## License

MIT. See [`LICENSE`](LICENSE) and [`SECURITY.md`](SECURITY.md).
