# JARVIS — Canlı ilerleme ve ajan devir kaydı

**Güncelleme:** 10 Aralık 2026 · 01.5 strict JSON ve kaynak sınırı kodlandı; exact CI/PC bekliyor.
**Depo:** `hamdkose-ctrl/Jarvis-V3` — gizli, ID 1490690572.
**Yetki:** AGENTS.md çalışma usulü; ARCHITECTURE.md mimari; ROADMAP.md tek sıra. Bu belge canlı kayıt, runtime hafızası değildir.

## 1. İlk okunacak özet

| Alan | Gerçek durum |
|---|---|
| Aktif aşama | 01 — Ortak veri sözleşmeleri |
| Aktif alt görev | 01.5 — JSON ve şema sınırı |
| Tamamlanan | 10/154 alt görev; 1/31 aşama (01.1–01.4 dalda kabul) |
| 00 kabul | [PR #2](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2) merged; exact kabul head `e9a0bc882ed3186ed7673c10755a76c0ab9d0103`, merge/main `4cc0debf1b4d60f033e97fb3b490b296ba5117ae` |
| CI/PC | 01.4 exact `1db5b8acff3f6119aabf6929484546b2619f33b3`; [CI 48596274859](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48596274859), [iş PC PASS](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3#issuecomment-7593450648); 28 PASS + 1 beklenen skip, exit 0. Yeni head tekrar kabul ister. |
| Teknoloji | CPython 3.14 x64 normal GIL, uv 0.13.13, SQLite 3.50.4 rollback (WAL kapalı), asyncio. |
| Sıradaki | 01.5 çapraz denetim, exact Windows CI ve iş PC kabulü; sonra PR #3 kapanışı. |

## 2. Aktif uygulama kartı — 01.5

**Amaç:** Tek katı sürümlü JSON sözleşme sınırı ve güvenilir giriş kapsamı; mevcut ortak veri türlerini kullan, ikinci router/otorite yaratma. **Önkoşul:** 01.4 exact CI ve fiziksel PC PASS. **Sahip:** ortak wire codec ve mevcut yerel giriş adaptörü. **Dosyalar:** src/jarvis/wire.py, request.py, __main__.py, tests/test_wire.py, scripts/validate_windows.py. **Kapsam dışı:** gerçek model çağrısı, remote kimlik doğrulama, hesap deposu, Core yetkilendirme, Worker/GoalState/Scheduler.
1. RequestOrigin: güvenilir adaptörün belirlediği owner/profile/session/source ve seçili referanslar. CLI tek yerel profil ve text kaynağıyla aynı Request'i üretir; JSON request decode aynı kapsamla uyuşmalıdır. JSON kendiliğinden kimlik, yetki veya yeni referans üretemez.
2. Tek v1 JSON envelope: kind/schema_version/payload, beklenen alanlar tam; duplikat anahtar, bilinmeyen/eksik alan, yanlış sürüm/tip, NaN/Infinity reddi. Açık türler, enumlar, UTC, tuple ve ContextReference dönüşümü. BrainDecision/ExpertProposal wire'da yalnız request_id; decode güvenilir orijinal Request'i bağlar. Referansların kaynağı güvenilir çağıran tarafından verilen mevcut koleksiyon (uydurulmuş file/account dahil reddedilir); katalog bilinmeyen araç/alan/uzman ve yanlış argümanı reddeder. Uzman kimliği beklenen uzmanla eşleşir.
3. WorkerResult/RuntimeEvent wire: beklenen güvenilir Correlation eşitliği, sonuçta beklenen Capability ve sonuç tipi; evidence referansı kayıtlı olmalı. Teşhis JSONL, wire içeriğini loglamaz. Şema doğrulama gerçek yetki/etki kanıtı değildir. Core gerçek risk, hesap ve effect doğrulaması 05/08/11.
4. Round-trip ve bozuk/veri sahteciliği testleri; mevcut gerçek CLI davranışı korunur. Düz/ters/çapraz bağımlılık ve tek giriş denetimi; exact Windows CI ve iş PC; PR #3 kullanıcı yetkisiyle kabul sonrası merge. 02 başlamaz.
**Risk:** Gerçek provider/hesap/worker yok; bilinen referans koleksiyonu güvenilir adaptör/registry girdisi, kimlik doğrulaması veya evidence gerçekliği değil. **Sonraki kesin işlem:** exact head CI/PC ve 01 çapraz denetim; merge yetkisi ve kanıt.

## 3. Checkpoint ve kuruluş kapanışı

- 01.5-01: tek wire.py v1 codec, açık mesaj türleri, katı alan/sürüm/enum/JSON kontrolü ve duplicate key reddi. RequestOrigin gerçek CLI girişine bağlandı; JSON owner/profile/source/session ve referans scope güvenilir adaptörden kontrol edilir. Brain/uzman yalnız request_id gönderir, orijinal Request bağlanır; capability/domain/expert/argüman/referans kontrolü aynı katalogdan. Worker sonucu beklenen correlation/capability ve tip ile, event beklenen correlation/source ile kontrol edilir. Metadata outbound-only; wire özel içerik loglanmaz. Bilinen referans, kimlik ve execution scope güvenilir çağırandan alınır; gerçek auth/izin/effect Core/registry sonraki aşama. Dört gerekli wire testi eklendi; Windows CI/PC henüz ölçülmedi. 10/154.

- 01.4-03: [CI](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48596274859) ve [iş PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3#issuecomment-7593450648) exact `1db5b8acff3f6119aabf6929484546b2619f33b3`; 28 PASS + 1 beklenen skip, exit 0. 01.4 kabul edildi; 01.5 aktif.

- 01.4-01: Correlation, GoalIdentity/GoalLifecycle, WorkerResult/ResultStatus/EffectState, RuntimeProblem, Progress, RuntimeEvent eklendi. Goal/plan/step/attempt kimlik şekli ve owner/profile tutarlılığı; başarı/kısmi evidence zorunlu, unknown effect ayrı, hata kodu. Ortak ContractValue ve ValueKind ile argüman/sonuç şekli tek yerde; gerçek katalog sonucu/kanıt/yetki kabulü Core'da. CLI record() RuntimeEvent.log_fields ile aynı JSONL alanlarını yazar, raw içerik yok. Gerçek Worker, kalıcı GoalState, lease/reducer, ikinci logger yok. 3 yeni gerekli davranış testi; önceki gerçek CLI regresyonu korunuyor. Yeni CI/PC henüz ölçülmedi; 9/154.

- 01.3-03: [CI](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48594434523) ve [iş PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3#issuecomment-7593247680) exact `0e0d3621b53ba7c755610939e85d279512fb9fd7`; 25 PASS + 1 beklenen skip, exit 0. 01.3 kabul edildi; 01.4 aktif.

- 01.3-01: CapabilityHub, Capability, ArgumentSpec, CapabilityCard ve tip/destek/etki enumları eklendi. Kısa kart aynı kayıt, ayrıntılı şema get, Brain/uzman ortak ActionProposal validate. Bilinmeyen/kapalı araç ve eksik/yanlış/fazla argüman reddi; integer/bool ayrımı ve referans türü. Varsayılan boş katalog, sahte üretim araçları veya router yok. Statik destek ve şema, gerçek sağlık/izin/başarı kanıtı değil. 3 sözleşme testi zorunlu suite'e eklendi; yeni CI/PC henüz ölçülmedi. 8/154.

- 01.2-03: [CI](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48592448501) ve [iş PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3#issuecomment-7593015002) exact `5a58416198fad7cae19463728a7920455db1cd46`; 22 PASS + 1 beklenen skip, exit 0. 01.2 kabul edildi; 01.3 aktif.

- 01.2-01: BrainDecision, ExpertProposal, ActionProposal, Argument, enum sözleşmeleri eklendi. Request nesnesi korunur; aynı eylem teklifi her iki yol için; çözülmemiş/uygunsuz direct öneri reddedilir. Referanslar gerçeklik/yetki kanıtı değildir; katalog ve Core doğrulaması henüz yok. Paylaşılan metin/referans şekil doğrulayıcıları tek sahipte. 3 davranış testi ortak koşucuda zorunlu; yeni Windows CI/PC henüz ölçülmedi. Model/araç/yürütme eklenmedi. 7/154.

- 01.1-03: [exact CI](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48589828561) ve [iş PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3#issuecomment-7592731023) aynı `0ac5482136f23bdf028e6c03e0ff7d2a92212d25`, 19 PASS + 1 skip, exit 0. 01.1 dalda kabul; 01.2 aktif. 7/154.

- 01.1-01: ortak frozen Request, RequestSource, ContextReference, UIInput eklendi; gerçek CLI her dolu satırda tek Request üretir, aynı kimliği olay ve kullanıcı yanıtına taşır. Ham metin/bağlam loglanmaz. Yerel owner etiketi yalnız mevcut OS kullanıcı kapsamı, izin kararı değil. Henüz tipli UI çalıştırma veya JSON sınırı yok. 3 sözleşme testi ve mevcut CLI kaynağı kontrolü zorunlu suite içinde; eski testler korunuyor. Windows CI ve iş PC henüz yeni head için ölçülmedi. Ayrı runtime bağımlılığı veya ikinci giriş yok. 6/154 kabul sayısı korunur.

### Kuruluş kapanışı ve kanıtlar

- 00.1 [5e96aa5c](https://github.com/hamdkose-ctrl/Jarvis-V3/commit/5e96aa5c6ab44f987714061275701c6e9636de05), dört belge; 00.2 [PR #1](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/1). 00.3–00.4 kilitli kurulum ve ilk CLI, ev PC geliştirme PASS.
- 00.5 [manuel PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7587326987), zamanlayıcı yeni deneme yukarıda; [yanlış SHA ve görev restart](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7588552367), [ayrı süreç kilidi/zorla sonlandırma](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7589965994), [eksik rapor](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7591234560), [bağımsız ajan](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7588953364) gerçek kayıt uyuşmazlığı ve engel fark etti. [Kapanış kararı](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7592246236). Ayrı yapay devir eksik-kanıt enjeksiyonu yapılmadı; tam Windows reboot ve bütün koşucu kesintisi/kalıntı temizliği 29 dayanıklılık kapsamında ÖLÇÜLEMEDİ. Eski iki görev disabled, yeni V3 görevi interactive limited, 5 dk; exact yerel kullanıcı onayı olmadan yeni SHA çalışmaz.
- 00.6 [iş PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7591508068): Python 3.14.11, 93 ms, 13.98 MiB working set, 8.99 MiB private, 15.69 GiB/12 CPU; geçici ölçüm klasörü temizliği hata verdi. [Ev PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7592094044): 3.14.7, 127 ms, 15.91 MiB, 9.43 MiB private, 61.69 GiB/32 CPU. İki cihaz 5 s boşta %0 CPU, EOF exit 0. Ayrı referans, sabit sınır değil. Önceki ayrıntılar PR #2 ve git geçmişinde.

## 4. Devir ve kabul

AGENTS.md protokolü geçerli. Yeni ajan gerçek main/PR/HEAD ve kanıtı kontrol eder, aktif kartı seçer. Yeni head için eski PASS kullanılmaz. Her checkpoint değişiklik/neden/dosya, gerçek kanıt, kalan risk ve sonraki kesin adımı içerir. Kapanışta test edilmiş HEAD sırf rapor için değiştirilmez; PR yorumu kanıtı ve sonraki checkpoint uzlaştırması kullanılır.
