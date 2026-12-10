# JARVIS — Canlı ilerleme ve ajan devir kaydı

**Güncelleme:** 10 Aralık 2026 · 01.3 CapabilityHub kodlandı; exact CI/PC bekliyor.
**Depo:** `hamdkose-ctrl/Jarvis-V3` — gizli, ID 1490690572.
**Yetki:** AGENTS.md çalışma usulü; ARCHITECTURE.md mimari; ROADMAP.md tek sıra. Bu belge canlı kayıt, runtime hafızası değildir.

## 1. İlk okunacak özet

| Alan | Gerçek durum |
|---|---|
| Aktif aşama | 01 — Ortak veri sözleşmeleri |
| Aktif alt görev | 01.3 — Tek CapabilityHub |
| Tamamlanan | 8/154 alt görev; 1/31 aşama (01.1–01.2 dalda kabul) |
| 00 kabul | [PR #2](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2) merged; exact kabul head `e9a0bc882ed3186ed7673c10755a76c0ab9d0103`, merge/main `4cc0debf1b4d60f033e97fb3b490b296ba5117ae` |
| CI/PC | 01.2 exact `5a58416198fad7cae19463728a7920455db1cd46`; [CI 48592448501](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48592448501), [iş PC PASS](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3#issuecomment-7593015002); 22 PASS + 1 beklenen skip, exit 0. Yeni head tekrar kabul ister. |
| Teknoloji | CPython 3.14 x64 normal GIL, uv 0.13.13, SQLite 3.50.4 rollback (WAL kapalı), asyncio. |
| Sıradaki | 01.3 exact Windows CI ve iş PC kabulü; sonra 01.4. |

## 2. Aktif uygulama kartı — 01.3

**Amaç:** Tek CapabilityHub; Brain kısa alan/yetenek kartı, uzman ayrıntılı tipli şema, ortak öneri için aynı katalog doğrulaması. **Önkoşul:** 01.2 exact CI ve fiziksel PC PASS. **Sahip:** ortak katalog. **Dosyalar:** src/jarvis/capability.py, tests/test_capability.py, scripts/validate_windows.py. **Kapsam dışı:** araç yürütme, gerçek Windows Worker, model/router, izin/hesap/cihaz doğrulaması, sahte üretim yetenekleri, dinamik kurulum.
1. Değişmez Capability tanımı: benzersiz kimlik, domain, uzman sahibi, kısa özet, destek durumu, argüman şeması, sonuç ve etki türü. Tipler mevcut Argument skaler/ref biçimleriyle eşleşir; gerekli/opsiyonel alan ve referans türü.
2. Tek immutable katalog; boş başlangıç gerçek durumu temsil eder. Brain kısa kartı aynı kayıttan türetilir, uzman aynı kaydın şemasını alır; uydurma/çift kimlik ve desteklenmeyen eylem reddi. Test örnekleri yalnız testte, üretim kaydı değil. Gerçek araçlar geldikçe geliştirici kaydı ekler.
3. Brain/uzman ActionProposal için tek validate metodu; bilinmeyen/eksik/yanlış tipli argüman ve yanlış referans türü reddedilir. İzin, gerçek hedef/provenance, cihaz sağlığı veya başarı iddiası değil; Core ve Worker sonraki aşamalarda.
4. Gerekli davranış testleri ortak Windows runner'a, exact CI/PC kabulü.
**Risk:** Statik destek metadata'sı gerçek erişim/sağlık kanıtı değildir; canlı araç olmadığı için katalog boş. **Sonraki kesin işlem:** yeni exact HEAD Windows CI ve gerçek iş PC kabulü.

## 3. Checkpoint ve kuruluş kapanışı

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
