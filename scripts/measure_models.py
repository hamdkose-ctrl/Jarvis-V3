"""Explicit live, synthetic model-class comparison; not Windows acceptance or Brain quality proof."""

import argparse
import asyncio
import json
import subprocess
import sys
from datetime import datetime, timezone
from time import perf_counter
from uuid import uuid4

from jarvis.__main__ import profile_owner, ProfileInUse
from jarvis.paths import development_profile
from jarvis.providers.provider import (
    MessageRole, ModelAccess, ModelCall, ModelClass, ModelMessage, OutputMode, ProviderError,
)
from jarvis.providers.provider_catalog import provider_hub
from jarvis.request import RequestOrigin, RequestSource


# Small, synthetic comparison. No live web, actual BrainDecision, execution or private data.
CASES = (
    ("B1", ModelClass.BRAIN,
     "Sadece JSON: {eylem,hedef,yuzde}. İstek: Ekran biraz karanlık kaldı; yüzde 65 yap, sesime dokunma. "
     "eylem 'ayarla', hedef 'parlaklik' veya 'ses', yuzde sayısal olsun.",
     {"eylem": "ayarla", "hedef": "parlaklik", "yuzde": 65}),
    ("R1", ModelClass.RESEARCH,
     "Varsayımsal iki kaynak: A, 2024'te 80 başvurunun 20'si kabul edildi diyor. "
     "B, 2025'te 120 başvurunun 36'sı kabul edildi diyor. Yalnız bu verilerden iki kabul oranını "
     "yüzde olarak ve hangisinin yüksek olduğunu bul. JSON: {a,b,yuksek}; yuksek A veya B, a ve b sayı.",
     {"a": 25, "b": 30, "yuksek": "B"}),
    ("H1", ModelClass.TEACHER,
     "Öğrenci 3/4 ile 2/3'ü toplarken paydaları da topluyor. Ortak en küçük paydayı, doğru "
     "sonucun sadeleşmiş payını ve paydasını ve hatanın türünü belirle. JSON: "
     "{ortak,pay,payda,hata}; hata 'paydalari_toplama' veya 'carpma'.",
     {"ortak": 12, "pay": 17, "payda": 12, "hata": "paydalari_toplama"}),
    ("M1", ModelClass.MATH,
     "Bir ürün 800 TL. Önce yüzde 25 zam, sonra yeni fiyattan yüzde 20 indirim yapılıyor. "
     "Son fiyat ve ilk fiyata göre net yüzde değişim nedir? JSON: {fiyat,degisim}; ikisi de sayı.",
     {"fiyat": 800, "degisim": 0}),
    ("C1", ModelClass.CODE,
     "Python kodu: a=[1,2]; b=a; b.append(3); c=a[:]; c.pop(). "
     "Kodu çalıştırmadan a,b,c'nin son değerlerini ve a ile b aynı nesne mi belirt. "
     "JSON: {a,b,c,ayni}; listeler sayı, ayni boolean.",
     {"a": [1, 2, 3], "b": [1, 2, 3], "c": [1, 2], "ayni": True}),
)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


async def compare(profile, sha):
    hub = provider_hub()
    routes = [route for route in hub.routes() if route.access is ModelAccess.FREE_REMOTE]
    origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT)
    print(json.dumps({"event": "comparison.started", "sha": sha, "cases": len(CASES),
                      "routes": [route.provider_id for route in routes],
                      "scope": "synthetic_json_smoke_no_fallback"}, ensure_ascii=True), flush=True)
    for case_id, task_class, prompt, expected in CASES:
        for route in routes:
            request = origin.create(uuid4().hex, datetime.now(timezone.utc), text=prompt)
            call = ModelCall(request, (
                ModelMessage(MessageRole.SYSTEM, "Türkçe talimatı izle. Yalnız istenen JSON nesnesini ver."),
                ModelMessage(MessageRole.USER, prompt),
            ), OutputMode.JSON, task_class)
            row = {"case": case_id, "class": task_class.value, "provider": route.provider_id,
                   "model": route.model_id}
            started = perf_counter()
            try:
                reply = await hub.generate(call, profile=profile, provider_id=route.provider_id,
                                           model_id=route.model_id, allow_alternative=False)
                row["status"] = "pass" if canonical(json.loads(reply.text)) == canonical(expected) else "wrong"
                row.update(reply.usage.fields())
            except ProviderError as error:
                row.update(status="unmeasured", problem=error.problem.value)
                if error.retry_after is not None:
                    row["retry_after_s"] = error.retry_after
            row["duration_ms"] = round((perf_counter() - started) * 1000, 3)
            print(json.dumps(row, ensure_ascii=True), flush=True)
    print(json.dumps({"event": "comparison.finished", "sha": sha}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-free", action="store_true",
                        help="Send only the fixed synthetic examples to configured Free providers.")
    args = parser.parse_args()
    if not args.run_free:
        parser.error("Explicit --run-free is required.")
    if sys.platform != "win32":
        parser.error("Windows required.")
    try:
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        if subprocess.check_output(["git", "status", "--porcelain"], text=True).strip():
            parser.error("Clean checkout required.")
        profile = development_profile()
        with profile_owner(profile):
            asyncio.run(compare(profile, sha))
    except (ProfileInUse, RuntimeError, OSError, subprocess.CalledProcessError, ValueError):
        print("comparison.failed: local setup/profile unavailable", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
