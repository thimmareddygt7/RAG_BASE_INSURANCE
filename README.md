# Health Insurance Policy RAG

![Python 3.11](https://img.shields.io/badge/python-3.11-blue.svg)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)
![Qdrant](https://img.shields.io/badge/Qdrant-hybrid%20dense%20%2B%20BM25-dc244c.svg)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)

Ask plain-English questions about health insurance policy documents and get answers with a **document name and page number**, or a clear "not in the documents" when the answer is missing. The project focuses on the hard parts of real-world RAG: messy PDFs, access control, citation checking, versioned documents and honest measurement.

> **Demo only, not insurance advice.** This is a technical demonstration. It does not provide medical, legal or insurance advice. Check official policy documents with a licensed representative.

## Status & Key Results

- **Implemented, unit-tested & live on AWS EC2:** Full end-to-end pipeline (PyMuPDF parsing, Tesseract OCR, layout chunking, Qdrant dense + BM25 hybrid search, cross-encoder reranking, citation verification, refusal calibration, JWT role-based access control, incremental indexing, FastAPI backend, Streamlit UI with PDF upload & Admin Panel). **184 unit tests** pass offline (`python -m unittest discover tests`, 1 skipped optional `pdfplumber` check).
- **All 5 stages evaluated (`openai/gpt-oss-20b`, zero model drift):**
  - **Main benchmark (100 questions):** Stage 4 (`+ reranker`) achieved **93.3% accuracy** (`84/90`, 95% CI 86.2–96.9), **98.9% hit@5**, **100.0% refusal accuracy**, and **1.4% false refusal**; Stage 6 (`+ OCR & tables`) reached **100.0% hit@5** on answerable questions.
  - **Blind benchmark (71 paraphrased / near-miss questions):** Adding the cross-encoder reranker (Stage 4) boosted accuracy from 60.9% → **91.3%** (`42/46`, $p < 0.001$) and MRR from 0.679 → **0.913** ($+0.234$, 95% CI +0.132 to +0.335), with **95.0% refusal accuracy**.
  - Full tables, confidence intervals, McNemar tests, and failure analysis are in [`docs/results.md`](docs/results.md) and [`eval/results/REPORT.md`](eval/results/REPORT.md).
- **Human judge audit complete:** **20/20** (`100%`, 95% CI 84–100%) agreement between human verdicts and the LLM judge on `stage4_rerank` ([`eval/audit/stage4_rerank_audit.md`](eval/audit/stage4_rerank_audit.md)).
- **Synthetic corpus + live PDF uploads:** The shipped benchmark corpus (`AGENT_GUIDE_FAKE` + 4 generated PDFs) is fictional so there is no proprietary insurer data in git; any real PDF (up to 50 MB) can be uploaded and queried directly via the Streamlit UI (`POST /upload`). *(Shipped gold CSVs remain `status=drafted` in git until `scripts/check_gold_evidence.py --write-verified` runs against locally generated PDFs.)*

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

Select a stage with `RAG_STAGE=stage4_rerank` (best QA accuracy) or `RAG_STAGE=stage6_ocr_tables` (best for scanned PDFs and tables). Full 95% confidence intervals and McNemar p-values are in [`docs/results.md`](docs/results.md); methodology is in [`docs/evaluation_plan.md`](docs/evaluation_plan.md).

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
| Tooling | Docker Compose, pytest, ruff, pre-commit with gitleaks |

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

## Live Deployment (AWS EC2)

- **Streamlit UI:** `http://13.239.137.215:8501` *(live when the EC2 demo instance is running)*
- **FastAPI Docs:** `http://13.239.137.215:8000/docs`
- **Active stage:** `stage6_ocr_tables` (hybrid dense + BM25 search, cross-encoder reranking, structure-aware chunking, Tesseract OCR, and PyMuPDF table parsing)
- **Demo logins (password `demo-password`):**
  - `alice` (`policyholder`) — sees customer policies & uploaded PDFs; blocked from internal agent guides
  - `bob` (`agent`) — sees customer policies + `AGENT_GUIDE_FAKE`
  - `carol` (`admin`) — full document access + **🛠️ Admin Panel** (corpus reindex & document deletion)

### Deploy your own copy on AWS EC2

1. Launch an **Ubuntu 24.04 LTS** **`t3.medium`** (2 vCPU, 4 GB RAM, 30 GB gp3) EC2 instance with inbound ports **`22`** and **`8501`** (or **`80`/`443`** with Nginx).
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
| `GET /health` | anyone | Liveness and mode |
| `POST /auth/login` | anyone | Returns a signed token (demo users: alice, bob, carol) |
| `GET /documents` | signed in | Documents visible to your group |
| `POST /ask` | signed in | Answer with citations and sources |
| `POST /upload` | signed in | Upload a PDF (up to 50 MB) and index it into Qdrant |
| `POST /admin/reindex` | admin | Incremental reindex of the official corpus (`sources.csv`) |
| `DELETE /admin/documents/{doc_id}` | admin | Delete a document and its chunks from Qdrant |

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
```

## Data and legal

Only public documents are used and none are committed. `scripts/download.py` rebuilds the corpus from source links and skips any document whose license has not been checked. See [`docs/data.md`](docs/data.md).

## Limitations

- The benchmark has about a hundred questions, so gaps of a few points are noise. Reports show confidence intervals for this reason.
- Answer and judge use the same model, which can bias scoring. Audit a sample by hand (`scripts/audit_sample.py`) and report the agreement with its confidence interval.
- The main gold set names the product and version in almost every question, so retrieval looks easy. The blind set removes those hints.
- The refusal threshold is only fitted when the calibration split has at least 5 answerable and 5 unanswerable questions. Otherwise the model's own refusal is used.
- The corpus is four generated documents, so results say little about real insurer PDFs.
- Table extraction from PDFs depends on PyMuPDF and may fail on complex layouts. Test it on your documents first.
- Demo accounts only. A real deployment needs a user database, rate limiting and audit logs.
- Hosted model names can be retired. Recheck `config.yaml` before reruns.
- English-language documents only.

## License

MIT. See [`LICENSE`](LICENSE) and [`SECURITY.md`](SECURITY.md).
