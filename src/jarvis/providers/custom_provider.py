"""Explicit one-request custom text API settings, using the existing provider hub."""

import argparse
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from getpass import getpass, GetPassWarning
import json
import re
import sys
from uuid import uuid4
import warnings

from jarvis.brain import BrainContractError, decide
from jarvis.capability import CapabilityHub
from jarvis.catalog import Catalog
from jarvis.recall.context import ConversationContext
from jarvis.credentials import ProfileSecrets
from jarvis.providers.openai_chat import chat_payload, chat_reply
from jarvis.providers.provider import (MessageRole, ModelAccess, ModelCall, ModelClass, ModelMessage,
                       ModelRoute, OutputMode, ProviderError, ProviderProblem)
from jarvis.providers.provider_http import CustomChatEndpoint, post_json, valid_bearer
from jarvis.request import RequestOrigin, RequestSource

ROLES = tuple(role for role in ModelClass if role not in (ModelClass.VISION, ModelClass.EMBEDDING))
FLAGS = ("--configure-custom-api", "--list-custom-apis", "--remove-custom-api", "--use-custom-api")
TOKEN_FIELDS = ("max_tokens", "max_completion_tokens")


def _details(role, base, model, token_field):
    if (not isinstance(role, ModelClass) or role not in ROLES
            or type(model) is not str or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+-]{0,159}", model) is None
            or (token_field is not None and token_field not in TOKEN_FIELDS)):
        raise ValueError("invalid custom API settings")
    endpoint = CustomChatEndpoint(base)
    return endpoint, token_field or ("max_completion_tokens" if endpoint.url.startswith(
        "https://api.openai.com/") else "max_tokens")


@dataclass(frozen=True, slots=True)
class CustomAPI:
    role: ModelClass
    base: str
    model: str
    key: str = field(repr=False, compare=False)
    token_field: str | None = None
    endpoint: CustomChatEndpoint = field(init=False)

    def __post_init__(self):
        endpoint, token_field = _details(self.role, self.base, self.model, self.token_field)
        if (not valid_bearer(self.key) or self.key in self.base or self.key in endpoint.url
                or self.key in self.model):
            raise ValueError("invalid custom API credential")
        object.__setattr__(self, "endpoint", endpoint)
        object.__setattr__(self, "token_field", token_field)

    @property
    def route(self):
        return ModelRoute("custom-" + self.role.value, self.model, ModelAccess.CUSTOM_REMOTE)

    def encode(self):
        return json.dumps({"base": self.endpoint.url, "model": self.model, "key": self.key,
                           "token_field": self.token_field},
                          ensure_ascii=True, separators=(",", ":"))

    @classmethod
    def decode(cls, role, value):
        settings = json.loads(value)
        if type(settings) is not dict or set(settings) not in ({"base", "model", "key"}, {"base", "model", "key", "token_field"}):
            raise ValueError("invalid custom API record")
        return cls(role, **settings)

    async def generate(self, route, call, *, credential):
        try:
            current = self.decode(self.role, credential)
        except (ValueError, TypeError, RecursionError):
            raise ProviderError(ProviderProblem.CREDENTIAL_STORE) from None
        if (route != self.route or call.task_class is not self.role or current.endpoint != self.endpoint
                or current.model != self.model or current.token_field != self.token_field):
            raise ProviderError(ProviderProblem.CREDENTIAL_STORE)
        keys = (self.key, current.key)
        if any(key in message.text for key in keys for message in call.messages):
            raise ProviderError(ProviderProblem.SENSITIVE_INPUT)
        result = await post_json(self.endpoint, chat_payload(route, call, token_field=self.token_field),
                                 timeout=30, credential=current.key)
        reply = chat_reply(route, call, result)
        # Brain JSON may escape parts of the key. Inspect the decoded form too.
        text = (json.dumps(json.loads(reply.text), ensure_ascii=False)
                if call.output is OutputMode.JSON else reply.text)
        if any(key in reply.text or key in text for key in keys):
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        return reply


def load_custom(profile, role):
    record = ProfileSecrets(profile).read("custom-" + role.value)
    return CustomAPI.decode(role, record) if record is not None else None


def custom_args(argv):
    parser = argparse.ArgumentParser(description="JARVIS özel API", allow_abbrev=False)
    role_names = [role.value for role in ROLES]
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument(FLAGS[0], dest="configure", choices=role_names)
    actions.add_argument(FLAGS[1], dest="show", action="store_true")
    actions.add_argument(FLAGS[2], dest="remove", choices=role_names)
    actions.add_argument(FLAGS[3], dest="use", choices=role_names)
    parser.add_argument("--api-base")
    parser.add_argument("--model")
    parser.add_argument("--token-field", choices=TOKEN_FIELDS)
    args = parser.parse_args(argv)
    if args.configure and not (args.api_base and args.model):
        parser.error("Kayıt için --api-base ve --model gerekli.")
    if not args.configure and any(value is not None for value in (args.api_base, args.model, args.token_field)):
        parser.error("Adres ve model yalnız kayıt sırasında seçilir.")
    return args


def custom_cli(profile, args):
    from jarvis.providers.provider_catalog import provider_hub

    secrets = ProfileSecrets(profile)
    if args.show:
        rows = []
        for role in ROLES:
            cfg = load_custom(profile, role)
            if cfg is not None:
                rows.append({"role": role.value, "endpoint": cfg.endpoint.url, "model": cfg.model,
                             "token_field": cfg.token_field})
        print(json.dumps(rows, ensure_ascii=False))
        return 0
    if args.remove:
        secrets.delete("custom-" + args.remove)
        print("JARVIS: Özel API kaydı yerel profilden kaldırıldı.")
        return 0
    if args.configure:
        _details(ModelClass(args.configure), args.api_base, args.model, args.token_field)
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            key = getpass("Özel API anahtarı (gizli): ")
        cfg = CustomAPI(ModelClass(args.configure), args.api_base, args.model, key, args.token_field)
        secrets.write(cfg.route.provider_id, cfg.encode())
        print("JARVIS: Özel API şifreli kaydedildi. İstek gönderilmedi.")
        return 0
    cfg = load_custom(profile, ModelClass(args.use))
    if cfg is None:
        print("JARVIS: Bu görev için özel API kaydı yok.", file=sys.stderr)
        return 1
    print(f"JARVIS: Ücretli olabilir. Bir istek: {cfg.endpoint.url} · {cfg.model}. Özel bilgi yazma.",
          file=sys.stderr, flush=True)
    text = sys.stdin.readline(8193)
    if len(text) > 8192 or not text.strip():
        raise ValueError("invalid custom API input")
    origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT)
    request = origin.create(uuid4().hex, datetime.now(timezone.utc), text=text.strip())
    hub = provider_hub(custom_selection=cfg)
    try:
        if cfg.role is ModelClass.BRAIN:
            catalog = Catalog(CapabilityHub())
            ctx = ConversationContext(uuid4().hex, request, (), ())
            turn = asyncio.run(decide(hub, profile, ctx, catalog, route=cfg.route))
            print(turn.reply_text or "JARVIS: Görev önerisi alındı. İşlem yapılmadı.")
        else:
            call = ModelCall(request, (ModelMessage(MessageRole.USER, text.strip()),), task_class=cfg.role)
            reply = asyncio.run(hub.generate(call, profile=profile,
                                provider_id=cfg.route.provider_id, model_id=cfg.route.model_id))
            print(reply.text)
    except (ProviderError, BrainContractError):
        print("JARVIS: Özel API yanıtı alınamadı veya doğrulanamadı. Tekrar gönderilmedi.", file=sys.stderr)
        return 1
    return 0
