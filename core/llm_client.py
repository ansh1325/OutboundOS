import contextvars
from contextlib import contextmanager
import hashlib
import json
import re
import time
import httpx
from typing import Dict, Any, Optional, List
from config import settings
import os

_LLM_PRIORITY_CTX: contextvars.ContextVar[str] = contextvars.ContextVar("llm_priority", default="standard")


@contextmanager
def llm_priority(level: str):
    """Context manager tagging outbound/reply LLM calls ('high' reserves final Groq RPD; 'low' yields)."""
    tok = _LLM_PRIORITY_CTX.set(level)
    try:
        yield
    finally:
        _LLM_PRIORITY_CTX.reset(tok)

_GROQ_TPD_EXHAUSTED_UNTIL: Dict[str, float] = {}
_GROQ_REMAINING_REQ: Dict[str, int] = {}
_OLLAMA_UNAVAILABLE_UNTIL: float = 0.0
_GROQ_LOOP_LOCKS: Dict[int, Any] = {}
_RETIRED_GROQ_MODELS = {
    "llama-3.1-8b-instant",
    "llama-3.3-70b-versatile",
    "llama3-70b-8192",
    "llama3-8b-8192",
    "mixtral-8x7b-32768",
    "gemma2-9b-it",
}
_SMALL_LOCAL_MODEL_RE = re.compile(r"(?:^|[:\-_])(?:0?\.\d+|[1-6](?:\.\d+)?)b(?:\b|$)|(?:tiny|nano|mini)\b", re.IGNORECASE)


def _require_content(raw_content: Any, provider_label: str) -> str:
    """Normalizes completion text, strips <think> tags, and raises on empty/null payloads so failover triggers cleanly."""
    cleaned = re.sub(r"<think>.*?</think>", "", str(raw_content or ""), flags=re.S).strip()
    if not cleaned:
        raise Exception(f"{provider_label} returned empty content")
    return cleaned


def is_capable_local_model(model_name: str) -> bool:
    """Rejects sub-7B local models (e.g. llama3.2:1b) from writing external prospect copy or JSON."""
    nm = (model_name or "").strip().lower()
    if not nm:
        return False
    return not bool(_SMALL_LOCAL_MODEL_RE.search(nm))


def _groq_slot_key(gkey: str, model_name: str) -> str:
    fp = hashlib.sha256((gkey or "").encode("utf-8")).hexdigest()[:10]
    return f"{fp}:{model_name}"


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
        self.openrouter_model = settings.OPENROUTER_MODEL or "openrouter/free"
        self.gemini_key = settings.GEMINI_API_KEY
        self.openai_key = settings.OPENAI_API_KEY
        self.openai_model = settings.OPENAI_MODEL
        self.cerebras_key = (getattr(settings, "CEREBRAS_API_KEY", "") or os.getenv("CEREBRAS_API_KEY") or "").strip()
        self.cerebras_model = (getattr(settings, "CEREBRAS_MODEL", "") or os.getenv("CEREBRAS_MODEL") or "gpt-oss-120b").strip()
        self.nvidia_key = (getattr(settings, "NVIDIA_API_KEY", "") or os.getenv("NVIDIA_API_KEY") or "").strip()
        self.nvidia_model = (getattr(settings, "NVIDIA_MODEL", "") or os.getenv("NVIDIA_MODEL") or "nvidia/nemotron-3.5-super-vl-120b-a12b").strip()
        self.sambanova_key = (getattr(settings, "SAMBANOVA_API_KEY", "") or os.getenv("SAMBANOVA_API_KEY") or "").strip()
        self.sambanova_model = (getattr(settings, "SAMBANOVA_MODEL", "") or os.getenv("SAMBANOVA_MODEL") or "Meta-Llama-3.3-70B-Instruct").strip()
        self.mistral_key = (getattr(settings, "MISTRAL_API_KEY", "") or os.getenv("MISTRAL_API_KEY") or "").strip()
        self.mistral_model = (getattr(settings, "MISTRAL_MODEL", "") or os.getenv("MISTRAL_MODEL") or "mistral-small-latest").strip()
        self.anthropic_key = settings.ANTHROPIC_API_KEY
        self.anthropic_model = settings.ANTHROPIC_MODEL
        self.ollama_url = settings.OLLAMA_BASE_URL
        self.ollama_model = settings.OLLAMA_MODEL
        self.provider = settings.DEFAULT_LLM_PROVIDER

    def _get_groq_keys(self) -> List[str]:
        keys: List[str] = []
        raw_multi = (os.getenv("GROQ_API_KEYS") or "").strip()
        for cand in ([self.groq_key] + ([k.strip() for k in raw_multi.split(",") if k.strip()] if raw_multi else [])):
            if cand and cand not in keys:
                keys.append(cand)
        return keys

    def get_quota_status(self) -> Dict[str, Any]:
        now_m = time.monotonic()
        keys = self._get_groq_keys()
        models = ("openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b")
        avail = 0
        for gkey in keys:
            for m in models:
                if _GROQ_TPD_EXHAUSTED_UNTIL.get(_groq_slot_key(gkey, m), 0.0) <= now_m:
                    avail += 1
        return {
            "groq_keys": len(keys),
            "active_groq_slots": avail,
            "remaining_requests": dict(_GROQ_REMAINING_REQ),
        }

    def has_available_slot(self, priority: str = "standard") -> bool:
        """Returns True when at least one non-exhausted cloud/capable LLM provider is ready."""
        if any(
            (getattr(self, attr, "") or "").strip()
            for attr in ("zhipu_key", "cerebras_key", "gemini_key", "sambanova_key", "nvidia_key", "mistral_key", "openrouter_key", "openai_key", "anthropic_key")
        ):
            return True
        keys = self._get_groq_keys()
        if not keys:
            return False
        now_m = time.monotonic()
        is_low = (priority or "standard").strip().lower() in ("low", "bulk")
        models = ("openai/gpt-oss-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b") if is_low else (
            None if (self.groq_model in _RETIRED_GROQ_MODELS) else self.groq_model,
            "openai/gpt-oss-120b",
            "openai/gpt-oss-20b",
            "qwen/qwen3.8-27b",
        )
        for gkey in keys:
            for m in models:
                if not m:
                    continue
                slot_k = _groq_slot_key(gkey, m)
                if _GROQ_TPD_EXHAUSTED_UNTIL.get(slot_k, 0.0) > now_m:
                    continue
                rem_k = _GROQ_REMAINING_REQ.get(slot_k)
                floor = 20 if (is_low and m == "openai/gpt-oss-120b") else (12 if is_low else 0)
                if rem_k is not None and rem_k <= floor:
                    continue
                return True
        return False

    async def generate_json(self, prompt: str, system_prompt: str = "", priority: str = "") -> Dict[str, Any]:
        """Generates a structured JSON response from the chosen LLM provider."""
        eff_priority = priority or _LLM_PRIORITY_CTX.get()
        text_resp = (
            await self.generate_text(
                prompt=f"{prompt}\n\nIMPORTANT: Return ONLY a valid JSON object. Do not include markdown code block syntax if possible, just raw JSON.",
                system_prompt=system_prompt,
                json_mode=True,
                priority=eff_priority,
            )
            or ""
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

    async def generate_text(self, prompt: str, system_prompt: str = "", json_mode: bool = False, priority: str = "") -> str:
        eff_priority = priority or _LLM_PRIORITY_CTX.get()
        prov = (self.provider or "auto").lower().strip()
        # Try explicit preferred provider first, then fall back across any configured real providers cleanly
        providers_ordered = []
        preferred_map = {
            "glm": ("glm", self.zhipu_key, self._call_zhipu_glm),
            "groq": ("groq", self.groq_key or (os.getenv("GROQ_API_KEYS") or "").strip(), self._call_groq),
            "cerebras": ("cerebras", self.cerebras_key, self._call_cerebras),
            "gemini": ("gemini", self.gemini_key, self._call_gemini),
            "sambanova": ("sambanova", self.sambanova_key, self._call_sambanova),
            "nvidia": ("nvidia", self.nvidia_key, self._call_nvidia),
            "mistral": ("mistral", self.mistral_key, self._call_mistral),
            "openrouter": ("openrouter", self.openrouter_key, self._call_openrouter),
            "openai": ("openai", self.openai_key, self._call_openai),
            "anthropic": ("anthropic", self.anthropic_key, self._call_anthropic),
        }
        default_chain = ("glm", "groq", "cerebras", "gemini", "nvidia", "sambanova", "mistral", "openrouter", "openai", "anthropic")
        if prov in preferred_map:
            providers_ordered.append(preferred_map[prov])
        for name in default_chain:
            if name != prov:
                providers_ordered.append(preferred_map[name])

        for name, key, caller in providers_ordered:
            if not key:
                continue
            try:
                if name == "groq":
                    return await caller(prompt, system_prompt, json_mode=json_mode, priority=eff_priority)
                if name in ("glm", "openrouter", "openai", "cerebras", "nvidia", "sambanova", "mistral", "gemini"):
                    return await caller(prompt, system_prompt, json_mode=json_mode)
                return await caller(prompt, system_prompt)
            except Exception as e:
                err_desc = str(e).strip() or type(e).__name__
                print(f"[LLM] {name} call failed: {err_desc}, falling back...")

        # Local Ollama: ONLY allow >=7B capable models (never let 1B/3B models write emails or JSON)
        global _OLLAMA_UNAVAILABLE_UNTIL
        if time.monotonic() >= _OLLAMA_UNAVAILABLE_UNTIL:
            try:
                async with httpx.AsyncClient(timeout=2.0) as client:
                    resp = await client.get(f"{self.ollama_url}/api/tags")
                    if resp.status_code == 200:
                        all_models = [m.get("name") for m in (resp.json().get("models") or []) if m.get("name")]
                        models = [m for m in all_models if is_capable_local_model(m)]
                        if models:
                            chosen = self.ollama_model if (self.ollama_model in models and is_capable_local_model(self.ollama_model)) else models[0]
                            return await self._call_ollama(prompt, system_prompt, model_override=chosen, json_mode=json_mode)
                        if all_models:
                            print(f"[LLM] Skipping sub-7B local Ollama models {all_models} to protect outbound copy quality.")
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
                return _require_content((data.get("choices") or [{}])[0].get("message", {}).get("content"), "Zhipu GLM")
            raise Exception(f"GLM API Error {resp.status_code}: {resp.text}")

    async def _call_groq(self, prompt: str, system_prompt: str, json_mode: bool = False, priority: str = "standard") -> str:
        import asyncio as _asyncio
        import re as _re
        url = "https://api.groq.com/openai/v1/chat/completions"
        keys = self._get_groq_keys()
        if not keys:
            raise Exception("No GROQ_API_KEY configured")

        is_low = priority in ("low", "bulk")
        pref_groq = None if (self.groq_model in _RETIRED_GROQ_MODELS) else self.groq_model
        ordered_candidates = (
            ("openai/gpt-oss-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b", pref_groq)
            if is_low
            else (pref_groq, "openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b")
        )
        candidate_models = []
        for m in ordered_candidates:
            if m and m not in candidate_models:
                candidate_models.append(m)

        last_err = None
        now_mono = time.monotonic()
        slots: List[tuple] = []
        for ki, gkey in enumerate(keys):
            for model_name in candidate_models:
                slot_k = _groq_slot_key(gkey, model_name)
                if _GROQ_TPD_EXHAUSTED_UNTIL.get(slot_k, 0.0) > now_mono:
                    continue
                rem_known = _GROQ_REMAINING_REQ.get(slot_k)
                reserve_floor = 20 if (is_low and model_name == "openai/gpt-oss-120b") else (12 if is_low else 0)
                if reserve_floor and rem_known is not None and rem_known <= reserve_floor:
                    continue
                slots.append((ki, gkey, model_name, slot_k))

        if not slots:
            raise Exception("All Groq models in daily TPD cooldown or reserved for high-priority replies")

        # Serializing Groq calls prevents parallel web crawls from bursting past the 8,000 TPM cap at once
        async with _get_groq_lock():
            async with httpx.AsyncClient(timeout=30.0) as client:
                for round_idx in range(2):
                    saw_rpm_limit = False
                    best_wait = 2.0
                    for ki, gkey, model_name, slot_k in slots:
                        if _GROQ_TPD_EXHAUSTED_UNTIL.get(slot_k, 0.0) > time.monotonic():
                            continue
                        rem_now = _GROQ_REMAINING_REQ.get(slot_k)
                        slot_floor = 20 if (is_low and model_name == "openai/gpt-oss-120b") else (12 if is_low else 0)
                        if slot_floor and rem_now is not None and rem_now <= slot_floor:
                            continue
                        max_out = 900 if "qwen" in model_name else (2048 if json_mode else 1000)
                        headers = {"Authorization": f"Bearer {gkey}"}
                        payload = {
                            "model": model_name,
                            "messages": [
                                {"role": "system", "content": system_prompt or "You are an expert autonomous B2B GTM Agent."},
                                {"role": "user", "content": prompt}
                            ],
                            "temperature": 0.4,
                            "max_tokens": max_out,
                        }
                        if json_mode:
                            payload["response_format"] = {"type": "json_object"}
                        resp = await client.post(url, headers=headers, json=payload)
                        if resp.status_code == 400 and json_mode and any(tok in resp.text.lower() for tok in ("response_format", "json_validate_failed", "failed_generation")):
                            payload.pop("response_format", None)
                            resp = await client.post(url, headers=headers, json=payload)
                        rem_hdr = resp.headers.get("x-ratelimit-remaining-requests")
                        if rem_hdr is not None and str(rem_hdr).isdigit():
                            _GROQ_REMAINING_REQ[slot_k] = int(rem_hdr)
                        if resp.status_code == 200:
                            raw_msg = ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content")
                            try:
                                return _require_content(raw_msg, f"Groq ({model_name})")
                            except Exception as empty_err:
                                last_err = str(empty_err)
                                continue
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
                                _GROQ_TPD_EXHAUSTED_UNTIL[slot_k] = time.monotonic() + min(max(wait_tpd, 300.0), 3600.0)
                                _GROQ_REMAINING_REQ[slot_k] = 0
                                continue
                            saw_rpm_limit = True
                            best_wait = max(best_wait, min(max(ra, 1.5), 12.0))
                            continue
                        if resp.status_code == 404:
                            _GROQ_TPD_EXHAUSTED_UNTIL[slot_k] = time.monotonic() + 86400.0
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
        models_try = []
        for m in (self.openrouter_model, "openrouter/free"):
            if m and m not in models_try:
                models_try.append(m)
        last_err = None
        async with httpx.AsyncClient(timeout=45.0) as client:
            for model_id in models_try:
                payload = {
                    "model": model_id,
                    "messages": [
                        {"role": "system", "content": system_prompt or "You are an expert autonomous B2B GTM Agent."},
                        {"role": "user", "content": prompt}
                    ]
                }
                if json_mode and model_id != "openrouter/free":
                    payload["response_format"] = {"type": "json_object"}
                resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code == 200:
                    raw_msg = ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content")
                    try:
                        return _require_content(raw_msg, f"OpenRouter ({model_id})")
                    except Exception as empty_err:
                        last_err = str(empty_err)
                        continue
                last_err = f"OpenRouter API error {resp.status_code} ({model_id}): {resp.text[:180]}"
        raise Exception(last_err or "OpenRouter API failed")

    async def _call_gemini(self, prompt: str, system_prompt: str, json_mode: bool = False) -> str:
        last_err = None
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0)) as client:
            for model_id in (
                "gemini-2.5-flash",
                "gemini-3-flash-preview",
                "gemini-3.1-flash-lite-preview",
                "gemini-flash-latest",
                "gemini-flash-lite-latest",
                "gemma-4-31b-it",
            ):
                payload: Dict[str, Any] = {
                    "contents": [
                        {"role": "user", "parts": [{"text": f"{system_prompt}\n\n{prompt}" if system_prompt else prompt}]}
                    ]
                }
                if json_mode and not model_id.startswith("gemma"):
                    payload["generationConfig"] = {"responseMimeType": "application/json", "temperature": 0.4}
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={self.gemini_key}"
                resp = await client.post(url, json=payload)
                if resp.status_code == 200:
                    data = resp.json()
                    parts = (data.get("candidates") or [{}])[0].get("content", {}).get("parts") or []
                    non_thought = [p.get("text") for p in reversed(parts) if not p.get("thought") and (p.get("text") or "").strip()]
                    if non_thought:
                        return _require_content(non_thought[0], f"Gemini ({model_id})")
                    last_err = f"Gemini empty non-thought response ({model_id})"
                    continue
                last_err = f"Gemini API error {resp.status_code} ({model_id}): {resp.text[:180]}"
                if resp.status_code not in (404, 429, 500, 503):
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
                return _require_content(((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content"), "Cerebras")
            raise Exception(f"Cerebras API error {resp.status_code}: {resp.text[:180]}")

    async def _call_nvidia(self, prompt: str, system_prompt: str, json_mode: bool = False) -> str:
        url = "https://integrate.api.nvidia.com/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.nvidia_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        retired = {
            "meta/llama-3.3-70b-instruct",
            "meta/llama-3.1-8b-instruct",
            "qwen/qwen3.5-122b-a10b",
        }
        verified_models = [
            "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "nvidia/nemotron-3.5-lightning-30b-a3b",
            "qwen/qwen4-35b-a3b",
            "poolside/laguna-xs-2.1",
        ]
        cand_models: List[str] = []
        if self.nvidia_model and self.nvidia_model not in retired:
            cand_models.append(self.nvidia_model)
        for m in verified_models:
            if m not in cand_models:
                cand_models.append(m)

        last_err = "no live NVIDIA NIM model responded"
        async with httpx.AsyncClient(timeout=20.0) as client:
            for model in cand_models:
                payload: Dict[str, Any] = {
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system_prompt or "You are an expert autonomous B2B GTM Agent."},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.4,
                    "max_tokens": 1200,
                }
                if model.startswith(("nvidia/", "qwen/")):
                    payload["chat_template_kwargs"] = {"enable_thinking": False}
                if json_mode:
                    payload["response_format"] = {"type": "json_object"}
                try:
                    resp = await client.post(url, headers=headers, json=payload)
                    if resp.status_code in (400, 422) and ("chat_template_kwargs" in payload or "response_format" in payload):
                        fallback_payload = {k: v for k, v in payload.items() if k != "chat_template_kwargs"}
                        if "response_format" in (resp.text or "").lower():
                            fallback_payload.pop("response_format", None)
                        resp = await client.post(url, headers=headers, json=fallback_payload)
                    if resp.status_code == 200:
                        msg = ((resp.json().get("choices") or [{}])[0].get("message") or {})
                        content = re.sub(r"<think>.*?</think>", "", str(msg.get("content") or ""), flags=re.S).strip()
                        if content:
                            return content
                        last_err = f"{model} returned empty content"
                        continue
                    last_err = f"{resp.status_code} ({model}): {resp.text[:140]}"
                except Exception as exc:
                    last_err = f"{model}: {exc}"
        raise Exception(f"NVIDIA NIM API error: {last_err}")

    async def _call_sambanova(self, prompt: str, system_prompt: str, json_mode: bool = False) -> str:
        url = "https://api.sambanova.ai/v1/chat/completions"
        headers = {"Authorization": f"Bearer {self.sambanova_key}", "Content-Type": "application/json"}
        payload = {
            "model": self.sambanova_model,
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
                return _require_content(((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content"), "SambaNova")
            raise Exception(f"SambaNova API error {resp.status_code}: {resp.text[:180]}")

    async def _call_mistral(self, prompt: str, system_prompt: str, json_mode: bool = False) -> str:
        url = "https://api.mistral.ai/v1/chat/completions"
        headers = {"Authorization": f"Bearer {self.mistral_key}", "Content-Type": "application/json"}
        payload = {
            "model": self.mistral_model,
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
                return _require_content(((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content"), "Mistral")
            raise Exception(f"Mistral API error {resp.status_code}: {resp.text[:180]}")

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
                return _require_content(((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content"), "OpenAI")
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
                return _require_content((resp.json().get("content") or [{}])[0].get("text"), "Anthropic")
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
                return _require_content((resp.json().get("message") or {}).get("content"), "Ollama")
            raise Exception(f"Ollama error {resp.status_code}")

    async def _call_heuristic_mock(self, prompt: str, system_prompt: str) -> str:
        """Fail-closed fallback when all configured LLM providers are unreachable (never invents fake metrics or copy)."""
        return "LLM_UNAVAILABLE"

llm = LLMClient()
