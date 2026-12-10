"""Streamlit demo: log in as a policyholder, agent or admin, upload PDFs, and ask questions.

Run the API first (offline demo: RAG_OFFLINE=1 AUTH_SECRET_KEY=<32+ chars> uvicorn app.api:app).
"""

import os

import httpx
import streamlit as st

API_URL = os.environ.get("API_URL", "http://localhost:8000")
DEMO_PASSWORD = os.environ.get("DEMO_PASSWORD", "demo-password")
SAMPLES = [
    "What is the room rent limit per day?",
    "What is the Gold tier commission?",
    "What is the waiting period for cataract surgery?",
    "What is the annual premium for a 45-year-old?",
]


def _fetch_health() -> dict:
    try:
        r = httpx.get(f"{API_URL}/health", timeout=5)
        if r.status_code == 200:
            return r.json()
    except httpx.HTTPError:
        pass
    return {"readonly": os.environ.get("PUBLIC_DEMO_READONLY", "") == "1"}


st.set_page_config(page_title="Health Insurance RAG", page_icon="🩺", layout="wide")
st.title("🩺 Health Insurance Policy Q&A")
st.warning("Demo only, not insurance advice.")

health_info = _fetch_health()
is_readonly_demo = bool(health_info.get("readonly", False))

with st.sidebar:
    st.header("👤 Sign in")
    if is_readonly_demo:
        st.info("Public demo is read-only: use **Alice** or **Bob** to test access control. Admin & uploads are disabled.")
        demo_choices = ["alice (policyholder)", "bob (agent)"]
    else:
        demo_choices = ["alice (policyholder)", "bob (agent)", "carol (admin)"]

    username = st.selectbox("Demo user", demo_choices)
    selected_user = username.split()[0]
    if selected_user == "carol" and health_info.get("admin_requires_password", False):
        login_pw = st.text_input("Admin password", type="password", placeholder="Enter private admin password")
    else:
        login_pw = DEMO_PASSWORD

    if st.button("Log in", use_container_width=True):
        try:
            r = httpx.post(
                f"{API_URL}/auth/login",
                timeout=30,
                json={"username": selected_user, "password": login_pw},
            )
            r.raise_for_status()
            st.session_state["auth"] = r.json()
        except httpx.HTTPError as exc:
            st.error(f"Login failed: {exc}")

    auth = st.session_state.get("auth")
    sidebar_docs = []
    if auth:
        st.success(f"Signed in as **{auth['display_name']}** (`{auth['group']}`)")
        headers = {"Authorization": f"Bearer {auth['access_token']}"}
        try:
            docs_resp = httpx.get(f"{API_URL}/documents", headers=headers, timeout=30)
            if docs_resp.status_code == 200:
                sidebar_docs = docs_resp.json()
                st.subheader(f"📚 Documents ({len(sidebar_docs)})")
                for d in sidebar_docs:
                    is_upload = d["doc_id"].startswith("UPLOAD_") or not d.get("verified", True)
                    icon = "⚠️ 📄" if is_upload else "📋"
                    tag = " [unverified]" if is_upload else ""
                    st.write(f"{icon} `{d['doc_id']}` ({d.get('version', 'v1')}){tag}")
        except Exception as exc:
            st.caption(f"Could not load documents: {exc}")

    version_scope = st.radio("Search scope", ["latest", "all"], horizontal=True,
                             help="'latest' searches only the newest version of each policy; 'all' searches every version.")

auth = st.session_state.get("auth")
if not auth:
    st.info("👈 Please choose a demo user in the sidebar and click **Log in** to start.")
    st.stop()

headers = {"Authorization": f"Bearer {auth['access_token']}"}
user_group = auth.get("group", "")
can_upload = (not is_readonly_demo) and user_group in ("agent", "admin")
can_admin = (not is_readonly_demo) and user_group == "admin"

tab_names = ["💬 Ask Questions"]
if can_upload:
    tab_names.append("📤 Upload Policy PDF")
if can_admin:
    tab_names.append("🛠️ Admin Panel")

tabs = st.tabs(tab_names)
tab_qa = tabs[0]
tab_upload = tabs[1] if can_upload else None
tab_admin = tabs[2 if can_upload else 1] if can_admin else None

# =========================================================================
# Tab 1: Ask Questions
# =========================================================================
with tab_qa:
    sample = st.selectbox("Sample questions (or type your own below)", [""] + SAMPLES)
    question = st.text_input("Your question about any indexed policy", value=sample,
                             placeholder="e.g. What is the coverage limit for critical illness?")

    col_btn, _ = st.columns([1, 5])
    with col_btn:
        ask_clicked = st.button("🔍 Ask Question", type="primary", use_container_width=True)

    if ask_clicked and question.strip():
        with st.spinner("Searching documents, reranking, and generating verified answer..."):
            try:
                r = httpx.post(
                    f"{API_URL}/ask",
                    headers=headers,
                    timeout=120,
                    json={"question": question.strip(), "version_scope": version_scope},
                )
                if r.status_code != 200:
                    st.error(f"Request failed ({r.status_code}): {r.text}")
                    st.stop()
                data = r.json()

                if data["refused"]:
                    st.info(f"ℹ️ **Refusal:** {data['answer']}")
                    st.caption(f"Reason: `{data.get('refusal_reason', 'unknown')}`")
                else:
                    st.success(f"### Answer\n{data['answer']}")

                    if data.get("citations"):
                        st.markdown("#### 📌 Citations")
                        for c in data["citations"]:
                            icon = "✅ Verified" if c["verified"] else "⚠️ Unverified"
                            st.write(f"- {icon}: **{c['doc_id']}**, page {c['page']}")

                with st.expander("🔍 Retrieved Context Sources (shown to the LLM)"):
                    for i, s in enumerate(data.get("sources", []), 1):
                        st.markdown(
                            f"**Source {i}: {s['doc_id']}** (ver {s['version']}), "
                            f"Page {s['page']} | Score: `{s['score']:.3f}`"
                        )
                        st.code(s["text"], language="markdown")

                st.caption(
                    f"⏱️ Total Latency: {data['timings_ms'].get('total', 0):.0f} ms "
                    f"(Retrieval: {data['timings_ms'].get('retrieval', 0):.0f} ms, "
                    f"LLM: {data['timings_ms'].get('llm', 0):.0f} ms) | {data['disclaimer']}"
                )
            except Exception as exc:
                st.error(f"Connection error: {exc}")

# =========================================================================
# Tab 2: Upload PDF (agent/admin only, disabled in read-only public demo)
# =========================================================================
if tab_upload is not None:
    with tab_upload:
        st.subheader("📄 Upload a New Policy PDF (Marked Unverified)")
        st.write(
            "Upload a PDF policy or terms document. Uploaded documents are marked **unverified** "
            "and scoped strictly to your own user group so they never leak to other roles."
        )

        uploaded_file = st.file_uploader(
            "Choose a PDF file",
            type=["pdf"],
            help="Upload standard digital or scanned PDF (up to 50 MB)",
        )

        if uploaded_file is not None:
            file_bytes = uploaded_file.getvalue()
            file_size_kb = len(file_bytes) / 1024
            st.write(f"**Selected File:** `{uploaded_file.name}` ({file_size_kb:.1f} KB)")

            if st.button("🚀 Upload & Index PDF", type="primary"):
                with st.spinner("Uploading, chunking, and embedding PDF into Qdrant..."):
                    try:
                        files = {"file": (uploaded_file.name, file_bytes, "application/pdf")}
                        r = httpx.post(f"{API_URL}/upload", headers=headers, files=files, timeout=180)
                        if r.status_code == 200:
                            res = r.json()
                            st.warning(res["message"])
                            st.markdown(f"""
                            - **Document ID:** `{res['doc_id']}`
                            - **Original File:** `{res['filename']}`
                            - **Status:** `Unverified` (`verified: {res.get('verified', False)}`)
                            - **Visible To Groups:** `{res.get('allowed_groups', [])}`
                            - **Chunks Created & Indexed:** `{res['chunks_indexed']}`
                            """)
                            st.info("👉 Switch to the **'💬 Ask Questions'** tab to ask any question about your document!")
                            st.rerun()
                        else:
                            st.error(f"Upload failed ({r.status_code}): {r.text}")
                    except Exception as exc:
                        st.error(f"Error connecting to server: {exc}")

# =========================================================================
# Tab 3: Admin Panel (carol only)
# =========================================================================
if tab_admin is not None:
    with tab_admin:
        st.subheader("🛠️ Admin Panel")
        st.caption("Manage the indexed corpus in Qdrant (visible only to `admin` users).")

        if "admin_notice" in st.session_state:
            st.success(st.session_state.pop("admin_notice"))
        if "reindex_report" in st.session_state:
            st.json(st.session_state.pop("reindex_report"))

        st.markdown("### 🔄 Reindex Official Corpus")
        st.write(
            "Scans `sources.csv` for added, modified, or removed documents and syncs Qdrant "
            "incrementally without touching UI-uploaded PDFs."
        )
        if st.button("🔄 Reindex Corpus", type="primary"):
            with st.spinner("Running incremental corpus sync..."):
                try:
                    r = httpx.post(f"{API_URL}/admin/reindex", headers=headers, timeout=180)
                    if r.status_code == 200:
                        st.session_state["admin_notice"] = "Corpus reindex complete."
                        st.session_state["reindex_report"] = r.json()
                        st.rerun()
                    else:
                        st.error(f"Reindex failed ({r.status_code}): {r.text}")
                except Exception as exc:
                    st.error(f"Connection error: {exc}")

        st.divider()
        st.markdown("### 🗑️ Manage Indexed Documents")
        if not sidebar_docs:
            st.info("No indexed documents found.")
        else:
            for d in sidebar_docs:
                doc_id = d["doc_id"]
                col_info, col_del = st.columns([4, 1])
                with col_info:
                    tag = "Uploaded PDF" if doc_id.startswith("UPLOAD_") else "Corpus Doc"
                    st.markdown(
                        f"**`{doc_id}`** ({tag}) — version `{d.get('version', 'v1')}`, "
                        f"`{d.get('chunks', '?')}` chunks, latest=`{d.get('is_latest', True)}`"
                    )
                with col_del:
                    if st.button("🗑️ Delete", key=f"del_{doc_id}", use_container_width=True):
                        try:
                            r = httpx.delete(
                                f"{API_URL}/admin/documents/{doc_id}",
                                headers=headers,
                                timeout=60,
                            )
                            if r.status_code == 200:
                                st.session_state["admin_notice"] = r.json()["message"]
                                st.rerun()
                            else:
                                st.error(f"Delete failed ({r.status_code}): {r.text}")
                        except Exception as exc:
                            st.error(f"Connection error: {exc}")
