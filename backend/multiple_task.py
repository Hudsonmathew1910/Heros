from backend.search_router import get_search_queries


class MultipleTask:
    """
    Handles multiple task modes when selected manually by the user.
    Combinations:
    - search + code
    - search + file
    - code + file
    - search + code + file
    """
    def __init__(self, baymax):
        self.baymax = baymax

    _CODE_NOTE = "Important: act as a coding assistant while handling these files."
    _VOICE_NOTE = ("Important: Keep your response extremely brief, casual, and natural (max 2-3 short sentences, under "
                   "60 words total) since this is a voice chat. Do not output lists or bullets.")

    def _answer(self, message, ask, note="", search_on=False) -> str:
        """`ask(prompt)` is an AI call that also reads the files. It can ask for skills and lookups like any message."""
        tools = self.baymax.tools
        response = ""
        if tools.forced:
            # The user typed @name: a small question is enough for what to look up, the answer comes after it
            response = self.baymax.quick_ask(
                f"{tools.with_router(message)}\n\n(Files are attached that you cannot see here. If you cannot tell what to look "
                "up without reading them, output only NEED_FILES.)", history=True)
        if not get_search_queries(response):
            response = ask(f"{tools.with_router(message, search_on)}\n\n{note}".strip())
        query = None if self.baymax.failed else tools.query(response, message)
        return tools.answer(query, message, ask, note) if query else response

    def handle_search_code(self, message: str) -> str:
        """search and send result to LLM with code task"""
        # We rely on handle_coding's built-in query router
        return self.baymax.handle_coding(message)

    def handle_file(self, message: str, files_data: list, note: str = "", search_on: bool = False) -> str:
        return self._answer(message, lambda prompt: self.baymax.handle_file(prompt, files_data), note, search_on)

    def handle_search_file(self, message: str, files_data: list) -> str:
        return self.handle_file(message, files_data, search_on=True)

    def handle_code_file(self, message: str, files_data: list) -> str:
        return self.handle_file(message, files_data, self._CODE_NOTE)

    def handle_search_code_file(self, message: str, files_data: list) -> str:
        return self.handle_file(message, files_data, self._CODE_NOTE, search_on=True)

    def handle_voice_file(self, message: str, files_data: list) -> str:
        """file preprocessing and send result to LLM with new prompt for voice chat."""
        prompt = (
            f"User message: {message}\n\n"
            f"Important: The user has just attached a file to this message. The file content is attached natively. "
            f"Act as a helpful conversational assistant discussing this file. "
            f"Keep your response concise and conversational since this is a voice chat."
        )
        
        primary = self.baymax.models["voice_chat"]
        max_tok = self.baymax._TOKEN_BUDGETS.get("voice", 256)
        
        return self.baymax._with_fallback(
            primary_model=primary,
            text=prompt,
            max_tokens=max_tok,
            task="voice",
            current_files=files_data
        )

    def handle_voice_search(self, message: str) -> str:
        """search and send result to LLM with voice chat response constraints"""
        return self.baymax.handle_voice_chat(message, search_on=True)

    def handle_voice_search_file(self, message: str, files_data: list) -> str:
        """Files and lookups, answered in a few spoken words."""
        return self._answer(message, lambda prompt: self.baymax._with_fallback(
            primary_model=self.baymax.models["voice_chat"], text=prompt,
            max_tokens=self.baymax._TOKEN_BUDGETS.get("voice", 256), task="voice", current_files=files_data,
        ), self._VOICE_NOTE, search_on=True)
