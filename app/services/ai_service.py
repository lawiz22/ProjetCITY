"""Multi-provider AI integration (Mammouth AI, OpenRouter).

Both providers expose an OpenAI-compatible ``/chat/completions`` endpoint.
Each provider keeps its own settings (API key, default model, token counter);
``ai_settings`` stores which provider is used by default.  Pages may override
the provider/model per request by posting ``provider`` and ``model`` fields.
"""
from __future__ import annotations

import hashlib
import re
import threading
import time
from pathlib import Path
from typing import Any

import requests
from flask import current_app, has_app_context, has_request_context, request, session as flask_session

from .app_state import load_json_setting, save_json_setting

PROVIDERS: dict[str, dict[str, Any]] = {
    "mammouth": {
        "id": "mammouth",
        "label": "Mammouth AI",
        "short": "MAMMOUTH",
        "emoji": "🦣",
        "logo": "images/mammouth_logo.svg",
        "api_base": "https://api.mammouth.ai/v1",
        "public_models_url": "https://api.mammouth.ai/public/models",
        "models_page": "https://api.mammouth.ai/public/models",
        "key_url": "https://mammouth.ai/app/account/settings/api",
        "host": "api.mammouth.ai",
        "settings_key": "mammouth_settings",
        "session_key": "mammouth_api_key",
        "default_model": "gpt-4.1-mini",
    },
    "openrouter": {
        "id": "openrouter",
        "label": "OpenRouter",
        "short": "OPENROUTER",
        "emoji": "🔀",
        "logo": "images/openrouter_logo.svg",
        "api_base": "https://openrouter.ai/api/v1",
        "public_models_url": "https://openrouter.ai/api/v1/models",
        "models_page": "https://openrouter.ai/models",
        "key_url": "https://openrouter.ai/settings/keys",
        "host": "openrouter.ai",
        "settings_key": "openrouter_settings",
        "session_key": "openrouter_api_key",
        "default_model": "openai/gpt-4.1-mini",
    },
}
DEFAULT_PROVIDER = "mammouth"
AI_SETTINGS_KEY = "ai_settings"
DATA_DIR = Path(__file__).resolve().parents[2] / "data"
PROMPTS_DIR = DATA_DIR / "prompts"

# Model ids that cannot answer a chat completion (image/audio/embedding…).
_NON_CHAT_MARKERS = ("embedding", "image", "nano-banana", "dall-e", "tts", "whisper", "moderation", "transcribe")

_MODELS_CACHE_TTL = 3600
_models_cache: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}
_models_cache_lock = threading.Lock()


# ------------------------------------------------------------------
#  Providers & settings
# ------------------------------------------------------------------

def normalize_provider(provider: str | None) -> str:
    provider = (provider or "").strip().lower()
    return provider if provider in PROVIDERS else ""


def get_provider_info(provider: str | None) -> dict[str, Any]:
    return PROVIDERS[normalize_provider(provider) or DEFAULT_PROVIDER]


def _require_user_key() -> bool:
    """Return True when each user must supply their own API key (prod mode)."""
    return has_app_context() and current_app.config.get("REQUIRE_USER_API_KEY", False)


def get_default_provider() -> str:
    data = load_json_setting(AI_SETTINGS_KEY, {"default_provider": DEFAULT_PROVIDER})
    return normalize_provider(data.get("default_provider")) or DEFAULT_PROVIDER


def set_default_provider(provider: str) -> None:
    provider = normalize_provider(provider) or DEFAULT_PROVIDER
    data = load_json_setting(AI_SETTINGS_KEY, {"default_provider": DEFAULT_PROVIDER})
    data["default_provider"] = provider
    save_json_setting(AI_SETTINGS_KEY, data)


def resolve_provider(provider: str | None = None) -> str:
    """Explicit provider > ``provider`` field of the current request > default."""
    explicit = normalize_provider(provider)
    if explicit:
        return explicit
    if has_request_context():
        requested = normalize_provider(request.values.get("provider"))
        if requested:
            return requested
    return get_default_provider()


def load_provider_settings(provider: str | None = None) -> dict[str, Any]:
    info = get_provider_info(resolve_provider(provider))
    defaults = {"api_key": "", "model": info["default_model"], "tokens_used": 0}
    settings = load_json_setting(info["settings_key"], defaults, fallback_path=DATA_DIR / f"{info['id']}_settings.json")
    if _require_user_key():
        # In prod mode, the API key lives in the browser session, not in the DB.
        settings["api_key"] = flask_session.get(info["session_key"], "")
    settings["model"] = settings.get("model") or info["default_model"]
    settings["provider"] = info["id"]
    settings["provider_label"] = info["label"]
    return settings


def save_provider_settings(settings: dict[str, Any], provider: str | None = None) -> None:
    info = get_provider_info(resolve_provider(provider or settings.get("provider")))
    normalized = {
        "api_key": settings.get("api_key", ""),
        "model": settings.get("model") or info["default_model"],
        "tokens_used": settings.get("tokens_used", 0),
    }
    if _require_user_key():
        # Store the key in the user's browser session; save everything else to DB.
        flask_session[info["session_key"]] = normalized.pop("api_key", "")
        flask_session.permanent = True
    save_json_setting(info["settings_key"], normalized, fallback_path=DATA_DIR / f"{info['id']}_settings.json")


# Backwards-compatible names used throughout routes.py.
def load_settings(provider: str | None = None) -> dict[str, Any]:
    return load_provider_settings(provider)


def save_settings(settings: dict[str, Any], provider: str | None = None) -> None:
    save_provider_settings(settings, provider)


def add_tokens(count: int, provider: str | None = None) -> int:
    """Add tokens to the provider's cumulative counter and return the new total."""
    settings = load_provider_settings(provider)
    settings["tokens_used"] = settings.get("tokens_used", 0) + count
    save_provider_settings(settings, settings["provider"])
    return settings["tokens_used"]


def reset_tokens(provider: str | None = None) -> None:
    settings = load_provider_settings(provider)
    settings["tokens_used"] = 0
    save_provider_settings(settings, settings["provider"])


def provider_config() -> dict[str, Any]:
    """Lightweight config for templates (no network call)."""
    default = get_default_provider()
    providers = []
    for pid, info in PROVIDERS.items():
        settings = load_provider_settings(pid)
        providers.append({
            "id": pid,
            "label": info["label"],
            "short": info["short"],
            "emoji": info["emoji"],
            "logo": info["logo"],
            "key_url": info["key_url"],
            "models_page": info["models_page"],
            "model": settings.get("model") or info["default_model"],
            "tokens_used": settings.get("tokens_used", 0),
            "has_key": bool(settings.get("api_key")),
        })
    return {"default_provider": default, "providers": providers}


# ------------------------------------------------------------------
#  Models
# ------------------------------------------------------------------

def _is_chat_model(model_id: str) -> bool:
    lowered = model_id.lower()
    return not any(marker in lowered for marker in _NON_CHAT_MARKERS)


def _format_price(value: Any) -> str:
    try:
        per_million = float(value) * 1_000_000
    except (TypeError, ValueError):
        return ""
    if per_million < 0:
        return ""
    return f"{per_million:.2f}".rstrip("0").rstrip(".")


def _normalize_mammouth_models(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    models = []
    for item in items:
        model_id = item.get("id") if isinstance(item, dict) else str(item)
        if not model_id or not _is_chat_model(model_id):
            continue
        models.append({"id": model_id, "label": model_id})
    return sorted(models, key=lambda m: m["id"].lower())


def _normalize_openrouter_models(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    models = []
    for item in items:
        model_id = item.get("id", "")
        if not model_id:
            continue
        arch = item.get("architecture") or {}
        outputs = arch.get("output_modalities") or ["text"]
        if "text" not in outputs or not _is_chat_model(model_id.split("/")[-1]):
            continue
        endpoints = item.get("endpoints")
        if endpoints and "/api/v1/chat/completions" not in endpoints:
            continue
        pricing = item.get("pricing") or {}
        free = model_id.endswith(":free") or (str(pricing.get("prompt")) in ("0", "0.0") and str(pricing.get("completion")) in ("0", "0.0"))
        name = item.get("name") or model_id
        if free:
            label = f"{name} — gratuit"
        else:
            prompt_price = _format_price(pricing.get("prompt"))
            completion_price = _format_price(pricing.get("completion"))
            label = f"{name} — ${prompt_price}/${completion_price} par M" if prompt_price and completion_price else name
        models.append({
            "id": model_id,
            "label": label,
            "group": model_id.split("/")[0],
            "free": free,
        })
    return sorted(models, key=lambda m: (m["group"].lower(), m["id"].lower()))


def _request_models(url: str, api_key: str = "") -> list[dict[str, Any]]:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    resp = requests.get(url, headers=headers, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        return data["data"]
    return []


def fetch_models(provider: str | None = None, api_key: str | None = None) -> list[dict[str, Any]]:
    """Return chat-capable models for a provider (cached).

    Mammouth: the authenticated ``/v1/models`` list (models actually usable with
    the key) with the public catalogue as fallback.  OpenRouter: public list.
    Each item: ``{"id", "label", ["group", "free"]}``.
    """
    info = get_provider_info(resolve_provider(provider))
    if api_key is None:
        api_key = load_provider_settings(info["id"]).get("api_key", "")
    key_hash = hashlib.sha256(api_key.encode()).hexdigest()[:16] if api_key else ""
    cache_key = (info["id"], key_hash)
    now = time.time()
    with _models_cache_lock:
        cached = _models_cache.get(cache_key)
        if cached and now - cached[0] < _MODELS_CACHE_TTL:
            return cached[1]

    models: list[dict[str, Any]] = []
    try:
        if info["id"] == "openrouter":
            models = _normalize_openrouter_models(_request_models(info["public_models_url"]))
        else:
            if api_key:
                try:
                    models = _normalize_mammouth_models(_request_models(f"{info['api_base']}/models", api_key))
                except Exception:
                    models = []
            if not models:
                models = _normalize_mammouth_models(_request_models(info["public_models_url"]))
    except Exception:
        models = []

    if models:
        with _models_cache_lock:
            _models_cache[cache_key] = (now, models)
    return models


def clear_models_cache() -> None:
    with _models_cache_lock:
        _models_cache.clear()


# ------------------------------------------------------------------
#  Chat completions
# ------------------------------------------------------------------

def _http_error_message(info: dict[str, Any], status: int, model: str, resp: requests.Response) -> str:
    detail = ""
    try:
        payload = resp.json()
        err = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(err, dict):
            detail = str(err.get("message") or "")
        elif isinstance(err, str):
            detail = err
    except ValueError:
        detail = (resp.text or "")[:200]
    label = info["label"]
    if status == 401:
        msg = f"Clé API {label} invalide (401)."
    elif status == 402:
        msg = f"Crédits {label} insuffisants (402)."
    elif status == 403:
        msg = f"Accès refusé par {label} (403)."
    elif status == 404:
        msg = (f"Modèle « {model} » introuvable ou non disponible pour votre clé {label} (404). "
               "Choisissez un autre modèle dans la liste.")
    elif status == 429:
        msg = f"Limite de requêtes {label} dépassée (429)."
    else:
        msg = f"Erreur {label} ({status})."
    if detail and detail not in msg:
        msg += f" Détail : {detail}"
    return msg


def chat_completion(
    api_key: str,
    model: str,
    prompt: str,
    *,
    provider: str | None = None,
    max_tokens: int = 2000,
    temperature: float | None = None,
    timeout: int = 300,
    lab_step: bool = False,
) -> dict[str, Any]:
    """Send one user message and return ``{success, reply, model, tokens, provider}``."""
    info = get_provider_info(resolve_provider(provider))
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if info["id"] == "openrouter":
        headers["HTTP-Referer"] = "https://github.com/lawiz22/ProjetCITY"
        headers["X-Title"] = "ProjetCITY"
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
    }
    if temperature is not None:
        payload["temperature"] = temperature
    if lab_step and info["id"] == "openrouter":
        # Reasoning and visible output share the same completion budget.
        payload["reasoning"] = {"effort": "low", "exclude": True}
    try:
        resp = requests.post(f"{info['api_base']}/chat/completions", headers=headers, json=payload, timeout=timeout)
        if resp.status_code >= 400:
            return {"success": False, "provider": info["id"],
                    "error": _http_error_message(info, resp.status_code, model, resp)}
        data = resp.json()
        if not isinstance(data, dict):
            return {"success": False, "provider": info["id"], "error": f"Réponse {info['label']} invalide."}
        tokens = (data.get("usage") or {}).get("total_tokens", 0)
        if isinstance(tokens, int) and tokens > 0:
            add_tokens(tokens, info["id"])
        choices = data.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        message = choice.get("message") or {}
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            content = "".join(part["text"] for part in content if isinstance(part, dict)
                              and part.get("type") in ("text", "output_text") and isinstance(part.get("text"), str))
        reply = content.strip() if isinstance(content, str) else ""
        finish = choice.get("finish_reason")
        error = data.get("error") or choice.get("error")
        reason = ""
        if error:
            reason = str(error.get("message") or "Erreur du fournisseur") if isinstance(error, dict) else str(error)
        elif finish == "length" and (lab_step or not reply):
            reason = f"Limite de sortie atteinte ({max_tokens} jetons). Réponse incomplète."
        elif finish in ("content_filter", "error") or (isinstance(message, dict) and message.get("refusal")):
            reason = "Réponse refusée ou interrompue par le fournisseur."
        elif not reply or (lab_step and re.fullmatch(r"```(?:python)?\s*```", reply, re.I)):
            reason = "Aucun texte reçu du modèle."
        if reason:
            usage = f" · {tokens} jetons déclarés" if tokens else ""
            return {"success": False, "provider": info["id"], "tokens": tokens,
                    "error": f"{info['label']} · {model} : {reason}{usage}"}
        return {
            "success": True,
            "provider": info["id"],
            "model": data.get("model", model),
            "reply": reply.strip(),
            "tokens": tokens,
        }
    except requests.exceptions.Timeout:
        return {"success": False, "provider": info["id"], "error": f"Délai d'attente dépassé (timeout {timeout}s)."}
    except requests.exceptions.ConnectionError:
        return {"success": False, "provider": info["id"], "error": f"Impossible de se connecter à {info['host']}."}
    except Exception as exc:
        return {"success": False, "provider": info["id"], "error": str(exc)}


def test_connection(api_key: str, model: str, provider: str | None = None) -> dict[str, Any]:
    """Send a minimal chat completion to verify the API key works."""
    return chat_completion(api_key, model, "Réponds uniquement: OK", provider=provider, max_tokens=10, timeout=30)


def generate_suggestion(api_key: str, model: str, prompt: str, *, max_tokens: int, temperature: float) -> dict[str, Any]:
    """Allow room for reasoning without using the full profile budget."""
    provider = resolve_provider()
    return chat_completion(api_key, model, prompt, provider=provider,
                           max_tokens=1024 if provider == "openrouter" else max_tokens,
                           temperature=temperature, lab_step=True)


def generate_city(
    api_key: str,
    model: str,
    city_input: str,
    prompt_text: str,
    *,
    max_tokens: int = 2000,
    temperature: float = 0.3,
    provider: str | None = None,
    lab_step: bool = False,
) -> dict[str, Any]:
    """Fill ``{CITY_INPUT}`` in the prompt and send it to the active provider."""
    final_prompt = prompt_text.replace("{CITY_INPUT}", city_input)
    if lab_step and resolve_provider(provider) == "openrouter":
        max_tokens = 8000
    return chat_completion(api_key, model, final_prompt, provider=provider, max_tokens=max_tokens,
                           temperature=temperature, lab_step=lab_step)


def load_prompt(name: str) -> str:
    """Load a prompt template from data/prompts/."""
    path = PROMPTS_DIR / name
    if path.exists():
        return path.read_text(encoding="utf-8")
    return ""
