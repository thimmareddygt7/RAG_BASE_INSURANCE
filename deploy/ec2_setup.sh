#!/usr/bin/env bash
# Bootstrap Health Insurance RAG on a fresh Ubuntu (22.04 / 24.04) AWS EC2 instance.
# Recommended instance: t3.medium (2 vCPU, 4 GB RAM, 30 GB EBS gp3).
# Usage: bash deploy/ec2_setup.sh

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_DIR"

echo "==> [1/6] Checking swap space (recommended on 4 GB RAM instances)..."
if [ -z "$(swapon --show)" ]; then
    echo "Creating 4G swapfile at /swapfile..."
    sudo fallocate -l 4G /swapfile || sudo dd if=/dev/zero of=/swapfile bs=1M count=4096
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
    sudo swapon /swapfile
    if ! grep -q '^/swapfile ' /etc/fstab; then
        echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
    fi
else
    echo "Swap already active."
fi

echo "==> [2/6] Installing Docker Engine & Docker Compose plugin..."
if ! command -v docker >/dev/null 2>&1; then
    sudo apt-get update
    sudo apt-get install -y ca-certificates curl gnupg openssl
    sudo install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
    sudo chmod a+r /etc/apt/keyrings/docker.gpg
    # shellcheck disable=SC1091
    . /etc/os-release
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
        | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
    sudo apt-get update
    sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    sudo usermod -aG docker "$USER" || true
else
    echo "Docker already installed: $(docker --version)"
fi

echo "==> [3/6] Fixing bind-mount permissions for container UID 10001 (appuser)..."
mkdir -p data/raw data/uploads data/vectorstore eval/results
sudo chown -R 10001:10001 data/raw data/uploads data/vectorstore eval/results

echo "==> [4/6] Preparing .env (stage4_rerank, read-only public demo, private admin password)..."
if [ ! -f .env ]; then
    cp .env.example .env
    SECRET="$(openssl rand -base64 48 | tr -dc 'A-Za-z0-9_-' | head -c 64)"
    ADMIN_PW="$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9_-' | head -c 24)"
    sed -i "s|^AUTH_SECRET_KEY=.*|AUTH_SECRET_KEY=${SECRET}|" .env
    sed -i "s|^ADMIN_PASSWORD=.*|ADMIN_PASSWORD=${ADMIN_PW}|" .env
    sed -i "s|^PUBLIC_DEMO_READONLY=.*|PUBLIC_DEMO_READONLY=1|" .env
    sed -i "s|^RAG_STAGE=.*|RAG_STAGE=stage4_rerank|" .env
    sed -i "s|^API_PORT=.*|API_PORT=8001|" .env
    if [ -n "${GROQ_API_KEY:-}" ]; then
        sed -i "s|^GROQ_API_KEY=.*|GROQ_API_KEY=${GROQ_API_KEY}|" .env
    fi
    echo "Created .env with stage4_rerank, PUBLIC_DEMO_READONLY=1, private ADMIN_PASSWORD, and API_PORT=8001."
fi

echo "==> [5/6] Building and starting Qdrant, FastAPI, and Streamlit..."
sudo docker compose up -d --build

echo "==> [6/6] Checking sample corpus & GROQ_API_KEY..."
if grep -q '^GROQ_API_KEY=your_groq_api_key_here' .env || grep -q '^GROQ_API_KEY=$' .env; then
    echo ""
    echo "ACTION REQUIRED: Add your real GROQ_API_KEY to ${REPO_DIR}/.env, then run:"
    echo "  sudo docker compose up -d api"
    echo "  sudo docker compose exec -T api python scripts/generate_sample_pdfs.py"
    echo "  sudo docker compose exec -T api python scripts/sync_index.py"
else
    sudo docker compose exec -T api python scripts/generate_sample_pdfs.py
    sudo docker compose exec -T api python scripts/sync_index.py
    echo ""
    echo "Deployment complete!"
    echo "Open the UI on port 8501 (or port 80 if Nginx is configured)."
fi
