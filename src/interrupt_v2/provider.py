"""Explicit custom-provider profiles, separate from ChatGPT account bindings."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import tomllib
from urllib.parse import urlsplit

from .dispatch import WrongTarget
from .runner import save


def settings(source):
    config = tomllib.loads(source.read_text(encoding="utf8"))
    name = config["model_provider"]
    entry = config["model_providers"][name]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", name) or name == "openai":
        raise ValueError("expected a named third-party provider")
    url = urlsplit(entry["base_url"])
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.query or url.fragment):
        raise ValueError("expected a provider HTTPS URL without embedded credentials")
    if entry.get("requires_openai_auth") or entry.get("wire_api", "responses") != "responses":
        raise ValueError("expected an independent Responses API provider")
    allowed = {"name", "base_url", "wire_api", "requires_openai_auth", "experimental_bearer_token",
               "env_key", "http_headers", "env_http_headers"}
    if entry.keys() - allowed:
        raise ValueError("unsupported provider options; refusing partial configuration")
    token = entry.get("experimental_bearer_token") or os.environ.get(entry.get("env_key", ""))
    if not token:
        raise ValueError("provider credential unavailable in the service environment")
    headers = dict(entry.get("http_headers", {}))
    for header, key in entry.get("env_http_headers", {}).items():
        headers[header] = os.environ[key]
    if any(not re.fullmatch(r"[a-zA-Z0-9_-]+", k) or k.lower() in ("authorization", "host")
           for k in headers):
        raise ValueError("unsupported provider header")
    return name, entry["base_url"].rstrip("/"), token, headers, config


def revision(source, salt):
    name, url, token, headers, config = settings(source)
    payload = json.dumps([name, url, token, headers], sort_keys=True).encode()
    return (hmac.digest(salt.encode(), payload, "sha256").hex(),
            (name, url, token, headers, config))


def configure(home, source):
    source = Path(source).expanduser().resolve(strict=True)
    salt = secrets.token_hex(32)
    digest, _ = revision(source, salt)
    # A fresh random generation invalidates previous bindings on explicit reconfiguration.
    save(home / "provider.json", dict(source=str(source), salt=salt, revision=digest,
                                      generation=secrets.token_hex(24)))
    return {"identity": "provider_profile", "requires_session_restart": True}


def prepare(home):
    selection = home / "provider.json"
    if not selection.exists():
        return [], {}, None
    profile = json.loads(selection.read_text(encoding="utf8"))
    digest, data = revision(Path(profile["source"]), profile["salt"])
    if not hmac.compare_digest(digest, profile["revision"]):
        raise ValueError("provider changed; select the provider again and create fresh bindings")
    name, url, token, headers, config = data
    prefix = "model_providers." + name + "."
    env = {"INTERRUPT_PROVIDER_KEY": token}
    overrides = {"model_provider": name, "model": config["model"], prefix + "name": name,
                 prefix + "base_url": url, prefix + "env_key": "INTERRUPT_PROVIDER_KEY",
                 prefix + "wire_api": "responses", prefix + "requires_openai_auth": False}
    for i, (header, value) in enumerate(sorted(headers.items())):
        key = "INTERRUPT_PROVIDER_HEADER_" + str(i)
        env[key] = value
        overrides[prefix + "env_http_headers." + header] = key
    overrides["shell_environment_policy.exclude"] = ["INTERRUPT_PROVIDER_*"]
    if config.get("model_catalog_json"):
        overrides["model_catalog_json"] = config["model_catalog_json"]
    args = []
    for key, value in overrides.items():
        args.extend(["-c", key + "=" + json.dumps(value, ensure_ascii=False)])
    return args, env, dict(id=name, url=url, generation=profile["generation"])


async def identity(client, info, thread=None):
    custom = info.get("provider")
    if custom:
        providers = await client.request("modelProvider/list")
        provider = custom["id"]
        match = [p for p in providers["data"] if p["id"] == provider]
        if (providers["defaultProviderId"] != provider or len(match) != 1 or
                (match[0].get("baseUrl") or "").rstrip("/") != custom["url"] or
                (thread is not None and thread.get("modelProvider") != provider)):
            raise WrongTarget
        return "profile:" + custom["generation"]
    sessions = await client.request("accountSession/list", refreshWorkspaceMetadata=False)
    active = [s for s in sessions["sessions"] if s["isActive"]]
    if len(active) != 1:
        raise WrongTarget
    user, workspace = active[0].get("userId"), active[0].get("selectedWorkspaceAccountId")
    if not user or not workspace:
        raise WrongTarget
    return hashlib.sha256(json.dumps([user, workspace]).encode()).hexdigest()
