import json
from unittest.mock import patch, MagicMock
from django.test import SimpleTestCase, TestCase
from infinsight.Rag import get_session_title

class RagTests(TestCase):
    @patch('google.genai.Client')
    def test_get_session_title(self, mock_client_class):
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value.text = "Financial Report Q3"
        mock_client_class.return_value = mock_client
        
        title = get_session_title("finance_q3.csv", "csv", "test-key")
        self.assertEqual(title, "Financial Report Q3")
        
        mock_client.models.generate_content.side_effect = Exception("API error")
        title_fallback = get_session_title("data.pdf", "pdf", "test-key")
        self.assertEqual(title_fallback, "data")



class AnalystSandboxTests(SimpleTestCase):
    """Code written by the AI must never reach files, modules or environment variables."""

    def setUp(self):
        import pandas as pd
        self.df = pd.DataFrame({"Cat": ["a", "b", "a"], "Sales": [1, 2, 3]})

    def run_code(self, code):
        from infinsight.analyst_engine import execute_pandas_query
        return execute_pandas_query(self.df, code)

    def test_file_and_module_access_is_blocked(self):
        for code in (
            "result = open('manage.py').read()",
            "result = pd.read_csv('manage.py')",
            "result = np.loadtxt('manage.py')",
            "result = loadtxt('manage.py')",
            "result = df.to_csv('evil.csv')",
            "f = df.to_string\nresult = f('evil.csv')",
            "result = df.apply('to_' + 'csv', path_or_buf='evil.csv')",
            "result = df.eval('Sales.to_csv(\"evil.csv\")')",
            "result = df.query('@pd.read_csv(\"manage.py\")')",
            "result = pd.io.common.os.environ",
            "result = sklearn.datasets.load_files('.')",
        ):
            with self.subTest(code=code):
                self.assertFalse(self.run_code(code)["success"])

    def test_normal_analysis_still_works(self):
        for code in (
            "result = df.groupby('Cat').agg({'Sales': ['sum', 'mean']})",
            "result = df.query('Sales > 1 and Cat == \"a\"')",
            "result = df.sort_values('Sales').to_string(index=False)",
            "m = LinearRegression()\nm.fit(df[['Sales']], df['Sales'])\nresult = m.predict(df[['Sales']])",
        ):
            with self.subTest(code=code):
                out = self.run_code(code)
                self.assertTrue(out["success"], out.get("error"))

    def test_excel_with_numeric_headers(self):
        import io
        import pandas as pd
        from infinsight.file_parses import parse_file
        from infinsight.Rag import _json_safe
        buffer = io.BytesIO()
        pd.DataFrame({2023: [1, None], "Sales": [3, 4]}).to_excel(buffer, index=False)
        buffer.seek(0)
        chunks, metadata = parse_file(buffer, "excel")
        self.assertTrue(chunks)
        json.dumps(_json_safe(metadata), allow_nan=False)


class RenameTests(TestCase):
    def test_only_the_owner_can_rename(self):
        from backend.models import User
        from infinsight.models import ProjectSession, UploadedFile
        owner, other = (User.objects.create(name=n, email=f"{n}@example.com", password_hash="x") for n in "ab")
        upload = UploadedFile.objects.create(user=owner, original_filename="a.csv", file_type="csv", file_size=1)
        session = ProjectSession.objects.create(user=owner, uploaded_file=upload, session_name="old")

        def rename(user, title):
            s = self.client.session
            s["user_id"] = str(user.user_id)
            s.save()
            return self.client.post(f"/infinsight/session/{session.session_id}/rename/",
                                    json.dumps({"title": title}), content_type="application/json").status_code
        self.assertEqual(rename(other, "stolen"), 404)
        self.assertEqual(rename(owner, "  "), 400)
        self.assertEqual(rename(owner, " Sales  2026 "), 200)
        session.refresh_from_db()
        self.assertEqual(session.session_name, "Sales 2026")


class _Uploads:
    def setUp(self):
        from django.core.cache import cache
        from backend.models import User
        cache.clear()                                                     # the upload rate limit
        self.user = User.objects.create(name="u", email="u@example.com", password_hash="x")
        s = self.client.session
        s["user_id"] = str(self.user.user_id)
        s.save()

    def _upload(self, data, name="sales.csv"):
        from django.core.files.uploadedfile import SimpleUploadedFile
        with patch("infinsight.views._resolve_key", return_value=("k", "own")), \
             patch("infinsight.views.get_session_title", return_value="Sales"), \
             patch("infinsight.views._ingest_executor") as pool:
            response = self.client.post("/infinsight/upload/", {"file": SimpleUploadedFile(name, data)})
        return response, pool


class StoredFileTests(_Uploads, TestCase):
    """Uploads are kept in the database, not on the server's disk, which is wiped on every deploy."""

    def test_upload_is_in_the_database_and_reads_back(self):
        from infinsight.models import UploadedFile
        from infinsight.stored_files import open_file
        from infinsight.analyst_engine import load_dataset
        data = b"region,sales\n" + b"".join(f"r{i % 3},{i}\n".encode() for i in range(500))
        response, pool = self._upload(data)
        self.assertEqual(response.status_code, 200, response.content)
        record = UploadedFile.objects.get(user=self.user)
        self.assertFalse(record.file)                                  # nothing on disk
        self.assertNotIn(b"region,sales", bytes(record.data))          # encrypted
        self.assertLess(record.stored, len(data))                      # compressed
        self.assertEqual(open_file(record).read(), data)
        df = load_dataset(open_file(record), "csv")                    # every row, for exact answers
        self.assertEqual((len(df), int(df["sales"].sum())), (500, sum(range(500))))
        self.assertIn(_async_ingest_of(pool), [1])

    def test_ingest_reads_the_file_from_the_database(self):
        from infinsight.models import ProjectSession
        from infinsight.views import _async_ingest
        self._upload(b"a,b\n1,2\n")
        session = ProjectSession.objects.get(user=self.user)
        seen = []
        with patch("infinsight.views.ingest_file", side_effect=lambda s, f, *a: seen.append(f.read()) or {}):
            _async_ingest(session.session_id, "csv", "k")
        self.assertEqual(seen, [b"a,b\n1,2\n"])

    def test_full_space_refuses_a_new_upload(self):
        from infinsight.models import UploadedFile
        with patch("infinsight.stored_files.MAX_OWNER_BYTES", 10):
            response, pool = self._upload(b"a,b\n1,2\n")
        self.assertEqual(response.status_code, 400)
        self.assertIn("storage is full", response.json()["message"])
        self.assertFalse(UploadedFile.objects.exists())
        self.assertEqual(_async_ingest_of(pool), 0)


class UploadLimitTests(_Uploads, TestCase):
    """One upload at a time, a number of files kept, a number of uploads a day; the title is made later."""

    def test_second_upload_waits_for_the_first(self):
        from infinsight.models import ProjectSession
        self.assertEqual(self._upload(b"a\n1\n")[0].status_code, 200)
        response, pool = self._upload(b"a\n2\n", "next.csv")              # the first is still processing
        self.assertEqual(response.status_code, 400)
        self.assertIn("still uploading", response.json()["message"])
        self.assertEqual(_async_ingest_of(pool), 0)
        ProjectSession.objects.update(status="ready")
        self.assertEqual(self._upload(b"a\n2\n", "next.csv")[0].status_code, 200)

    def test_file_and_day_limits(self):
        from infinsight.models import ProjectSession
        with patch("infinsight.views.MAX_FILES_PER_OWNER", 2):
            for i in range(2):
                self.assertEqual(self._upload(b"a\n1\n")[0].status_code, 200)
                ProjectSession.objects.update(status="ready")
            self.assertIn("up to 2 files", self._upload(b"a\n1\n")[0].json()["message"])
        ProjectSession.objects.all().delete()                             # deleting does not give uploads back
        with patch("infinsight.views.MAX_UPLOADS_PER_DAY", 2):
            self.assertIn("2 files a day", self._upload(b"a\n1\n")[0].json()["message"])

    def test_title_is_made_after_the_upload(self):
        from infinsight.models import ProjectSession
        from infinsight.views import _async_title
        self._upload(b"a\n1\n", "q3_sales.csv")
        session = ProjectSession.objects.get(user=self.user)
        self.assertEqual(session.session_name, "q3_sales")
        with patch("infinsight.views.get_session_title", return_value="Q3 Sales Report"):
            _async_title(session.session_id, "q3_sales.csv", "csv", "k")
        session.refresh_from_db()
        self.assertEqual(session.session_name, "Q3 Sales Report")
        session.session_name = "Mine"                                     # renamed by the user: kept
        session.save()
        with patch("infinsight.views.get_session_title", return_value="Other"):
            _async_title(session.session_id, "q3_sales.csv", "csv", "k")
        session.refresh_from_db()
        self.assertEqual(session.session_name, "Mine")


def _async_ingest_of(pool) -> int:
    """How often the upload started reading the file (the pool also runs the guest clean-up)."""
    return sum(c.args[0].__name__ == "_async_ingest" for c in pool.submit.call_args_list)


class EmbeddingModelTests(TestCase):
    """All chunks of a file come from one embedding model, and questions about it use that model."""

    def _client(self, fail=lambda model, n: False):
        """A fake Gemini client: model 1 gives vectors [1, n], model 2 gives [2, n]."""
        calls = []

        def embed_content(model, contents, config):
            calls.append((model, len(contents)))
            if fail(model, len(calls)):
                raise Exception("429 RESOURCE_EXHAUSTED")
            tag = 1 if model.endswith("001") else 2
            return MagicMock(embeddings=[MagicMock(values=[tag, n]) for n in range(len(contents))])
        client = MagicMock()
        client.models.embed_content.side_effect = embed_content
        return client, calls

    def _session(self, metadata=None):
        from backend.models import User
        from infinsight.models import ProjectSession, UploadedFile
        user = User.objects.create(name="e", email="e@example.com", password_hash="x")
        upload = UploadedFile.objects.create(user=user, original_filename="a.pdf", file_type="pdf", file_size=1,
                                             metadata=metadata or {})
        return ProjectSession.objects.create(user=user, uploaded_file=upload, session_name="a")

    def test_a_file_failing_part_way_is_redone_with_one_model(self):
        from infinsight.Embedding import embed_document
        # model 1 works for the first batch of 50, then hits the limit
        client, calls = self._client(fail=lambda model, n: model.endswith("001") and n == 2)
        with patch("google.genai.Client", return_value=client):
            vectors, model = embed_document([f"chunk {i}" for i in range(120)], "k")
        self.assertEqual(model, "models/gemini-embedding-2")
        self.assertEqual(len(vectors), 120)
        self.assertEqual({v[0] for v in vectors}, {2})                   # none left from model 1

    def test_ingest_records_the_model_and_questions_use_it(self):
        import io
        from infinsight.Rag import ingest_file, search_chunks
        session = self._session()
        client, calls = self._client(fail=lambda model, n: model.endswith("001"))
        index = MagicMock()
        index.query.return_value = {"matches": [{"score": 0.8, "metadata": {"text": "t"}}]}
        with patch("google.genai.Client", return_value=client), \
             patch("infinsight.Embedding._get_pinecone_index", return_value=index), \
             patch("infinsight.Rag.parse_file", return_value=([{"text": "t", "metadata": {}}], {})):
            ingest_file(session, io.BytesIO(b"x"), "pdf", "k")
            session.refresh_from_db()
            self.assertEqual(session.uploaded_file.metadata["embedding_model"], "models/gemini-embedding-2")
            calls.clear()
            search_chunks(session, "question?", "k")
        self.assertEqual(calls, [("models/gemini-embedding-2", 1)])     # not model 1, not both

    def test_a_failing_question_does_not_switch_model(self):
        from infinsight.Embedding import EmbeddingError
        from infinsight.Rag import search_chunks
        session = self._session({"embedding_model": "models/gemini-embedding-001"})
        client, calls = self._client(fail=lambda model, n: True)
        with patch("google.genai.Client", return_value=client), self.assertRaises(EmbeddingError) as error:
            search_chunks(session, "question?", "k")
        self.assertEqual([m for m, _ in calls], ["models/gemini-embedding-001"])
        self.assertIn("try again in a minute", str(error.exception))

    def test_an_older_file_finds_its_model_once(self):
        from infinsight.Rag import search_chunks
        session = self._session()                                         # embedded before the model was recorded
        client, calls = self._client()
        index = MagicMock()
        # the vectors were made with model 2: its question vector matches well, model 1's only by chance
        index.query.side_effect = lambda vector, **kw: {"matches": [{"score": 0.81 if vector[0] == 2 else 0.12,
                                                                     "metadata": {"text": "t"}}]}
        with patch("google.genai.Client", return_value=client), \
             patch("infinsight.Embedding._get_pinecone_index", return_value=index):
            hits = search_chunks(session, "question?", "k")
            self.assertEqual(hits[0]["score"], 0.81)
            session.uploaded_file.refresh_from_db()
            self.assertEqual(session.uploaded_file.metadata["embedding_model"], "models/gemini-embedding-2")
            calls.clear()
            search_chunks(session, "again?", "k")
        self.assertEqual(calls, [("models/gemini-embedding-2", 1)])


class GeminiFallbackTests(SimpleTestCase):
    """A busy model is skipped quickly; when none answers the user gets a short message, not technical details."""

    def test_busy_model_is_skipped_and_none_answering_is_short(self):
        from infinsight import Llm
        client = MagicMock()
        client.models.generate_content.side_effect = [Exception("503 UNAVAILABLE"), MagicMock(text=" ok ")]
        with patch("google.genai.Client", return_value=client) as make, \
             patch("infinsight.Llm._models_for", return_value=["models/a", "models/b"]):
            self.assertEqual(Llm._generate("k", "p", {}, "t"), ("ok", "models/b"))
            self.assertEqual(make.call_args.kwargs["http_options"], {"timeout": Llm._TRY_FOR * 1000})
            client.models.generate_content.side_effect = Exception("504 DEADLINE_EXCEEDED secret-detail")
            reply = Llm.generate_final_interpretation("q", "total = 42", "k")
        self.assertIn("total = 42", reply)
        self.assertNotIn("secret-detail", reply)


class PineconeDownTests(TestCase):
    """When Pinecone cannot be reached: fail at once on the next question, and still answer CSV and Excel from the data."""

    def setUp(self):
        import infinsight.Embedding as E
        E._pinecone_index, E._failed_at = None, 0.0
        self.addCleanup(setattr, E, "_failed_at", 0.0)

    def test_a_failed_connection_is_not_retried_for_a_minute(self):
        import infinsight.Embedding as E
        with patch("pinecone.Pinecone") as pc:
            pc.return_value.Index.side_effect = Exception("too many 500 error responses")
            for _ in range(3):
                with self.assertRaises(E.PineconeDown):
                    E.query_chunks([0.1], "ns")
        self.assertEqual(pc.return_value.Index.call_count, 1)

    def test_the_host_setting_skips_the_lookup(self):
        import infinsight.Embedding as E
        with self.settings(PINECONE_INDEX_HOST="https://idx.example"), patch("pinecone.Pinecone") as pc:
            E._get_pinecone_index()
        pc.return_value.Index.assert_called_once_with(host="https://idx.example")
        E._pinecone_index = None

    def _ask(self, name, data, error=None):
        from backend.models import User
        from infinsight.models import ProjectSession, UploadedFile
        from infinsight.stored_files import pack
        from infinsight.Embedding import PineconeDown
        from infinsight.Rag import query_session
        error = error or PineconeDown("500")
        user = User.objects.create(name="p", email=f"p{name}@example.com", password_hash="x")
        packed = pack(data)
        upload = UploadedFile.objects.create(user=user, original_filename=name, file_type=name.rsplit(".")[-1],
                                             file_size=len(data), data=packed, stored=len(packed),
                                             metadata={"embedding_model": "models/gemini-embedding-001"})
        session = ProjectSession.objects.create(user=user, uploaded_file=upload, session_name="s", status="ready")
        with patch("infinsight.Rag.search_chunks", side_effect=error), \
             patch("infinsight.Rag.generate_analyst_response", return_value=("The total is 3.", "m")) as llm:
            final = [e for e in query_session(session, "total?", "k") if e["type"] == "final"][0]
        return final, llm

    def test_a_slow_embedding_still_answers_a_csv(self):
        from infinsight.Embedding import EmbeddingError
        final, llm = self._ask("b.csv", b"x\n1\n2\n", EmbeddingError("Gemini is slow right now."))
        self.assertEqual(final["reply"], "The total is 3.")
        final, llm = self._ask("b.pdf", b"%PDF", EmbeddingError("Gemini is slow right now."))
        self.assertIn("Gemini is slow", final["reply"])

    def test_csv_is_answered_without_pinecone_and_pdf_gets_a_clear_message(self):
        final, llm = self._ask("a.csv", b"x\n1\n2\n")
        self.assertEqual(final["reply"], "The total is 3.")
        self.assertEqual(llm.call_args.kwargs["context_chunks"], [])
        final, llm = self._ask("a.pdf", b"%PDF")
        self.assertIn("not reachable", final["reply"])
        llm.assert_not_called()


class InfinsightSkillTests(TestCase):
    """Skills used with / in a question: only those that fit the file, and their instructions reach both AI calls."""

    def test_every_skill_file_reads_and_fits_its_files(self):
        from infinsight import skills
        names = {s["name"]: s["files"] for s in skills.listing()}
        self.assertGreaterEqual(len(names), 10)
        self.assertIn("trend", skills.for_file("csv"))
        self.assertNotIn("trend", skills.for_file("pdf"))        # a PDF has no columns
        self.assertIn("key-points", skills.for_file("pdf"))
        self.assertIn("report", skills.for_file("excel"))       # 'any'
        self.assertEqual(skills.split("/trend of sales by month", skills.for_file("csv")), (["trend"], "of sales by month"))
        self.assertEqual(skills.split("/trend of the text", skills.for_file("pdf"))[0], [])
        self.assertIn("<skill name=\"trend\">", skills.instructions(["trend"], skills.for_file("csv")))

    def test_chart_and_diagram_are_offered_for_every_file(self):
        from infinsight import skills
        for kind in ("csv", "excel", "pdf"):
            offered = skills.for_file(kind)
            self.assertEqual(skills.split("/chart sales by region", offered), (["chart"], "sales by region"))
            self.assertIn("```json chart", skills.instructions(["chart"], offered))
            self.assertIn("```mermaid", skills.instructions(["diagram"], offered))

    def test_the_chat_passes_the_skill_and_the_question_without_it(self):
        from backend.models import User
        from infinsight.models import ProjectSession, UploadedFile
        user = User.objects.create(name="s", email="s@example.com", password_hash="x")
        upload = UploadedFile.objects.create(user=user, original_filename="a.csv", file_type="csv", file_size=1)
        session = ProjectSession.objects.create(user=user, uploaded_file=upload, session_name="a", status="ready")
        s = self.client.session
        s["user_id"] = str(user.user_id)
        s.save()
        seen = {}

        def fake_query(session, question, key, history, skills=""):
            seen.update(question=question, skills=skills)
            yield {"type": "final", "reply": "ok", "model": "m", "sources": []}
        with patch("infinsight.views._resolve_key", return_value=("k", "own")), \
             patch("infinsight.views.query_session", side_effect=fake_query):
            response = self.client.post("/infinsight/chat/", json.dumps(
                {"session_id": str(session.session_id), "message": "/top /trend sales by category"}), content_type="application/json")
            body = b"".join(response.streaming_content).decode()
        self.assertEqual(seen["question"], "sales by category")
        self.assertIn('<skill name="top">', seen["skills"])
        self.assertIn('<skill name="trend">', seen["skills"])
        self.assertIn('"skills": ["top", "trend"]', body)
        self.assertEqual(json.loads(self.client.get("/infinsight/skills/").content)["status"], "success")

    def test_the_prompts_carry_the_skill(self):
        from infinsight import Llm
        prompt = Llm._build_prompt("q", [], [], "schema", skills="### SKILLS THE USER CHOSE\nX")
        self.assertLess(prompt.index("SKILLS THE USER CHOSE"), prompt.index("USER QUESTION"))
        with patch("infinsight.Llm._generate", return_value=("done", "m")) as gen:
            Llm.generate_final_interpretation("q", "42", "k", skills="### SKILLS THE USER CHOSE\nX")
        self.assertIn("SKILLS THE USER CHOSE", gen.call_args.args[1])


class AnalysisStepTests(TestCase):
    """Failing analysis code gets one fix; an empty result is not read as an empty file."""

    def _session(self):
        from backend.models import User
        from infinsight.models import ProjectSession, UploadedFile
        from infinsight.stored_files import pack
        user = User.objects.create(name="a", email="a@example.com", password_hash="x")
        data = b"x,y\n1,2\n3,4\n"
        upload = UploadedFile.objects.create(user=user, original_filename="a.csv", file_type="csv", file_size=len(data),
                                             data=pack(data), stored=1)
        return ProjectSession.objects.create(user=user, uploaded_file=upload, session_name="a", status="ready")

    def _run(self, replies):
        from infinsight.Rag import query_session
        seen = []
        with patch("infinsight.Rag.search_chunks", return_value=[]), \
             patch("infinsight.Rag.generate_analyst_response", side_effect=[(r, "m") for r in replies]), \
             patch("infinsight.Rag.generate_final_interpretation", side_effect=lambda **kw: seen.append(kw) or "done"):
            final = [e for e in query_session(self._session(), "q", "k") if e["type"] == "final"][0]
        return final, seen

    def test_failing_code_is_fixed_once(self):
        final, seen = self._run(["```python_pandas\nresult = df['nope'].sum()\n```",
                                 "```python_pandas\nresult = df['x'].sum()\n```"])
        self.assertEqual(final["reply"], "done")
        self.assertIn("4", seen[0]["code_execution_result"])

    def test_an_empty_result_is_not_an_empty_file(self):
        final, seen = self._run(["```python_pandas\nresult = df[df['x'] > 100]\n```"])
        self.assertIn("all 2 rows", seen[0]["code_execution_result"])
        self.assertIn("not empty", seen[0]["code_execution_result"])


class SessionPageUrlTests(SimpleTestCase):
    """Each Infinsight session has its own address on the same page."""

    def test_session_address_serves_infinsight_page(self):
        res = self.client.get('/infinsight/c/3f2b8c1e-4d5a-4b6c-9e7f-0a1b2c3d4e5f/')
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, 'infinsight.html')

    def test_bad_session_address_is_not_found(self):
        res = self.client.get('/infinsight/c/nope/')
        self.assertEqual(res.status_code, 404)


class AddedSkillTests(TestCase):
    """Infinsight > Settings > Skills: own files, and skills copied from the Heros chat."""

    SKILL = "---\nname: kpi\ndescription: Key numbers\n---\nShow three KPIs."

    def setUp(self):
        from django.core.cache import cache
        from backend.models import User
        cache.clear()
        self.user = User.objects.create(name="s", email="s@example.com", password_hash="x")
        s = self.client.session
        s["user_id"] = str(self.user.user_id)
        s.save()

    def post(self, url, body=None):
        return self.client.post(url, json.dumps(body or {}), content_type="application/json")

    def names(self):
        return {s["name"]: s["source"] for s in self.client.get("/infinsight/skills/").json()["skills"]}

    def test_upload_use_and_delete_an_own_skill(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from infinsight import skills
        res = self.client.post("/infinsight/skills/upload/", {"file": SimpleUploadedFile("SKILL.md", self.SKILL.encode())})
        self.assertEqual(res.json()["name"], "kpi")
        self.assertEqual(self.names()["kpi"], "own")
        available = skills.for_file("pdf", self.user)
        self.assertEqual(skills.split("/kpi for May", available), (["kpi"], "for May"))
        self.assertIn("Show three KPIs.", skills.instructions(["kpi"], available))
        self.assertNotIn("kpi", skills.for_file("pdf"))             # nobody else has it
        self.assertEqual(self.post("/infinsight/skills/kpi/delete/").status_code, 200)
        self.assertNotIn("kpi", self.names())
        self.assertEqual(self.post("/infinsight/skills/trend/delete/").status_code, 404)    # built in

    def test_import_from_the_chat(self):
        from backend.models import UserSkill
        UserSkill.objects.create(user=self.user, name="my-style", description="d", instructions="Be brief.")
        offered = {s["name"]: s for s in self.client.get("/infinsight/skills/chat/").json()["skills"]}
        self.assertTrue(offered["my-style"]["own"])
        self.assertIn("explain", offered)
        for makes_files_or_searches in ("docx", "xlsx", "deep-research"):
            self.assertNotIn(makes_files_or_searches, offered)
        res = self.post("/infinsight/skills/import/", {"names": ["explain", "my-style", "docx"]})
        self.assertEqual(res.json()["added"], ["explain", "my-style"])
        self.assertEqual(self.names()["explain"], "chat")
        offered = {s["name"]: s["added"] for s in self.client.get("/infinsight/skills/chat/").json()["skills"]}
        self.assertTrue(offered["explain"])
        self.assertFalse(offered["email"])
        for bad in ({}, {"names": "explain"}, {"names": ["nope"]}):
            self.assertGreaterEqual(self.post("/infinsight/skills/import/", bad).status_code, 400)

    def test_bad_file_and_guests(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        res = self.client.post("/infinsight/skills/upload/", {"file": SimpleUploadedFile("a.md", b"hello")})
        self.assertEqual(res.status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.get("/infinsight/skills/").json()["status"], "success")
        self.assertEqual(self.client.get("/infinsight/skills/chat/").status_code, 401)
        self.assertEqual(self.post("/infinsight/skills/import/", {"names": ["explain"]}).status_code, 401)

    def test_personalization_reaches_infinsight(self):
        from backend.models import Setting
        from django.core.cache import cache
        from infinsight.views import _about_user
        self.assertEqual(_about_user(None), "")
        self.assertEqual(_about_user(self.user), "")
        setting = Setting.objects.create(user=self.user, user_role="Shop owner", user_instruction="Answer in Tamil")
        cache.clear()
        self.assertIn("Shop owner", _about_user(self.user))
        self.assertIn("Answer in Tamil", _about_user(self.user))
        setting.enable_custom_instructions = False
        setting.save()
        cache.clear()
        self.assertNotIn("Tamil", _about_user(self.user))

    def test_page_has_the_settings(self):
        page = self.client.get("/infinsight/").content.decode()
        for part in ("insSettings", "insSkillFile", "heros/css/settings.css", "infinsight-settings.js"):
            self.assertIn(part, page)
