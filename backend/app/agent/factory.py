"""Provider-Agnostic LLM Factory with Streaming & Native Tool-Call Planning.

Seamlessly instantiates and manages free-tier and BYOK models:
- Google Gemini Flash (Default Cloud - Free via AI Studio or User BYOK)
- Groq Cloud (High Speed Cloud - Free Developer Tier or User BYOK)
- Local Ollama (100% Offline & Private)
- Deterministic Mock Provider (Unit Testing, CI/CD & Offline Fallback)
"""

import json
import httpx
from typing import Dict, Any, List, Optional, AsyncGenerator
from ..config import settings

AMRA_TOOLS_DECLARATIONS = [
    {
        "name": "search_literature",
        "description": "Search arXiv and OpenAlex for peer-reviewed papers, citations, and open-access PDFs.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    },
    {
        "name": "search_datasets",
        "description": "Search Kaggle and Hugging Face Hub for tabular ML benchmark datasets.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    },
    {
        "name": "propose_data_pipeline",
        "description": "Propose HITL authorization to download, clean, and train a baseline ML model on a dataset.",
        "parameters": {"type": "object", "properties": {"dataset_id": {"type": "string"}}, "required": ["dataset_id"]},
    },
    {
        "name": "extract_paper_insights",
        "description": "Extract specific methodology, loss functions, or benchmark metrics from an academic PDF URL.",
        "parameters": {"type": "object", "properties": {"pdf_url": {"type": "string"}, "focus_query": {"type": "string"}}, "required": ["pdf_url"]},
    },
]


class BaseLLMAdapter:
    """Base interface for model providers supporting full responses and token streaming."""

    def __init__(self, model_name: str):
        self.model_name = model_name

    async def generate_response(
        self,
        messages: List[Dict[str, str]],
        tools_manifest: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        raise NotImplementedError

    async def generate_stream(
        self,
        messages: List[Dict[str, str]],
        tools_manifest: Optional[List[Dict[str, Any]]] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Default streaming fallback: yields single text delta + audit summary."""
        res = await self.generate_response(messages=messages, tools_manifest=tools_manifest)
        text = res.get("text", "")
        if text:
            # Yield progressive word chunks for responsive streaming UI
            words = text.split(" ")
            step = max(1, len(words) // 6)
            for idx in range(0, len(words), step):
                chunk = " ".join(words[idx: idx + step]) + (" " if idx + step < len(words) else "")
                yield {"type": "delta", "content": chunk}
        yield {
            "type": "meta",
            "provider": res.get("provider", "unknown"),
            "model": res.get("model", self.model_name),
            "prompt_tokens": res.get("prompt_tokens", 0),
            "completion_tokens": res.get("completion_tokens", 0),
            "cost_usd": res.get("cost_usd", 0.00),
            "text": text,
        }


class GeminiAdapter(BaseLLMAdapter):
    """Google Gemini Flash adapter with real SSE streaming and system instructions."""

    def __init__(self, api_key: str, model_name: str = "gemini-2.5-flash"):
        super().__init__(model_name)
        self.api_key = api_key

    def _build_payload(self, messages: List[Dict[str, str]]) -> tuple[Dict[str, Any], str]:
        system_parts = [m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
        contents = []
        for m in messages:
            if m.get("role") == "system":
                continue
            role = "model" if m.get("role") == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": m.get("content", "")}]})
        if not contents:
            contents = [{"role": "user", "parts": [{"text": ""}]}]

        payload: Dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 1024},
        }
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        last_user = messages[-1]["content"] if messages else ""
        return payload, last_user

    async def generate_response(
        self,
        messages: List[Dict[str, str]],
        tools_manifest: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        payload, last_user_msg = self._build_payload(messages)
        models_to_try = [m for m in [self.model_name, "gemini-2.5-flash", "gemini-2.5-flash-lite"] if m and "3.8" not in m and "3.5" not in m]
        if not models_to_try:
            models_to_try = ["gemini-2.5-flash", "gemini-2.5-flash-lite"]
        headers = {"Content-Type": "application/json", "x-goog-api-key": self.api_key}
        last_error = None

        async with httpx.AsyncClient(timeout=30.0) as client:
            for model in models_to_try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                try:
                    resp = await client.post(url, json=payload, headers=headers)
                    if resp.status_code == 200:
                        data = resp.json()
                        candidates = data.get("candidates", [])
                        text = "".join(p.get("text", "") for p in candidates[0].get("content", {}).get("parts", [])) if candidates else ""
                        usage = data.get("usageMetadata", {})
                        return {
                            "text": text,
                            "provider": "gemini",
                            "model": model,
                            "prompt_tokens": usage.get("promptTokenCount", len(last_user_msg) // 4),
                            "completion_tokens": usage.get("candidatesTokenCount", len(text) // 4),
                            "cost_usd": 0.00,
                        }
                    last_error = f"Gemini API ({model}) returned {resp.status_code}: {resp.text[:200]}"
                except Exception as exc:
                    last_error = f"Connection error for {model}: {str(exc)}"
        raise RuntimeError(last_error or "All Gemini model endpoints failed.")

    async def generate_stream(
        self,
        messages: List[Dict[str, str]],
        tools_manifest: Optional[List[Dict[str, Any]]] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Streams real-time SSE chunks from Gemini streamGenerateContent."""
        payload, last_user_msg = self._build_payload(messages)
        headers = {"Content-Type": "application/json", "x-goog-api-key": self.api_key}
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_name}:streamGenerateContent?alt=sse"

        try:
            full_text = []
            prompt_tokens = len(last_user_msg) // 4
            completion_tokens = 0
            async with httpx.AsyncClient(timeout=35.0) as client:
                async with client.stream("POST", url, json=payload, headers=headers) as resp:
                    if resp.status_code != 200:
                        raise RuntimeError(f"Gemini stream returned HTTP {resp.status_code}")
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if not raw:
                            continue
                        chunk_json = json.loads(raw)
                        candidates = chunk_json.get("candidates", [])
                        if candidates:
                            parts = candidates[0].get("content", {}).get("parts", [])
                            delta = "".join(p.get("text", "") for p in parts)
                            if delta:
                                full_text.append(delta)
                                yield {"type": "delta", "content": delta}
                        usage = chunk_json.get("usageMetadata", {})
                        if usage:
                            prompt_tokens = usage.get("promptTokenCount", prompt_tokens)
                            completion_tokens = usage.get("candidatesTokenCount", completion_tokens)

            joined = "".join(full_text)
            if completion_tokens == 0:
                completion_tokens = len(joined) // 4
            yield {
                "type": "meta",
                "provider": "gemini",
                "model": self.model_name,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "cost_usd": 0.00,
                "text": joined,
            }
        except Exception:
            # Fallback to standard generate_response chunking
            async for ev in super().generate_stream(messages, tools_manifest):
                yield ev


class GroqAdapter(BaseLLMAdapter):
    """Groq Cloud adapter utilizing OpenAI-compatible high-speed streaming API."""

    def __init__(self, api_key: str, model_name: str = "llama-3.3-70b-versatile"):
        super().__init__(model_name)
        self.api_key = api_key
        self.base_url = "https://api.groq.com/openai/v1/chat/completions"

    async def generate_response(
        self,
        messages: List[Dict[str, str]],
        tools_manifest: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        models_to_try = [self.model_name] + [
            m for m in ["llama-3.3-70b-versatile", "openai/gpt-oss-120b", "openai/gpt-oss-20b"]
            if m != self.model_name
        ]

        last_error = None
        async with httpx.AsyncClient(timeout=20.0) as client:
            for model in models_to_try:
                payload = {"model": model, "messages": messages, "temperature": 0.2}
                try:
                    resp = await client.post(self.base_url, headers=headers, json=payload)
                    if resp.status_code == 200:
                        data = resp.json()
                        text = data["choices"][0]["message"]["content"]
                        usage = data.get("usage", {})
                        return {
                            "text": text,
                            "provider": "groq",
                            "model": model,
                            "prompt_tokens": usage.get("prompt_tokens", 0),
                            "completion_tokens": usage.get("completion_tokens", 0),
                            "cost_usd": 0.00,
                        }
                    last_error = f"Groq API error ({resp.status_code}): {resp.text[:200]}"
                except Exception as exc:
                    last_error = f"Connection error for Groq model {model}: {str(exc)}"
        raise RuntimeError(last_error or "All Groq model endpoints failed.")

    async def generate_stream(
        self,
        messages: List[Dict[str, str]],
        tools_manifest: Optional[List[Dict[str, Any]]] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Streams real-time SSE chunks from Groq chat completions."""
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        payload = {"model": self.model_name, "messages": messages, "temperature": 0.2, "stream": True}
        try:
            full_text = []
            async with httpx.AsyncClient(timeout=25.0) as client:
                async with client.stream("POST", self.base_url, headers=headers, json=payload) as resp:
                    if resp.status_code != 200:
                        raise RuntimeError(f"Groq stream returned {resp.status_code}")
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            break
                        chunk = json.loads(raw)
                        delta = chunk.get("choices", [{}])[0].get("delta", {}).get("content", "")
                        if delta:
                            full_text.append(delta)
                            yield {"type": "delta", "content": delta}
            joined = "".join(full_text)
            yield {
                "type": "meta",
                "provider": "groq",
                "model": self.model_name,
                "prompt_tokens": sum(len(m.get("content", "")) for m in messages) // 4,
                "completion_tokens": len(joined) // 4,
                "cost_usd": 0.00,
                "text": joined,
            }
        except Exception:
            async for ev in super().generate_stream(messages, tools_manifest):
                yield ev


class OllamaAdapter(BaseLLMAdapter):
    """Local Ollama adapter for 100% offline, air-gapped execution."""

    def __init__(self, base_url: str = "http://localhost:11434", model_name: str = "qwen2.5:14b"):
        super().__init__(model_name)
        self.base_url = f"{base_url.rstrip('/')}/api/chat"

    async def generate_response(
        self,
        messages: List[Dict[str, str]],
        tools_manifest: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        payload = {"model": self.model_name, "messages": messages, "stream": False}
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(self.base_url, json=payload)
            if resp.status_code != 200:
                raise RuntimeError(f"Ollama server error {resp.status_code}: {resp.text[:200]}")
            data = resp.json()
            return {
                "text": data.get("message", {}).get("content", ""),
                "provider": "ollama",
                "model": self.model_name,
                "prompt_tokens": data.get("prompt_eval_count", 0),
                "completion_tokens": data.get("eval_count", 0),
                "cost_usd": 0.00,
            }


class MockLLMAdapter(BaseLLMAdapter):
    """Deterministic Mock Adapter for unit testing, CI/CD, and offline verification."""

    def __init__(self, model_name: str = "mock-reasoning-v1"):
        super().__init__(model_name)

    async def generate_response(
        self,
        messages: List[Dict[str, str]],
        tools_manifest: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        query = messages[-1]["content"].lower() if messages else ""
        if "paper" in query or "arxiv" in query or "research" in query:
            text = "I recommend investigating state-of-the-art literature on this topic. Let me search arXiv and OpenAlex for verified peer-reviewed works."
        elif "dataset" in query or "kaggle" in query:
            text = "I have identified matching high-usability datasets across Kaggle and Hugging Face for benchmark evaluation."
        elif "clean" in query or "pipeline" in query:
            text = "The data cleaning pipeline is ready to normalize headers, impute null values, and run leak-free LightGBM baseline modeling. Please confirm execution."
        else:
            text = f"Analyzing your research query: '{messages[-1]['content'] if messages else ''}'. Sourcing literature and datasets now."

        return {
            "text": text,
            "provider": "mock",
            "model": self.model_name,
            "prompt_tokens": len(query) // 4,
            "completion_tokens": len(text) // 4,
            "cost_usd": 0.00,
        }


def get_model_adapter(
    provider_override: Optional[str] = None,
    api_key_override: Optional[str] = None,
) -> BaseLLMAdapter:
    """Factory function returning the configured LLM adapter (supporting user BYOK keys)."""
    provider = (provider_override or settings.MODEL_PROVIDER).lower()

    if provider == "gemini":
        key = api_key_override or settings.GEMINI_API_KEY
        if not key:
            return MockLLMAdapter(model_name="mock-gemini-fallback")
        return GeminiAdapter(api_key=key, model_name=settings.GEMINI_MODEL)

    elif provider == "groq":
        key = api_key_override or settings.GROQ_API_KEY
        if not key:
            return MockLLMAdapter(model_name="mock-groq-fallback")
        return GroqAdapter(api_key=key, model_name=settings.GROQ_MODEL)

    elif provider == "ollama":
        return OllamaAdapter(base_url=settings.OLLAMA_BASE_URL, model_name=settings.OLLAMA_MODEL)

    elif provider == "mock":
        return MockLLMAdapter()

    return MockLLMAdapter(model_name=f"mock-{provider}")
