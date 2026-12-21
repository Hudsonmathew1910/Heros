import os
import re
import time
import traceback

from backend import media_router, trace


class FileHandler:
    """Turns files into text (a picture into a description of it) and lets the AI answer about them."""

    TYPES = {".pdf": "pdf", ".doc": "docx", ".docx": "docx", ".txt": "txt",
             ".jpg": "picture", ".jpeg": "picture", ".png": "picture", ".webp": "picture", ".gif": "picture",
             ".mp4": "recording", ".mov": "recording", ".mp3": "recording", ".wav": "recording", ".m4a": "recording",
             ".flac": "recording", ".ogg": "recording"}

    def __init__(self, ai_model=None):
        """Initialize with an optional Baymax AI model instance."""
        self.ai_model = ai_model

    def process_multiple_files(self, files_info: list[tuple[str, str]], user_query: str) -> str:
        """Process multiple files in a single LLM request. files_info is a list of (file_path, file_name)."""
        combined_text = []
        readable = 0
        only_pictures = True
        trace.step("READING FILES", Files=len(files_info))
        try:
            for file_path, file_name in files_info:
                if not os.path.exists(file_path):
                    combined_text.append(f"Error: File {file_name} does not exist.")
                    continue

                file_type = self._get_file_type(file_path)
                if not file_type:
                    combined_text.append(f"Error: Unsupported file format for {file_name}.")
                    continue

                started = time.monotonic()
                try:
                    raw_text = self._extract_text(file_path, file_type)
                except media_router.MediaError as e:
                    combined_text.append(f"**{file_name}**: {e}")
                    continue
                trace.line(f"{file_type.upper()} | {trace.private(file_name)} | {len(raw_text or ''):,} characters read | "
                           f"{time.monotonic() - started:.2f}s")
                if not raw_text or not raw_text.strip():
                    combined_text.append(f"Error: Could not extract readable text from {file_name}.")
                    continue

                cleaned_text = self._clean_text(raw_text)
                readable += 1
                if file_type in ("picture", "recording"):
                    cleaned_text = (f"(A {file_type}. This is what is in it. Talk about the {file_type} itself, not about a description "
                                    f"or a document.)\n{cleaned_text}")
                else:
                    only_pictures = False
                combined_text.append(f"--- DOCUMENT: {file_name} ---\n{cleaned_text}\n--- END OF {file_name} ---")

            if not readable:
                # Nothing to analyse: tell the user instead of asking the model about an error text.
                return "\n\n".join(combined_text) or "Error: Could not extract text from any of the provided files."

            final_text = "\n\n".join(combined_text)

            from backend.Nlp import preprocess
            nlp_result = preprocess(user_query, source="file_handle")
            intent = nlp_result.get("intent", "file_analysis")

            return self._route_to_model(final_text, user_query, intent, only_pictures)

        except Exception as e:
            traceback.print_exc()
            return f"Error during multi-file processing: {str(e)}"

    def process_file(self, file_path: str, user_query: str) -> str:
        """Main pipeline: detect type → extract → clean → NLP → model."""
        try:
            if not os.path.exists(file_path):
                return "Error: File does not exist."

            file_type = self._get_file_type(file_path)
            if not file_type:
                return "Error: Unsupported file format. Only PDF, DOCX, DOC, and TXT are supported."

            raw_text = self._extract_text(file_path, file_type)
            if not raw_text or not raw_text.strip():
                return "Error: Could not extract readable text from the file."

            cleaned_text = self._clean_text(raw_text)

            from backend.Nlp import preprocess
            nlp_result = preprocess(user_query, source="file_handle")
            intent = nlp_result.get("intent", "file_analysis")

            return self._route_to_model(cleaned_text, user_query, intent)

        except Exception as e:
            traceback.print_exc()
            return f"Error during file processing: {str(e)}"

    def _get_file_type(self, file_path: str) -> str:
        """Detect file type based on extension; returns None for unsupported types."""
        ext = os.path.splitext(file_path)[1].lower()
        return self.TYPES.get(ext)

    def _extract_text(self, file_path: str, file_type: str) -> str:
        """Route to the appropriate extractor based on file type."""
        if file_type == "pdf":
            return self._read_pdf(file_path)
        elif file_type == "docx":
            return self._read_docx(file_path)
        elif file_type == "txt":
            return self._read_txt(file_path)
        elif file_type in ("picture", "recording"):
            return self._read_picture(file_path)
        return ""

    def _read_picture(self, file_path: str) -> str:
        """What a picture shows, or what happens in a video or sound. Raises MediaError with a message for the user."""
        with open(file_path, "rb") as f:
            data = f.read()
        gemini_keys, tools = getattr(self.ai_model, "gemini_keys", ()), getattr(self.ai_model, "tools", None)
        return tools.look_at(data, gemini_keys) if tools else media_router.see(data, gemini_keys=gemini_keys)

    def _read_pdf(self, file_path: str) -> str:
        """Extract text from a PDF using pdfplumber."""
        text_content = []
        try:
            import pdfplumber
            with pdfplumber.open(file_path) as pdf:
                for page in pdf.pages:
                    extracted = page.extract_text()
                    if extracted:
                        text_content.append(extracted)
        except ImportError:
            return "Error: pdfplumber is not installed. Please install it via pip."
        except Exception as e:
            print(f"Error reading PDF: {e}")
        return "\n".join(text_content)

    def _read_docx(self, file_path: str) -> str:
        """Extract text from a DOCX/DOC file using python-docx."""
        text_content = []
        try:
            import docx
            from backend.file_safety import zip_problem
            with open(file_path, "rb") as f:
                if zip_problem(f.read()):
                    return ""
            doc = docx.Document(file_path)
            for block in doc.iter_inner_content():      # paragraphs and tables, in page order
                if hasattr(block, "rows"):
                    for row in block.rows:
                        text_content.append(" | ".join(cell.text.strip() for cell in row.cells))
                else:
                    text_content.append(block.text)
        except ImportError:
            return "Error: python-docx is not installed. Please install it via pip."
        except Exception as e:
            print(f"Error reading DOC/DOCX: {e}")
        return "\n".join(text_content)

    def _read_txt(self, file_path: str) -> str:
        """Read a plain text file with UTF-8 and ISO-8859-1 fallback."""
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                return f.read()
        except UnicodeDecodeError:
            try:
                with open(file_path, "r", encoding="iso-8859-1") as f:
                    return f.read()
            except Exception as e:
                print(f"Error reading TXT: {e}")
        except Exception as e:
            print(f"Error reading TXT: {e}")
        return ""

    def _clean_text(self, text: str) -> str:
        """Remove excess whitespace, noise characters, and consecutive blank lines."""
        if not text:
            return ""
        # Only invisible control characters are noise. Symbols ($ < > & ₹ `), other scripts and
        # indentation are content.
        cleaned = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', text.replace('\r\n', '\n'))
        cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
        return cleaned.strip('\n').rstrip()

    def _route_to_model(self, file_content: str, user_query: str, intent: str, only_pictures: bool = False) -> str:
        """Format the extracted content and send it to the AI model for analysis."""
        if not self.ai_model:
            return "Error: No AI model provided to process the extracted text."

        combined_prompt = (
            f"Here is the content of the uploaded document(s):\n\n"
            f"--- DOCUMENT START ---\n"
            f"{file_content}\n"
            f"--- DOCUMENT END ---\n\n"
            f"User request: {user_query}\n\n"
            f"IMPORTANT:\n"
            f"- Give clear and useful answer\n"
            f"- Focus on user question\n"
            f"- Keep response structured\n"
            f"- Avoid unnecessary long explanation\n"
        )
        if not only_pictures:           # a question about a photo wants an answer, not a report
            combined_prompt += (
                "- Do NOT stop early\n"
                "- Cover ALL sections of the document(s)\n"
                "- Continue until full analysis is done\n"
            )

        if hasattr(self.ai_model, "handle_text"):
            return self.ai_model._with_fallback(
                self.ai_model.models["file_analysis"],
                combined_prompt,
                max_tokens=self.ai_model._TOKEN_BUDGETS["file_analysis"],
                task="file_analysis",
            )

        return "Error: The configured AI model lacks a text handling method."