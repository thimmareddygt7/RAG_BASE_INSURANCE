# Deploying Health Insurance RAG on AWS EC2 (Option 1)

This guide runs the full Docker Compose stack (`qdrant` + `api` + `ui`) on a single Ubuntu EC2 instance.

---

## 1. Launch the EC2 Instance (AWS Console)

1. Go to **EC2 -> Launch instance**:
   - **AMI:** Ubuntu Server 24.04 LTS (64-bit x86)
   - **Instance type:** `t3.medium` (**2 vCPU, 4 GB RAM**)
     > Do not use `t2.micro` / `t3.micro` (1 GB RAM) — CPU PyTorch, the `BAAI/bge-small-en-v1.5` embedder, `ms-marco-MiniLM-L-6-v2` reranker, and Qdrant require at least 4 GB RAM.
   - **Storage:** `30 GB gp3`
   - **Key pair:** Create or select your `.pem` SSH key.
2. **Security Group (Firewall) Inbound Rules:**
   - **SSH (22):** Source = **My IP**
   - **Custom TCP (8501):** Source = `0.0.0.0/0` (direct Streamlit access) — *or skip 8501 and open **HTTP (80)** / **HTTPS (443)** if using Nginx below*
   - Keep **6333** (Qdrant) and **8000 / 8001** (FastAPI) **closed** to the internet (`ui` reaches `api` over Docker's internal network, and `api` binds `127.0.0.1:${API_PORT:-8001}` so it never clashes with other apps on port `8000`).

---

## 2. Connect via SSH & Clone the Repo

```bash
ssh -i /path/to/your-key.pem ubuntu@<EC2_PUBLIC_IP>

git clone https://github.com/thimmareddygt7/RAG_BASE_INSURANCE.git
cd RAG_BASE_INSURANCE
```

---

## 3. Configure `.env` & Run Setup

Export your Groq API key (get one at https://console.groq.com) and run the setup script:

```bash
export GROQ_API_KEY="gsk_your_real_groq_key_here"
bash deploy/ec2_setup.sh
```

What [`deploy/ec2_setup.sh`](../deploy/ec2_setup.sh) does automatically:
1. Creates a 4 GB swapfile so builds and model loads never hit Out-Of-Memory.
2. Installs Docker Engine and Docker Compose.
3. Sets `chown -R 10001:10001 data/raw data/uploads data/vectorstore eval/results` so the non-root `api` container (`appuser`) can save manifests/files on Linux without blocking future `git pull`s.
4. Creates `.env` with:
   - a random `AUTH_SECRET_KEY` and private random `ADMIN_PASSWORD` (replacing `demo-password` for `carol`)
   - `PUBLIC_DEMO_READONLY=1` (read-only public demo: disables admin mutations and public PDF uploads)
   - `RAG_STAGE=stage4_rerank` (best measured stage: 93.3% main / 91.3% blind accuracy, 0.913 MRR)
   - `API_PORT=8001` bound to `127.0.0.1` only (avoids clashing with port `8000`)
5. Runs `docker compose up -d --build`.
6. Generates the 5 demo PDFs and indexes them into Qdrant.

Open **`http://<EC2_PUBLIC_IP>:8501`** in your browser and sign in as **`alice`** (`policyholder`) or **`bob`** (`agent`) with password `demo-password` to verify RBAC and citations.

*(If you run a private instance where you want uploads and admin controls enabled, edit `.env` to set `PUBLIC_DEMO_READONLY=0`, use your private `ADMIN_PASSWORD`, and restart `api` and `ui`.)*

---

## 4. Optional: Serve on Port 80 (and HTTPS) with Nginx

To serve the UI cleanly on standard HTTP port `80` (with WebSocket support):

```bash
sudo apt-get update && sudo apt-get install -y nginx
sudo cp deploy/nginx.conf /etc/nginx/sites-available/insurance-rag
sudo ln -sf /etc/nginx/sites-available/insurance-rag /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx
```

Now open **`http://<EC2_PUBLIC_IP>`** (no `:8501` needed, and you can close port `8501` in your EC2 Security Group).

If you attach a domain name (`example.com` pointing to `<EC2_PUBLIC_IP>`), add free HTTPS with Certbot:

```bash
sudo apt-get install -y certbot python3-certbot-nginx
sudo certbot --nginx -d example.com
```

---

## 5. Useful Operations on EC2

- **Check running containers:** `sudo docker compose ps`
- **View API logs:** `sudo docker compose logs -f api`
- **Restart after editing `.env`:** `sudo docker compose up -d api ui`
- **Update to latest code:**
  ```bash
  git pull origin main
  sudo chown -R 10001:10001 data/raw data/uploads data/vectorstore eval/results
  sudo docker compose up -d --build
  ```
