import json
import httpx
from typing import Dict, Any, Optional
from config import settings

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
        self.anthropic_key = settings.ANTHROPIC_API_KEY
        self.anthropic_model = settings.ANTHROPIC_MODEL
        self.ollama_url = settings.OLLAMA_BASE_URL
        self.ollama_model = settings.OLLAMA_MODEL
        self.provider = settings.DEFAULT_LLM_PROVIDER

    async def generate_json(self, prompt: str, system_prompt: str = "") -> Dict[str, Any]:
        """Generates a structured JSON response from the chosen LLM provider."""
        text_resp = await self.generate_text(
            prompt=f"{prompt}\n\nIMPORTANT: Return ONLY a valid JSON object. Do not include markdown code block syntax if possible, just raw JSON.",
            system_prompt=system_prompt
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
            return json.loads(clean_text)
        except Exception:
            try:
                start = text_resp.find("{")
                end = text_resp.rfind("}")
                if start != -1 and end != -1:
                    return json.loads(text_resp[start:end+1])
            except Exception:
                pass
            return {"raw_response": text_resp}

    async def generate_text(self, prompt: str, system_prompt: str = "") -> str:
        # Priority order:
        # 1. Zhipu GLM (GLM-4-Flash is permanently free & Claude-level reasoning)
        if self.zhipu_key and (self.provider in ("auto", "glm")):
            try:
                return await self._call_zhipu_glm(prompt, system_prompt)
            except Exception as e:
                print(f"[LLM] GLM call failed: {e}, falling back...")

        # 2. Groq (Ultra fast Llama-3.3-70B)
        if self.groq_key and (self.provider in ("auto", "groq")):
            try:
                return await self._call_groq(prompt, system_prompt)
            except Exception as e:
                print(f"[LLM] Groq call failed: {e}, falling back...")

        # 3. OpenRouter (Free DeepSeek-R1 / Qwen-2.5)
        if self.openrouter_key and (self.provider in ("auto", "openrouter")):
            try:
                return await self._call_openrouter(prompt, system_prompt)
            except Exception as e:
                print(f"[LLM] OpenRouter call failed: {e}, falling back...")

        # 4. Gemini Free Tier
        if self.gemini_key and (self.provider in ("auto", "gemini")):
            try:
                return await self._call_gemini(prompt, system_prompt)
            except Exception as e:
                print(f"[LLM] Gemini call failed: {e}, falling back...")

        # 5. OpenAI (ChatGPT)
        if self.openai_key and (self.provider in ("auto", "openai")):
            try:
                return await self._call_openai(prompt, system_prompt)
            except Exception as e:
                print(f"[LLM] OpenAI call failed: {e}, falling back...")

        # 6. Anthropic (Claude)
        if self.anthropic_key and (self.provider in ("auto", "anthropic")):
            try:
                return await self._call_anthropic(prompt, system_prompt)
            except Exception as e:
                print(f"[LLM] Anthropic call failed: {e}, falling back...")

        # 5. Local Ollama (Completely unlimited, 100% offline)
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(f"{self.ollama_url}/api/tags")
                if resp.status_code == 200:
                    return await self._call_ollama(prompt, system_prompt)
        except Exception:
            pass

        # 6. Built-in Offline Simulation Engine (Zero rate limits, $0, always works)
        return await self._call_heuristic_mock(prompt, system_prompt)

    async def _call_zhipu_glm(self, prompt: str, system_prompt: str) -> str:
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
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 200:
                data = resp.json()
                return data["choices"][0]["message"]["content"]
            raise Exception(f"GLM API Error {resp.status_code}: {resp.text}")

    async def _call_groq(self, prompt: str, system_prompt: str) -> str:
        import asyncio as _asyncio
        url = "https://api.groq.com/openai/v1/chat/completions"
        headers = {"Authorization": f"Bearer {self.groq_key}"}
        candidate_models = []
        for m in (
            self.groq_model,
            "openai/gpt-oss-20b",
            "qwen/qwen3.8-27b",
        ):
            if m and m not in candidate_models:
                candidate_models.append(m)

        last_err = None
        async with httpx.AsyncClient(timeout=30.0) as client:
            for round_idx in range(2):
                saw_rate_limit = False
                for model_name in candidate_models:
                    payload = {
                        "model": model_name,
                        "messages": [
                            {"role": "system", "content": system_prompt or "You are an expert autonomous B2B GTM Agent."},
                            {"role": "user", "content": prompt}
                        ],
                        "temperature": 0.4
                    }
                    resp = await client.post(url, headers=headers, json=payload)
                    if resp.status_code == 200:
                        return resp.json()["choices"][0]["message"]["content"]
                    last_err = f"Groq API error {resp.status_code} ({model_name}): {resp.text[:220]}"
                    if resp.status_code == 429:
                        saw_rate_limit = True
                        try:
                            ra = float(resp.headers.get("retry-after", "1.5") or 1.5)
                        except ValueError:
                            ra = 1.5
                        await _asyncio.sleep(min(max(ra, 0.8), 3.0))
                        continue
                    if resp.status_code not in (404, 503):
                        break
                if not saw_rate_limit or round_idx == 1:
                    break
        raise Exception(last_err or "Groq API failed across all models")

    async def _call_openrouter(self, prompt: str, system_prompt: str) -> str:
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
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 200:
                return resp.json()["choices"][0]["message"]["content"]
            raise Exception(f"OpenRouter API error {resp.status_code}: {resp.text}")

    async def _call_gemini(self, prompt: str, system_prompt: str) -> str:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={self.gemini_key}"
        payload = {
            "contents": [
                {"role": "user", "parts": [{"text": f"{system_prompt}\n\n{prompt}" if system_prompt else prompt}]}
            ]
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code == 200:
                data = resp.json()
                return data["candidates"][0]["content"]["parts"][0]["text"]
            raise Exception(f"Gemini API error {resp.status_code}: {resp.text}")

    async def _call_openai(self, prompt: str, system_prompt: str) -> str:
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

    async def _call_ollama(self, prompt: str, system_prompt: str) -> str:
        url = f"{self.ollama_url}/api/chat"
        payload = {
            "model": self.ollama_model,
            "messages": [
                {"role": "system", "content": system_prompt or "You are an expert autonomous B2B GTM Agent."},
                {"role": "user", "content": prompt}
            ],
            "stream": False
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code == 200:
                return resp.json()["message"]["content"]
            raise Exception(f"Ollama error {resp.status_code}")

    async def _call_heuristic_mock(self, prompt: str, system_prompt: str) -> str:
        """Fail-closed fallback when all configured LLM providers are unreachable (never invents fake metrics or copy)."""
        return "LLM_UNAVAILABLE"

llm = LLMClient()
