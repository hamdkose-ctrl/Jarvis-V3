# JARVIS — Tek Birleşik Ana Yol Haritası

**Revizyon 5 · 10 Aralık 2026 — depo başlangıç kaydı**  
**Depo:** `hamdkose-ctrl/Jarvis-V3`  
**Güncel durum:** Aşama tablosu aşağıda; devir ve kabul kanıtları [PROGRESS.md](PROGRESS.md) içindedir.

Bu dosya Brain (BRAIN-00–11), OTONOM (OTO-1–9), SERBEST (SER-1–4), genel ürün yol haritası ve araştırma defterindeki 15 araştırma ile Harness² deneyini **tek uygulama sırasına** bağlar. `ARCHITECTURE.md` mimari sözleşmedir, `AGENTS.md` geliştirme usulüdür, `PROGRESS.md` canlı iş ve devir kaydının tek kaynağıdır. Bunlar ikinci iş kuyruğu değildir. V2 kodu, eski PR durumları, legacy/uyumluluk/göç adımları ve eski başarı etiketleri alınmaz.

## 1. Ürün tanımı ve bağlayıcı kararlar

- **Kullanıcı hedefi belirler, JARVIS çözüm yolunu bulur.** Doğal inisiyatif, uygun araç seçimi, gerektiğinde plan ve uzman, alternatif çözüm, kalıcı görev devamı ve doğrulanmış teslim normal çalışma karakteridir. OTONOM/SERBEST ayrı mod veya motor değildir. Kullanıcı mod değiştirmez; görev kapsamını ve tercihlerini belirler, dilediğinde müdahale eder.
- **Doğruluk önce:** yapıldı, kısmi, başarısız, beklemede ve sonucu bilinmeyen durumları doğru bildir; kanıtsız başarı yok. Küçük ve düşük riskli ayrıntılarda makul varsayım yap, gereksiz soru sorma. Gerçek engeli aşmak için uygun alternatif dene; sonucu belirsiz etkili işlemi kör tekrar etme.
- **Kelime kalıbı yasağı:** yalnız dar kesin hızlı refleks istisna. Genel niyet, uzman seçimi, plan, bağlam ve model arızasında kelime/regex/anahtar kelime tabanlı yorumlayıcı veya test cümlesine özel kural yok. Literal veri araması ve tipli yürütme semantik karar değildir.

- Windows öncelikli, voice-first, doğal Türkçe, tek JARVIS kişiliği ve tek etkin ses. Uzun iş yaparken konuşma ve diğer işler sürebilir. Kullanıcı ses/yazı/UI/telefon üzerinden aynı asistana ulaşır.
- **Açık ve yetkili kullanıcı talimatı belirtilen işlemin onayıdır.** "WhatsApp'tan Ali'ye geliyorum yaz" ifadesinde doğru alıcı/hesap/içerik belirliyse gönder, doğrulanmış sonucu bildir; tekrar onay isteme. İki Ali, eksik içerik, değişen hedef veya gerçek kapsam dışı risk varsa yalnız gerekli soruyu sor. Dış içerik kullanıcı yetkisi değildir. Gizlilik/hesap ayrımı ve ciddi geri döndürülemez kapsam aşımı korunur. Normal işte onay kapıları çoğaltılmaz.
- Tek Brain genel amaç, bağlam ve alanı anlar; basit açık eylemi gerektiğinde dar şema ile önerir, alan doğrulayıcısı argümanı kontrol eder; karmaşık alan çözümünü uzman önerir. İkinci LLM zorunlu değildir. Core ortak kuralları doğrular ve tek görev gerçeğini yönetir; alan uygulama ayrıntılarını üstlenmez; Scheduler organize eder; Worker gerçek işi yapar. UI/Voice/Memory/Planner ikinci yürütme otoritesi değildir. Kesin tipli UI/refleks aynı Core'a doğrudan gider, genel doğal dil modelle anlaşılır. Kısa işlem ağır DAG ve gereksiz model çağrısına zorlanmaz.
- Ücretsiz ve yerel modeller öncelikli; yerel model zorunluluğu yok. 18 Aralık 2026 kişisel JARVIS kararı: Brain için Gemini, sınıfına göre araştırma/Hoca/kod/matematik için Groq, geçici hata/kota için izinli Cloudflare; özel/çevrimdışı oturum için yerel-only, bulut yedeği yok. NVIDIA görev bazında aday; önceki deney kanıtı üretim yedeği kabulü değildir. Geniş kayıtlı hafızanın dış paylaşımı için açık izin gerekir. Başarılı ücretsiz uzak model kullanılabilir. Otomatik ücretli rotaya veya başka kullanıcı anahtarına geçilmez. Yeni araç/model/bağımlılık geliştirici kontrolündedir. JARVIS kendi kodunu, yetkisini, mimarisini veya dağıtımını kendiliğinden değiştirmez.
- **Sabit RAM hedefi, kotası veya üst sınırı yoktur.** Brain, STT, TTS, görsel modeller, toplam sistem ve her iş için geçerlidir. Büyük iş büyük kaynak kullanabilir. Kullanılabilir fiziksel RAM/VRAM ve diğer kaynaklara göre dinamik planlama yapılır; gereksiz tüketim, sızıntı, boşta sürekli çağrı ve kopya yükleme önlenir. İş tamamlanınca artık gerekli olmayan kaynaklar serbest bırakılır; tekrar kullanılacak kaynaklar ölçülmüş faydayla sıcak tutulabilir. Kalite, doğruluk ve gerçek kullanıcı ihtiyacı kaynak tasarrufu uğruna düşürülmez. Donanım sınırında dürüstçe bekletme veya alternatif öneri yapılır; ses ve kullanıcı kontrolü önceliklidir.

### Tek çalışma akışı

```text
Kullanıcı → ortak Request + gerçek bağlam
          → kesin refleks / tipli UI ──────────────┐
          → tek Brain (genel niyet/alan) ──────────┤
                                                  ↓
                         Core (kapsam + tek GoalState)
                            ↕ uzman önerisi / plan
                            → kısa Worker veya tek Canonical Scheduler → Worker
                            ← WorkerResult + gerçek kanıt
                            → Core sonuç kabulü → tek Persona / Voice / UI
```

Açık kullanıcı talimatı ile yetkilendirme, teknik doğrulama ve gerçek sonuç birbirinden ayrıdır. Teknik doğrulama tekrar kullanıcı onayı değildir. Core aynı etkiyi gereksiz tekrar kontrol eden ikinci kapılar yaratmaz; değişen hedef, iptal veya eski lease gibi yarışlar gerektiğinde etki sınırında yeniden doğrulanır.

## 2. Uygulama yöntemi

1. Tek sıra 00 → 01 → … → 30. Alt adımlar numaralıdır. Yalnız aktif aşamanın zorunlu işlerini yap; sonraki aşamaların arayüz sözleşmesini önceden düşün fakat boş/mükerrer uygulamalar yazma.
2. Her aşamanın önceki temel bağımlılığı ve gerçek kabulü vardır. Kullanılabilir küçük dikey dilim oluştur; 03–04'te aynı kalıcı hafızaya ilk sohbet ve tercihler, 06'da temel PC, 07'de gerçek ses ve minimal kalıcı arayüz, 11'de uzun görev, 16'da günlük iletişim, 17–20'de bağımsız devam ve çok uzmanlı çalışma. Kullanıcı her hazır dilimi özgür ifadelerle gerçek PC'de dener. Temel doğrulanmadan sonraki özelliği kurma; ihtiyaç oluştuğunda mevcut sahibini genişlet.
3. **Araştırma koşullu, ürün hedefi zorunludur.** Deney kaydı: hipotez → özgün kaynak/lisans → gerçek karşılaştırma → sonuç → seçim/ret/erteleme. Yayımlanmamış Bilge, başarısız model adayı, özel eğitim veya opsiyonel sağlayıcı bütün işi durdurmaz; uygun mevcut çözümle ilerle. Ürün için gerekli doğrulama yoksa o davranış PASS sayılmaz. Deneyler ayrı çalışma kuyruğu değildir.
4. Bir aşama kabul edilmeden bağımlı aşamaya geçme. Opsiyonel deney/cihazın erişilememesi temel ürün kabulünü engellemiyorsa nedenini aynı aşamada kaydet, zorunlu davranıştaki gerçek eksikliği gizleme. Sonradan uygun olursa ilgili sahibi genişlet, ikinci uygulama kurma.
5. Durumlar: `BAŞLANMADI`, `AKTİF`, `ENGELLİ`, `KABULDE`, `TAMAMLANDI`. Her tamamlanmış aşamada exact SHA, gerçek kanıt, çalıştırılmayan kontroller ve kalan bağımlılık PROGRESS.md üzerinden izlenir. Bu tablodaki durumlar doğrulanmış canlı kayıtla tutarlı özetlerdir, ikinci bağımsız otorite değildir. Her koşullu araştırma ayrıca `ADAY`, `DENENDİ`, `SEÇİLDİ`, `ELENDİ`, `KOŞULLU ERTELENDİ` olarak kendi aşamasında kaydedilir. Planın hazırlanması üretim tamamlanması değildir.
6. Tek açık geliştirme PR'ı (kullanıcı onaylı gerekçeli istisna hariç). Üretim PR'ı için aynı güncel head SHA'da GitHub Actions Windows CI başarılı ve `validation.exit_code=0`; mock ve gerçek model/cihaz kabulü ayrı. Kullanıcı onayı olmadan kapsam/mimari değişikliği yok; geçici yama, force push, eski PASS kullanma yok. Test sayısı hedef değil; gerçek davranış, güvenlik, veri bütünlüğü ve kullanıcı deneyimi korunur.

7. Her ajan AGENTS.md devir protokolünü uygular; her alt görev için aktif uygulama kartı, her anlamlı adımda checkpoint, gerçek git/kanıt karşılaştırması, net sonraki adım. 00'da bağımsız ajan devir kabulü zorunludur.
8. Tek kod tabanı, izole geliştirme/test ortamı; günlük kullanım için erken dağıtım kanalı yok. İlk çalışan dilimden itibaren ortak korelasyonla yapılandırılmış teşhis, gerçek hata kök nedeni ve davranış regresyonu; ham sır/özel içerik Git/loga girmez.

## 3. Tek sıra ve ilerleme

**Tamamlanan aşamalar 12/31 (00–06, 08–12).**

| Aşama | Konu | Durum | Önceki bağımlılık | Somut kazanım |
|---|---|---|---|---|
| 00 | Kuruluş | TAMAMLANDI | Yok; yeni bağımsız depo, README başlangıcı. | Çalıştırılabilir temiz temel. |
| 01 | Ortak veri sözleşmeleri | TAMAMLANDI | 00 | Ortak, test edilebilir dil. |
| 02 | Model ve sağlayıcı | TAMAMLANDI | 01 | İlk gerçek model yanıtı. |
| 03 | Bağlam ve referanslar | TAMAMLANDI | 01–02; temel kalıcı geçmiş/tercihler, 08 ve 12'de genişleyecek. | Bağlamlı konuşma ve gerçek referans. |
| 04 | Tek Brain | TAMAMLANDI | 01–03 | Doğal Türkçe anlayan ilk Brain. |
| 05 | Core ve hafif yetki | TAMAMLANDI | 01–04 | Kullanıcıyı yormayan gerçek yürütme sınırı. |
| 06 | Refleks ve ilk Windows araçları | TAMAMLANDI | 05 | İlk kullanılabilir yazılı PC asistanı. |
| 07 | Ses ve persona | DAR TESLİM BİRLEŞTİ | 06; ses olayları 01'de tanımlanan aynı girişten gider. | İlk gerçek voice-first JARVIS. |
| 08 | Hedef ve yaşam döngüsü | TAMAMLANDI | 05–07 | Tek kalıcı görev gerçeği. |
| 09 | Planlama | TAMAMLANDI | 08 | Tek planlama sözleşmesi. |
| 10 | Canonical Scheduler | TAMAMLANDI | 08–09 | Çok görevli tek motor. |
| 11 | Kalıcı sonuç ve etkiler | TAMAMLANDI | 08–10 | Güvenilir teslim ve restart. |
| 12 | Hafıza ve kişisel uyum | TAMAMLANDI | 03,08,11 | Kullanıcıyı tanıyan JARVIS. |
| 13 | Windows masaüstü uzmanı | TAMAMLANDI | 06,10–11 | Gerçek bilgisayar kontrolü. |
| 14 | Web, YouTube, araştırma ve analiz | TAMAMLANDI (14.1–14.4; 14.5 → 17) | 10–13 | Araştıran ve web kullanan asistan. |
| 15 | Dosya ve belge uzmanı | SÜRÜYOR | 11,13–14 | Gerçek belge ve dosya çalışanı. |
| 16 | İletişim ve günlük uzmanı | BAŞLANMADI | 11,12,14–15 | Günlük iletişim işleri. |
| 17 | Zamanlama ve proaktif görev kontrolü | BAŞLANMADI | 08–11,14–16 | İlk planlı ve proaktif işler. |
| 18 | Kalıcı devam ve kota yönetimi | BAŞLANMADI | 17 | Kalıcı kendi kendine devam. |
| 19 | Bağımsız çalışma, canlı yönetim ve teslim | BAŞLANMADI | 18 | Kota/kesintide kendiliğinden devam eden doğal asistan. |
| 20 | İnisiyatif ve uzman organizasyonu | BAŞLANMADI | 19 | İhtiyaca göre çok uzmanlı doğal çalışma. |
| 21 | Tek masaüstü deneyimi | BAŞLANMADI | 07,10–12,15–20 | Birleşik günlük kullanıcı deneyimi. |
| 22 | Hoca ve Çalışma | BAŞLANMADI | 14–15,21 | Kişisel öğretmen ve çalışma masası. |
| 23 | Telefon ve görsel iletişim | BAŞLANMADI | 07,10–12,13,21 | Cihazlar arası aynı JARVIS. |
| 24 | Finans, hava ve harita | BAŞLANMADI | 14,17,19,21 | Günlük bilgi ve analiz uzmanları. |
| 25 | Sosyal medya ve medya üretimi | BAŞLANMADI | 11,14–16,20–21 | Medya ve sosyal üretim. |
| 26 | 3D maskot ve görsel karakter | BAŞLANMADI | 07,21,25 | Tek yaşayan görsel karakter. |
| 27 | Geliştirici kontrollü araç genişletme | BAŞLANMADI | 01,05,10–11,20,23,25–26 | Genişletilebilir araç ekosistemi. |
| 28 | Kullanıcı işi için yazılım üretimi | BAŞLANMADI | 20,27 | Kod üreten kullanıcı asistanı. |
| 29 | Ürün dayanıklılığı ve performans | BAŞLANMADI | 00–28; temel ölçüm ve doğrulamalar önceki aşamalarda zaten yapılmış olmalı. | Günlük kullanımda olgunlaşmış ürün. |
| 30 | Birleşik ürün kabulü | BAŞLANMADI | 00–29 | Doğrulanmış bütünleşik JARVIS. |

## 4. Ayrıntılı tek uygulama sırası

**Araştırma kayıtlarının sınırı:** 8 Aralık defterindeki model adları, sayı ve lisans notları aktarılan aday bilgilerdir, özgün kaynak veya yeni canlı deneyle doğrulanmış sonuçlar değildir. Model ve hizmetlerin güncel lisansı, erişimi, ücretsiz kullanım koşulu ve gerçek Windows uyumu ilgili aşamada doğrulanır. Geçmiş RAM sayısal hedefleri yeni kullanıcı kararıyla geçersizdir; model boyutu/donanım bilgisi yalnız aday bilgisi olarak kalır.

### 00 — Kuruluş

**Durum:** TAMAMLANDI (PR #2; gerçek kabul ve ayrı cihaz ölçümleri)  
**Bağımlılık:** Yok; yeni bağımsız depo, README başlangıcı.  
**Kazanım:** Çalıştırılabilir temiz temel.

**İş sırası**

- 00.1 Dört temel belgeyi tutarlı hale getir: AGENTS.md çalışma/devir protokolü, ARCHITECTURE.md mimari, ROADMAP.md tek kapsam/sıra, PROGRESS.md canlı durum/kanıt/sonraki adım. Yeni depoya GitHub erişimi ve dört dosyanın aynı yetkili committe yer aldığını doğrula; önceki README ve kullanıcı işi korunur. İlk aktif kartı ve bağımsız devir deneyi planını kaydet. Belgeyi kaydetmeden kaydedilmiş sayma.
- 00.2 Windows hedef ortamını, Python/alternatif runtime sürümlerini, lisansları, paketleme ve ses/Windows API desteğini karşılaştır; dil ve temel depolama seçimini kullanıcıya gerekçeli sun. Şimdiden mikroservis, Docker veya veritabanı sunucusu zorunlu kılma.
- 00.3 Tek uygulama başlangıç noktası, sade dizin, bağımlılık manifesti/lock, profil dizini ve yapılandırma; izole geliştirme/test çalışma alanları (tek kod tabanı, erken günlük kullanım dağıtım kanalı yok); sırları işletim sisteminin güvenli yerel deposunda veya uygun korumalı ortamda tut. Kullanıcı verisi Git'e girmez.
- 00.4 Minimal çalıştırılabilir uygulama, doğru hata/çıkış kodu, tek süreç sahipliği; ilk yazılı kullanıcı girişi ve durum çıktısı. İlk Request korelasyon kimliği, yapılandırılmış olay/hata ve süre kaydı; özel içerik/sır maskeleme. Henüz sahte Brain/Core üretme.
- 00.5 GitHub Actions'ta Windows doğrulaması: güncel PR başının tam SHA'sı, ortak doğrulama komutu, kilitli Python/uv ortamı, test sonucu ve JSON kanıtı. Yeni SHA yeni doğrulama ister. Boş/atlanmış zorunlu test, kirli checkout, yanlış/eskimiş SHA, kesinti ve bozuk rapor kabul edilmez. Ev PC kontrolü CI kanıtı değildir; aşamaya özgü gerçek cihaz ve model doğrulaması ayrı tutulur. Ayrı yerel kabul koşucusu veya otomatik merge yok. Bağımsız devir deneyinde ayrı oturum/ajan yalnız dört belge + gerçek Git/kanıt ile kesilen 00 işinden devam eder; yanlış kayıt/HEAD ve engel davranışı da sınanır.
- 00.6 İlk başlangıç/boşta kaynak ölçümü; ev PC ve iş PC sonuçları ayrı. İlerleyen her aşama kendi gerçek iş yükünü, standart PC tepkisini ve kaynak kullanımını raporlasın.

**Bu aşamadaki araştırma ve koşullu deneyler**

- Defterde eğitim donanımı RTX 5070 Ti ve 64 GB RAM; kullanım donanımı MX550 2 GB VRAM ve 16 GB RAM olarak aktarılıyor. Bu defterdeki değerler aday bilgisi; iş PC RAM/CPU envanteri 00.6'da ölçüldü; GPU ayrıca ölçülmedi. Ev PC geliştirme/model deney ortamıdır; PR doğrulaması GitHub Actions'ta, donanım ölçümleri ilgili cihazda yapılır. Teknoloji seçimini evde kurulu araçlara değil ürün gereksinimine göre yap; normal PC'yi öncele, eğitim sistemi günlük runtime'ın zorunlu parçası değildir.
- İlk çalıştırmadan itibaren kaynak, başlangıç süresi ve model çağrısı ölçümünü ekle; 29'da topluca değerlendir. Tek açık PR (gerekçeli kullanıcı istisnası hariç), force push yok, kuruluş belgelerinden sonraki değişiklikler normal PR akışı. Eski V2 SHA/başarıları yeni kabul değildir.

**Gerçek kabul:** Dört belge depoda tutarlı ve erişilebilir; geçmiş sohbeti bilmeyen bağımsız ajan doğru checkpoint'ten devam edebiliyor (ayrı ajan yoksa ÖLÇÜLEMEDİ, kabul değil). Temiz Windows ortamında ilk kurulum/başlatma/kapatma ve hata senaryosu; korelasyonlu gerçek teşhis; CI ve PC aynı SHA; hiçbir gerçek işlev yokken asistan hazır denmez. Dil/runtime ve geliştirme kurulum kararı kaydedilir; dağıtım paketleyicisi aday olarak belirtilir, nihai kurulum/güncelleme/geri alma seçimi 29'da gerçek ihtiyaç ve kabul ile kesinleşir.

**Kanıt / SHA:** [PR #2](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2); kabul head `e9a0bc882ed3186ed7673c10755a76c0ab9d0103`, merge `4cc0debf1b4d60f033e97fb3b490b296ba5117ae`; [kapanış](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/2#issuecomment-7592246236). Tam reboot ve genişletilmiş kesinti ölçülmedi, 29 kapsamında açık.

### 01 — Ortak veri sözleşmeleri

**Durum:** TAMAMLANDI — PR #3 merged  
**Bağımlılık:** 00  
**Kazanım:** Ortak, test edilebilir dil.

**İş sırası**

- 01.1 Tek Request zarfı: istek/owner/profile, kaynak, zaman, metin veya tipli UI, ayrı ContextReference ve korelasyon kimliği; ilgili bileşenler arasında aynı istek/görev izi taşınır. Dosya yolu metne enjekte edilmez.
- 01.2 BrainDecision: sohbet/iş/açıklama/denetim, genel intent, relation, alan/uzman, görev şekli ve referans; yetki veya gerçek effect içermez. Basit ve kesinleşmiş eylem için isteğe bağlı tipli eylem/argüman önerisi; uzman proposal: capability, tipli argüman, kanıt, adım önerisi. Her ikisi aynı alan doğrulayıcısı ve Core sözleşmesinden geçer.
- 01.3 Tek CapabilityHub/katalog: kısa alan kartı, ayrıntılı araç şeması, yetenek sahibi, destek durumu, sonuç ve effect türü. Başlangıç yalnız kullanılacak araçlar; katalogdan ayrı router yok.
- 01.4 WorkerResult, yapılandırılmış hata, progress/RuntimeEvent sözleşmesi; GoalState kimlik ve yaşam döngüsü için gerekli alanların sözleşmesi. 08'e kadar sahte kalıcı görev deposu kurma.
- 01.5 JSON serileştirme, şema ve sürüm sınırı, kaynak/owner doğrulama; bağımlılık yönleri ve tek giriş. Kullanılan asgari alanları tanımla, ileride ihtiyaçla genişlet.

**Gerçek kabul:** Geçerli ve bozuk zarflar; uydurma araç/hesap/owner, eksik tip, yanlış sürüm; sözleşme düzeyinde reddedilir. Üretim aracı yoksa effect kabulü iddia edilmez.

**Kanıt / SHA:** 01.1 `0ac5482136f23bdf028e6c03e0ff7d2a92212d25`, [CI](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48589828561), [iş PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3#issuecomment-7592731023); 01.2 `5a58416198fad7cae19463728a7920455db1cd46`, [CI](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48592448501), [iş PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3#issuecomment-7593015002); 01.3 `0e0d3621b53ba7c755610939e85d279512fb9fd7`, [CI](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48594434523), [iş PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3#issuecomment-7593247680); 01.4 `1db5b8acff3f6119aabf6929484546b2619f33b3`, [CI](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48596274859), [iş PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3#issuecomment-7593450648); 01.5 `3a418dccf8cfdfb91a5ef202e150ccb4e55caed9`, [CI](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48597757093), [iş PC](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3#issuecomment-7593662947); 32 PASS + 1 beklenen skip, exit 0, [PR #3](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/3) merge `528c51738e8988a37ebc2254d7c9c80b699cea45`, diff boş. 01 tamamlandı.

### 02 — Model ve sağlayıcı

**Durum:** TAMAMLANDI — ücretsiz Türkçe yanıt ve gerçek kota geçişi doğrulandı.
**Bağımlılık:** 01  
**Kazanım:** İlk gerçek model yanıtı.

**İş sırası**

- 02.1 Tek provider adaptör arayüzü; yerel ve ücretsiz uzak sağlayıcı adaylarını gerçek donanım ve güncel kullanım koşuluyla incele. Aktif adaylar Ollama, Groq, Gemini ve Cloudflare Workers AI Free; OpenRouter kullanıcı kararıyla kapsam dışı (adaptör veya fallback eklenmez). Tek geliştirici kontrollü katalog; her profilin anahtarı ayrı.
- 02.2 İlk doğrulanmış sağlayıcıyla streaming/structured output gerekiyorsa destek, normal Türkçe yanıt, iptal ve timeout. Ollama tamamen opsiyonel; zorunlu kabul kurulu yerel model gerektirmez, kullanıcıya Ollama kurdurma şartı yok. Ollama bulunmayan cihazda gerçek ücretsiz uzak rota bağımsız doğrulanacak. Kullanılabilir olmayan özelliği var sayma.
- 02.3 Kota/429, Retry-After, bağlantı arızası, bozuk çıktı, sınırlı retry/cooldown; yalnız doğrulanmış ve ücretsiz alternatif; başka profil anahtarı, ücretli fallback veya semantik regex fallback yok.
- 02.4 Model seçimi görev sınıfına göre: Brain, genel araştırma, Hoca/matematik, kod, görsel, embedding. Bu yalnız model seçimi, ikinci niyet router'ı değil. İlk aşamada tek çalışan model yeterli; alan modelleri gerçek ihtiyaçta karşılaştırılır. Kullanıcı 10 Aralık kararı: Bilge yayımlanıp bağımsız Türkçe/JSON/argüman testinde ölçülmeden ana model değil; Ollama cihaz bazlı RAM/VRAM/CPU/GPU ve gerçek gecikmeye göre opsiyonel, model adı zorunlu bağımlılık değil. Ollama varsa kullanıcı uygun kurulu yerel modelleri açıkça seçebilmeli; Ollama yoksa veya erişilemiyorsa doğrulanmış ücretsiz uzak rota bağımsız çalışabilmeli. Ollama bir kurulum, açılış, temel özellik veya zorunlu kabul önkoşulu değildir. Kullanıcının 10 Aralık ek kararı: iş PC'de önceki küçük model deneyleri yeterli sonuç vermedi; dinamik yerel model seçimi ve yeni küçük model deneyi 04/29 araştırmasına ertelendi, mevcut opsiyonel yol korunur. Cloudflare Workers AI Free üçüncü uzak rota canlı doğrulandı. [15 sentetik JSON çağrısı](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/4#issuecomment-7600007986) sonucunda geçici sıra Groq → Cloudflare → Gemini; gerçek Brain/uzman kalitesi sonraki ilgili aşamalarda ölçülür. Model seçimi katalog/cihaz/erişim doğrulamasına bağlıdır; ilk sabit deney modeli nihai model listesi değildir. Görev sınıfı bazında ana/uygun alternatif, gerçek hesap kotası, kalite, özellik ve gecikmeyle seçilir; rastgele dolaşım, ikinci semantik router, otomatik model indirme veya ücretli geçiş yok.
- 02.5 Gerçek model adı, çağrı süresi, token, hata ve kota görünümü; sır ve özel metin loga dökülmez. Model yüklemesini talebe ve gerçek kapasiteye göre yönet.
- 13 ve 18 Aralık 02.4 kullanıcı kararı: Özel API için kullanıcı adres, model, anahtar ve görev sınıfı seçebilir. İlk teslim HTTPS OpenAI uyumlu Chat Completions ile profilde şifreli kayıt ve açık tek yazılı çağrı; kayıt otomatik ücretli geçiş veya tekrar izni vermez. Ücretsiz/yerel varsayımlar değişmez. Native Claude ve masaüstü ayarı ayrı kapsamdır.
- 13 Aralık 02.4 güncellemesi: Brain seçimi Türkçe anlama başarısına göre yapılır. Önce yanlış eylem ve hedef, sonra tam karar doğruluğu, eşitlikte gecikme değerlendirilir. Brain için önceki geçici sıranın yerini Gemini → Cloudflare → Groq aldı. Bu tercih diğer görev sınıflarını değiştirmez. Yedek rotalar yalnız izinli kota ve geçici hata koşullarında kullanılır.
- 13 Aralık 02.4 kullanıcı kararı: Göreve göre Groq Free GPT-OSS 120B de kullanılabilir. Kod ve matematik sınıflarında ilk tercih 120B, araştırma ve Hoca için 20B. Açık model seçimi öncelikli. Bu bir katalog tercihidir. Uzmanların uçtan uca kalitesi kendi aşamalarında ölçülür.
- 18 Aralık 02.4 görev ayrımı: Gemini 3.5 Flash-Lite Brain; Groq GPT-OSS 20B araştırma/Hoca, 120B kod/matematik; Cloudflare GPT-OSS 20B mevcut izinli ücretsiz yedek. Yerel llama.cpp Brain/özel oturum yalnız yerel kalır; özel konuşma yeniden açılışta ve uzak geri çağırmada dışarı çıkarılmaz. Mevcut uzman çağıranları kendi aşamasında tipli sınıfı kullanır; CLI sınıf seçimi yeni uzman yürütme motoru değildir. NVIDIA deneyleri (#50): Decision 8B 24/35 sınıflama (413 ms medyan), 200 araçta 32/33 aday görünürlüğü (%99 kapısı geçilmedi), hedef kısa listesinde 2/5; A/B doğruluk artışı toplam gecikme/token artışıyla birlikte, bütün kollar kabul dışı. API ayrı karar protokolüdür, genel metin/JSON yedeği olarak kaydedilmez. Lightning metin/JSON adayı; kalite, erişim ve ücretsiz koşul kanıtı bekler. Önceki deneyleri tekrarlamak zorunlu değil. [Canlı #50 kayıtları](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/50#issuecomment-7817936019), [Lightning aday kaydı](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/50#issuecomment-7809979474).
- 18 Aralık 02.4 ek kullanıcı kararı: yerel model PC'deki mevcut ve uyumlu GGUF ağırlıklarına göre değişir; sabit Qwen kimliği ve tek dosya SHA şartı kaldırılır, Ollama'nın içerik digest'i korunur. Oturum başı gerçek kapasite ölçümüyle uygun CUDA0/CPU adayı seçilir; yoksa açık hata. Kurulum veya bulut yedeği yok. CPU-only ve farklı model mimarilerinde gerçek cihaz/Brain kabulü açık; 15 Aralık tek model profili kaydı tarihîdir.

**Bu aşamadaki araştırma ve koşullu deneyler**

- Yerel adaylar: Bilge 1B/9B, FunctionGemma 270M, Qwen3.5 0.8B Tool Calling TR, Granite 1.6B, LFM2.5 1.2B, xLAM 1.35B, Qwen2.5 3B. Yerel zorunlu değil; daha doğru ücretsiz uzak model seçilebilir. [Bilge yayın sayfası](https://bilge.gov.tr/acik-modellerimiz/); defterde 11 Aralık 12:30 yayın kontrolü kaydı vardır, yeni görev kurulmaz. 1B hafif Brain, 9B güçlü model ve Embedding arama/hafıza adayı; yayın ve uygunluk doğrulanacak.
- Aynı model adaptöründe genel Brain (Türkçe/katı JSON), araştırma (genel model), Hoca (muhakeme/anlatım), matematik (muhakeme + hesap aracı), kodlama (kod modeli), görsel (VLM), embedding (arama/hafıza) sınıflarını tanımla. Kesin PC işi kodla yapılır. Uzman modeli yalnız gerektiğinde yüklenir; ayrı genel niyet router'ı veya sürekli model ordusu yoktur. Kesin uzman model listesi henüz yoktur. Ortak yetenek/sağlık görünümünü ilk sağlayıcıdan başlat; her araç/cihaz eklendiğinde gerçek destek/erişim/hata durumunu aynı görünümde yayınla. Ayrı motor kurma.

**Gerçek kabul:** Gerçek ücretsiz/yerel sağlayıcıdan Türkçe cevap; gerçek/uygun testlerle timeout ve kota davranışı, iptal; ücretli/başka profile düşüş yok. Bilge yayımlanmasa da kullanılabilir bir rota ile ilerle.

**Kanıt / SHA:** [#4](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/4) (`54a7906`) ve [#18](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/18) (`1411134`). Groq kota hatası sonrası aynı çağrı izinli Cloudflare rotasında Türkçe yanıt aldı. Ücretli geçiş kapalı. Uzman karşılaştırmaları ilgili alanda yapılır.

### 03 — Bağlam ve referanslar

**Durum:** TAMAMLANDI — 03.1–03.4 doğrulandı. 03.5'in gelişmiş hafıza bağlantısı 12'de yapılır.
**Bağımlılık:** 01–02; temel kalıcı geçmiş/tercihler, 08 ve 12'de genişleyecek.  
**Kazanım:** Bağlamlı konuşma ve gerçek referans.

**İş sırası**

- 03.1 Tek konuşma bağlamı: kullanıcı mesajı, ilgili geçmiş, etkin profil ve gerçek ekler; kaynak, sürüm ve kimlik. İlk sürüm aynı Memory sahibinde kalıcı sohbet geçmişi ve açık tercih kaydı/okuması sunar; 04'te gerçek sohbetle kullanılır. Ayrı geçici hafıza yok.
- 03.2 Candidate Builder ve Reference Resolver: seçili dosya, son üretilen çıktı, kişi, açık uygulama gibi gözlenebilen adaylar. Aday yoksa uydurma; eşit belirsizlikte kısa soru. Aktif hedef kartı kaynağı yalnız 08'de GoalState oluşunca eklenir.
- 03.3 Kataloğun kısa araç/alan özetleri ve uzmanların gereken şemaları; küçük katalogla basit arama. Büyüdüğünde karşılaştırmalı semantik retrieval; literal ad/kimlik/metin araması yalnız veri bulmak içindir. Araç aday araması karar vermez; niyet/uzman seçiminde anahtar kelime kuralı yok.
- 03.4 Bağlam kırpma, kaynak ve kullanıcı isteği ayrımı, açık uçlu bekleyen sorunun ilgisiz yeni isteği tüketmemesi. Bağlamı kopya state veya izin deposuna dönüştürme.
- 03.5 12'de aynı retrieval mekanizmasını gelişmiş hafızaya genişlet; embedding yalnız ölçülmüş ihtiyaç varsa. Burada ikinci hafıza motoru kurma.

**Bu aşamadaki araştırma ve koşullu deneyler**

- Tek capability kataloğu → gerekliyse embedding/semantik arama ile aday getir (literal veri araması ayrı, niyet kuralı değil) → kısa Brain yetenek kartı/ilgili uzmanın ayrıntılı araç şeması → Core/Scheduler/Worker. Arama yalnız aday getirir; semantik veya yürütme otoritesi değildir. Az araçlı ilk sürümde sade katalog yeterliyse embedding'i zorunlu bağımlılık yapma.
- Bilge Embedding, multilingual E5 Small, BGE-M3 karşılaştırılacak. Defter hedefi aday kapsama %99, nihai seçim/çoklu komut ≥%95, arama <50 ms. Yeni araç eklemek bütün modeli yeniden eğitmeyi gerektirmemeli.
- Referans araştırma adları: Anthropic Tool Search (aktarılan %85 token tasarrufu), Google Re-Invoke, Toollery, ToolRet (aktarılan 43.000 araç), BFCL. Dış sonuçlar JARVIS performansı değildir; özgün kaynakları ve ölçüm yöntemini önce doğrula.

**Gerçek kabul:** 'Bunu açıkla', 'son dosyayı aç', iki aday ve yeni konu; doğru referans veya tek açıklama sorusu. Başka profil kaynağı seçilmez. Aktif hedef testinin gerçek entegrasyonu 08'de.

**Kanıt / SHA:** [#5](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/5) ve [#18](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/18) (`1411134`). Dört canlı kaynak denemesi geçti. Tek aday doğru seçildi, iki eşdeğer adayda açıklama istendi, yeni konu bekleyen soruyu kapatmadı.

### 04 — Tek Brain

**Durum:** TAMAMLANDI — karar ve hedef kabulü sağlandı. Gerçek araçların kapsamı genişledikçe aynı senaryolar yeniden ölçülür.
**Bağımlılık:** 01–03  
**Kazanım:** Doğal Türkçe anlayan ilk Brain.

**İş sırası**

- 04.1 Tek semantik Brain: sohbet, açıklama, eylem, yeni/devam/ekle/düzelt/iptal, tek/batch/uzun iş, zaman ihtiyacı ve uzman seçimi. Basit açık istekte Brain dar tipli eylem/argüman önerebilir; alan doğrulayıcısı kontrol eder, ikinci model zorunlu değil. Karmaşık alan argümanı/planı uzman oluşturur; genel niyeti yeniden yorumlamaz. Kullanıcı metni ve gerçek referans korunur.
- 04.2 Modelden katı JSON öneri; sözleşmeye uymayan cevap sınırlı düzeltme veya açıklama/WAIT. Brain hiçbir eylemi çalıştırmaz; bu aşamada yalnız karar/yanıt ölçülür.
- 04.3 Türkçe görülmemiş cümlelerden sınıflandırma ve argüman testleri: olumsuzlama, alıntı, soru/komut farkı, ironi, yazım/STT hataları, birleşik ve çelişkili cümleler. Holdout prompt'a kopyalanmaz.
- 04.4 İstem boyutu/kalite ve araç retrieval karşılaştırması; Harness² ancak ölçülebilir iyileştirme hipoteziyle. Bilge ve koşullu eğitim aşağıdaki araştırma kayıtlarına göre; bunlar üretim yolunun zorunlu önkoşulu değil.
- 04.5 Canlı semantik baseline ve hangi vakaların ölçülemediği kaydedilir. 05–07 ve gerçek uzmanlar geldikçe aynı senaryolar uçtan uca çalıştırılır.

**Bu aşamadaki araştırma ve koşullu deneyler**

- Karşılaştırma senaryosu: “Ekranı yüzde 45 yap, sesi değiştirme.” Defterdeki eski Qwen çıktısı ses %45/parlaklık %0, 1,237 s; 124,81 istem ve 78,83 çıktı token/s olarak aktarılıyor. Ham kanıt doğrulanmadı. Hızdan önce niyet, hedef, doğru argüman ve istenmeyen eylem olmaması; bu cümleyi yeni bağımsız regresyon örneğine al.
- Eski istem ölçümü: 67 yetenek, 49.483 karakter, 10.486 token (temizlik öncesi). Yeni depo gerçek ölçümünü sıfırdan al. İlk olarak orijinal modelde Türkçe ve kompakt İngilizce sistem istemini karşılaştır; kullanıcı dili her zaman Türkçe. Eğitim gerekirse dört kollu deney: orijinal/eğitilmiş × Türkçe/kompakt İngilizce; niyet, argüman, çoklu komut, token ve gecikme. Yeni araç sözleşmelerinin gerektiğinde yüklenmesini 03 ile birlikte ölç.
- Harness² doğrudan bağımlılık veya runtime kod düzenleyicisi değil; geliştirici kontrollü karşılaştırmalı deney. 24 başlangıç komutu, ses/dosya/tarayıcıdan 5–6 örnek içeren küçük deneme; hata kök nedeni, istem ve araç açıklamasını iyileştirme, görülmemiş cümle ve önceki başarılı görevlerde regresyon. Asıl kapsam bu örnek sayılarıyla sınırlı değildir. Ses/dosya/tarayıcı henüz yoksa ilgili aşamada gerçek akışla tekrar ölç.
- Bilge değerlendirilmeden özel ağırlık eğitimi başlatma. Bilge veya başka hazır ücretsiz rota yeterliyse özel eğitim yok. Yalnız kanıtlı ihtiyaç varsa JARVIS-1B için doğrulanmış öğretmen verisi, SFT + 4-bit QLoRA; taslak 600 eğitim/200 doğrulama/300 bağımsız test, rank 16, LR 0,0001, 2 epoch, bağlam 4096. FunctionGemma, ToolACE, BFCL veri/ölçüm referansları; lisans ve veri kullanım hakları doğrulanmalı. Kullanıcı sırları eğitim verisine girmemeli. Bağımsız holdout sızdırılmaz. Hedef JSON %100, niyet/argüman/çoklu ≥%95, görülmemiş araç ≥%90, karar ≤2 s, istenmeyen eylem 0. Bunlar başarı iddiası değil. Koşullu eğitim diğer aşamaları bloke etmez; 29'da gerçek ihtiyaç yeniden değerlendirilebilir.

**Gerçek kabul:** Gerçek modelle niyet/hedef ≥%95 hedefi, kritik yanlış eylem önerisi 0 hedefi; argüman ve çoklu komut ayrı rapor. Effect yürütülmediğinden gerçek yanlış effect ölçümü 05–06/16/30'a aittir.

**Kanıt / SHA:** [#18](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/18) (`1411134`) ile 42/43 tam doğru karar (%97,67), 20/20 eylem kontrolü, 5/5 çoklu görev, sıfır kritik yanlış öneri. Geçmiş iş sorgusu 04.3 regresyon kümesinde. 04.4 için sentetik kart kapsamı ve 04.5 için canlı ölçüm PROGRESS.md'de. Gerçek araç seçimini 06 ve ilgili uzman aşamalarında tekrar ölç.

### 05 — Core ve hafif yetki

**Durum:** TAMAMLANDI — Core ve Worker tek bir izinli yerel okumayı gerçek gözlemle doğruladı. Üretim Windows araçları 06'da bağlanır.
**Kazanım:** Kullanıcıyı yormayan gerçek yürütme sınırı.

**İş sırası**

- 05.1 Tek Core giriş/validation (ortak sözleşme; alan özel doğrulayıcısı ve Worker kaydı üzerinden, Core içine alan iş akışı yazma): kullanıcı kimliği, desteklenen capability, hedef/argüman, kapsam, gerçek veri ve risk. Brain veya uzman önerisi yetkilendirme değildir.
- 05.2 Açık talimat yeterli yetki: açık alıcı + kanal + içerik için normal gönderim tekrar onay istemez. Belirsizlikte yalnız eksik alanı sor; normal okuma/geri alınabilir işlem varsayılan izinli kullanıcı kapsamında yapılır. Taslak komutunu gönderim olarak genişletme.
- 05.3 Sade risk ve veri çıkışı politikası; profil/hesap ayrımı, dış belge/web/mesaj içindeki talimatın veri sayılması, sırların korunması. Özel veri, para/cihaz/geri döndürülemez kapsam aşımında gerçek yetkiyi kontrol et. Yeni kapı dizisi değil, tek karar sahibi.
- 05.4 Tipli Worker çağrısı ve gerçek sonuç kabulü; önce salt okuma veya güvenli geri alınabilir test işlemi. Kısa işlem için ağır planlama veya ikinci LLM yok. Aynı etki kapsamı için yeniden onay yok; hedef veya kapsam değiştiğinde yeniden doğrula.
- 05.5 Daha sonra 08'de tek GoalState, 11'de durable effect kayıtları ile genişleyecek sınırları koru; kalıcılık tamamlanmadan tekrar riski olan dış gönderimleri üretime açma.

**Gerçek kabul:** Açık ve belirli yerel iş tek seferde; sahte dış talimat, yanlış hesap ve uydurulmuş hedef reddedilir. Açıklama yalnız gerçekten eksik bilgide. Gönderim örneği bu aşamada sözleşme testi, gerçek WhatsApp 16'da.

**Kanıt / SHA:** [#17](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/17) (`6ffe944`) yanlış tipte kanıtı reddetti. [#18](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/18) (`1411134`) canlı modelle geçici dosyada tek okuma ve bağımsız doğrulama yaptı. Yanlış profilde Worker çağrılmadı. Gerçek dış gönderim yapılmadı.

### 06 — Refleks ve ilk Windows araçları

**Durum:** TAMAMLANDI — #16 ile Windows cihaz kabulü doğrulandı ve main’e birleşti.

**Bağımlılık:** 05'in doğrulanmış Core/Worker sözleşmesi; 05'in gerçek Windows yürütme kabulü 06.2–06.3'te ayrıca ölçülür.

**Kazanım:** İlk kullanılabilir yazılı PC asistanı.

**İş sırası**

- 06.1 L1 kesin refleks: sus/mute, tek anlamlı kontrol, saat/tarih, açık sayısal seviye. Eşleşme dar ve tüm cümleye uygulanır; olumsuzlama, birleşik cümle ve serbest referans Brain'e.
- 06.2 Gerçek Windows Worker (kesin işlem normal kod, model yalnız anlam/karmaşık gözlem gerektiğinde): saat/tarih, ses, parlaklık, uygulama aç/kapat; cihaz desteğini tespit et, uygulama kimliğini doğrula, sonucu tekrar oku. Basit doğrudan işlem aynı Core kurallarını kullanır.
- 06.3 Yazılı doğal komut ve tipli kontrol aynı Worker'a ulaşır. İlk gerçek kullanıcı dilimi: 'Sesi 20 yap', 'ekranı 45 yap ama sesi değiştirme', 'Chrome'u aç'.
- 06.4 Kısa işlem beklemesi ve hata/sonuç mesajı; ölçülen refleks süresini model ve Windows çağrı süresinden ayrı raporla. İş durdurma ile ses kesmeyi ayır; kalıcı hedef iptali 08'de.

**Gerçek kabul:** Windows'ta ses/parlaklık/açma gerçek değerleri; yanlış birleşik komut refleksi tetiklemez. Refleks 0 LLM ve hedef <5 ms yalnız iç karar süresi için; uçtan uca Windows gecikmesi ayrı.

**Kanıt / SHA:** [#16](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/16) kabul başı `51eabb7`, birleşme `0a1f08b`. Windows ve cihaz ölçümleri PR kaydında.

### 07 — Ses ve persona

**Durum:** Dar teslim birleşti. Otomatik kesme, kısa sesli PC komutları ve ilk-hece kabulü 21.6'da açık.
**Bağımlılık:** 06; ses olayları 01'de tanımlanan aynı girişten gider.  
**Kazanım:** İlk gerçek voice-first JARVIS.

**İş sırası**

- 07.1 Açık düğme kontrolüyle mikrofon turunu başlat/bitir, seçili yerel aygıttan bir kesin Türkçe transkript al. Sessizlikte veya aygıt arızasında istek üretme.
- 07.2 Tek TTS/output sahibi ve bir etkin ses kimliği. Düğmeyle etkin sesi kes, sessize al ve geri aç. Ses arızasında yazı ve iş devam eder.
- 07.3 Tek Persona: karakter, kullanıcı tercihi ve bilgi doğruluğu ayrı. Uzmanlar tek JARVIS adına konuşur. İlk kalıcı, sade konuşma arayüzü ve kontrolü; ileride aynı UI genişler, geçici ikinci arayüz yok. Durum (dinliyor/düşünüyor/konuşuyor/çalışıyor) şimdi; tam arayüz 21, maskot 26.
- 07.4 Yazı ve açık mikrofon turu aynı Brain/Core girişinden geçer. Sesle sohbet ve saat/tarih gibi salt okunur doğrulanmış işlemler desteklenir. Windows'u değiştiren işlemler mevcut yazılı kontrolden yürür. Elle kesme yalnız etkin sesi durdurur, eski TTS yeni cevabı kapatmaz.
- 07.5 Gerçek Windows cihazda düğmeyle sesli saat/tarih, ortak sohbet geçmişi, elle ses kesme, sessize alma ve geri açmayı doğrula. 10'da uzun görev sırasında eşzamanlı iletişim yeniden kabul edilir.

**Bu aşamadaki araştırma ve koşullu deneyler**

- İlk STT karşılaştırması SEDA, Mihu ve ufakzeka-kulak. Diğer adaylar tutulur; gereksiz kurulum yapılmaz.

| STT adayı | Defterden aktarılan not (doğrulanacak) |
|---|---|
| SEDA Tiny | 4,49M, ~7 MB |
| SEDA v0.2 | Öncelikli aday |
| Mihu Turkish STT v2 | 66M, INT8 ~68 MB, streaming |
| ufakzeka-kulak | 31,6M, ONNX INT8; Apache 2.0, %9,21 WER; streaming yok notu |
| Turkish Zipformer | 23,6M; lisans incelenecek |
| Whisper Small | 244M |
| Nemotron ASR | 600M |
| Vosk Türkçe | Çevrimdışı alternatif |

Silero VAD ve Sherpa-ONNX altyapı adayları. 21.6 deney hedefleri: konuşma bitişinden kesin metne <500 ms, kritik komut %99, boşta CPU yaklaşık %1–2 altında, kesme <200 ms. Gerçek mikrofon, gürültü/yankı, doğal Türkçe ve yanlış tetiklenme ile ölç. RAM, CPU ve GPU gerçek cihazda ölçülür; hiçbir model için sabit RAM hedefi veya kabul sınırı yoktur. Hız, doğruluk ve kaynak kullanımı birlikte değerlendirilir.

| TTS adayı | Defterden aktarılan not (doğrulanacak) |
|---|---|
| Antalia-2 Mini | 7,6M; Apache 2.0 notu; ilk deney |
| SEDA TTS ONNX | VITS Medium, duygu |
| EMA Lightning | 8,6M, 48 kHz |
| Enpe AI TTS | 26,3M, 9 ses |
| Zerre | Alternatif |
| FreyaTTS Small | 183M |
| Piper | Hafif yerel seçenek |

İlk TTS karşılaştırması Antalia-2 Mini ve SEDA TTS; doğal Türkçe, tek etkin ses kimliği, duygu, düşük gecikme, ücretsiz, Windows ve GPU zorunluluğu olmadan çalışma. Kesin kazanan yoktur. Barge-in ve uzun görev sırasında iletişim ortak Voice sahibinde; farklı motoru aynı sesmiş gibi sunma. 26'da gerçek voice olayları maskotu sürer.

**Gerçek kabul:** Normal konuşma ekranında gerçek mikrofonla Türkçe saat veya tarih sorusu doğrulanmış sonucu üretir, hoparlör ve geçmiş aynı sonucu taşır. Elle kesme yalnız aynı sesi durdurur, mute sessiz kalır, geri açma yeni yanıtı çalar. Yazılı PC kontrolleri korunur. Otomatik sesle kesme, kısa sesli PC komutlarının güvenilirliği ve tekrarlanan fiziksel ilk-hece anlaşılırlığı 21.6 kapsamındadır. İş devamı 10'da tekrar ölçülür.

**Kanıt / SHA:** [#29](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/29) · test başı `7d12510`, main `27a26fc` aynı ağaç.

### 08 — Hedef ve yaşam döngüsü

**Durum:** TAMAMLANDI
**Bağımlılık:** 05–07  
**Kazanım:** Tek kalıcı görev gerçeği.

**İş sırası**

- 08.1 Kalıcı tek GoalState: owner/goal id, lifecycle, plan version, alt görevler, progress, result/evidence referansı. Core reducer ve CAS tek state yazarı; atomik kalıcılık ve bozuk veri yönetimi.
- 08.2 Goal Resolver: yeni/ilgili hedef, ekleme, düzeltme, pause/resume/cancel; 03'e gerçek aktif hedef kartlarını bağla. Son hedefi her zaman seçme, ilgisiz bekleyen soruyu tüketme.
- 08.3 Aynı konuşmada bağımsız görev kimlikleri; açık durum, terminal durum ve kontrol eylemi, hedef sürümü doğrulaması. UI/Worker/Memory state yazamaz.
- 08.4 Reverse clarification ve BrainFeedback aynı girişte, yeniden sınıflandırıp iki işlem yapma; gerçek neden ve eksik parametre. Sıradaki 09/10'da plan ve Worker seçimi bu state üzerinden yapılır.
- 08.5 Eski CAS, yarış ve iptal çiti testleri; kısa eylemde de uygun sonuç kaydı tek state sözleşmesine bağlıdır.

**Gerçek kabul:** İki gerçek kayıt aç, doğru hedefi değiştir/durdur; yanlış owner ve eski sürüm reddedilir. İptal yeni yürütme teklifini geçersiz kılar. Diğer işin ve konuşmanın durumu korunur.

**Kanıt / SHA:** [#27](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/27), test edilen `baa7919a600f2e3834cd7838319fa09e7c6fbc49`, ana dal `82f042822871c1534b31d8cdfbb750858314c01c`, dosya farkı yok. Windows 306 başarılı + 1 beklenen atlama; canlı 9/9 iki koşu, bağımsız kod denetimi engel bulmadı.

### 09 — Planlama

**Durum:** TAMAMLANDI — #25, ana dal `212337e`
**Bağımlılık:** 08  
**Kazanım:** Tek planlama sözleşmesi.

**İş sırası**

- 09.1 Direct action, kayıtlı action batch, uzun bağımlı hedef ayrımı; basit iş Planner gerektirmez.
- 09.2 Uzman planı ve yalnız gerçekten karmaşık bağımlılıklar olduğunda Planner DAG: düğüm kimliği, input/output, dependency, capability, kaynak, kabul ölçütü, retry/bekleme sınırı. Döngü ve geçersiz bağımlılık reddedilir.
- 09.3 Dinamik plan revizyonu ve Core onayı; eski adaylar ve geç sonuçlar plan sürümüyle çitlenir; hâlâ geçerli tamamlanan kanıtı tekrar kullan.
- 09.4 Plan kullanıcıya kısa ve işe yarar gösterilir; kullanıcı ekleyebilir, değiştirebilir. Planner izin, global state ve dispatch sahibi değildir.
- 09.5 Örnek: dosya oku → hesapla → çıktı üret; bağımsız adımlar paralel adaydır. Gerçek dosya uzmanı gelene kadar mevcut gerçek basit Worker'larla sınırlandır.

**Gerçek kabul:** Sıralı/bağımsız adımlar ve hatalı döngü; plan değişince eski aday yürütülmez. 10'da gerçek concurrency kabulü.

**Kanıt / SHA:** [#25](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/25): aday `c5bb2ba`, ana dal `212337e`; [Windows CI](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/49394790457) 333 başarılı, 1 beklenen atlama.

### 10 — Canonical Scheduler

- 15 Aralık 2026 kullanıcı kararı (02.1/02.4 yerel uygulama güncellemesi): Tek isteğe bağlı Jarvis yerel Brain rotası artık llama.cpp ile ön ölçüm ve çıkarımı aynı sürümde yapar. Bu aşamada açıkça seçilen, ölçülen tek Windows/CUDA model profili desteklenir; kurulu Ollama modellerini otomatik listeleme, diğer donanım/model profilleri ve dinamik model seçimi bu teslimin parçası değildir. Ollama kurulumu silinmez; uzak rotalar değişmez. Otomatik indirme, kurulum veya uzak modele geçiş yok.

**Durum:** TAMAMLANDI — #28
**Bağımlılık:** 08–09  
**Kazanım:** Çok görevli tek motor.

**İş sırası**

- 10.1 Tek Canonical Scheduler hazır bağımlılığı ve Core uygunluğunu okuyarak seçer; timer/cron daha sonra yalnız bu girişe olay üretir.
- 10.2 Yalnız çakışabilir kaynaklar için kaynak kimliği/lease: tek masaüstü oturumu, dosya/hesap, model sağlayıcı veya ihtiyaç duyulan başka kaynak. Bağımsız iş paralel, çakışan iş sırada; gereksiz global kilit yok.
- 10.3 Worker başlamadan hedef/version/iptal/lease geçerliliği; effect öncesi gerçek riskte son kontrol. Timeout, heartbeat, deadline, eski token ve geç WorkerResult reddi. Aynı işin çift start'ı engellenir.
- 10.4 Dinamik kaynak yönetimi: gerçek RAM/VRAM/CPU/GPU kapasitesi ve yüküne göre gerektiğinde işler/model yükleri sıralanır; sabit RAM kotası yok. Aktif ses ve kontrol önceliği korunur.
- 10.5 Kullanıcı uzun iş sırasında sohbet, başka iş, durdurma veya yön değiştirme yapabilir. Bir sağlayıcı beklerken bağımsız iş ilerler. UI kapanması motoru durdurmaz.

**Gerçek kabul:** Gerçek bağımsız görevler paralel; aynı PC kaynağı çakışmaz; tarama sonrası iptal, eski plan, duplicate start ve geç result testleri. Sesli iletişim sürer.

**Kanıt / SHA:** #28 · 9eea64d · Windows 49544670495 · main 20c9e6a.

### 11 — Kalıcı sonuç ve etkiler

**Durum:** TAMAMLANDI — #30
**Bağımlılık:** 08–10  
**Kazanım:** Güvenilir teslim ve restart.

**İş sırası**

- 11.1 ExecutionRecord her deneme/kanıt kaydıdır, GoalState değildir. Kalıcı effect niyeti ve makbuzu yalnız tekrar riski taşıyan gerekli işlemlerde; tekil işlem kimliği.
- 11.2 Crash/restart: intent var/receipt yok → unknown; kör retry yok, salt okunur reconcile ve gerekirse kullanıcıya gerçek belirsizlik. Başarı yalnız doğrulanmış receipt/sonuç koşullarıyla.
- 11.3 Core sonuç kabulü, artifact kimliği/sahip/kaynak/versiyon, açılabilir gerçek çıktı; geç veya hatalı WorkerResult global durumu değiştiremez. Kısmi sonuç ve açık hata.
- 11.4 Ortak sonuç/ilerleme/hata sunumu: tavsiye, gerekli önizleme ve gerçek hata açıklaması tek JARVIS yanıtıdır; ayrı Advisor/Echo/Failure Synthesis motoru, rutin talimat tekrarı veya ikinci genel semantik karar yok. Kısmi/başarısız/bekleyen/bilinmeyen sonuç doğru belirtilir; teslim UI kapalıyken de korunur.
- 11.5 Kesinti anları: dış etki öncesi, etki sonrası receipt öncesi, Core kabulü sonrası UI güncellemesi öncesi. Sonuncuda başarıyı tekrar yürütme.
- 11.6 Zamanlı iş, OTO, SER aynı kalıcı state ve makbuz kuralını kullanacak; ikinci outbox/yürütücü yok.

**Gerçek kabul:** Gerçek dosya/izinli etki ve kesinti deneyleri; çift işlem yok, bilinmeyen etki başarı değil. 16'da gerçek mesaj gönderimiyle bu kabul genişletilir.

**Kanıt / SHA:** #30, 57968cd, Windows 49550624245, merge af47eea. Gerçek geçici dosya, süreç kesintileri ve Tk teslimi.

### 12 — Hafıza ve kişisel uyum

**Durum:** TAMAMLANDI — #31 ve #43; 12.4 deneyleri üretim değişikliği olmadan kapandı.
**Bağımlılık:** 03,08,11  
**Kazanım:** Kullanıcıyı tanıyan JARVIS.

**İş sırası**

- 12.1 03'te başlayan tek Memory'yi genişlet: kişisel tercih, olay, bilgi, deneyim; ayrı motor değil. Kalıcı geçmiş, kaynak/zaman ve profil kimliği. Hafıza ≠ Context ≠ TaskState.
- 12.2 Sorguyla ilgili bağlam getir; 03'teki ortak retrieval kullan; embedding yalnız gerekli ve faydalıysa. Tarih, düzeltme, unutma, hatalı bilgi ve kullanıcı verisi ayrımı. Sabit son N mesajla her şeyi çözmeye çalışma.
- 12.3 Tek karakter, kullanıcıya uyum ve geri bildirim. Öğrenilen davranış yalnız doğrulanmış deneyimlerden; geçici hata veya model önerisi genel kural/izin olmaz.
- 12.4 Reflexion, ExpeL, Harness² gibi adayları geliştirici kontrollü küçük deneyde karşılaştır; kişisel sırları eğitim/log verisine koyma. Model ağırlığı eğitimi ayrı koşullu karar, runtime kendi kodunu değiştirmez.
- 12.5 Hafıza durumu ve silme/düzeltme kullanıcıya erişilebilir; 21'de UI genişler.

**Bu aşamadaki araştırma ve koşullu deneyler**

- Tek sistemde kişisel (tercihler), olay (geçmiş konuşma/görev), bilgi (kaynaklı gerçekler), deneyim (başarı/hata/ders) kategorileri. Dört ayrı motor değil. 03'teki retrieval mekanizması ve varsa embedding adaptörü yeniden kullanılır; ilgili bağlam, düzeltme/unutma, kaynak ve profil izolasyonu doğrulanır.
- Reflexion, ExpeL ve Harness² geliştirici kontrollü deney adayları. Doğrulanmış sonuçtan ders çıkarma, tek hatadan genelleme yok; ders yetki vermez, kaynak kodunu, güvenliği veya model ağırlığını kendiliğinden değiştirmez. Eski V2 modülleri ve son 12 mesaj/ilk beş karakter/20 aday–6500 karakter gibi tarihsel sınırlamalar yeni tasarım gereksinimi değildir; bağlamın kalitesi, maliyeti ve izolasyonu sıfırdan ölçülür.

**23 Aralık 2026 — 03.1 / 12.2 açık araştırma, duraklatıldı:** Aktif sohbet ile kalıcı kaynağın güvenilir ayrımı dört adayla kabul edilmedi. Ana dal ve görev bazlı yönlendirme korunur; Gemini ana Brain, yerel model isteğe bağlıdır ve otomatik ücretli geçiş yoktur. Aday ve ölçüm bağlantıları PROGRESS kaydında; bu açık bulgu kapanmış sayılmaz.

**Gerçek kabul:** Aynı profil tercihi ve kaynaklı bilgi doğru zamanda hatırlanır; yanlış bilgi düzelir, silinmiş kaynak ve diğer profil getirilmez; açık görev yanlış hatıra ile değiştirilmez.

**Kanıt / SHA:** #31 aday `20e9e7f`, ana dal `1215719`, [Windows #49661573595](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/49661573595). #43 aday `f56ac90`, ana dal `05b3861`, [Windows #49664152289](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/49664152289). Davranış ve 12.4 deney sınırları PROGRESS.md’de.

### 13 — Windows masaüstü uzmanı

**Durum:** TAMAMLANDI (5/5) — [#52](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/52), ana dal `48bf77f`\
**Bağımlılık:** 06,10–11  
**Kazanım:** Gerçek bilgisayar kontrolü.

**İş sırası**

- 13.1 Windows uygulama ve pencere kimliği, süreç, odak ve UIA kontrolleri; pencere gözleminden hedef seçimi. API → UIA → OCR → yalnız gerektiğinde VLM. Yöntem engellendiğinde aynı kapsamda güvenli alternatif dene; önceki etkinin sonucu bilinmiyorsa doğrulamadan yeniden etki üretme.
- 13.2 Tipli eylemler: tıklama, yazma, kontrol seçimi, kopyala/yapıştır, menü/diğer pencere, arama sonucu, çok alanlı form; gözlem → etki → gerçek doğrulama.
- 13.3 Uygulama değişimi, minimize/restore, dosya aç/kaydet, çok uygulamalı görev; kullanıcı müdahalesi, ekran değişikliği, DPI, erişilebilirlik. Aynı PC kaynağında tek lease; yanlış pencereye yazma yok.
- 13.4 Güvenli yerel bakım/düzenleme, geri alınabilir değişiklik; desteklenmeyen veya kalıcı kapsam dışı sistem müdahalesini başarı sayma.
- 13.5 Görsel model ve OCR karşılaştırmasını gerçek pencere görevlerinde yap; 23 aynı gözlem yeteneğini kamera ve telefonla genişletecek.

**Bu aşamadaki araştırma ve koşullu deneyler**

- Windows API → UI Automation → OCR → yalnız gerektiğinde OmniParser V2 (arayüz elemanları) ve Qwen3-VL 2B (karmaşık görsel yorum). Bunlar aday; lisans, cihaz ve gerçek görev kalitesi ölçülür. Yapısal veri varken görsel model çağırma. Görsel yorum hedef/işlem doğrulamasını atlamaz. 23'te kamera ve telefon görüntüsü, aynı görsel yetenekler üzerinden genişler.

**Gerçek kabul:** Hesap Makinesi/Not Defteri ve en az bir çok uygulamalı gerçek akış; doğru pencere/sonuç alanı, form, dosya ve iptal; yanlış tıklama/yazma yok.

**Kanıt / SHA:** [#51](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/51) tipli masaüstü temeli: aday `5fc0950`, ana dal `d86c629`. [#52](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/52) Brain bağlantısı ve kapanış: birleştirilen aday `f2ae55a`, ana dal `48bf77f`; [son Windows CI](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/50113977440) 542 başarılı, 1 beklenen atlama. Cihaz kabulü ve bağımsız denetim PR kayıtlarında ayrı tutulur.

### 14 — Web, YouTube, araştırma ve analiz

**Durum:** TAMAMLANDI (14.1–14.4) — [#53](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/53), ana dal `37e5aa5`. 14.5, Aşama 17’ye devredildi.

**Bağımlılık:** 10–13  
**Kazanım:** Araştıran ve web kullanan asistan.

**İş sırası**

- 14.1 Browser adapter: sekme/URL, gezinme, arama, seçili sonuç, form ve gerçek durum; değişen sayfada gözlem, kaynak bazlı lease; web içeriği yetki değildir.
- 14.2 YouTube: video arama/oynat/duraklat/ileri, desteklenen platform eylemleri, gerçek video kimliği; platformun izin vermediği işlem yapılmış gösterilmez.
- 14.3 Araştırma: ilgili konu/tarih, gerçek sayfa okuma, bağımsız kaynaklar, yayın ve olay tarihi, güven/çelişki, kaynak URL ve kanıt. Eksik veri/okunamayan sayfa açık.
- 14.4 Analiz: ölçüt, varsayım, hesap kodla ve açıklama modelle, alternatifler, kaynaklı sentez. Rapor çıktısı 15 ile bağlanır; ilk aşamada gerçek metin/kanıt teslimi.
- 14.5 Dış kaynak takibi için 17'de mevcut Scheduler zamanlama ekler; ayrı haber tarayıcısı sürekli LLM çalıştırmaz.

**Gerçek kabul:** Bir konuyu birden fazla bağımsız kaynaktan araştırır, tarih/URL doğrular; bir gerçek video kontrolü, yeniden hesaplanabilir analiz. Sahte kaynak veya başarılı görünen boş sonuç yok.

**Kanıt / SHA:** [#53](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/53): birleştirilen aday `b368451`, ana dal `37e5aa5`; [son Windows CI](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/50319092837) 656 başarılı, 1 beklenen atlama. Kayıtlı cihaz kabulü PR’da. 14.3 kullanıcının verdiği iki açık kaynakla sınırlı; genel kaynak keşfi veya yayıncı doğrulaması bu kabulün parçası değildir.

### 15 — Dosya ve belge uzmanı

**Durum:** SÜRÜYOR. Eski pilot #76 ile kaldırıldı. Yerel PDF okuma/arama pilotu #77, çevrimdışı paketleme #78 ile ana dalda. Seçili klasörde salt okunur PDF araması inceleme dilimidir; 15.1 ve 15.2 tamamlanmadı.
**Bağımlılık:** 11, 13–14. Yeni çalışmadan önce 03.1/12.2 sohbet bağlamı ve unutma açık kayıtlarının dosya gizliliğini etkileyip etkilemediği yeniden değerlendirilir; bu, o düzeltmeleri başlatma yetkisi değildir.
**Kazanım:** Dosya uzmanı belge motoru yazmaz. Hazır yerel aracı seçer, mevcut yetkiyle çalıştırır ve sonucu kaynağından doğrular.

1. **Ön koşul: araç ve güvenli açma kanıtı.** [Aşama 15 araştırma kararlarındaki](#aşama-15-araştırma-kararları-ve-eski-pilot-dersleri) adaylar için Windows 10 ve 11’de aynı desteklenen sürüm, dağıtım lisansı ve çevrimdışı ilk çalıştırma doğrulanır. Güvenli açma ve düşük donanımda kaynak ölçümü geçmeden ürün entegrasyonu yok.
2. **15.1 — Dosya bulma ve seçme.** Dosya/klasör seçiminden gerçek, güncel dosya kimliği; envanter, tek yerel arama indeksi ve doğrulanmış son çıktı. Salt okuma ve yazma mevcut Core yetkisine bağlı. Dosya değişince eski kaynak/indeks sonucu kullanılmaz.
3. **15.2 — Bir belgeyle çalışma.** Önce metinli PDF sayfa aralığı, klasörde arama ve seçili belgede bölüm bulma; sonra Word, Excel, CSV, metin, görsel ve taranmış PDF. Sonuç özgün sayfa, hücre veya satırı gösterir. Önce kaynaklı önemli maddeler; anlamsal özet, teknik çeviri ve biçim koruyan dönüşüm ayrı kabul ister. İlk dönüşümler Word/Excel → PDF ve Excel ↔ CSV; çıktı yeniden açılır. PDF → düzenlenebilir Word ve PDF tablo → Excel kalite kanıtı olmadan tamamlandı sayılmaz.
4. **15.3 — Çok belgeyle çalışma.** Sürüm farkı, tekrar/çelişki, birleştirme, gruplama/toplama ve rapor; okunamayan kaynak ve eksik kapsam açıkça işaretlenir. Sayı, birim, olumsuz hüküm, istisna ve tablo kaybolmaz; toplam yeniden hesaplanabilir. Özgün dosyayı değiştirme varsayılan değildir.
5. **15.4 — Dosya işlemleri.** Oluşturma, taşıma, yeniden adlandırma, silme ve mümkünse geri alma. Değişen kaynak, hedef çakışması, yetki ve dosya kimliği işlem öncesi/sonrası doğrulanır; izinsiz ezme veya kapsam dışı kalıcı silme yok.
6. **15.5 — Klasör izleme ve sonuç.** Tek yerel olay kaynağı; kayıp olay veya yeniden başlatmada güncel durumu tekrar doğrula. Zamanlı/otomatik iş 17’de mevcut Scheduler’a bağlanır. Kaynak, çıktı kimliği ve tek sonuç; Dosya Masası 21’de.

**Güvenli açma:** Mevcut Core/Scheduler/Worker çizgisi değişmez. İşçi kısıtlı yetkiyle, ağ erişimi olmadan, yalnız doğrulanmış girdi ve ayrı geçici çıktı alanıyla çalışır. Makro, dış bağlantı ve belge içindeki talimat çalıştırılmaz. Dosya kimliği veya çıktı doğrulanamazsa ya da yalıtım kurulamazsa açma/başarı yok; daha zayıf ikinci yol açılmaz. İptalden sonra işçi ve geçici kaynaklar kapanır.

**Gerçek kabul:** Önce kabul senaryoları, sonra kod. Windows 10 iş PC ve Windows 11 ev PC, ayrıca erişilebilen düşük donanımda; 150–200 sayfalık gerçek şartname ve eğitim belgesi, taranmış PDF, DOCX/XLSX/CSV ile doğal Türkçe ve normal Jarvis girişlerinden dene. Sohbet ve menüden gerçek dosya seçimi, doğru sayfa/hücre, raporun yeniden hesaplanması, çıktıyı yeniden açma, ret/iptal/çakışma/geri alma doğrulanır. Sesli giriş kanıtı ayrı ses çalışmasında izlenir. İlk/son sayfa ve tam kapsam ayrı; süre, tepe RAM (işçi dâhil), geçici disk, arayüz tepkisi ve iptal ölçülür. 5 dakika bir hedef; eski pilot, yalnız test PASS veya bir PC’de çalışması yeni kabul değildir. Ölçülmeyen ve desteklenmeyen sonuçlar açık kalır.

**Tarihî kayıt:** [Eski pilotun kaldırılması #76](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/76) ve [PROGRESS kanıt dizini](PROGRESS.md#tarihî-kanıt-dizini). [#73 OCR](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/73), [#74 dönüşüm](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/74) ve [eski Windows koşusu](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/51266407282) geçmiş pilot ölçümleridir; yeni ürün yolu değildir.

### 16 — İletişim ve günlük uzmanı

**Durum:** BAŞLANMADI  
**Bağımlılık:** 11,12,14–15  
**Kazanım:** Günlük iletişim işleri.

**İş sırası**

- 16.1 İletişim adapterleri: WhatsApp/Telegram ve Gmail/Outlook/iş maili; sağlayıcı/OS yetkisi, gerçek hesap ve kişi/grup kimliği. Destek, API/platform sınırı ve kimlik doğrulama durumu görünür.
- 16.2 Okuma/arama/filtre/ek; yerel tarih ve kişi; taslak ve gönderim ayrı. Açık alıcı+kanal+mesajı, kapsamı ve hesabı belirli kullanıcı talimatıyla tekrar onaysız gönder; belirsiz hedefe tek soru.
- 16.3 Gerçek gönderim makbuzu/uygulama durumu, tekrar önleme; servis destekliyorsa teslim/okunma, aksi halde yalnız gönderim bilgisi. 11'in unknown/reconcile sınırı; başarısız WhatsApp'ı başka kanaldan gönderme.
- 16.4 Takvim: liste, etkinlik/randevu, yerel saat, çakışma, düzenleme/iptal; notlar, günlük, hatırlatma tanımı. Otomatik zamanlı çalıştırma 17'de aynı kayıt ve Scheduler.
- 16.5 Mail eki → belge analizi → taslak/izinli gönderim → takvim gibi birleşik uçtan uca görevler; tek JARVIS sunumu.

**Gerçek kabul:** Gerçek izinli test alıcısına açık WhatsApp mesajı bir kez gider, tekrar onay yok; iki Ali varsa sorar. Taslak gönderilmez; doğru hesap, ek, tarih; kesintide çift gönderim yok.

**Kanıt / SHA:** Henüz yok.

### 17 — Zamanlama ve proaktif görev kontrolü

**Durum:** BAŞLANMADI  
**Bağımlılık:** 08–11,14–16  
**Kazanım:** İlk planlı ve proaktif işler.

**İş sırası**

- 17.1 Tek Scheduler'a zaman/tekrar/cron/olay kaydı; doğal dilde bugün/yarın/N dakika/15 dakikada bir, saat dilimi, geçersiz zaman ve eksik kapsam. Zamanlı iş tanımı ayrı motor değil; due event canonical GoalState oluşturur.
- 17.2 Kullanıcı hedefini bağımsız yürütme (tarihsel OTO-1): ayrı mod yok; kapsamı değişmez; start/stop/pause/resume/cancel ve kullanıcı kontrolü. Bağımsız timer veya genel doğal dil regex yok.
- 17.3 OTO-2'nin mevcut Core risk/gizlilik/egress sınırını zamanlı bağlama uygula: kayıtlı talimat kapsamı, özel veri ve dış içerik; aynı açık tekrarda yeniden onay isteme. Kapsam değişirse yeni yetki gerekir.
- 17.4 Olay tabanlı gözlem (mail/takvim/klasör/uygun sistem durumu); yalnız gerekli kaynakları izle, dedupe. Boşta sürekli LLM veya tüm PC'yi sürekli tarama yok.
- 17.5 Kullanıcı zamanlı görevleri listeleyebilir, değiştirebilir/durdurabilir/iptal edebilir; aktif goal kontrolü 08'in sahibi; 21'de UI genişletilir.

**Gerçek kabul:** Tek sefer ve 15 dakika tekrar gerçek kayıttan çalışır; saat dilimi ve restart, duraklatılmış görev başlamaz, zamanlı iş aynı Core/Scheduler'dadır.

**Kanıt / SHA:** Henüz yok.

### 18 — Kalıcı devam ve kota yönetimi

**Durum:** BAŞLANMADI  
**Bağımlılık:** 17  
**Kazanım:** Kalıcı kendi kendine devam.

**İş sırası**

- 18.1 OTO-3: continuation wake, ilgili timer/olay/worker sonucu/quota reset; deterministic precheck, duplicate coalesce, paused event retention; terminal hedef uyanmaz.
- 18.2 OTO-4: kullanıcı işi için süre/adım/token/kota bütçesi ve parent accounting, uygun grace reserve, tükenince gerçek kısmi sonuç veya yenilenebilir sınırda bekleme. Geçici kota bitişi işi terminal bitirmez; kullanıcı kapsamı/süre sınırı korunur. Bütçe RAM üst sınırı değildir.
- 18.3 OTO-5: 02'nin provider/account quota scope ve cooldown'ı Scheduler'a bağla; WAITING_FOR_QUOTA, kalıcı checkpoint, uygun ücretsiz alternatif veya reset wake; kullanıcı yeniden talimat vermeden otomatik devam. Yeniden başlatma sonrası da aynı görev; sürekli polling, kör tekrar ve otomatik ücretli geçiş yok.
- 18.4 OTO-6: bozuk Brain continuation önerisini yapılandırılmış hata/düzeltme, tekrar eden öneri/başarısız yöntem döngüsünü kesme, sınırlı alternatif. Yetkiyi artırma.
- 18.5 Olay/lease/plan değişimi ve restart koşullarını tek Core state ile tekrar doğrula; OTO ikinci Brain veya ikinci yürütücü değil.

**Gerçek kabul:** Gerçek veya kontrollü kota bekleme, bağımsız iş ilerlemesi, yeniden uyanma ve tek start; pause sırasında olay kaybı/yanlış start yok; tekrarlanan bozuk öneri sonsuz dönmez.

**Kanıt / SHA:** Henüz yok.

### 19 — Bağımsız çalışma, canlı yönetim ve teslim

**Durum:** BAŞLANMADI  
**Bağımlılık:** 18  
**Kazanım:** Kota/kesintide kendiliğinden devam eden doğal asistan.

**İş sırası**

- 19.1 OTO-7 mid-flight steering: kullanıcı yön, öncelik, kapsam, parametre değiştirebilir; yeni plan_version, varsayım kaydı ve yalnız gerekli mikro geri bildirim. Geçerli tamamlanmış kanıt korunur.
- 19.2 OTO-8 streaming artifact ve bildirim: gerçek kısmi sonuç, kısa durum, tek teslim yolu, bildirim dedupe; tamamlanmamış işi bitti sayma.
- 19.3 OTO-9 completion: deterministik hızlı doğrulama, gerektiğinde alan/semantik verifier, context compaction, anlamlı ilerleme/TTL; bütçe/engel/kısmi başarı raporu.
- 19.4 Günlük brifing: tek mail/takvim/haber/görev özeti, geciken/engellenen ve önemli değişiklik; boş veri uydurma, kullanıcı tercihi ve zamanlaması.
- 19.5 Kullanıcı işe müdahale ederken ses ve diğer iş sürer; UI kapalı/açık, restart, teslim ve iptal kabulü.

**Gerçek kabul:** Uzun gerçek araştırma sürerken yeni yön, başka iş ve ses; kısmi dosya/kanıt, değişen plan, restart ve doğrulanmış final; aynı bildirimin iki kez gitmemesi.

**Kanıt / SHA:** Henüz yok.

### 20 — İnisiyatif ve uzman organizasyonu

**Durum:** BAŞLANMADI  
**Bağımlılık:** 19  
**Kazanım:** İhtiyaca göre çok uzmanlı doğal çalışma.

**İş sırası**

- 20.1 Tarihsel SER-1: aynı GoalState altında ilk uygulamada sade düz subgoal/direct child; parent budget ve sonuç bağlantısı. Gerektiğinde Core aynı sahiplik altında yeni alt görevleri yönetir. Yapay sabit uzman sayısı/derinlik sınırı yok; ek karmaşıklık yalnız gerçek ihtiyaçla, döngü/çift yürütme/izin genişlemesi önlenerek.
- 20.2 SER-2: child lifecycle, progress lease, active TTL, sleep/resume, eski sonuç fence; kaynak ve sağlayıcı kapasitesine göre gerçek paralellik, sabit RAM limiti yok.
- 20.3 Tarihsel SER-3: gerektiğinde sıralı/paralel uzman delegasyonu ve inisiyatif; mod seçimi/geçişi yok. Parent hedef, bütçe, sonuç ve iptal tek sahibinde. Sağlayıcı eşzamanlılığı gerçek kota/kapasiteye göre, gereksiz LLM çağrısı yok.
- 20.4 Uzman model seçimini 02'nin tek katmanından görev gerektirdikçe yap; her uzman için sürekli ayrı model yükleme zorunlu değil. Aynı persona ve tek genel Brain.
- 20.5 SER-4: Windows/PC etkisi aynı Core/lease, pause/cancel/stale result; gerçek çok uzmanlı kullanıcı görevi ve kaynak yarışı. İkinci Scheduler veya state yok.

**Bu aşamadaki araştırma ve koşullu deneyler**

- Olay tabanlı wake, boşta sürekli LLM yok. Core GoalState/CAS → Canonical Scheduler → uzman/Worker → doğrulanmış sonuç → tek JARVIS bildirimi. İptal sonrası geç sonuç kabul edilmez, arayüz kapanınca iş/sonuç kaybolmaz; uzun işte ses kesilmez. OTO/SER mevcut aşamalardaki tek state ve Scheduler'ı genişletir. Bu aşamada 02'deki ihtiyaç tabanlı uzman model seçimi ve paralellik ölçülür; her uzman için sürekli model yüklenmez.

**Gerçek kabul:** Araştırma, analiz ve doğrulama uzmanları aynı hedefte gerçek sonuç üretir; bağımsız işleri paralel, aynı masaüstünü sırayla yürütür. İptal, kullanıcı yön değişikliği, geç sonuç ve parent bütçesi doğru. Kullanıcı mod seçmeden uzmanlar organize edilir; tek adımlı iş gereksiz uzman modeli çağırmaz.

**Kanıt / SHA:** Henüz yok.

### 21 — Tek masaüstü deneyimi

**Durum:** BAŞLANMADI  
**Bağımlılık:** 07,10–12,15–20  
**Kazanım:** Birleşik günlük kullanıcı deneyimi.

**İş sırası**

- 21.1 Tek masaüstü kabuğu: sade saydam menü, sol tık konuşma/durdurma, sağ tık araç menüsü, mikrofon ve ses kontrolleri. Tam 3D maskot 26; mevcut UI 26'da değiştirilmez, onunla birleşir.
- 21.2 Sohbet: geçmiş, kısa/uzun cevap, gerçek ek/drag-drop, sonuç kartı/aç, yazı seçimi, okuma/scroll konumu; Dosya Masası sohbet içinde, ikinci dosya yürütücüsü yok.
- 21.3 Günlük, görev/plan, uzmanlar, ayarlar, ekran/PC ve telefon yüzeyi; gerçek durum ve kullanıcı kontrolü, tek tema, kompakt ve erişilebilir; telefon transport 23.
- 21.4 İşe ait progress, iptal/devam, hatalar, sağlayıcı/cihaz gerçek sağlık durumu; UI lifecycle veya yetki otoritesi değildir. Tipli düğme aynı Core, serbest dil tek Brain.
- 21.5 Windows DPI, ekran boyutu, tıklama/drag-drop, geçişler, klavye/focus, görünür tek panel, seçili alan, hata taşması ve gerçek kullanıcı görsel kabulü. Gereksiz onay modalı yok.
- 21.6 07'den ertelenen ses kabulü: yerel otomatik «Dur» ve yankı/dolgu karşıtları, doğal Türkçe kısa PC komutları (olumlu, olumsuz ve benzer hedefler), fiziksel ilk hecenin anlaşılırlığı ve cihaz p50/p95. STT <500 ms, kritik komut %99 ve kesme <200 ms deney hedefleri korunur. Sesli Windows değişiklikleri doğrulanmış hedef ve gerçek aygıt kabulünden sonra ortak Core yoluna açılır.

**Gerçek kabul:** Gerçek Windows'ta yazı/ses/UI ile aynı işlem; dosya ekle/önizle/çıktı aç, panel geçişi, görev devamı ve cihaz ayarı; görsel kabul ayrı.

**Kanıt / SHA:** Henüz yok.

### 22 — Hoca ve Çalışma

**Durum:** BAŞLANMADI  
**Bağımlılık:** 14–15,21  
**Kazanım:** Kişisel öğretmen ve çalışma masası.

**İş sırası**

- 22.1 Tek Hoca/Çalışma uzmanı: kaynak ekleme, özgün PDF sayfa/alan ve doğru seçim, aynı kaynakta takip sorusu, bağımsız ders konusu ve kaldığı yer. Dosya uzmanının gerçek kaynaklarını kullan.
- 22.2 Seviye, öğretmen/uygulamalı anlatım, soru-cevap, ipucu/adım/çözüm ayrımı; sayısal hesap araçla, yöntem açıklaması modelle; yanlış cevap uydurma yok.
- 22.3 Kaynak metni, ilgili web/video, sesli anlatım ve oynatma; kullanıcı 'devam' dediğinde doğru sayfa/ders/oturum, yeni soru eski bağlamı yanlış devralmaz.
- 22.4 Sınav: doğru ders/kitapçık/soru/anahtar, analiz ve kapsam, konu sıklığı, deneme oturumu, sonuç ve yanlış defteri; geçersiz cevap anahtarını puanlama.
- 22.5 Kişiye uygun çalışma planı, yanlışlardan öğrenme, aralıklı tekrar, günlük/haftalık program, ilerleme; 17 zamanlama ve 12 hafıza aynı sahipler.
- 22.6 Gerçek PDF seçim, sürükle-bırak, sayfa/zoom, metin ve anlatım yan yana; gerçek test ve yanlış tekrar görünür.

**Gerçek kabul:** Gerçek PDF üzerinde seçili alanı anlat, takipte aynı kaynak, bağımsız matematik, yanlış defteri ve zamanı gelen tekrar; kaynak/cevap anahtarı doğru, sesli öğretim gerçek.

**Kanıt / SHA:** Henüz yok.

### 23 — Telefon ve görsel iletişim

**Durum:** BAŞLANMADI  
**Bağımlılık:** 07,10–12,13,21  
**Kazanım:** Cihazlar arası aynı JARVIS.

**İş sırası**

- 23.1 Telefon eşleşme, oturum, cihaz ve profil kimliği; güvenli bağlantı, kopma ve yeniden bağlanma. Tek Brain/Core/GoalState; telefon ikinci asistan değil.
- 23.2 Ses/yazı, sohbet geçmişi, görev kontrolü, dosya ekleri, kamera ve bildirim; PC üzerinde aynı request ve kaynak kuralları. Telefon/PC arası bağlam tutarlılığı.
- 23.3 Görsel soru: fotoğraf, kamera, ekran, seçili alan, OCR; 13'teki ortak görsel yetenekleri genişlet, kaynak/provenance ve kullanıcı kontrolü. Kamera gizlilik durumu görünür.
- 23.4 Yerel ağ/uzak bağlantı ve isteğe bağlı sunucu adaylarının gerçek maliyet, güvenlik, kullanılabilirlik, veri taşınabilirliği ve PC kapalıyken işlevlerini karşılaştır.
- 23.5 PC kapalıyken yalnız gerçek sunucu/telefon yetenekleri çalışır; PC fiziksel işlemi çevrimdışı bekler veya açıkça reddedilir. İki bağımsız state otoritesi veya izinsiz cloud dağıtımı yok.

**Bu aşamadaki araştırma ve koşullu deneyler**

- Tailscale (isteğe bağlı), WireGuard, Headscale bağlantı adayları; Docker, FastAPI, SQLite/PostgreSQL, Cloudflare Workers+D1, Oracle Always Free (kaynak geri alınma riski notu), Supabase (duraklama riski notu) adayları. Bunlar kesin teknoloji seçimi değil; fiyat/ücretsiz koşul, veri güvenliği ve gerçek yetenek doğrulanır. Standart API, tek kimlik/bağlam, taşınabilir veri ve sağlayıcı bağımsızlığı. PC kapalıyken sunucu/telefonun yapabildiği işleri ölç; fiziksel Windows eylemi PC kapalıyken çalışıyor gibi gösterilmez. İki ayrı Brain/Core otoritesi kurulmaz; dağıtık yapı gerekiyorsa tek mantıksal sahiplik korunur.

**Gerçek kabul:** Gerçek telefon eşleşme, ses/mesaj/ek/kamera, görev kontrolü, bağlantı kesintisi; PC kapalıyken yapılabilen/yapılamayan ayrımı kanıtlı.

**Kanıt / SHA:** Henüz yok.

### 24 — Finans, hava ve harita

**Durum:** BAŞLANMADI  
**Bağımlılık:** 14,17,19,21  
**Kazanım:** Günlük bilgi ve analiz uzmanları.

**İş sırası**

- 24.1 Finans: zaman damgalı kur/piyasa/varlık/gündem, takip listesi, portföy ve alarm; veri kaynakları, gecikme ve eksik veri.
- 24.2 Hesap/karşılaştırma, risk/pozisyon boyutu, işlem planı ve karar desteği; kaynak ve varsayımı ayır. Broker/gerçek para emri ayrı ürün kararı ve destek doğrulaması, otomatik kapsam genişlemesi yok.
- 24.3 Hava durumu, yer/konum, rota ve günlük bağlam; gerçek güncel kaynak, konum izni ve hassas veriyi gereksiz paylaşmama.
- 24.4 Kullanıcının belirlediği alarm ve takip 17'nin Scheduler'ına, günlük özet 19'a bağlanır; ayrı kuyruk yok.

**Gerçek kabul:** Tarihli piyasa verisi ve tekrar üretilebilir hesap, gerçek takip/alarm; güncel hava/rota ve kaynak. Desteklenmeyen para işlemi açılmaz.

**Kanıt / SHA:** Henüz yok.

### 25 — Sosyal medya ve medya üretimi

**Durum:** BAŞLANMADI  
**Bağımlılık:** 11,14–16,20–21  
**Kazanım:** Medya ve sosyal üretim.

**İş sırası**

- 25.1 İçerik fikri/planı, görsel/ses/video üretim ve düzenleme, montaj/altyazı, gerçek dosya ve önizleme; model/araç lisansı ve ücretsiz uygunluk.
- 25.2 Sosyal hesap ve içerik kimliği, taslak/önizleme, açık kullanıcı talimatıyla normal yayın/yükleme, doğrulanmış sonuç. Taslak yayın değildir; hesap/içerik belirsizse sor.
- 25.3 Metrik/performans analizi ve kaynaklı rapor; 17'de belirlenen kapsamda zamanlı yayın/takip, 11'in tekrar önleme/unknown effect kuralı.
- 25.4 Medya işleri kaynak ağır olabilir; gerçek ihtiyacı kadar CPU/GPU/RAM kullanır; kaynak yetersizse işi sırala, kaliteyi gizlice düşürme.

**Gerçek kabul:** Gerçek medya çıktısını aç ve kontrol et; açık kapsamla test hesabına tek yayın; yanlış hesap/çift yayın yok, metrik gerçek kaynaktan.

**Kanıt / SHA:** Henüz yok.

### 26 — 3D maskot ve görsel karakter

**Durum:** BAŞLANMADI  
**Bağımlılık:** 07,21,25  
**Kazanım:** Tek yaşayan görsel karakter.

**İş sırası**

- 26.1 Tek masaüstü 3D karakteri; saydam alan, GLB/FBX veya uygun aday format, konum/ölçek ve gerçek Windows render; formatı araştırma/ölçümle seç.
- 26.2 Dinleme/düşünme/konuşma/çalışma/idle ve duygu hareketleri; gerçek Voice/Core olayları tek animasyon sahibine gider. Dudak senkronu, göz, yüz ve kısa doğal hareket.
- 26.3 Gövde etkileşimi, saydam arka alan click-through, sol tık ses, sağ tık mevcut menü; sürükleme, DPI, konum ve araç paneliyle bütünlük; ikinci menü veya ikinci persona yok.
- 26.4 Uzun yanıt ve işte baloncuk taşması/yanlış durum; konuşma kesilince ağız durur, görev çalışırken doğru animasyon. Görsel ve kaynak ölçümleri, kullanıcı görsel kabulü.

**Gerçek kabul:** Gerçek Windows'ta tek maskot, duyulur tek ses, dudak senkronu, durum geçişi ve click-through; hareketler kullanıcı tarafından değerlendirilir.

**Kanıt / SHA:** Henüz yok.

### 27 — Geliştirici kontrollü araç genişletme

**Durum:** BAŞLANMADI  
**Bağımlılık:** 01,05,10–11,20,23,25–26  
**Kazanım:** Genişletilebilir araç ekosistemi.

**İş sırası**

- 27.1 Geliştirici kontrollü CapabilityHub genişletme: native/MCP/uygun adapter, kaynak/lisans/bağımlılık inceleme, desteklenen tipli araç ve gerçek sağlık; otomatik kurulum yok.
- 27.2 İki farklı türde entegrasyonu ayrı ayrı doğrula: bağlantı, okuma, eylem, sonuç, iptal, kaynak/izin. Yeni katalog veya özel Core kurulmaz.
- 27.3 İleri CAD/3D/Motion Studio ve dilimleyici/3D yazıcı araştırma; kullanıcı ihtiyacı, cihaz/ücretsiz yazılım desteği, gerçek fiziksel risk ve işlem yetkisi. Fiziksel üretim gerçek cihaz olmadan PASS değil.
- 27.4 Diğer uygun cihaz ve araçlar, kamera veya yazıcı; desteklenmeyen eylem açık, yetki genişlemesi geliştirici ve kullanıcı kontrollü. Kaynaklar gerektiği kadar kullanılır.

**Gerçek kabul:** İki ayrı gerçek araçta tam uçtan uca destek; fiziksel iş yalnız gerçek cihaz ve açık kapsamla doğrulanır; yoksa ölçülemedi. Otomatik skill/bağımlılık yükleme yok.

**Kanıt / SHA:** Henüz yok.

### 28 — Kullanıcı işi için yazılım üretimi

**Durum:** BAŞLANMADI  
**Bağımlılık:** 20,27  
**Kazanım:** Kod üreten kullanıcı asistanı.

**İş sırası**

- 28.1 Kullanıcı işi için gereksinim/plan, kod/doküman/test üretme; izole çalışma alanı ve tipli dosya/çalıştırma araçları, kullanıcı kapsamı.
- 28.2 Sandbox/izolasyon: iş için gerekli erişim, gerçek host/secret sınırı, kaynak ihtiyacı, timeout/iptal; gereksiz katman değil, gerçek izole kod yürütme sınırı. İnternet ve yeni kurulum açık yetki/kapsamla.
- 28.3 Diff, sürüm, test kanıtı, artifact, taslak PR ve geri alma; insan incelemesi. Kendi JARVIS kaynağını, mimarisini, izinlerini veya dağıtımını değiştirmesi yok.
- 28.4 Hata/öğrenme önerisi geliştirme işine girdi olabilir; otomatik kod güncelleme, merge/deploy ve yetki genişletme yok. İleri skill araştırması geliştirici kontrolünde.
  - Göstererek beceri öğretme: kullanıcı açıkça kayıt başlatır/durdurur; 13'ün Windows gözlem yetenekleriyle uygulama, erişilebilir nesne kimliği ve eylem bağlamı alınır. Görünür kayıt, iptal, hassas alanların ve sırların kaynakta dışlanması; eksik/taşmış kayıt beceri kabulü değildir. Ham tuş günlüğü kalıcı tutulmaz.
  - Brain, gösterimi mevcut tipli araç ve plan sözleşmelerine bağlı taslağa dönüştürür; sabit/değişken değerler, parametre tipleri, önkoşul, beklenen etki ve gerektiğinde kullanıcı tarafından açıklanan koşullar belirlenir. Belirsiz hedef/parametre sorulur; tek gösterimden doğrulanmamış genelleme yapılmaz. Koordinat veya serbest Markdown tek başına yürütme sözleşmesi değildir. Kullanıcı taslağı ve değişiklikleri onaylar; beceri onayı sonraki hassas işlemlere genel izin vermez.
  - Onaylı, sürümlü beceri mevcut kalıcı veri ve yetenek katalog sözleşmelerine bağlanır; doğal Türkçe seçim mevcut Brain üzerinden, yürütme mevcut Core/Scheduler/Worker üzerinden gerçekleşir. Her etkili adım mevcut doğrulama ve yetki kurallarına tabidir; belirsiz sonuçta kör tekrar yok. Düzeltme yeni taslak/sürüm ve yeniden kabul gerektirir. Yeni runtime otoritesi, otomatik kod/bağımlılık yükleme veya kelime kalıbı router'ı yok.

**28.4 araştırma adayları (18 Aralık 2026; ADAY, henüz JARVIS üzerinde ölçülmedi):**
- [APOLO demo.js](https://github.com/DMNENGINE/apolo/blob/main/core/escritorio/demo.js), incelenen blob `7fc8ac5f3040f269e98ac7ac6ed41941aaa537b2`: UIA ad/tür/AutomationId, olay gruplama, taslak beceri, modelden değişken notları. Koordinat yedeği ve literal metin korunuyor; 5000 olay sonrası sessiz kesilme, koordinatla çift tıklama birleştirme ve Markdown doğrulama talimatı riskleri. Windows canlı tekrar ve diğer kaynak dosyaları doğrulanmadı; kodu taşımak yerine teknikleri değerlendir.
- [SUGILITE](https://aclanthology.org/2020.acl-demos.25/): sözlü açıklama + gösterim + erişilebilirlik ağacı; [PUMICE](https://www.cs.cmu.edu/afs/cs/usr/mitchell/ftp/pubs/Li_Pumice_UIST19.pdf): kullanıcıyla koşul/kavram tanımlama; [ParamMacros](https://conf.researchr.org/details/vlhcc-2022/vlhcc-2022-vl-hcc-main-conference/22/ParamMacros-Creating-UI-Automation-Leveraging-End-User-Natural-Language-Parameteriza): doğal dil parametrelerini gösterimle bağlama; [Ringer](https://www.microsoft.com/en-us/research/publication/ringer-web-automation-demonstration/): değişen web arayüzünde dayanıklı tekrar. Bunlar dış araştırma referanslarıdır; özgün metin, lisans, kod ve Windows'a aktarılabilirlik uygulama öncesi doğrulanır. Android/web sonuçları Windows kabulü değildir.
- Karşılaştırma: mevcut planlama ile onaylı parametreli beceri tekrarını aynı görev/model/cihazda ölç; görülmemiş parametre ve Türkçe çağrı, yanlış hedef/etki, soru sayısı, görev başarısı, gecikme, token ve model çağrıları. Basit tekrar, değişken parametre, koşullu ve çok uygulamalı görevleri ayrı ölç; yarar kanıtlanmayan araştırma tekniğini alma.
- Gerçek kabul ekleri: gerçek Windows'ta gösterimden beceriye ve normal Jarvis girişinden doğrulanmış sonuca; pencere konumu/DPI, değişen dosya adı, aynı adlı iki nesne, eksik nesne, yanlış gösterim, sağlanmayan koşul, uygulama değişimi, hassas alan, kayıt iptali/taşması, kullanıcı düzeltmesi ve eski sürüm. Yanlış etkili işlem olmamalı; belirsizlikte soru/durma. Testler izole güvenli verilerle; mock/model/cihaz kanıtları ayrı.

**Gerçek kabul:** İzole küçük gerçek kullanıcı kod görevi, test ve açılabilir çıktı, iptal/hata; host ve sır erişimi sınırı korunur, kendi kendine merge/deploy yok.

**Kanıt / SHA:** Henüz yok.

### 29 — Ürün dayanıklılığı ve performans

**Durum:** BAŞLANMADI  
**Bağımlılık:** 00–28; temel ölçüm ve doğrulamalar önceki aşamalarda zaten yapılmış olmalı.  
**Kazanım:** Günlük kullanımda olgunlaşmış ürün.

**İş sırası**

- 29.1 02 ve ilgili araç aşamalarından itibaren gelişen ortak yetenek/sağlık görünümünün bütünleşik denetimi: gerçekten bağlı/eksik/bozuk model, araç, cihaz ve hesap; gerçek destek ve son doğrulama zamanı. Hata durumunu gizleme.
- 29.2 Temiz Windows kurulum, açılış, güncelleme kontrolü ve açık kullanıcıyla kurulum, doğrulanmış paket, yedek/geri alma, profil/veri bütünlüğü, restart; izinsiz indirme yok.
- 29.3 Standart/düşük kapasiteli Windows cihaz ve güçlü geliştirme cihazında ayrı sonuçlar; uygulanabilir CPU-only rotası, uzun süreli iş PC testleri. Boşta, basit komut, uzun araştırma, belge, yerel model, görsel, medya ve paralel işte RAM/VRAM/CPU/GPU, p50/p95, token, başlangıç/yanıt ve kaynak geri kazanımı. Hiçbir bileşene veya toplama sabit RAM hedefi/üst sınırı yok. Donanım kapasitesi yetersizse iş/model yönetimi ile beklet, daha uygun rota öner; görevi sessizce basitleştirme.
- 29.4 Gereksiz model çağrıları, thread, tarama, çift cache/yük, leak ve I/O; gerçek kök neden, kalite ve kullanıcı deneyimini bozma. Özellikle ses uzun işte öncelikli.
- 29.5 Bu aşamanın başında kullanıcıya ertelenmiş 288 eski araştırma bulgusunun (özgün üç rapor) ayrıntılı ortak denetimini hatırlat. Belgeler sağlanırsa yeni JARVIS ile karşılaştır; sağlanmazsa eksik kanıtı açık kaydet. Bu, eski kodu geri getirme işi değildir. Önceki araştırma deneyleri gerçek ihtiyaç halinde yeniden değerlendirilir: yeni model, kompakt istem, retrieval, Harness² veya koşullu SFT. Yeterli sistem varsa ekstra deney zorunlu değil.
- 29.6 Gerçek hatalar davranış regresyonuna dönüşür; bağımsız çapraz denetim, kaldırılmış/ölü/mükerrer kod, dinamik kayıtlar ve çağrı zinciri; test sayısı hedef değil.

**Ölçüm hedefleri:** Spinal karar <5 ms ve 0 LLM; basit Brain 1–2 s; STT, TTS ve barge-in gecikmeleri 07'deki hedeflerle karşılaştırılır. Boşta CPU yaklaşık %1–2 altı araştırma hedefidir, iş yükü altında zorunlu sınır değildir. Modelin ve tüm süreçlerin RAM/VRAM değerleri ölçüm olarak ayrı raporlanır; RAM için hedef, kota veya üst sınır konulmaz.

**Gerçek kabul:** Standart PC/iş PC ile güçlü ev PC kanıtı ayrı tutulur; standart cihazda temel işlev ve tepkisellik, uygulanabilir CPU-only rota gerçek ölçülür. Aynı donanımda iş yükleri ayrı ölçülür; gereksiz kaynak tüketimi ve sızıntı giderilmiş; gerçek yoğun iş kalitesi korunur. Kurulum/güncelleme/geri alma ve kritik regresyonlar.

**Kanıt / SHA:** Henüz yok.

### 30 — Birleşik ürün kabulü

**Durum:** BAŞLANMADI  
**Bağımlılık:** 00–29  
**Kazanım:** Doğrulanmış bütünleşik JARVIS.

**İş sırası**

- 30.1 Tüm kaynak ve aşama izlenebilirliği: her hedef gerçek kod, gerçek giriş, doğru sonuç ve kanıta bağlanmış mı? Araştırma adayları için seçildi/reddedildi/koşullu ertelendi gerekçesi, bitmiş gibi gösterme.
- 30.2 Gerçek model holdout ve kullanıcının serbest, önceden görülmemiş ifadelerle gerçek kullanım denemesi: doğal Türkçe, yanlış hedef, olumsuzlama, bağlam, çoklu görev, model kesinti/kota; niyet/hedef/argüman ayrı ve critical false effect sıfır hedefi.
- 30.3 Gerçek Windows kullanıcı kabulü: ses ve yazı, refleks, PC ve tarayıcı, WhatsApp/Telegram/mail/takvim, PDF/Excel/rapor, Hoca, planlı işler, OTO/SER, telefon/kamera, maskot, desteklenen diğer araçlar.
- 30.4 Eşzamanlılık: bağımsız işler, aynı kaynak, araya konuşma, iptal, plan revizyonu, geç sonuç, restart/unknown effect, yanlış profil, dış içerik, kısmi teslim. Açık talimat gereksiz onay olmadan; belirsizlikte tek soru.
- 30.5 Güncel PR başının tam SHA'sında GitHub Actions Windows CI ve ürüne özel gerçek sağlayıcı, cihaz ve kullanıcı ölçümü ayrı kanıtlardır. Ölçülemedi, FAIL ve PASS ayrı. Test ve ürün kabulü birbirine eşit değil.
- 30.6 Mimari uygunluk, gerçek davranış ve doğal/kullanışlı deneyim birlikte doğrulanır. Kullanıcının kullanım kabulü ve gerçek eksiklerin raporu; desteklenmeyen opsiyonel alanı gizleme, onaylanmamış ileri fikirleri uygulamış sayma. Ürün kapanışı yalnız doğrulanmış kapsam için.

**Gerçek kabul:** Geniş gerçek uçtan uca kabul; Aynı SHA'da GitHub Actions Windows CI, canlı semantik ve cihaz/kullanıcı kanıtı. Kritik açık varsa bitmiş denmez.

**Kanıt / SHA:** Henüz yok.

## 5. Kaynak kapsamı ve çapraz eşleme (iş sırası değildir)

Bu bölüm yalnız kaynak izini gösterir. Bütün uygulama adımları 04. bölümdeki tek sıradadır.


V2 referansı: `d66b5d95f927c4bfb6166ca8a894a9925d4bb026`. Aşağıdaki eşleme eski paketlerin hedeflerinin nereye yerleştiğini gösterir; ikinci bir görev kuyruğu değildir.

| Kaynak hedef | Yeni sıra |
|---|---|
| BRAIN-00 (envanter/geçiş) | 00: sadece başlangıç sözleşmesi, eski migration işi alınmaz |
| BRAIN-01/02/03 (birincil anlama, giriş paritesi, cutover) | 01–07, 21, 23, 30; geçiş işleri alınmaz |
| BRAIN-04/05 (bağlam ve hedef ilişkisi) | 03, 08, 12 |
| BRAIN-06 (DAG) | 09 |
| BRAIN-07 (scheduler/worker) | 10–11 |
| BRAIN-08 (onay/outbox) | 05, 11, 16; açık talimatın yeniden onaylanması kaldırılır |
| BRAIN-09/10 (dayanıklılık, sonuç ve görünürlük) | 02, 11, 18–19, 21 |
| BRAIN-11 (canlı ürün kabulü) | 04, 07, 16, 30 |
| OTO-1/2 (kontrol, risk/gizlilik/egress) | 05, 08, 10–11, 17–18; mevcut sınırı genişlet, ikinci kapı kurma |
| OTO-3/4/5/6 (wake, bütçe, kota, continuation) | 02, 17–18 |
| OTO-7/8/9 (steering, streaming, completion/compaction) | 11, 19 |
| SER-1/2/3/4 (child, lifecycle, sibling, PC kabulü) | 20, 30 |
| Genel 14 alan, güncel çalışma/arayüz ve diğer ürün hedefleri | 06–07, 12–16, 21–28 |
| Genel kurulum/dayanıklılık, ölçüm ve kabul | 00, 02, 29–30; her aşamanın kendi kabulü |

Kaynaklar:
- [Brain V2 sözleşmesi](https://github.com/hamdkose-ctrl/Jarvis-v2/blob/d66b5d95f927c4bfb6166ca8a894a9925d4bb026/docs/architecture/JARVIS_BRAIN_ARCHITECTURE_CONTRACT_V2.md)
- [Brain Migration Map (yalnız hedef bağımlılıkları)](https://github.com/hamdkose-ctrl/Jarvis-v2/blob/d66b5d95f927c4bfb6166ca8a894a9925d4bb026/docs/architecture/JARVIS_BRAIN_MIGRATION_MAP_V1.md)
- [Brain 00–11 kapanış kaydı (yalnız hedef eşlemesi)](https://github.com/hamdkose-ctrl/Jarvis-v2/blob/d66b5d95f927c4bfb6166ca8a894a9925d4bb026/docs/architecture/BRAIN_00_11_KAPANIS_2026-11-26.md)
- [OTO-SER v1.1, özellikle §33](https://github.com/hamdkose-ctrl/Jarvis-v2/blob/d66b5d95f927c4bfb6166ca8a894a9925d4bb026/docs/architecture/JARVIS_AUTONOMOUS_FREE_RUNTIME_V1_1.md#33-uygulama-sırası-ve-paket-isimleri)
- [Aktif genel yol haritası](https://github.com/hamdkose-ctrl/Jarvis-v2/blob/d66b5d95f927c4bfb6166ca8a894a9925d4bb026/docs/Jarvis_Yol_Haritasi.md)
- [Tarihsel birleşik 14 alan kapsamı, §4](https://github.com/hamdkose-ctrl/Jarvis-v2/blob/d66b5d95f927c4bfb6166ca8a894a9925d4bb026/docs/archive/roadmaps/yol-haritasi-birlesik-2026-10-20.md)
- [Voice Core](https://github.com/hamdkose-ctrl/Jarvis-v2/blob/d66b5d95f927c4bfb6166ca8a894a9925d4bb026/docs/architecture/JARVIS_VOICE_CORE_V1.md)


### 15 araştırma ve ek deneyin izlenebilirliği

| Araştırma | Sahibi olan aşama | Bağlantılı uygulama |
|---|---|---|
| 1 Yerel Brain modelleri | 02 | 04,29 kalite ölçümü |
| 2 Bilge 1B/9B/Embedding | 02 | 03,04,12; yayını beklemek geliştirmeyi durdurmaz |
| 3 JARVIS özel eğitim | 04 | Yalnız gerekli ve kanıtlıysa, 29'da tekrar değerlendirilebilir |
| 4 Öğretmen model aktarımı | 04 | Koşullu eğitim, doğrulanmış veri ve lisans |
| 5 Brain istem optimizasyonu | 04 | 03,29 ölçümü |
| 6 Dinamik yetenek/araç arama | 03 | Tek katalog, 27 genişletme |
| 7 Hafıza/embedding | 12 | 03 ortak retrieval |
| 8 STT | 07 | 26 gerçek durum, 29 tekrar ölçüm |
| 9 TTS | 07 | 26 senkron, 29 tekrar ölçüm |
| 10 Uzman model seçimi | 02 | 20 ve her alan, gerektiğinde yükle |
| 11 Deneyimden öğrenme | 12 | 04/29 geliştirici kontrollü eval |
| 12 Proaktif JARVIS | 17–20 | 08–11 ortak motor |
| 13 RAM/CPU/gecikme | 00'dan itibaren | 29 bütünleşik; sabit RAM hedefi veya sınırı yok |
| 14 Görme/ekran | 13 | 23 kamera/görsel |
| 15 Telefon/sunucu | 23 | 00,01 taşınabilirlik sözleşmesi |
| Harness² | 04 | 12,29; deney, zorunlu runtime bağımlılığı değil |

### Aşama 15 araştırma kararları ve eski pilot dersleri

| İş | Tek araç adayı | Kabulden önce |
|---|---|---|
| PDF metin çıkarma, sayfa okuma/görüntüleme | [pypdfium2 / PDFium](https://pypdfium2.readthedocs.io/en/stable/readme.html) | Python bağlantısı Apache‑2.0/BSD‑3‑Clause; PDFium BSD türü; sabit paketin üçüncü taraf bildirimleri korunur. Windows 10/11’de aynı paket, dosyadan sayfaya erişim ve gerçek RAM ölçülür. Eski WASM paketi geri gelmez. |
| Görsel/taranmış sayfa OCR | [Tesseract](https://github.com/tesseract-ocr/tesseract), Apache‑2.0 | Windows paketi ve Türkçe/İngilizce dil verisinin lisansı doğrulanır ve önceden kurulur. PDFium görüntü üretir, Tesseract tek OCR yoludur. İlk/son sayfa, kalite, çevrimdışı çalışma ve iptal ayrı ölçülür. |
| Word/Excel/CSV, ilk dönüşümler ve tablo raporu | [LibreOffice](https://www.libreoffice.org/licenses/), MPL 2.0 ve paketteki diğer bildirimler | [Windows 10/11 listeleniyor](https://www.libreoffice.org/system-requirements/); bu, Jarvis kabulü veya RAM ölçümü değildir. Yerel çalıştırma, makro/dış bağlantı kapalı profil, biçim, sıfırla başlayan değer, sayfa düzeni ve yeniden açma kanıtlanır. |
| Belge arama ve kaynaklı bulgu | [SQLite FTS5](https://www.sqlite.org/fts5.html), [SQLite kamu malı](https://www.sqlite.org/copyright.html) | Tek yerel indeks; mevcut Python paketinde FTS5, Türkçe karakterler, doğru ilk sonuç ve eski indeks reddi ölçülür. Önce sayfa/hücre kaynaklı bulgu; arama veya alıntı seçimi anlamsal özet değildir. |
| Teknik çeviri | [Argos Translate](https://github.com/argosopentech/argos-translate), araç MIT/CC0 | Yalnız araştırma adayı. Türkçe model paketi ve verisinin lisansı, iki Windows’ta tamamen çevrimdışı ilk çalıştırma ve terim/sayı/birim/olumsuzluk kalitesi kanıtlanmadan dağıtılmaz. Buluta otomatik geçiş yok. |
| Dosya etkisi ve klasör olayları | Mevcut Windows altyapısı | Ek motor veya ikinci dosya kuyruğu yok. Tek olay kaynağı, yetki, kimlik, çakışma, iptal ve geri alma gerçek dosyada denenir. |

**Eski pilotun dersleri**

- **Güvenlik ve uyumluluk sonra eklenmez.** Sadece bir Windows sürümünde çalışan açma mekanizmasına bağımlı olmayız. Yalıtımı, ağ yasağını ve yalnız seçilen dosyaya erişimi ilk deneyde ispatlamadan aracı bağlamayız.
- **Dosya boyutu RAM değildir.** Eski 2 MiB eşiğini veya 192/512 MiB işçi tavanlarını taşımayız. Büyük görseli, açılmış Office içeriğini, sayfa sayısını, RAM’i, süreyi, çıktıyı ve geçici diski ayrı ölçeriz. Çoklu tam kopya ve Base64 aktarımı kullanmayız. Mevcut kaynak politikasına göre başlatır veya bekleriz; güvenlik korumasını kanıtsız gevşetmeyiz.
- **Kaliteyi “bir çıktı geldi” diye geçmeyiz.** Önceki özet önemli şartları atladı, çeviri olumsuz hükümleri ve sayıları bozabildi, arama doğru yeri her zaman ilk sıraya getirmedi. İlk pilot bu davranışları birbirinden ayırır. Benzerlik tek başına kaynak doğruluğu değildir; okunamayan veya kapsam dışı sayfalar açıkça gösterilir.
- **Tek yol ve küçük denemeler.** Her işin bir hazır aracı vardır. Araç başarısızsa ikinci yol, yeni motor, yeni indeks ya da geçici yama eklemeyiz. Ölçüm ve güncel gerçek cihaz kabulü, sonradan değiştirilmiş testlerin yerine geçmez. Tarihî `a113038`, `6f1ae1e`, `d2b908f` ve [önceki test/cihaz kayıtları](PROGRESS.md#tarihî-kanıt-dizini) korunur; hiçbiri yeni Aşama 15 için kabul değildir.

### 16 Aralık 2026 — OpenJarvis / OpenUltron karşılaştırmalı dış araştırma notu (koşullu)

**Kullanıcı kararı:** Mevcut çalışan kodu kaldırmak, yeniden yazmak, yamalamak veya ücretli bağımlılığa geçmek gerektiren öneriler alınmaz. Yalnız henüz önümüzde bulunan ilgili aşamalarda mevcut mimari ve sözleşmelere doğal biçimde uyan, ücretsiz, ölçülebilir fayda sağlayan adaylar değerlendirilir. Tamamlanmış aşamalar yeniden açılmaz; hazırlık PR'ları değiştirilmez. Ayrı iş kuyruğu, yeni zorunlu kabul maddesi veya kurulum emri değildir; 00–30 sırası ve AGENTS.md geçerlidir.

**İnceleme özeti:** Jarvis V3'ün tamamlanmış 00–30 hedefi (aktif Türkçe anlama yapay zekâsı/Brain Lab çalışması dahil) ile diğer iki deponun incelenen mevcut kodu karşılaştırıldı. OpenJarvis genel ajan, öğrenme, retrieval, entegrasyon ve değerlendirme altyapısında güçlü; OpenUltron bu altyapıyı temel alıp Windows/voice-first asistan katmanları ekliyor. Bizim tek semantik Brain, Core, Canonical Scheduler, Memory, CapabilityHub ve doğrulanmış etki yaklaşımı korunur. Üç sistem aynı model/donanım/görevle canlı karşılaştırılmadı; özellik kapsamı ölçülmüş zekâ veya performans sıralaması değildir. Aktif özel anlama çalışmasının başarı sonucu bu notla ilan edilmez.

**Süzülmüş adaylar:** Mevcut hazırlıklar (#32 Windows, #40 web, #38 belge, #39 iletişim) ve main yol haritası/Memory tekrar karşılaştırıldı. Aşağıdakiler yeni zorunlu özellikler değil, yalnız mevcut aşamadaki gerçek ihtiyaç için özgün araştırma referanslarıdır.

| Aday | İlgili ileri aşama | Koşullu değerlendirme ve sınır |
|---|---|---|
| Çok adımlı derin araştırma + karma kaynak arama | 14, 19, 20 | #40 zaten Playwright adayını, gerçek sayfa gözlemini, tarih/alıntı/iddia bağını ve kaynak çelişkisi adaylarını içeriyor. Bunları tekrarlama. OpenJarvis'in sonuçlara göre yeni sorgu üretme, çok kaynaklı araştırma, gerektiğinde metadata/BM25/embedding/RRF ve konuşma bağlamı, sınırlı araştırma bütçesi teknikleri yalnız eksik kalırsa değerlendir. #38 belge kaynak koordinatları ve 12 Memory/retrieval değişmez; ikinci indeks/depo/araştırma yürütücüsü yok. Sabit tur ve bütçe dolunca zorunlu final yok; mevcut Core/Scheduler ile kanıtlı kısmi sonuç, devam ve doğrulama korunur. |
| Ek ücretsiz servis adaptörleri ve artımlı veri alma | 27 (gerektiğinde 18) | #39 Gmail/Outlook, WhatsApp/Telegram ve takvim için kendi sözleşme/kanıt hazırlıklarını içeriyor; bunlar tekrar yazılmaz. Yalnız kullanıcı ihtiyacında yeni Drive/Dropbox, Notion/Obsidian, Slack/Discord vb. bağlantı, artımlı cursor/dedupe/bağlam teknikleri veya MCP adapter referansı. 27'nin zaten planlı native/MCP/CapabilityHub yolunda, mevcut Scheduler ve veri sahibiyle; ayrı sync motoru/kalıcı görev otoritesi veya tüm arşivin zorunlu kopyası yok. Okuma connector'u gönderim desteği değildir. Servis lisansı, resmi erişim, ücretsiz kota, hesap ve silme/gizlilik sınırı doğrulanır. |
| Deneyimden model seçimi | 20.4 | TraceDrivenPolicy / SFTRouterPolicy araştırma referansı. Görev sınıfına göre seçim 02/20'de zaten var; yalnız geçmiş doğrulanmış başarı, gecikme ve kota verilerinden seçim önerisini öğrenmenin ölçülebilir ek faydası değerlendirilir. Mevcut model katmanı, ücretsiz ve açık rota; ikinci niyet router'ı, kelime sezgiseli, otomatik eğitim veya ücretli geçiş yok. Mevcut çözüm yeterliyse alınmaz. |
| Deneyimden çalışma stratejisi | 20.3, 29.5 | AgentAdvisorPolicy / ICLUpdaterPolicy; 12.4'teki Reflexion/ExpeL/Harness² deneylerinin yerine değil, yalnız yeni uzman görevlerinde doğrulanmış sonuçtan yöntem önerisinin faydasını ölçmek için. 12 yeniden açılmaz; tek hatadan genelleme, runtime kod/yetki değişimi, zorunlu model eğitimi yok. |
| Yerel ses kimliği | 21.6 | OpenUltron WeSpeaker ResNet34 ONNX (~26 MB, CPU), mevcut ses zincirine müdahale etmeden izole aday. Model lisansı, Windows/3.14 uyumu, yanlış kabul/ret, yankı, kısa Türkçe komut ve gecikme ölçülür. Kaynakta model/profil yokken ve <0,8 s klipte kontrol atlanır; bu kısa «Dur» çözümü veya güvenlik garantisi değildir. Ses izi yerel, açık kayıt/silme; kimlik işlem yetkisi vermez. Fayda yoksa veya ses akışı yeniden yazılacaksa alınmaz. |
| Enerji başına model başarısı | 29.3 | Mevcut RAM/VRAM/CPU/GPU, doğruluk ve gecikme ölçümlerine ek olarak cihaz destekliyorsa ücretsiz yerel enerji ölçümü (Wh veya joule/başarılı görev) karşılaştırılabilir. Destek yoksa ÖLÇÜLEMEDİ; ayrı altyapı, ücretli sayaç/hizmet, donanım alımı veya sabit kaynak sınırı yok. |
| Ek bağımsız değerlendirme örnekleri | 29, 30 | Mevcut Türkçe holdout ve gerçek ürün kabulünü değiştirmeden OpenJarvis eval düzeni, uygun lisanslı BFCL/GAIA vb. veri kümelerinden yalnız ihtiyaçta ek karşıt görev alınabilir. Ücretsiz yerel/uygun rota; ücretli hakem, yeni eğitim veya bütün değerlendirme framework'ünü kurma zorunluluğu yok. |

**Ayıklama kararı:** Windows kontrolü çıkarıldı: #32 Win32/UIA hedef, süreç ömrü, pencere/DPI/odak, kontrol durumu ve karşıt gözlem hazırlıkları mevcut; tıklama/form/çoklu uygulama/OCR/VLM zaten 13'ün açık kapsamı. Playwright ayrı aday olarak çıkarıldı: #40 zaten bu teknolojiyi araştırmış ve sentetik gerçek Chromium DOM karşıtlarında kullanmış, sürüm seçimi ilgili aşamanın kendi işi. Bilgi grafiği çıkarıldı: tamamlanmış 12 Memory için kanıtlı yeni ihtiyaç yok. 3D hologram çıkarıldı: 26 zaten daha kapsamlı 3D karakter ve dudak senkronu istiyor; incelenen Sentinel render ağdan Three.js yükleyen, ağız/lip-sync içermeyen görsel efekt uygulaması; hazır ikame değil. MCP ayrı araştırma olarak çıkarıldı: 27.1 zaten bu entegrasyonun sahibi; yalnız ek adaptör satırında kaynak referansı kalır. Genel kaynak/bağlam takibi ayrı iş değil, mevcut 14–16 sözleşmelerine ait. Bu kararlar ürünün mevcut roadmap gereksinimlerini kaldırmaz.

**Kurulum/maliyet:** Şu anda hiçbir yeni kurulum yok. OpenJarvis/OpenUltron'un tamamı, ikinci asistan, başka model çalıştırıcısı, yeni veritabanı veya framework kurulmaz. İki repo Apache-2.0; harici ağırlıklar, veri kümeleri, API ve bağımlılıklar ayrıca kontrol edilir. Kod alınacaksa gerekli lisans/NOTICE/atıf ve değişiklik bilgisi korunur. CPython 3.14 x64/uv kilitli ortam korunur. Ücretli API, abonelik, zorunlu ücretli sunucu, ücretli hakem/eğitim veya mevcut çalışan kodu değiştirme gerekiyorsa aday bırakılır.

**Kaynak izi (incelenen anlık görüntüler):** [OpenJarvis](https://github.com/open-jarvis/OpenJarvis/tree/17e9a265e9d64273fcb1f17873fc70e032347472) — [learning](https://github.com/open-jarvis/OpenJarvis/blob/17e9a265e9d64273fcb1f17873fc70e032347472/docs/architecture/learning.md), [deep research](https://github.com/open-jarvis/OpenJarvis/blob/17e9a265e9d64273fcb1f17873fc70e032347472/src/openjarvis/agents/deep_research.py), [research loop](https://github.com/open-jarvis/OpenJarvis/blob/17e9a265e9d64273fcb1f17873fc70e032347472/src/openjarvis/agents/research_loop.py), [hybrid search](https://github.com/open-jarvis/OpenJarvis/blob/17e9a265e9d64273fcb1f17873fc70e032347472/src/openjarvis/connectors/hybrid_search.py), [connector sözleşmesi](https://github.com/open-jarvis/OpenJarvis/blob/17e9a265e9d64273fcb1f17873fc70e032347472/src/openjarvis/connectors/_stubs.py), [ingestion](https://github.com/open-jarvis/OpenJarvis/blob/17e9a265e9d64273fcb1f17873fc70e032347472/src/openjarvis/connectors/pipeline.py), [sync](https://github.com/open-jarvis/OpenJarvis/blob/17e9a265e9d64273fcb1f17873fc70e032347472/src/openjarvis/connectors/sync_engine.py), [MCP](https://github.com/open-jarvis/OpenJarvis/blob/17e9a265e9d64273fcb1f17873fc70e032347472/src/openjarvis/tools/mcp_adapter.py), [evals](https://github.com/open-jarvis/OpenJarvis/blob/17e9a265e9d64273fcb1f17873fc70e032347472/docs/user-guide/evaluations.md), [benchmark](https://github.com/open-jarvis/OpenJarvis/blob/17e9a265e9d64273fcb1f17873fc70e032347472/docs/user-guide/benchmarks.md). [OpenUltron](https://github.com/codeWithNitish01/OpenUltron/tree/8610508300cf26d18cd0f23961146894956e2265) — [voice ID](https://github.com/codeWithNitish01/OpenUltron/blob/8610508300cf26d18cd0f23961146894956e2265/src/ultron/voice_id.py).

**Karar usulü:** Sırası gelen aşamada zaten mevcut çözümün karşıladığı iş için tekrar deney açma; somut eksik varsa ücretsiz ve izole karşılaştırma, gerçek fayda/güvenlik/uyumluluk kanıtı, seçildi/reddedildi/ertelendi gerekçesi. Hiçbir aday roadmap'i bloke etmez. Bu inceleme kaynak kodu ve hazırlık kayıtları düzeyindedir; gerçek model/cihaz/servis deneyi ve kurulum yapılmadı.

### 22 Aralık 2026 — FounderOS karşılaştırmalı dış araştırma notu (koşullu)

**Durum: ADAY.** [FounderOS](https://github.com/Bennettxai/FounderOS) ile JARVIS yol haritasının ön karşılaştırması; kaynak kodu, lisans, Windows uyumu ve gerçek performans henüz doğrulanmadı. Aşağıdaki başlıklar kanıtlanmış eksik veya yeni zorunlu iş değildir.

| Aday | İlgili aşama | Koşullu değerlendirme |
|---|---|---|
| Kalıcı proje çalışma alanı, kart/pencere yerleşimi ve oturum geri yükleme | 21 | Mevcut tek masaüstü ve GoalState referanslarıyla; ikinci görev deposu yok. |
| Kaynak ve hafıza ilişkilerinin görsel denetimi | 21 | Mevcut 12 Memory üzerinden salt okunur görünüm; tamamlanmış 12 yeniden açılmaz, ikinci indeks veya bilgi grafiği zorunlu değil. |
| Canlı görev/uzman haritası ve kaynak görünümü | 19–21, 29 | Mevcut Core/Scheduler olaylarından; ayrı ajan yürütücüsü veya durum otoritesi yok. |
| Medya üretim çalışma alanı (Content Lab yaklaşımı) | 25 | Yalnız mevcut kapsamda somut kullanıcı faydası varsa. |
| Entegre terminal oturum görünümü | 28 | Mevcut Worker, yetki, iptal ve sonuç sözleşmeleri korunur. |
| Servis sağlık ve bağlantı durumu | 21, 29 | Mevcut teşhis kayıtları üzerinden; ikinci izleme altyapısı yok. |

**Karar usulü:** Önce ilgili aşamanın mevcut maddeleri ve koduyla mükerrerlik kontrolü; yalnız gerçek eksik için ücretsiz, izole karşılaştırma. Özgün kaynak/SHA, lisans, Windows 10/11 uyumu, düşük cihaz kaynak tüketimi ve gerçek davranış ölçülür. FounderOS'un tamamı, Electron/Go/PostgreSQL/Redis altyapısı, ikinci Brain, Scheduler veya hafıza motoru alınmaz. Mevcut çalışan kod yeniden yazılmaz; ayrı iş kuyruğu, zorunlu kabul maddesi veya kurulum emri oluşturulmaz. Fayda yoksa aday elenir. Bu not üretim kabulü değildir.

### Kaynak ve kapsam sınırları

- Bu revizyon önceki birleşik ROADMAP ve gönderilen `Yapıştırılan metin(20261210-025020).txt` (8 Aralık araştırma defteri) ile V2'nin yukarıdaki sabit SHA kaynaklarındaki hedeflerin ayrıntılı denetimidir. BRAIN paketlerinin göç/legacy işleri bilinçli dışarıda bırakıldı; OTO-1–9 ve SER-1–4 ürün davranışları ilgili aşamalara yerleştirildi; tarihsel mod ve mod geçişi şartları bilinçli olarak kaldırıldı.
- Özgün 15 araştırmanın tam metinleri, ham sonuçları, bazı kaynak bağlantıları ve eski üç büyük rapor (`JARVIS-v2_10_Bolum_Birlesik_Mimari_Arastirma_2026-11-16.pdf`, `JARVIS-v2_TEK_BIRLESIK_TAM_MIMARI_RAPOR.docx`, `JARVIS_Rapor.pdf`) sağlanmadı. Defterde aktarılan 288 eski bulgunun her birinin birebir eşlemesi yapılmış değildir; ulaşılınca yalnız ilgili aşamalara çapraz eşlenir. Yeni araştırma sonucunu gerçek ölçüm gibi yazma.
- V2'nin aktif genel planındaki tarihsel hata/PR kayıtlarının her birini birebir yeni göreve çevirmedik. Eski uygulama sorunları gerekli ürün davranışına/regresyona dönüştürülür; eski kod veya uyumluluk borcu alınmaz. Onaylanmamış fikir havuzu otomatik geliştirme emri değildir.
- V4 mutabakatı: OTONOM/SERBEST ayrı mod değildir; doğal inisiyatif, gerçek doğruluk, otomatik kota/kesinti devamı, dar refleks dışında kelime kalıbı yasağı, ihtiyaç kadar model/plan/lease, erken tek hafıza ve sağlık görünümü, alan kodundan arındırılmış Core. Temel bağımlılık ve aynı SHA kabul kuralı korunur.
- Bu revizyonun planlama kararları: 00–30 numarası korundu; araştırmalar ilgili aşamaya taşındı; asgari sözleşme önce, gerçek veri sahibi hazır olduğunda bağlantı; erken dikey ses/PC dilimi; canlı mesaj/dış effect öncesinde kalıcı tekrar önleme; tüm RAM hedefleri kaldırıldı. 00.2 kararında ana runtime CPython 3.14 x64, yerel SQLite ve uv seçildi; kesin patch/runtime kurulumu 00.3'te doğrulanacak. Model, UI framework ve paketleyici seçimleri ilgili aşamalara bırakıldı; ayrı veritabanı sunucusu yok.

## 6. Şu an yapılacak tek iş

**13 — Windows masaüstü uzmanı.** Güncel adım ve kanıt PROGRESS.md içinde.
