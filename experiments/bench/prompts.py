"""Task prompts, fixed for all experiments (changing them changes the results: keep them versioned)."""
from __future__ import annotations

PROMPTS_VERSION = "1"


def math(question: str) -> str:
    return ("Solve this problem. Show brief working, then give the final answer on its own last line as "
            f"'Answer: <number>'.\n\nProblem: {question}")


def code(prompt: str, first_test: str) -> str:
    return (f"{prompt}\nYour code should pass this test:\n{first_test}\n\n"
            "Reply with only the Python code, in one ```python block.")


def short_answer(question: str, context: str | None = None) -> str:
    ctx = f"Context:\n{context}\n\n" if context else ""
    return f"{ctx}Answer with a short phrase only (a few words, no explanation).\nQuestion: {question}"


RAG_SYSTEM = "You answer questions using the passages provided when they are relevant."
