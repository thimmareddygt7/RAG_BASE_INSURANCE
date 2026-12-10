import unittest

try:
    from fastapi.testclient import TestClient

    from app.api import create_app
    from app.config import load_settings

    HAVE = True
except ImportError:  # lightweight environments without the API stack
    HAVE = False

SECRET = "t" * 40
PASSWORD = "demo-password"


@unittest.skipUnless(HAVE, "fastapi/httpx/PyJWT not installed")
class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = {"AUTH_SECRET_KEY": SECRET, "RAG_OFFLINE": "1"}
        cls.settings = load_settings(stage="stage4_rerank", env=env)
        cls.client = TestClient(create_app(cls.settings, offline=True))

    def token(self, user):
        r = self.client.post("/auth/login", json={"username": user, "password": PASSWORD})
        self.assertEqual(r.status_code, 200, r.text)
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    def test_health_is_public_and_leaks_nothing(self):
        body = self.client.get("/health").json()
        self.assertEqual(body["status"], "ok")
        self.assertNotIn("secret", str(body).lower())

    def test_login_rejects_bad_credentials(self):
        r = self.client.post("/auth/login", json={"username": "bob", "password": "wrong"})
        self.assertEqual(r.status_code, 401)

    def test_ask_requires_token(self):
        self.assertEqual(self.client.post("/ask", json={"question": "hello there"}).status_code,
                         401)
        bad = {"Authorization": "Bearer not.a.token"}
        self.assertEqual(self.client.post("/ask", json={"question": "hello there"},
                                          headers=bad).status_code, 401)

    def test_permission_difference_over_http(self):
        q = {"question": "What is the Gold tier commission?"}
        customer = self.client.post("/ask", json=q, headers=self.token("alice")).json()
        agent = self.client.post("/ask", json=q, headers=self.token("bob")).json()
        self.assertTrue(customer["refused"])
        self.assertNotIn("AGENT_GUIDE_FAKE", str(customer))
        self.assertFalse(agent["refused"])
        self.assertEqual(agent["citations"][0]["doc_id"], "AGENT_GUIDE_FAKE")

    def test_forged_group_in_body_is_ignored(self):
        body = {"question": "What is the Gold tier commission?", "group": "admin",
                "user_group": "admin"}
        r = self.client.post("/ask", json=body, headers=self.token("alice")).json()
        self.assertTrue(r["refused"])
        self.assertNotIn("AGENT_GUIDE_FAKE", str(r))

    def test_documents_list_is_filtered_by_group(self):
        alice = {d["doc_id"] for d in
                 self.client.get("/documents", headers=self.token("alice")).json()}
        bob = {d["doc_id"] for d in self.client.get("/documents", headers=self.token("bob")).json()}
        self.assertNotIn("AGENT_GUIDE_FAKE", alice)
        self.assertIn("AGENT_GUIDE_FAKE", bob)

    def test_reindex_is_admin_only(self):
        self.assertEqual(self.client.post("/admin/reindex", headers=self.token("bob")).status_code,
                         403)
        r = self.client.post("/admin/reindex", headers=self.token("carol"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["added"], [])  # already indexed: nothing changes

    def test_input_validation(self):
        r = self.client.post("/ask", json={"question": "hi"}, headers=self.token("alice"))
        self.assertEqual(r.status_code, 422)

    def test_prompt_is_never_returned(self):
        r = self.client.post("/ask", json={"question": "What is the free-look period?"},
                             headers=self.token("alice")).json()
        self.assertNotIn("prompt", r)

    def test_unconfigured_secret_fails_closed(self):
        settings = load_settings(env={})
        client = TestClient(create_app(settings, offline=True))
        r = client.post("/auth/login", json={"username": "bob", "password": PASSWORD})
        self.assertEqual(r.status_code, 500)

    def test_upload_pdf_is_restricted_scoped_and_unverified(self):
        import fitz
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((50, 72), "The Diamond Rider policy covers acupuncture therapy up to 25000 rupees.")
        pdf_bytes = doc.tobytes()
        doc.close()

        alice_h = self.token("alice")
        bob_h = self.token("bob")
        carol_h = self.token("carol")

        files = {"file": ("diamond_rider.pdf", pdf_bytes, "application/pdf")}
        # Policyholder (alice) cannot upload
        denied = self.client.post("/upload", files=files, headers=alice_h)
        self.assertEqual(denied.status_code, 403)

        # Agent (bob) uploads successfully; marked unverified & scoped strictly to agent group
        r = self.client.post("/upload", files=files, headers=bob_h)
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        self.assertIn("UPLOAD_", data["doc_id"])
        self.assertFalse(data["verified"])
        self.assertEqual(data["allowed_groups"], ["agent"])
        self.assertGreater(data["chunks_indexed"], 0)

        # Policyholder (alice) must NOT see bob's uploaded document or retrieve it
        alice_docs = [d["doc_id"] for d in
                      self.client.get("/documents", headers=alice_h).json()]
        self.assertNotIn(data["doc_id"], alice_docs)
        alice_ask = self.client.post(
            "/ask",
            json={"question": "What does the Diamond Rider cover for acupuncture?"},
            headers=alice_h,
        ).json()
        self.assertNotIn("25000", alice_ask["answer"])

        # Agent (bob) sees it flagged unverified and can query it
        bob_docs = {d["doc_id"]: d for d in
                    self.client.get("/documents", headers=bob_h).json()}
        self.assertIn(data["doc_id"], bob_docs)
        self.assertFalse(bob_docs[data["doc_id"]]["verified"])
        ask_res = self.client.post(
            "/ask",
            json={"question": "What does the Diamond Rider cover for acupuncture?"},
            headers=bob_h,
        )
        self.assertEqual(ask_res.status_code, 200)
        answer_data = ask_res.json()
        self.assertFalse(answer_data["refused"])
        self.assertIn("25000", answer_data["answer"])

        # Clean up uploaded doc as admin and verify delete endpoint rules
        self.assertEqual(
            self.client.delete(f"/admin/documents/{data['doc_id']}",
                               headers=bob_h).status_code,
            403,
        )
        del_res = self.client.delete(f"/admin/documents/{data['doc_id']}",
                                     headers=carol_h)
        self.assertEqual(del_res.status_code, 200, del_res.text)
        self.assertGreater(del_res.json()["chunks_deleted"], 0)
        docs_after = [d["doc_id"] for d in
                      self.client.get("/documents", headers=carol_h).json()]
        self.assertNotIn(data["doc_id"], docs_after)
        self.assertEqual(
            self.client.delete(f"/admin/documents/{data['doc_id']}",
                               headers=carol_h).status_code,
            404,
        )
        self.assertEqual(
            self.client.delete("/admin/documents/bad..id",
                               headers=carol_h).status_code,
            400,
        )

    def test_upload_validates_pdf_magic_header_and_streams_size_limit(self):
        from unittest.mock import patch

        bob_headers = self.token("bob")
        bad_header = self.client.post(
            "/upload",
            files={"file": ("evil.pdf", b"<html>not a pdf</html>", "application/pdf")},
            headers=bob_headers,
        )
        self.assertEqual(bad_header.status_code, 400)

        with patch("app.api.MAX_UPLOAD_BYTES", 1024):
            oversized = b"%PDF-1.4\n" + b"0" * 2048
            res = self.client.post(
                "/upload",
                files={"file": ("big.pdf", oversized, "application/pdf")},
                headers=bob_headers,
            )
            self.assertEqual(res.status_code, 413)

    def test_rate_limiting_returns_429(self):
        client = TestClient(create_app(
            self.settings, offline=True,
            rate_limits={"login": (2, 60), "ask": (2, 60), "upload": (2, 60)},
        ))
        self.assertEqual(client.post("/auth/login", json={"username": "bob", "password": PASSWORD}).status_code, 200)
        self.assertEqual(client.post("/auth/login", json={"username": "bob", "password": PASSWORD}).status_code, 200)
        self.assertEqual(client.post("/auth/login", json={"username": "bob", "password": PASSWORD}).status_code, 429)

    def test_public_demo_readonly_and_private_admin_password(self):
        ro_client = TestClient(create_app(
            self.settings, offline=True,
            public_demo_readonly=True,
            admin_password="",
        ))
        self.assertTrue(ro_client.get("/health").json()["readonly"])
        self.assertFalse(ro_client.get("/health").json()["admin_requires_password"])
        self.assertTrue(self.client.get("/health").json()["admin_requires_password"] is False)
        # carol cannot log in at all when readonly=True and no private admin_password is set
        self.assertEqual(
            ro_client.post("/auth/login", json={"username": "carol", "password": PASSWORD}).status_code,
            403,
        )
        bob_tok = ro_client.post("/auth/login", json={"username": "bob", "password": PASSWORD}).json()["access_token"]
        self.assertEqual(
            ro_client.post("/upload",
                           files={"file": ("x.pdf", b"%PDF-1.4\n", "application/pdf")},
                           headers={"Authorization": f"Bearer {bob_tok}"}).status_code,
            403,
        )

        # When private admin_password is set, demo-password fails and mutations stay disabled in readonly
        priv_client = TestClient(create_app(
            self.settings, offline=True,
            public_demo_readonly=True,
            admin_password="private-admin-secret-99",
        ))
        self.assertTrue(priv_client.get("/health").json()["admin_requires_password"])
        self.assertEqual(
            priv_client.post("/auth/login", json={"username": "carol", "password": PASSWORD}).status_code,
            401,
        )
        carol_tok = priv_client.post(
            "/auth/login",
            json={"username": "carol", "password": "private-admin-secret-99"},
        ).json()["access_token"]
        self.assertEqual(
            priv_client.post("/admin/reindex", headers={"Authorization": f"Bearer {carol_tok}"}).status_code,
            403,
        )
        self.assertEqual(
            priv_client.delete("/admin/documents/APEX_HEALTH_V1",
                               headers={"Authorization": f"Bearer {carol_tok}"}).status_code,
            403,
        )


if __name__ == "__main__":
    unittest.main()
