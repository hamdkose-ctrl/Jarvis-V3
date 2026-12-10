# JARVIS — Canlı ilerleme ve ajan devir kaydı

**Güncelleme:** 10 Aralık 2026 · 00.2 teknoloji seçimi; ev PC envanteri ve Python/SQLite/VRAM ölçümü alındı; diğer hedef cihaz ve kullanıcı kararı bekliyor.
**Depo:** `hamdkose-ctrl/Jarvis-V3` — gizli depo, ID 1490690572.
**Yetki:** AGENTS.md çalışma usulü; ARCHITECTURE.md mimari; ROADMAP.md tek kapsam ve sıra. Bu kayıt canlı durum, aktif iş, kanıt ve devir otoritesidir; runtime hafızası değildir.

## 1. İlk okunacak özet

| Alan | Gerçek durum |
|---|---|
| Aktif aşama | 00 — Kuruluş (AKTİF) |
| Aktif alt görev | 00.2 — teknoloji kararı (öneri hazır; ev PC envanteri ve Python/SQLite/VRAM ölçümü alındı; diğer hedef cihaz ve kullanıcı kararı bekliyor) |
| Tamamlanan üretim aşaması | 0/31 |
| Tamamlanan alt görev | 1/154 |
| Son doğrulanmış main | `5e96aa5c6ab44f987714061275701c6e9636de05` — dört başlangıç belgesi |
| Açık çalışma | `docs/00-02-teknoloji-karari`; bu 00.2 belge PR'ı. Yeni ajan güncel PR/HEAD'i doğrular, aynı işe ikinci PR açmaz. |
| Kod/Windows/PC | Üretim kodu yok; ev PC Windows ve kurulu Python envanteri kullanıcı çıktısıyla doğrulandı. Diğer hedef cihaz ve kütüphane çalışması ölçülmedi. 00.5 CI/PC koşucusu/devir testi henüz yapılmadı. |
| Kesin sonraki işlem | Diğer hedef cihaz (iş PC) envanterini uygun zamanda al; Python 3.14 + SQLite + uv önerisine kullanıcı kararını al. SQLite 3.50.4 ile WAL açma; gerçek runtime seçimini 00.3'te doğrula. 00.2 kararını bu PR'da kesinleştir. 00.3'e henüz geçme. |

00.1 kapanışı: [başlangıç commit'i](https://github.com/hamdkose-ctrl/Jarvis-V3/commit/5e96aa5c6ab44f987714061275701c6e9636de05) main'de doğrulandı. [Parent ile karşılaştırma](https://github.com/hamdkose-ctrl/Jarvis-V3/compare/de38a1583da1af66007c4a3a8260f67bd3894bb3...5e96aa5c6ab44f987714061275701c6e9636de05) yalnız dört Markdown dosyası ekliyor, README değişmedi. Dört dosya exact SHA'dan okundu. 00.1 PASS (belge kabulü); 00 aşamasının tamamı veya üretim kabulü değil.

## 2. Aktif uygulama kartı — 00.2

**Amaç:** Tek Windows uygulaması için doğru, ücretsiz ve sürdürülebilir dil/runtime, depolama ve geliştirme/paketleme yaklaşımı. **Önkoşul:** 00.1 PASS. **Sahip:** Geliştirme ajanı. **Kapsam:** ROADMAP 00.2; dosya yalnız PROGRESS.md (öneri ve kanıt). **Kapsam dışı:** 00.3 iskeleti, kurulum, yeni motor, ücretli hizmet, UI teknolojisini erkenden kilitlemek, V2 kodu. **Durum:** Kaynak incelemesi tamamlandı; ev PC envanteri alındı. Python 3.14.7, SQLite 3.50.4 ve VRAM doğrulandı; diğer hedef PC bilgisi ve kullanıcı kararı bekliyor.

### Gerekçeli teknoloji önerisi (henüz kesin karar değil)

| Aday | Değerlendirme |
|---|---|
| CPython 3.14 x64, normal GIL'li sürüm | Önerilen tek ana runtime. Windows 10+ desteği; 2030'a dek yaşam döngüsü; pywin32 ve ONNX Runtime için 3.14 x64 paketleri mevcut; ses ve model ekosistemi ile uyumlu aday. GIL, yoğun CPU işlerini event loop dışında çalıştırmayı gerektirir. |
| Python 3.15 | 2031'e dek destek; daha yeni olması tek başına üstünlük kanıtı değil. Gerekli paketlerin tümü için Windows uyumluluğu bu tur doğrulanmadı. Ana runtime olarak şimdilik seçilmedi. |
| Python 3.13 | 2029'a dek destek; daha kısa kalan ömür ve güvenlik bakım evresi. 3.14'te gerekli bir paketin gerçek engeli çıkarsa yeniden değerlendirilebilir; paralel ikinci runtime zorunluluğu yok. |
| C# / .NET 10 LTS | Windows API/yerel arayüz ve tip güvenliğinde güçlü; Microsoft desteği 2028'e dek, Windows 10 sürüm/edition koşulları var. Model/ses Python ekosistemiyle ek köprü gereksinimi doğurabilir. Ana runtime için seçilmedi, ileride yalnız kanıtlanmış ihtiyaçta yerel adapter adayı. |
| TypeScript / Node.js LTS | UI/web için güçlü; ana çalışma motoru olarak model ve native Windows erişimini ek adaptörlerle çözmek gerekir. Şimdilik Node/Electron yüklemeye gerek yok. |

- **Depolama:** Python stdlib `sqlite3`, profil başına yerel SQLite veritabanı; işlem/transaction, tek mantıksal state sahibi ve Core CAS işlemleri. Tek dosya tabanlı kurulum, ayrı sunucu yok. Büyük belgeler/medya dosya sisteminde, metadata DB'de; sırlar OS korumalı depoda. SQLite açık kaynak/public domain. Ağ/senkron klasöründe aktif DB yok. WAL ve durability ayarları gerçek ihtiyaç ve testle belirlenir; bir yazma işlemi kısıtı, busy timeout, yedek/restore ve restart testleri ileride ilgili aşamada. SQLite resmi WAL-reset hatası 3.51.3+ ve belirtilen backportlarda düzeltilmiştir; runtime SQLite sürümünü kontrol et ve yamalı sürüm olmadan WAL'ı etkinleştirme.
- **Eşzamanlılık:** stdlib asyncio ile asenkron I/O; bloklayan Win32/COM ve CPU/model işleri uygun worker thread/process ya da onaylı native adapter üzerinde. COM thread sahipliği, iptal ve kaynak yaşam döngüsü ölçülür. Tek mantıksal Scheduler; ayrı servis veya ikinci görev otoritesi yok. 00.2'de bunları kodlama.
- **Bağımlılık yönetimi:** pyproject.toml + uv.lock, izole .venv. uv MIT/Apache-2.0; kilidi açıkça güncelle, CI'da locked sync, normal uygulama başlatmada otomatik kurulum/sync veya indirme yok. 00.3'te gerçek manifest oluşturulur; şimdilik pywin32, sounddevice, ONNX gibi paketler yalnız aday, yükleme yok.
- **Paketleme:** Geliştirme aşamasında kilitli ortamdan doğrudan Python modülü; Windows dağıtımında PyInstaller one-dir aday (Windows üzerinde build/test ve lisans incelemesi); kurulum/geri alma 29'da. İlk çalışan arayüz ve 3D maskotun özel UI teknolojisi 07/21/26'da kullanım ve gerçek ölçümlerle belirlenir; PySide6 (LGPL/GPL şartları), WebView2, Electron alternatifleri. Şimdiden ikinci UI/runtime kurma.
- **Lisans:** Python PSF, SQLite public domain, uv MIT/Apache-2.0. Bağımlılıkların ve modellerin özgün lisansı eklendiği aşamada ayrı doğrulanır. Paket varlığı, cihazda çalıştığı veya tüm modelin ücretsiz olduğu anlamına gelmez.

### Kaynak kanıtları (10 Aralık 2026; canlı PC testi değildir)

- [Python sürüm yaşam döngüsü](https://devguide.python.org/versions/index.html), [Windows 3.14](https://docs.python.org/3.14/using/windows.html), [Python lisansı](https://docs.python.org/3/license.html), [asyncio](https://docs.python.org/3.14/library/asyncio.html).
- [pywin32](https://pypi.org/project/pywin32/) 312 cp314 Windows x64 wheel; [ONNX Runtime](https://pypi.org/project/onnxruntime/1.32.0/) cp314 Windows x64 wheel; [sounddevice](https://pypi.org/project/sounddevice/) Windows x64 wheel. Gerçek model/driver/native dependency uyumu ölçülmedi. PyTorch resmi kurulum sayfalarında sürüm bilgisi farklılaşabiliyor; şu anda zorunlu bağımlılık değil, gerektiğinde pinlenmiş sürüm/cihaz testi yapılır.
- [.NET destek](https://dotnet.microsoft.com/en-us/platform/support/policy), [Windows koşulları](https://learn.microsoft.com/en-us/dotnet/core/install/windows), [Node.js sürümleri](https://nodejs.org/en/about/previous-releases).
- [SQLite uygun kullanım](https://sqlite.org/whentouse.html), [WAL ve 2026 WAL-reset düzeltmesi](https://sqlite.org/wal.html), [SQLite lisansı](https://sqlite.org/copyright.html).
- [uv kilitleme](https://docs.astral.sh/uv/concepts/projects/sync/), [uv lisansı](https://docs.astral.sh/uv/reference/policies/license/), [PyInstaller](https://www.pyinstaller.org/en/stable/), [Qt lisansı](https://doc.qt.io/qtforpython-6.11/), [WebView2 dağıtımı](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution).

### Gerçek ortam envanteri — ev PC (kullanıcının 10 Aralık 2026 PowerShell çıktısı)

| Bileşen | Gözlenen değer |
|---|---|
| Windows | Windows 11 Pro, 10.0.26300, build 26300, 64 bit |
| RAM | 61,7 GiB (PowerShell 1GB = 2^30 bayt); kapasite, sabit uygulama sınırı değil |
| CPU | AMD Ryzen 9 9955HX3D, 16 çekirdek / 32 mantıksal işlemci |
| GPU | AMD Radeon 610M (sürücü 32.0.21045.29003), NVIDIA GeForce RTX 5070 Ti Laptop GPU (32.0.16.2140) |
| Python | py -0: 3.15 x64 varsayılan, 3.14 x64 kurulu |
| Python 3.14 tam sürüm | 3.14.7, MSC v.1944, AMD64 64 bit; sqlite3 import başarılı |
| SQLite | 3.50.4 — WAL-reset düzeltmesi olmayan sürüm ailesi |
| VRAM | nvidia-smi: 12227 MiB (yaklaşık 11,94 GiB) |

Ev bilgisayarı olarak etiketlendi; diğer kullanım cihazının donanımı bu çıktıdan çıkarılamaz. Bu güçlü cihaz geliştirme ve model deneylerine uygun adaydır; gerçek hız, GPU backend ve model uyumu ölçülmedi. Windows build 26300 bilgisi mevcut; servis kanalı/kararlılık durumu ayrıca doğrulanmadı. Ürün güçlü ev GPU'sunu zorunlu bağımlılık yapmayacak; farklı gerçek kapasitelere uyum korunur. Python 3.15 varsayılan kalabilir, proje açıkça 3.14 x64 kullanacak (öneri); sistemdeki Python kurulumlarını kaldırma/değiştirme.

### Ev PC ek ölçümü ve teknik karar adayı (10 Aralık 2026)

Kullanıcının `py -3.14 -c ...` ve `nvidia-smi --query-gpu=name,memory.total --format=csv,noheader` çıktıları: CPython 3.14.7 x64; sqlite3 3.50.4; RTX 5070 Ti Laptop GPU 12227 MiB. Python çalışması ve sqlite3 import doğrulandı; DB işlemi, CUDA/ONNX çalışması, gerçek model hızı henüz test edilmedi.

SQLite resmi [WAL-reset açıklaması, §11](https://sqlite.org/wal.html#the_wal_reset_bug) ve [3.51.3 sürüm notu](https://sqlite.org/releaselog/3_51_3.html): çok nadir eşzamanlı WAL yazma/checkpoint yarışında veri bozulması olasılığı; düzeltme 3.51.3 ve sonraki sürümlerde, ayrıca 3.50.7 ve 3.44.6 backportlarında. Gözlenen 3.50.4 bu düzeltme listesinde yok. Bu, SQLite mimarisini reddetme nedeni değildir; ilk kurulumda gerçek sqlite3 sürümünü ölç, desteklenen güncel Python 3.14.x paketini tercih et ve düzeltme kanıtı olmadan WAL etkinleştirme. Gerekli aşamaya kadar standart rollback journal (DELETE) yeterlidir; WAL gerekip gerekmediğini gerçek iş yüküyle belirle. Sistem DLL'lerini elle değiştirme, paralel DB motoru/yama kurma. Kullanıcının mevcut Python kurulumlarına dokunma; 00.3'te izole proje runtime'ı ve kilitli bağımlılıklar. Bugün kurulum yok.

Diğer hedef cihaz: iş PC envanteri henüz alınmadı; ev PC'nin 61,7 GiB RAM ve 12227 MiB VRAM değerlerini ona atfetme. Aynı salt okunur Windows/CPU/RAM/GPU/Python kontrolünü, mümkünse Python SQLite sürümünü diğer cihazda al. Kullanıcıya uygun zamanda sor; varsayım ile PASS verme. 00.2 seçimi ve kullanıcı kararı henüz kapanmadı.

**Kabul:** Hedef Windows/kurulu runtime bilgisi + resmi kaynaklar ile uygunluk; kullanıcı gerekçeli teknoloji önerisini değerlendirir; seçilen sürüm/varsayım/henüz ölçülmeyen noktalar kaydedilir. 00.2 kabulü olmadan 00.3 açma. Gerçek PC testi ve bağımsız devir 00.5'te; bu belge-only PR için üretim CI/PC UYGULANMAZ. Kaynak incelemesi, gerçek PC uyumluluk PASS'i değildir.

## 3. Son kararlar ve checkpoint kayıtları

| Tarih / kayıt | Değişiklik ve gerekçe | Kanıt / devam |
|---|---|---|
| 10 Aralık / V4 | Doğal inisiyatif ve kalıcı devam; ayrı OTO-SER modu yok; tek Brain, Core, Scheduler; dar refleks dışında kalıp yok; gereksiz LLM/katman yok; sabit RAM sınırı yok; sağlam temel kabulü | V4 üç belge; V5'te korundu |
| 10 Aralık / V5-01 | Kullanıcı ajanların değişebileceğini, kota/sohbet kesintisinde kesin devam gerektiğini belirtti. Dört dosya ve her anlamlı adımda checkpoint; aktif kart ve bağımsız devir deneyi | AGENTS.md ve ROADMAP 00.1/00.5; deney henüz yapılmadı |
| 10 Aralık / V5-02 | Günlük kullanılan ayrı sürüm öncelik değil; tek kod tabanı ve izole test; doğru kök neden ve ortak teşhis, değerli davranış regresyonları | ARCHITECTURE.md, AGENTS.md, ROADMAP 00.3–00.6/29 |
| 10 Aralık / V5-03 | Önceki turda yeni repo main/README okundu; dört belge yok, açık PR araması 0; Git tree yazma denemesi 403 | c003e4bc, dört dosya 404, yazma 403. Tarihsel engel; V5-04 ile çözüldü |
| 10 Aralık / V5-04 | GitHub uygulaması yeni depoya yetkilendirildi; kullanıcı depoyu Jarvis-V3 olarak yeniden adlandırdı ve gizliye aldı. Son kontrol: repo ID 1490690572, main parent de38a158, README korunuyor, açık PR yok. | Yazma tree denemesi başarıyla doğrulandı; eski erişim engeli kapandı. İlk dört belge kaydının kabulü 00.1-f gerçek git koşuluna bağlı. |
| 10 Aralık / 00.1 | Dört başlangıç belgesi main'de tek commit ile doğrulandı; README değişmedi. | 5e96aa5c6ab44f987714061275701c6e9636de05 — 00.1 PASS |
| 10 Aralık / 00.2-01 | Resmi destek, paket, lisans ve yerel depolama kaynakları karşılaştırıldı; CPython 3.14 + SQLite + uv önerisi. | Bu PR; kullanıcı kararı bekliyor. |
| 10 Aralık / 00.2-02 | Kullanıcı ev PC envanterini verdi. Windows 11 x64, 61,7 GiB, Ryzen 9 9955HX3D, RTX 5070 Ti Laptop; Python 3.14 ve 3.15 x64 mevcut. | Yukarıdaki kullanıcı çıktısı; bu kayıt ilk envanter anına ait. |
| 10 Aralık / 00.2-03 | Ev PC'de CPython 3.14.7 x64, sqlite3 3.50.4 ve RTX 5070 Ti 12227 MiB VRAM ölçüldü; resmi SQLite WAL-reset düzeltmesi kontrol edildi. | Python çalıştı; sqlite3 import başarılı. WAL için düzeltilmiş sürüm şartı; diğer cihaz ve kullanıcı kararı bekliyor. |

## 4. Kanıt ve engeller

| Kontrol | Durum | Kanıt / neden |
|---|---|---|
| 00.1 depo kaydı | PASS | 5e96aa5c6ab44f987714061275701c6e9636de05; dört dosya geri okundu, diff yalnız dört ekleme |
| 00.2 resmi kaynak incelemesi | PASS (statik) | Yukarıdaki bağlantılar; paket varlığı gerçek yürütme testi değil |
| Ev PC Windows/runtime envanteri | PASS (envanter) | Kullanıcının PowerShell çıktısı; 3.14 x64 kurulu, varsayılan 3.15 |
| Ev PC Python/SQLite/VRAM | PASS (envanter) | 3.14.7 x64, SQLite 3.50.4, 12227 MiB; sqlite3 import başarılı |
| SQLite WAL düzeltmesi | FAIL (mevcut sürüm) | 3.50.4 düzeltme listesinde yok; WAL kapalı kalacak, güncel runtime seçimi 00.3'te doğrulanacak |
| Diğer hedef cihaz | ÖLÇÜLEMEDİ | İş PC envanteri bekleniyor |
| 00.2 kullanıcı kararı | BEKLİYOR | Gerekçeli öneri sunuldu; 00.3'e geçilmedi |
| Windows CI/PC | UYGULANMAZ (belge-only) | 00.5 koşucusu henüz yok |
| Bağımsız ajan devir deneyi | ÖLÇÜLEMEDİ | 00.5 kapsamı |
| 288 özgün eski bulgu | KOŞULLU ERTELENDİ | 29. aşama; eski kod yok |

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
