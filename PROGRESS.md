# JARVIS — Canlı ilerleme ve ajan devir kaydı

**Güncelleme:** 10 Aralık 2026 · 01.1 Request uygulanmış; exact Windows CI ve PC kabulü bekliyor.
**Depo:** `hamdkose-ctrl/Jarvis-V3` — gizli, ID 1490690572.
**Yetki:** AGENTS.md çalışma usulü; ARCHITECTURE.md mimari; ROADMAP.md tek sıra. Bu belge canlı kayıt, runtime hafızası değildir.

## 1. İlk okunacak özet

| Alan | Gerçek durum |
|---|---|
| Aktif aşama | 01 — Ortak veri sözleşmeleri |
| Aktif alt görev | 01.1 — Tek Request zarfı |
| Tamamlanan | 6/154 alt görev; 1/31 aşama |
| 00 kabul | [PR #2](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2) merged; exact kabul head `e9a0bc882ed3186ed7673c10755a76c0ab9d0103`, merge/main `4cc0debf1b4d60f033e97fb3b490b296ba5117ae` |
| CI/PC | [CI 48546099032](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48546099032), [gerçek PC zamanlı PASS](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7587630347); 16 PASS + 1 beklenen skip, exit 0. Yeni head tekrar kabul ister. |
| Teknoloji | CPython 3.14 x64 normal GIL, uv 0.13.13, SQLite 3.50.4 rollback (WAL kapalı), asyncio. |
| Sıradaki | 01.1 exact Windows CI ve gerçek iş PC kabulü; sonra 01.2. |

## 2. Aktif uygulama kartı — 01.1

**Amaç:** Tek değişmez Request zarfı, üretim CLI yazılı girdisinin aynı korelasyon kimliğini log ve kullanıcı çıktısına taşıması. Ayrı ContextReference ve tipli UI giriş biçimi; metne yol ekleme yok. **Önkoşul:** 00 merge/main yukarıda. **Sahip:** ortak sözleşme modülü ve mevcut giriş adaptörü.
**Dosyalar:** yeni src/jarvis/request.py; mevcut src/jarvis/__main__.py ve ilgili testler; ortak doğrulama zorunlu test kümesi. **Kapsam dışı:** Brain, Core, UI/Voice/Phone uygulaması, araç kataloğu, yetki kararları, yeni profil/hesap motoru, JSON sınırı (01.5).
1. Request kimliği ve mevcut session korelasyonu, owner/profile, kaynak, UTC zamanı, metin XOR tipli UI, değişmez ContextReference koleksiyonu. Yalnız mevcut tek OS kullanıcı profili yerel kapsamı; local owner etiketi gerçek uzaktan kimlik doğrulaması değildir, 01.5/Core'da doğrulama. Tipli UI yalnız eylem kimliği ve ayrı referansları temsil eder; gerçek UI/argüman şeması sonraki işte.
2. CLI -> Request -> aynı request_id ile mevcut güvenli olay/yanıt. Ham metin veya referans loglanmaz; niyet yorumlama veya sahte yürütme yok.
3. Geçerli metin ve tipli UI, yanlış tip/çift payload/eksik kimlik/yanlış kaynak ve değişmez referans davranışlarını gerekli testlerle doğrula; var olan gerçek subprocess CLI testi korelasyon ve gizliliği korur. Yeni zorunlu test kimlikleri ortak runner'a.
4. Exact head Windows CI ve iş PC Watcher; yeni onay gerekir. Değişiklik yokken yeniden test/commit yok.
**Risk:** ContextReference yalnız zarf verisi, yetki/gerçek kaynak iddiası değil; kaynak ve owner güveni Core/01.5 sorumluluğu. Test edilen giriş mevcut yazılı CLI; UI/voice henüz bağlı değil. **Sonraki kesin işlem:** yeni exact head Windows CI, ardından açık onaylı iş PC Watcher.

## 3. 01.1 checkpoint ve kuruluş kapanışı

- 01.1-01: ortak frozen Request, RequestSource, ContextReference, UIInput eklendi; gerçek CLI her dolu satırda tek Request üretir, aynı kimliği olay ve kullanıcı yanıtına taşır. Ham metin/bağlam loglanmaz. Yerel owner etiketi yalnız mevcut OS kullanıcı kapsamı, izin kararı değil. Henüz tipli UI çalıştırma veya JSON sınırı yok. 3 sözleşme testi ve mevcut CLI kaynağı kontrolü zorunlu suite içinde; eski testler korunuyor. Windows CI ve iş PC henüz yeni head için ölçülmedi. Ayrı runtime bağımlılığı veya ikinci giriş yok. 6/154 kabul sayısı korunur.

### Kuruluş kapanışı ve kanıtlar

- 00.1 [5e96aa5c](https://github.com/hamdkose-ctrl/Jarvis-V3/commit/5e96aa5c6ab44f987714061275701c6e9636de05), dört belge; 00.2 [PR #1](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/1). 00.3–00.4 kilitli kurulum ve ilk CLI, ev PC geliştirme PASS.
- 00.5 [manuel PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7587326987), zamanlayıcı yeni deneme yukarıda; [yanlış SHA ve görev restart](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7588552367), [ayrı süreç kilidi/zorla sonlandırma](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7589965994), [eksik rapor](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7591234560), [bağımsız ajan](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7588953364) gerçek kayıt uyuşmazlığı ve engel fark etti. [Kapanış kararı](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7592246236). Ayrı yapay devir eksik-kanıt enjeksiyonu yapılmadı; tam Windows reboot ve bütün koşucu kesintisi/kalıntı temizliği 29 dayanıklılık kapsamında ÖLÇÜLEMEDİ. Eski iki görev disabled, yeni V3 görevi interactive limited, 5 dk; exact yerel kullanıcı onayı olmadan yeni SHA çalışmaz.
- 00.6 [iş PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7591508068): Python 3.14.11, 93 ms, 13.98 MiB working set, 8.99 MiB private, 15.69 GiB/12 CPU; geçici ölçüm klasörü temizliği hata verdi. [Ev PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7592094044): 3.14.7, 127 ms, 15.91 MiB, 9.43 MiB private, 61.69 GiB/32 CPU. İki cihaz 5 s boşta %0 CPU, EOF exit 0. Ayrı referans, sabit sınır değil. Önceki ayrıntılar PR #2 ve git geçmişinde.

## 4. Devir ve kabul

AGENTS.md protokolü geçerli. Yeni ajan gerçek main/PR/HEAD ve kanıtı kontrol eder, aktif kartı seçer. Yeni head için eski PASS kullanılmaz. Her checkpoint değişiklik/neden/dosya, gerçek kanıt, kalan risk ve sonraki kesin adımı içerir. Kapanışta test edilmiş HEAD sırf rapor için değiştirilmez; PR yorumu kanıtı ve sonraki checkpoint uzlaştırması kullanılır.
