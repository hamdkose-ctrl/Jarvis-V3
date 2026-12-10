# JARVIS — Canlı ilerleme ve ajan devir kaydı

**Güncelleme:** 10 Aralık 2026 · V5 başlangıç kaydı.
**Depo:** `hamdkose-ctrl/Jarvis-V3` — gizli depo, ID 1490690572; eski adı Jarvis-V-Bilmem-Ka-.
**Yetki:** AGENTS.md çalışma usulü; ARCHITECTURE.md mimari; ROADMAP.md tek kapsam ve sıra. Bu kayıt canlı durum, aktif iş, kanıt ve devir otoritesidir; runtime hafızası değildir.

## 1. İlk okunacak özet

| Alan | Gerçek durum / kabul kuralı |
|---|---|
| Aktif aşama | 00 — Kuruluş (AKTİF) |
| Aktif alt görev | İlk dört belge commit'inin main'de gerçek doğrulanması (00.1-f); kabul sağlanıyorsa 00.2 — teknoloji seçimi |
| Tamamlanan üretim aşaması | 0/31 |
| Tamamlanan alt görev | 00.1 git kabulü sağlandıysa 1/154, aksi halde 0/154; 00.2–30 henüz başlanmadı |
| Son gözlenen başlangıç parent | `de38a1583da1af66007c4a3a8260f67bd3894bb3` — Update README.md |
| Başlangıç kayıt SHA'sı | Bu dört belgeyi ilk ekleyen commit. Kendi SHA'sını kendi içeriğine yazma; gerçek git geçmişinden belirle. Main ve dört dosyanın exact SHA'dan geri okunması kabul kanıtıdır. |
| Depo erişimi | Private ve aynı repo ID doğrulandı. GitHub uygulaması yeni depoya erişiyor; README okundu ve tree yazma isteği başarılı oldu. Eski 403 güncel engel değil. |
| Aktif dal/PR | Kayıt öncesi main; açık PR araması 0. Yeni ajan güncel HEAD/PR'ı kontrol eder. |
| Kod/Windows/PC | Üretim kodu yok. CI/PC koşucusu ve bağımsız devir deneyi 00.5'te; henüz yapılmadı. |
| Sonraki kesin işlem | 00.1-f: gerçek main/diff/dört dosya/README'yi doğrula; koşul sağlanırsa tekrar yazmadan 00.2 kartına geç. |

[Başlangıç parent](https://github.com/hamdkose-ctrl/Jarvis-V3/commit/de38a1583da1af66007c4a3a8260f67bd3894bb3) README ad değişikliğidir. Başlangıç belge commit'inde yalnız dört yeni Markdown dosyası bulunmalı; README blob'u korunmalı. Ajan geçmiş sohbeti veya eski yerel paketi istemez; GitHub kanıtından ilerler. Başlangıç kaydı daha sonra başka commit ile değişmişse güncel içerik ve geçmişi karşılaştır; önceki ajan işini silme.

## 2. Aktif uygulama kartı — 00.1 kapanış / 00.2 devam

**00.1 amaç:** Dört mutabakat belgesinin kullanıcı tarafından yetkilendirilmiş tek başlangıç commit'iyle depoya kaydı. **Sahip:** Geliştirme ajanı. **Kapsam dışı:** eski repo, üretim kodu, test edilmiş gibi raporlama.

| Adım | Durum / doğrulama |
|---|---|
| 00.1-a/b/c | V4/V5 belgeleri ve kullanıcı kararları karşılaştırıldı; devir kartı, izlenebilirlik, 31 aşama ve 154 alt görev korundu. |
| 00.1-d | Depo adı ve gizlilik güncellendi; repo ID değişmedi. Parent, açık PR ve README kontrol edildi. Yazma izni doğrulandı. |
| 00.1-e | Dört belgeyi aynı başlangıç commit'inde main'e kaydetme; bu kaydın bulunduğu gerçek commit kanıttır. |
| 00.1-f | Main'in doğru commit'i içerdiğini, yalnız dört belge eklendiğini, README'nin aynı olduğunu ve belgelerin geri okunabildiğini doğrula. Koşul gerçekleşmişse 00.1 TAMAMLANDI; başka ajan aynı işi yeniden yapmaz. |

**00.1 kabul:** Dört dosya aynı gerçek başlangıç commit'inde mevcut; sıra/kimlikler, kapsam ve kararlar tutarlı; README korunmuş; eski repo değişmemiş. Üretim CI/PC ve bağımsız ajan deneyinin yerine geçmez.

### Sıradaki alt görev: 00.2 — teknoloji kararı

**Amaç:** Windows üzerinde doğal, genişletilebilir JARVIS için dil/runtime ve temel depolama seçimini gerçek kanıtla yap; kullanıcıya öneri ve gerekçeleri sun.

**Önkoşul:** 00.1 kabulünü GitHub'dan doğrula. AGENTS ve ARCHITECTURE sınırlarını koru. **Sahip:** Geliştirme ajanı; henüz runtime bileşeni yok. **Kapsam:** ROADMAP 00.2; dil/runtime, yerel depolama, paketleme ve Windows API/ses desteği. **Kapsam dışı:** 00.3 uygulama iskeleti, bağımlılık kurulumu, yeni mimari veya ayrı motor, ücretli servis ve eski V2 kodu.

1. Güncel main/PR ve dört belgeyi kontrol et. 00.1 kabulü gerçekleşmişse aktif kartı 00.2 olarak güncelle.
2. Gerçek Windows ortamı, kurulu runtime sürümleri, donanım ve mevcut erişimleri tespit et. Bilinmeyen bilgiyi uydurma; gerekirse kullanıcıya tek net salt okunur PowerShell testi ver.
3. Uygun dil/runtime ve yerel veri saklama adaylarını Windows API/UIA, STT/TTS ve model adaptörleri, asenkron işler, paketleme, bakım, ücretsiz lisans, gerçek hedef donanım ve geliştirici kolaylığına göre karşılaştır. Gerekli güncel resmi kaynakları doğrula. Uygun çözüm varsa sunucu/mikroservis veya Docker'ı zorunlu kılma.
4. Seçim, gerekçe, alternatifler, riskler ve henüz ölçülmeyen noktaları kaydet. Kararı kullanıcıya sun; kullanıcı kararı olmadan yeni kapsam ya da kurulum açma.
5. Onaylanan teknoloji kararını ilgili belgelerde tek sahipli tut; 00.2 kabulünü kaydet, 00.3'ün ilk gerçek adımını hazırla.

**Doğrulama:** Kaynak/destek/lisans kanıtı ve gerektiğinde gerçek Windows ortam çıktısı; seçim gerekçesi ROADMAP 00.2 ve ARCHITECTURE'a uygun olmalı. 00.2 kabulünden önce üretim iskeleti veya model/araç kurulumu yok. Windows CI/PC koşucusunun fiili kurulumu 00.5'te.

**Açık sorun:** Dil/runtime, depolama ve gerçek ortam henüz seçilmedi. **Kullanıcıdan gereken:** Şu an ek işlem yok; 00.2 kanıtı hazır olduğunda teknoloji kararını değerlendirir. **Sonraki kesin adım:** 00.1 git geri okuması ardından 00.2 adım 1–2.

## 3. Son kararlar ve checkpoint kayıtları

| Tarih / kayıt | Değişiklik ve gerekçe | Kanıt / devam |
|---|---|---|
| 10 Aralık / V4 | Doğal inisiyatif ve kalıcı devam; ayrı OTO-SER modu yok; tek Brain, Core, Scheduler; dar refleks dışında kalıp yok; gereksiz LLM/katman yok; sabit RAM sınırı yok; sağlam temel kabulü | V4 üç belge; V5'te korundu |
| 10 Aralık / V5-01 | Kullanıcı ajanların değişebileceğini, kota/sohbet kesintisinde kesin devam gerektiğini belirtti. Dört dosya ve her anlamlı adımda checkpoint; aktif kart ve bağımsız devir deneyi | AGENTS.md ve ROADMAP 00.1/00.5; deney henüz yapılmadı |
| 10 Aralık / V5-02 | Günlük kullanılan ayrı sürüm öncelik değil; tek kod tabanı ve izole test; doğru kök neden ve ortak teşhis, değerli davranış regresyonları | ARCHITECTURE.md, AGENTS.md, ROADMAP 00.3–00.6/29 |
| 10 Aralık / V5-03 | Önceki turda yeni repo main/README okundu; dört belge yok, açık PR araması 0; Git tree yazma denemesi 403 | c003e4bc, dört dosya 404, yazma 403. Tarihsel engel; V5-04 ile çözüldü |
| 10 Aralık / V5-04 | GitHub uygulaması yeni depoya yetkilendirildi; kullanıcı depoyu Jarvis-V3 olarak yeniden adlandırdı ve gizliye aldı. Son kontrol: repo ID 1490690572, main parent de38a158, README korunuyor, açık PR yok. | Yazma tree denemesi başarıyla doğrulandı; eski erişim engeli kapandı. İlk dört belge kaydının kabulü 00.1-f gerçek git koşuluna bağlı. |

## 4. Kanıt ve engeller

| Kontrol | Durum | Kanıt / neden |
|---|---|---|
| Depo kimliği/gizlilik/okuma | PASS | ID 1490690572, private, main parent de38a158, README okundu |
| Entegrasyon yazma erişimi | PASS | README ağacı oluşturma isteği başarılı; eski 403 tarihsel kayıt |
| Dört belge depo kaydı | Main ve exact commit ile doğrula | 00.1-f; yalnız bu dört yeni dosya; README aynı |
| Belge bütünlüğü | PASS (statik) | 31 aşama ve 154 alt kimlik korunur; mimari ve devir kuralları karşılaştırıldı |
| Windows CI / PC kabul | UYGULANMAZ (00.1) | Üretim kodu yok; 00.5'te kurulacak |
| Bağımsız ajan devir deneyi | ÖLÇÜLEMEDİ | Ayrı ajan/oturum çalıştırılmadı; 00.5 kapsamı |
| 288 özgün eski bulgu | KOŞULLU ERTELENDİ | 29. aşamada özgün üç raporla konuş ve karşılaştır; eski kodu geri getirme. Hatırlatma zaten var, ikinci görev açma |

## 5. Devam eden ajan için kısa kayıt biçimi

Bu bölüm şablondur, ikinci iş listesi değildir. Bir sonraki ajan §1 ve §2'yi günceller, §3–4'e yalnız anlamlı kanıt/karar ekler; geçmiş ayrıntıları git/PR referanslarıyla tutar. Ajan değişirse önce güncel main/HEAD/PR ve aktif kartı doğrular.

- **Checkpoint:** tarih/sıra, görev kimliği, dal/HEAD (tam SHA veya yerel), ne yapıldı/neden, değişen dosya, gerçek doğrulama komutu/çıktı referansı, PASS/FAIL/ÖLÇÜLEMEDİ/UYGULANMAZ, sorun ve kesin sonraki adım.
- **Aktif kart:** amaç, bağımlılık ve kanıt, sahip, kapsam/içermez, sıralı adımlar, doğrulama ve kullanıcı talimatı, kabul ölçütü, risk, engel, sonraki adım.
- **Kapanış:** doğrulanmış üretim head SHA, CI linki ve PC raporu/exit code (gerektiğinde), merge SHA, kullanıcı testi, çalıştırılmayan doğrulama, kalan iş; belge-only ise üretim kabulü iddiası yok.

## 6. Devir deneyi (00.5 kabulünün parçası)

1. İlk ajan 00 kapsamındaki gerçek küçük bir adımı güvenli checkpoint'te bırakır; aktif kartta sonraki işlem, neden, gerçek SHA ve doğrulama yazılıdır. Test için sahte başarı veya ikinci üretim yolu oluşturulmaz.
2. Geçmiş sohbeti bilmeyen ayrı ajan yalnız dört belge ve gerçek git/PR/kanıt kaynaklarıyla `devam et` alır. Aktif alt görev, son başarılı adım, mimari talimatlar, açık sorun, sonraki işlemi doğru belirler; yetkili kapsamda uygular veya gerçek engeli raporlar.
3. Kontrollü kayıt/HEAD uyuşmazlığı ve eksik kanıt senaryosunda kör ilerlememesi doğrulanır. Varsa kesinti sonrası git ile son checkpoint uzlaştırılır. Gerçek başka ajan yoksa deney ÖLÇÜLEMEDİ; aynı ajanın simülasyonu bağımsız kabul değildir.
4. Gerçek sonuç, kullanılan commit/kanıt ve kalan eksik bu kayda işlenir; temel kabul eksikse 01'e geçilmez.
