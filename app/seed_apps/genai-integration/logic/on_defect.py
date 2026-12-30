"""GenAI integration handler stub. Actual logic is in
app/services/app_builtins.py::genai_send_defect."""


def handle(event: str, payload: dict) -> None:
    print(f"[genai-integration] {event}: {payload.get('title')}")
