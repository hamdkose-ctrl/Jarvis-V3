# JARVIS — Canlı ilerleme ve ajan devir kaydı

**Güncelleme:** 10 Aralık 2026 · 02.1 ve otomatik PC aktarımı kabul edildi; 02.2 aktif.
**Depo:** `hamdkose-ctrl/Jarvis-V3` — gizli, ID 1490690572.
**Yetki:** AGENTS.md çalışma usulü; ARCHITECTURE.md mimari; ROADMAP.md tek sıra. Bu belge canlı kayıt, runtime hafızası değildir.

## 1. İlk okunacak özet

| Alan | Gerçek durum |
|---|---|
| Aktif aşama | 02 — Model ve sağlayıcı |
| Aktif alt görev | 02.2 — İlk gerçek model bağlantısı |
| Tamamlanan | 12/154 alt görev; 2/31 aşama |
| 00 kabul | [PR #2](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2) merged; exact kabul head `e9a0bc882ed3186ed7673c10755a76c0ab9d0103`, merge/main `4cc0debf1b4d60f033e97fb3b490b296ba5117ae` |
| 01 kabul | [PR #3](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3) merged; exact kabul head `3a418dccf8cfdfb91a5ef202e150ccb4e55caed9`, merge/main `528c51738e8988a37ebc2254d7c9c80b699cea45`, diff boş. |
| CI/PC | 02.1 exact `673c0e414949ffa7a4d6d5a1afc082c2e633bf02`, [CI 48608153749](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48608153749), [otomatik iş PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/4#issuecomment-7595433168); 37 PASS + 1 beklenen skip, exit 0, 8/8 aşama. |
| Teknoloji | CPython 3.14 x64 normal GIL, uv 0.13.13, SQLite 3.50.4 rollback (WAL kapalı), asyncio. |
| Sıradaki | 02.2 yerel ilk model adaptörü, gerçek HTTP ve canlı Türkçe ölçümü. |

## 2. Aktif uygulama kartı — 02.2

**Amaç:** İlk gerçek model bağlantısı; aynı ProviderHub üzerinden gerçek Türkçe metin ve JSON format isteği, iptal/timeout, açık erişim hatası. **Önkoşul:** 02.1 ve otomatik fiziksel kabul exact `673c0e414949ffa7a4d6d5a1afc082c2e633bf02` PASS. **Sahip:** model adaptörü, mevcut tek CLI giriş. **Dosyalar:** src/jarvis/ollama_adapter.py, provider.py, __main__.py, tests/test_ollama_adapter.py, scripts/validate_windows.py. **Kapsam dışı:** Brain/intent/araç, model seçimi algoritması, retry/fallback (02.3), streaming UI (ses ve UI daha sonra), otomatik servis/model kurulumu, ücretli rota.
1. İlk aday yerel Ollama + qwen2.5:3b (yaklaşık 1.9 GB model dosyası; [model](https://ollama.com/library/qwen2.5), Qwen lisansı; kişisel deney, dağıtım kararı değil). [chat API](https://docs.ollama.com/api/chat), [model bilgi](https://github.com/ollama/ollama/blob/main/docs/api.md), [cloud kapatma](https://docs.ollama.com/faq#how-can-i-disable-ollamas-cloud-features), [Windows curl](https://learn.microsoft.com/en-us/windows/curl/). Yerel ilk dilim API anahtarı ve ücret riski olmadan bağlantı ölçer. Cloudflare/Groq/Gemini adayları korunur; gerçek ilk model başarısı henüz ölçülmedi, iş PC yerel model ve GPU durumu bilinmiyor.
2. Tek geliştirici kaydı, açık CLI --model ile opt-in. Varsayılan mevcut bağlantısız giriş korunur; model seçilmedikçe ağ isteği yok. Loopback IP, sabit API yolları, remote model metadata reddi, yerel GGUF bilgi kontrolü; cloud devre dışı olan güvenilir yerel Ollama şartı. Otomatik model indirme/başlatma yok. Windows sistem curl.exe, shell yok, payload stdin, proxy/redirect yok, toplam timeout, iptalde istemci process kapatılır. Sunucunun inference durması ayrıca ölçülür, istemci iptali başarı sayılmaz. Yeni Python paketi yok.
3. Model mesajı/yanıtı mevcut ModelCall/Reply; tamamlanmamış/yanlış model/bozuk yanıt açık hata, JSON formatı istenir; asıl Brain strict wire doğrulaması 04'te. Tek CLI request→hub→adapter→reply, yalnız güvenli teşhis; model çıktısı asistan metni, araç yürütmez. 
4. Gerçek Windows loopback HTTP fixture ile transport, text/JSON, remote reddi, timeout ve cancellation; test double model yanıtı canlı LLM kanıtı değildir. Exact Windows CI/otomatik PC; sonrasında gerçek kurulu yerel modelle serbest Türkçe ve gerçek gecikme, gerekirse kullanıcı kontrollü ilk model kurulumu. 02.3 başlamaz, 02.2 gerçek model erişimi eksikken tamamlanmış sayılmaz.
**Risk:** Ollama/cloud kapalı kurulum ve model mevcut değilse canlı kabul ENGELLİ; yalnız test sonucu PASS sayılır. **Sonraki kesin işlem:** tek yerel adapter ve mevcut CLI bağlantısı.

## 3. Checkpoint ve kuruluş kapanışı

- 02.1-04/00.5-autoaccept: [CI](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48608153749), [otomatik iş PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/4#issuecomment-7595433168), exact `673c0e414949ffa7a4d6d5a1afc082c2e633bf02`. Kullanıcı tek sefer dış kurulum yaptı, GH CLI hamdkose-ctrl doğrulandı. Request 91d59224c8c05b42927007673cce8831, attempt a2f11c973bc84533803150c24106a0db; 17:58:47.386258–17:59:08.853575 UTC, dış 21468 ms iç 14944 ms. 37 PASS + 1 beklenen skip, 0 hata, exit 0, 8 aşama. Otomatik gerçek PC raporu 17:59:16 UTC PR'a ulaştı. 02.1 dalda kabul; 12/154, 2/31. Dış watcher kurulu SHA sabit, kendini güncellemez.

- 00.5-autocode: mevcut pc_watcher.py tek kilit/Job Object/runner korunarak opt-in auto.json ile GitHub CLI discovery/publish eklendi. Repo ID/owner/PR/base/branch/workflow/exact SHA/latest success/artifact filtresi, deterministik istek, terminal rapor tekrarı yerine yayın retry, stale sonuçta dur, özel payload yayınlama yok. İki zorunlu test: yanlış scope/latest CI/artifact ve gerçek cached terminal yolunda yayın hatası/retry/stale. Dış kurulum ve canlı GitHub aktarımı henüz yok. CLI yetkilendirmesi ve bir defalık kullanıcı kurulumu gerekli. 02.1 ve otomasyon aynı yeni SHA ile doğrulanacak.

- 00.5-autoplan: kullanıcı sürekli otomatik kabul aktarımını istedi. AGENTS kapsamı güncellendi; exact SHA ve kullanıcı merge kuralı korunuyor. 02.1 eski head CI PASS tek başına kabul değil; yeni head yeniden CI/PC ister.

- 02.1-03: provider.py tek ModelAdapter async generate, ModelCall/Reply, developer-owned ProviderHub bindings, local/free_remote access ve tek route lookup, hata kodu; Request korunur, profile mismatch/eksik anahtar/uydurma rota reddedilir, fallback yok. credentials.py gerçek Windows kullanıcı DPAPI ve profile/provider entropy, atomik şifreli depo; global env yok. Yeni paket yok, CLI henüz model çağırmaz, kayıt boş. Ücretsiz/yerel tanımı geliştirici seçimi, gerçek servis koşulu/hesap/sağlık 02.2 doğrulaması gerektirir. Windows testlerinde sentetik sır, ayrı geçici profil, DPAPI roundtrip ve çapraz dosya kopyasının reddi, test-only adapter. Üç zorunlu test, henüz exact CI/PC sonucu yok. Aynı OS kullanıcısı içinde güvenilir adapter profil seçimi varsayılır; kötü amaçlı aynı kullanıcı koduna karşı sandbox veya remote authentication değildir. 11/154.

- 02.1-02 uygulama ayrıntısı: [Windows CryptProtectData](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata) ve [CryptUnprotectData](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptunprotectdata) kullanıcı kapsamı ve optional entropy ile profil/provider bağlama. UI forbidden, machine-wide flag yok, atomik şifreli dosya; gerçek Windows testinde yalnız sentetik anahtar ve geçici profil. Tek async generate arayüzü, explicit developer bindings ve ücretsiz/yerel erişim türü; boş üretim kaydı, gerçek sağlayıcı/health iddiası yok. Yeni paket yok.

- 02.1-01: kullanıcı OpenRouter'ı gereksiz buldu; aktif adaylardan çıkarıldı. Cloudflare Workers AI Free aday olarak eklendi. Aktif adaylar: Ollama (yerel), Groq, Gemini, Cloudflare Workers AI; Bilge yayımlanınca ölçüm adayı. Ücretli kullanım ve otomatik yükseltme yok. Henüz provider kodu/gerçek erişim yok; yalnız belge değişikliği, 11/154.

- 01 kapanış: [çapraz denetim ve CI](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3#issuecomment-7593581617), [gerçek PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3#issuecomment-7593662947), [kullanıcı merge onayı](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3#issuecomment-7593689613); exact `3a418dccf8cfdfb91a5ef202e150ccb4e55caed9`, merge `528c51738e8988a37ebc2254d7c9c80b699cea45`, main karşılaştırması boş. 01.1–01.5 tamamlandı. Gerçek model/Worker/yetki henüz yok; 11/154, 2/31.
- 02.1-00: resmî ücretsiz/yerel aday belgeleri okundu ve cihaz ölçüm referansı uzlaştırıldı. Gerçek provider erişimi/kalite, kurulu model ve GPU ölçülmedi; çalışma kodu henüz yok. Bu belge checkpoint'i 02.1 kabulü değildir.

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
