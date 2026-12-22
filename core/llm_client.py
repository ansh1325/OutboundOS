import json
import time
import httpx
from typing import Dict, Any, Optional
from config import settings
import os

_GROQ_TPD_EXHAUSTED_UNTIL: Dict[str, float] = {}
_OLLAMA_UNAVAILABLE_UNTIL: float = 0.0
_GROQ_LOOP_LOCKS: Dict[int, Any] = {}


def _get_groq_lock():
    import asyncio as _asyncio
    loop = _asyncio.get_running_loop()
    key = id(loop)
    lock = _GROQ_LOOP_LOCKS.get(key)
    if lock is None:
        lock = _asyncio.Lock()
        _GROQ_LOOP_LOCKS[key] = lock
    return lock

class LLMClient:
    def __init__(self):
        self.zhipu_key = settings.ZHIPU_API_KEY
        self.glm_model = settings.GLM_MODEL
        self.groq_key = settings.GROQ_API_KEY
        self.groq_model = settings.GROQ_MODEL
        self.openrouter_key = settings.OPENROUTER_API_KEY
        self.openrouter_model = settings.OPENROUTER_MODEL
        self.gemini_key = settings.GEMINI_API_KEY
        self.openai_key = settings.OPENAI_API_KEY
        self.openai_model = settings.OPENAI_MODEL
        self.cerebras_key = (os.getenv("CEREBRAS_API_KEY") or "").strip()
        self.cerebras_model = (os.getenv("CEREBRAS_MODEL") or "gpt-oss-120b").strip()
        self.nvidia_key = (os.getenv("NVIDIA_API_KEY") or "").strip()
        self.nvidia_model = (os.getenv("NVIDIA_MODEL") or "meta/llama-3.3-70b-instruct").strip()
        self.anthropic_key = settings.ANTHROPIC_API_KEY
        self.anthropic_model = settings.ANTHROPIC_MODEL
        self.ollama_url = settings.OLLAMA_BASE_URL
        self.ollama_model = settings.OLLAMA_MODEL
        self.provider = settings.DEFAULT_LLM_PROVIDER

    async def generate_json(self, prompt: str, system_prompt: str = "") -> Dict[str, Any]:
        """Generates a structured JSON response from the chosen LLM provider."""
        text_resp = await self.generate_text(
            prompt=f"{prompt}\n\nIMPORTANT: Return ONLY a valid JSON object. Do not include markdown code block syntax if possible, just raw JSON.",
            system_prompt=system_prompt,
            json_mode=True,
        )
        try:
            clean_text = text_resp.strip()
            if clean_text.startswith("```"):
                lines = clean_text.splitlines()
                if lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].startswith("```"):
                    lines = lines[:-1]
                clean_text = "\n".join(lines).strip()
            parsed = json.loads(clean_text)
            if isinstance(parsed, dict):
                return parsed
            return {"raw_response": text_resp}
        except Exception:
            try:
                start = text_resp.find("{")
                end = text_resp.rfind("}")
                if start != -1 and end != -1:
                    parsed = json.loads(text_resp[start:end+1])
                    if isinstance(parsed, dict):
                        return parsed
            except Exception:
                pass
            return {"raw_response": text_resp}

    async def generate_text(self, prompt: str, system_prompt: str = "", json_mode: bool = False) -> str:
        prov = (self.provider or "auto").lower().strip()
        # Try explicit preferred provider first, then fall back across any configured real providers cleanly
        providers_ordered = []
        preferred_map = {
            "glm": ("glm", self.zhipu_key, self._call_zhipu_glm),
            "groq": ("groq", self.groq_key, self._call_groq),
            "cerebras": ("cerebras", self.cerebras_key, self._call_cerebras),
            "gemini": ("gemini", self.gemini_key, self._call_gemini),
            "nvidia": ("nvidia", self.nvidia_key, self._call_nvidia),
            "openrouter": ("openrouter", self.openrouter_key, self._call_openrouter),
            "openai": ("openai", self.openai_key, self._call_openai),
            "anthropic": ("anthropic", self.anthropic_key, self._call_anthropic),
        }
        default_chain = ("glm", "groq", "cerebras", "gemini", "nvidia", "openrouter", "openai", "anthropic")
        if prov in preferred_map:
            providers_ordered.append(preferred_map[prov])
        for name in default_chain:
            if name != prov:
                providers_ordered.append(preferred_map[name])

        for name, key, caller in providers_ordered:
            if not key:
                continue
            try:
                if name in ("groq", "glm", "openrouter", "openai", "cerebras", "nvidia"):
                    return await caller(prompt, system_prompt, json_mode=json_mode)
                return await caller(prompt, system_prompt)
            except Exception as e:
                print(f"[LLM] {name} call failed: {e}, falling back...")

        # Local Ollama (Completely unlimited, 100% offline — cache refusal for 5 mins to prevent 2-3s connect stalls)
        global _OLLAMA_UNAVAILABLE_UNTIL
        if time.monotonic() >= _OLLAMA_UNAVAILABLE_UNTIL:
            try:
                async with httpx.AsyncClient(timeout=2.0) as client:
                    resp = await client.get(f"{self.ollama_url}/api/tags")
                    if resp.status_code == 200:
                        models = [m.get("name") for m in (resp.json().get("models") or []) if m.get("name")]
                        if models:
                            chosen = self.ollama_model if self.ollama_model in models else models[0]
                            return await self._call_ollama(prompt, system_prompt, model_override=chosen, json_mode=json_mode)
                _OLLAMA_UNAVAILABLE_UNTIL = time.monotonic() + 300.0
            except Exception as oe:
                print(f"[LLM] Ollama fallback notice: {oe}")
                _OLLAMA_UNAVAILABLE_UNTIL = time.monotonic() + 300.0

        # Built-in Fail-Closed Offline Mock
        return await self._call_heuristic_mock(prompt, system_prompt)

    async def _call_zhipu_glm(self, prompt: str, system_prompt: str, json_mode: bool = False) -> str:
        """Calls Zhipu AI GLM-4-Flash (Free, frontier reasoning model)."""
        url = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.zhipu_key}",
            "Content-Type": "application/json"
        }
        payload = {
            "model": self.glm_model,
            "messages": [
                {"role": "system", "content": system_prompt or "You are an elite autonomous B2B GTM Agent."},
                {"role": "user", "content": prompt}
            ],
            "temperature": 0.4
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 200:
                data = resp.json()
                return data["choices"][0]["message"]["content"]
            raise Exception(f"GLM API Error {resp.status_code}: {resp.text}")

    async def _call_groq(self, prompt: str, system_prompt: str, json_mode: bool = False) -> str:
        import asyncio as _asyncio
        import re as _re
        url = "https://api.groq.com/openai/v1/chat/completions"
        headers = {"Authorization": f"Bearer {self.groq_key}"}
        candidate_models = []
        for m in (
            self.groq_model,
            "openai/gpt-oss-120b",
            "openai/gpt-oss-20b",
            "llama-3.3-70b-versatile",
            "llama-3.1-8b-instant",
            "qwen/qwen3.8-27b",
        ):
            if m and m not in candidate_models:
                candidate_models.append(m)

        last_err = None
        now_mono = time.monotonic()
        active_models = [m for m in candidate_models if _GROQ_TPD_EXHAUSTED_UNTIL.get(m, 0.0) <= now_mono]
        if not active_models:
            raise Exception("All Groq models in daily TPD cooldown")

        # Serializing Groq calls prevents parallel web crawls from bursting past the 8,000 TPM cap at once
        async with _get_groq_lock():
            async with httpx.AsyncClient(timeout=30.0) as client:
                for round_idx in range(2):
                    saw_rpm_limit = False
                    best_wait = 2.0
                    for model_name in active_models:
                        if _GROQ_TPD_EXHAUSTED_UNTIL.get(model_name, 0.0) > time.monotonic():
                            continue
                        payload = {
                            "model": model_name,
                            "messages": [
                                {"role": "system", "content": system_prompt or "You are an expert autonomous B2B GTM Agent."},
                                {"role": "user", "content": prompt}
                            ],
                            "temperature": 0.4,
                            "max_tokens": 2048 if json_mode else 1000,
                        }
                        if json_mode:
                            payload["response_format"] = {"type": "json_object"}
                        resp = await client.post(url, headers=headers, json=payload)
                        if resp.status_code == 400 and json_mode and any(tok in resp.text.lower() for tok in ("response_format", "json_validate_failed", "failed_generation")):
                            payload.pop("response_format", None)
                            resp = await client.post(url, headers=headers, json=payload)
                        if resp.status_code == 200:
                            return resp.json()["choices"][0]["message"]["content"]
                        last_err = f"Groq API error {resp.status_code} ({model_name}): {resp.text[:220]}"
                        if resp.status_code == 429:
                            body_low = resp.text.lower()
                            try:
                                ra = float(resp.headers.get("retry-after", "2.0") or 2.0)
                            except ValueError:
                                ra = 2.0
                            if any(tok in body_low for tok in ("tokens per day", "tpd", "requests per day", "rpd")):
                                m_reset = _re.search(r"try\s+again\s+in\s+(?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", body_low)
                                wait_tpd = ra
                                if m_reset:
                                    hrs = float(m_reset.group(1) or 0)
                                    mins = float(m_reset.group(2) or 0)
                                    secs = float(m_reset.group(3) or 0)
                                    parsed_s = hrs * 3600.0 + mins * 60.0 + secs
                                    if parsed_s > 0:
                                        wait_tpd = max(wait_tpd, parsed_s)
                                _GROQ_TPD_EXHAUSTED_UNTIL[model_name] = time.monotonic() + min(max(wait_tpd, 300.0), 3600.0)
                                continue
                            saw_rpm_limit = True
                            best_wait = max(best_wait, min(max(ra, 1.5), 12.0))
                            continue
                        if resp.status_code == 404:
                            _GROQ_TPD_EXHAUSTED_UNTIL[model_name] = time.monotonic() + 3600.0
                            continue
                        if resp.status_code != 503:
                            break
                    if not saw_rpm_limit or round_idx == 1:
                        break
                    await _asyncio.sleep(best_wait)
        raise Exception(last_err or "Groq API failed across all models")

    async def _call_openrouter(self, prompt: str, system_prompt: str, json_mode: bool = False) -> str:
        url = "https://openrouter.ai/api/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.openrouter_key}",
            "HTTP-Referer": "http://localhost:8000",
            "X-Title": "Autonomous GTM Agent"
        }
        payload = {
            "model": self.openrouter_model,
            "messages": [
                {"role": "system", "content": system_prompt or "You are an expert autonomous B2B GTM Agent."},
                {"role": "user", "content": prompt}
            ]
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 200:
                return resp.json()["choices"][0]["message"]["content"]
            raise Exception(f"OpenRouter API error {resp.status_code}: {resp.text}")

    async def _call_gemini(self, prompt: str, system_prompt: str) -> str:
        payload = {
            "contents": [
                {"role": "user", "parts": [{"text": f"{system_prompt}\n\n{prompt}" if system_prompt else prompt}]}
            ]
        }
        last_err = None
        async with httpx.AsyncClient(timeout=30.0) as client:
            for model_id in ("gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"):
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={self.gemini_key}"
                resp = await client.post(url, json=payload)
                if resp.status_code == 200:
                    data = resp.json()
                    return data["candidates"][0]["content"]["parts"][0]["text"]
                last_err = f"Gemini API error {resp.status_code} ({model_id}): {resp.text[:180]}"
                if resp.status_code not in (404, 429):
                    break
        raise Exception(last_err or "Gemini API failed")

    async def _call_cerebras(self, prompt: str, system_prompt: str, json_mode: bool = False) -> str:
        url = "https://api.cerebras.ai/v1/chat/completions"
        headers = {"Authorization": f"Bearer {self.cerebras_key}", "Content-Type": "application/json"}
        payload = {
            "model": self.cerebras_model,
            "messages": [
                {"role": "system", "content": system_prompt or "You are an expert autonomous B2B GTM Agent."},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.4,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 200:
                return resp.json()["choices"][0]["message"]["content"]
            raise Exception(f"Cerebras API error {resp.status_code}: {resp.text[:180]}")

    async def _call_nvidia(self, prompt: str, system_prompt: str, json_mode: bool = False) -> str:
        url = "https://integrate.api.nvidia.com/v1/chat/completions"
        headers = {"Authorization": f"Bearer {self.nvidia_key}", "Content-Type": "application/json"}
        payload = {
            "model": self.nvidia_model,
            "messages": [
                {"role": "system", "content": system_prompt or "You are an expert autonomous B2B GTM Agent."},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.4,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 200:
                return resp.json()["choices"][0]["message"]["content"]
            raise Exception(f"NVIDIA NIM API error {resp.status_code}: {resp.text[:180]}")

    async def _call_openai(self, prompt: str, system_prompt: str, json_mode: bool = False) -> str:
        url = "https://api.openai.com/v1/chat/completions"
        headers = {"Authorization": f"Bearer {self.openai_key}", "Content-Type": "application/json"}
        payload = {
            "model": self.openai_model,
            "messages": [
                {"role": "system", "content": system_prompt or "You are an expert autonomous B2B GTM Agent."},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.4,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 200:
                return resp.json()["choices"][0]["message"]["content"]
            raise Exception(f"OpenAI API error {resp.status_code}: {resp.text}")

    async def _call_anthropic(self, prompt: str, system_prompt: str) -> str:
        url = "https://api.anthropic.com/v1/messages"
        headers = {
            "x-api-key": self.anthropic_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.anthropic_model,
            "max_tokens": 1500,
            "system": system_prompt or "You are an expert autonomous B2B GTM Agent.",
            "messages": [{"role": "user", "content": prompt}],
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 200:
                return resp.json()["content"][0]["text"]
            raise Exception(f"Anthropic API error {resp.status_code}: {resp.text}")

    async def _call_ollama(self, prompt: str, system_prompt: str, model_override: Optional[str] = None, json_mode: bool = False) -> str:
        url = f"{self.ollama_url}/api/chat"
        payload = {
            "model": model_override or self.ollama_model,
            "messages": [
                {"role": "system", "content": system_prompt or "You are an expert autonomous B2B GTM Agent."},
                {"role": "user", "content": prompt}
            ],
            "stream": False
        }
        if json_mode:
            payload["format"] = "json"
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code == 200:
                return resp.json()["message"]["content"]
            raise Exception(f"Ollama error {resp.status_code}")

    async def _call_heuristic_mock(self, prompt: str, system_prompt: str) -> str:
        """Fail-closed fallback when all configured LLM providers are unreachable (never invents fake metrics or copy)."""
        return "LLM_UNAVAILABLE"

llm = LLMClient()
