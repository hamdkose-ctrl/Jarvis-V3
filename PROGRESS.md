# JARVIS — İlerleme ve devir

**24 Aralık 2026.** Bu kod tabanı eski Aşama 15 uygulamasını içermez. Bağımsız denetimde onaylanan temizlik tamamlandı; yeni Aşama 15 geliştirmesi başlamadı.

| Durum | Kapsam |
|---|---|
| Son kabul edilen aşama | **14.1–14.4** (14.5 zamanlı dış kaynak takibi → 17.4). |
| Eski Aşama 15 | **15.1–15.5 pilot uygulaması kaldırıldı.** Geçmiş pilot ölçümleri ve kabul kayıtları aşağıda saklanıyor. |
| Sıradaki aşama | **Yeni Aşama 15 başlamadı; Aşama 16 ana dala alınmadı.** `codex/stage16-gmail-readonly` üzerindeki `b994847` ayrı hazırlık; canlı hesap/gönderim kabulü yok. |

[ROADMAP.md](ROADMAP.md) iş sırasının, [ARCHITECTURE.md](ARCHITECTURE.md) sahiplik ve güvenliğin, [AGENTS.md](AGENTS.md) çalışma usulünün kaynağıdır. Bu dosya canlı durum ve kanıt dizinidir; tarihî kayıtlardaki “açık”, “incelemede” ve ölçüm ifadeleri yazıldıkları SHA’ya aittir.

**Yeni Aşama 15 — PDF okuyucu ön denemesi (24 Aralık, `46972f8` planı):** [pypdfium2 5.16.0](https://pypi.org/project/pypdfium2/5.16.0/), PDFium 161.0.8216.0, Windows x64 wheel SHA-256 `20b6c37a2e88c2f8a446f4c64fa782fb55851202026bff743583be7ea7be47dc`. İki PC’de Python 3.14.11, aynı doğrulanmış wheel, yalnız geçici klasöre `--no-index --no-deps` kurulumu; paket üçüncü taraf bildirimleri içeriyor ve motor V8/XFA bayrağı bildirmedi. 200 sayfalık 12,55 MiB sentetik PDF’de ilk/son sayfa metni ve görüntü boyutu doğrulandı; dosyadan yalnız 246.896 bayt okundu. Tüm 200 sayfanın sentetik metni ev Windows 11’de 18,9 ms / 47,88 MiB tepe çalışma belleği, iş Windows 10’da 25,0 ms / 44,77 MiB; süre tam metin okuma döngüsüne, bellek Python + okuyucu sürecine aittir. Bunlar sıcak işletim sistemi önbelleği ve basit yapay içerik ölçümleridir, ürün performansı değildir. Dosya içeriği gönderilmedi; işletim sistemi düzeyinde ağ/dosya yalıtımı, gerçek belgeler, iptal ve arayüz denenmedi. Yeni ürün entegrasyonu yapılmadı; gerçek dosya açma için güvenli çalıştırma sınırı kanıtlanacak.

**Aşama 15 güvenli açma eşiği — geçmedi (24 Aralık, sentetik kontrol):** Aynı pypdfium2 paketiyle normal Windows alt süreci, iki PC’de de izinli PDF’yi açtı ve çıktı alanına yazdı; fakat çıktı/girdi alanı dışında özellikle oluşturulan sahte dosyayı okuyup değiştirdi ve aynı PC’deki deneme dinleyicisine bağlandı. Yalnız sentetik dosyalar ve yerel bağlantı kullanıldı, sistem ayarları değiştirilmedi. Ayrı süreç ve geçici klasör tek başına yetki sınırı değildir. Güncel üründe bu çalıştırıcı için doğrulanmış dosya/ağ yalıtımı yok. Gerçek belge, ürün entegrasyonu ve genel kabul beklemede; eski Windows Sandbox/AppContainer kodu geri getirilmedi.

**Aşama 15 — geçici AppContainer deneyi (24 Aralık; ürün dışı):** Ev Windows 11 ve iş Windows 10’da aynı pypdfium2 5.16.0 ve Python 3.14.11, sentetik 200 sayfalık PDF. `022b337` tarihî geliştirici başlatıcısı yalnız ayrı geçici klasörde kullanıldı; ürün koduna dönmedi. Başlatıcı askıdaki sürecin AppContainer kimliğini ve sıfır yetenekli belirtecini doğrulayıp tek süreçli Job’a bağladı (256 MiB yalnız deney tavanı). İlk ve son sayfa okundu; çıktı alanına yazıldı. Kaynağa yazma ve alan dışındaki sahte dosyayı okuma/yazma iki cihazda da açıkça reddedildi. Aynı yerel TCP dinleyicisine yalıtımsız kontrol önce ve sonra ulaştı; kapsayıcıdaki bağlantı iki cihazda da zaman aşımına uğradı ve dinleyiciye ulaşmadı. Windows engelleme olayı/filtre kökeni ve İnternet geneli doğrulanmadı; ağ için üretim kabulü açık. Süreç kapandı, geçici profil ve çalışma alanı kaldırıldı; güvenlik duvarı ve ağ istisnaları değiştirilmedi. Gerçek belge yüklenmedi.

**Aşama 15 — LibreOffice ön denemesi (24 Aralık; ürün dışı):** LibreOffice 26.8.4.1 ile ev Windows 11 ve iş Windows 10’da ayrı geçici profilde sentetik DOCX → PDF, XLSX → PDF ve XLSX → CSV geçti. Word PDF’i iki sayfa olarak yeniden açıldı; Türkçe, tablodaki 137 mm ve son sayfadaki 45 kPa korundu. Excel PDF/CSV’de 0012/0007 ve formül toplamı 13 korundu; kaynak dosyaların SHA-256 değerleri değişmedi. Sırasıyla evde 6,36/1,09/0,75 sn; işte 16,14/3,39/3,11 sn (tek koşu, ilk süre açılış dâhil). İş PC’de resmî 26.8.4 MSI, SHA-256 `ee44cbdb322e78eb730ccc4f6a3363443f71918b8ac7970dd3297a44da4588db` ve Windows imzası doğrulanarak yalnız geçici dizine çıkarıldı; yaklaşık 1,88 GiB geçici alan sonradan kaldırıldı, sistem kurulumu bırakılmadı. Deneme yerel komutla ve çevrimiçi hizmet çağırmadan yapıldı; OS ağ engeli, dosya sınırı, RAM, büyük gerçek belgeler, ters CSV→Excel, makro engelinin bağımsız testi ve ürün kabulü doğrulanmadı. Yeni ürün kodu veya bağımlılığı yok.

## Aşama 15: eski uygulamanın kaldırılması

15.1–15.5 eski uygulaması bu sürümden kaldırıldı. Yeni geliştirme başlamadı. Geri dönüş etiketi `rollback/stage15-before-removal-20261223` → `022b337`. Aşağıdaki geçmiş kayıtlar ve `a113038`, `6f1ae1e`, `d2b908f` korundu.

| Yerel kod adımı | Commit ve doğrulama |
|---|---|
| Eski paket hazırlığı, metin eki, klasör izleme ve PDF OCR girişleri | Önceki ara kayıt `25aeabd`; 114 odaklı Windows testi. |
| Aşama 15 belge taşıma, karantina, yeniden adlandırma ve geri alma bağlantıları | `c1e3d2c`; 152 odaklı Windows testi. |
| Bağlantısı kesilmiş PDF/Word/Excel, WASM ve yalıtılmış belge işçileri | `2f38a1f`; 12 belge testi ve 1 bağımlılık testi. |
| Dönüşüm menüsü ve oturumu; kalan eski okuma/arama/rapor menüleri ve Worker yetkileri | `d1fdd66`, `a3a67c6`, `b919d9e`; sırasıyla 152, 151 ve 151 odaklı test. İlk denetim eski belge oturumu silmesini durdurdu; Not Defteri yeniden doğrulamasının artık `text_session_output.py` içinde çalıştığı çağrı ve Windows testleriyle doğrulandıktan sonra yalnız ölü oturum dosyası çıkarıldı. |
| Bağlantısız dönüşüm, keşif, karşılaştırma, rapor, belge OCR ve eski dosya altyapısı | `c94e6c1`, `f576cc4`, `040620a`, `0da3e98`, `c90c7a5`. Eski dosya modülleri yüklenemezken 233 Windows senaryosu (232 başarılı, 1 beklenen atlama); ortak güvenli yeniden adlandırma 2/2; son okuyucu silme sonrası 151 odaklı test. |
| Eski ek bağımlılıklar, kullanılmayan aday türleri ve zorunlu test listesinde kalan eski kayıt | `97f5cc6`, `1026e08`. Sabit uv 0.13.13 ile çevrimdışı kilit doğrulaması ve ayrı geçici ortama temiz kurulum geçti. Worker kataloğunda belge yeteneği, temiz ortamda openpyxl veya defusedxml yok. |

**Önceki yerel koşu, `1026e08` (Python 3.14.7):** Yerel Windows, CPython 3.14.7 x64: 676 genel senaryoda 675 başarılı, 1 Windows’ta beklenen platform atlaması; 61 ses çalışma testi ve keşif dışında ayrı yürütülen 7 ses istek sınırı testi başarılı. Toplam **743 başarılı, 1 beklenen atlama, 0 hata**. Zorunlu 520 test adı keşfedildi; eksik 0. GitHub Actions çalıştırılmadı. Bu koşu, sabit 3.14.11 doğrulaması değildir. Fiziksel ses/ayrı iş PC kabulü bu kaldırma turunda yapılmadı.

**Bağımsız denetim, `669f900`:** PC’de zaten kurulu CPython 3.14.11 x64 ve uv 0.13.13 ile çevrimdışı resmî Windows doğrulayıcısı 8/8 adımda geçti; 675 genel test başarılı, 1 beklenen atlama. Aynı sürümde 61 ses ve 7 ses istek sınırı testi de geçti. Bu, yukarıdaki 3.14.7 koşusundan ayrı kanıttır. Denetim eski `on_problem` geri bildiriminin tek çağıranının silindiğini saptadı; bu düzeltmede kullanılmayan parametre ve koşul çıkarıldı. Başka aktif belge yolu bulunmadı. Ana dal tabanına göre 97 dosya silindi; tam liste için `git diff --name-status --diff-filter=D 022b337 1026e08`. Core, Scheduler, Memory, WindowsDevice ve ekran OCR koduna dokunulmadı. Brain’de yalnız önceki açık onayla eski ek talimatı çıkarıldı. Dosya kimliği, yetki kontrolü, üzerine yazmayan metin yeniden adlandırma ve Hesap Makinesi → Not Defteri’nin salt okunur yeniden kontrolü korunuyor. Yerel geçmiş ve kullanıcı verileri silinmedi. PR ve birleştirme yok.

**Son doğrulama, `aa14ef2`:** CPython 3.14.11 x64 ve uv 0.13.13 ile çevrimdışı resmî Windows doğrulayıcısı 8/8 adımda geçti (46,6 sn): 675 başarılı, 1 beklenen atlama, 0 hata. Aynı Python ile 61 ek ses testi ve 7 ses istek sınırı testi geçti. Ölü kod ve kapsam karşılaştırması yalnız onaylı parametre ve koşulun silindiğini doğruladı; yeni kod veya mükerrer yol yok. Fiziksel ses ve ayrı iş PC kabulü bu turda yapılmadı. Bu yerel koşu sırasında PR, Actions, push veya merge yoktu.

## Tarihî kayıt: kaldırma öncesi temizlik

Bu bölüm eski pilotun temizliğini ve o tarihteki kabulü anlatır; bu sürümde eski belge işçisi yoktur. Denetim aralığı `64b9869..8845b8d` (51 commit; `03a17a3` ile başlayan temizlik). Yalnız bu kayıt ve README güncellendi; **ürün kodu, Brain ve dört büyük dosya bu kapanışta değiştirilmedi.**

| İş | Sonuç ve dayanak |
|---|---|
| Tek korumalı belge yolu | Kullanılmayan ürün dışı deneyler ayrıldı. Sayfa aralığı, klasör/bölüm araması, odaklı özet ve sürüm karşılaştırması mevcut okuyucuya bağlandı. `6063ee9` / `59ecf4b`: Windows Sandbox, eski paket, ikinci PDF bağlantısı ve kalıcı OCR indeksi çıkarıldı. OCR taraması kaldı. `e0c8897`: ürün kodu uygulamadan yükleniyor; eski ZIP girişi canlı uygulama için yok. Paketleyicinin eski girdi arşivini dönüştürmesi ve Python standart kitaplık ZIP’i ayrı. |
| Paket ve yerel temizlik | `49582fb` / `923b72d` / `f14a4e2` / `86c209a`: eski okuyucu, Excel işçisi taşıması, üç deneysel ayar ve ürün modül adları. `4eeaf9a` / `7205517`: yalnız onaylı eski kopyalar ve birleşmiş boş dallar temizlendi; profil, belgeler, sırlar, ses verileri, canlı/masa/mini ve ses prototipleri korundu. İş PC’de kimlik/hafıza adlı çıktılar bulunan dizinin tamamı silinmedi. [Geri dönüş etiketi](https://github.com/hamdkose-ctrl/Jarvis-V3/tree/rollback/stage15-before-cleanup-20261223) doğrulandı (`59ecf4b`). |
| Testler ve oturum | `f8d5f54` / `5c50969`: kapsam ve boyut kuralı. `0698adc`: ürün testlerinin taşınması. `a81fd72` / `b07904d`: yazılı oturum 822 → 640 satır; bağlam, sonuç teslimi, model çağrısı ve hedef hazırlığı ayrıldı. Kalan onay/yürütme/teslim zinciri sırf satır hedefi için bölünmesin. |
| Tek pencere, doğru kontrol | `ccecfcb`: kurucu 708 → 70 satır, Excel-only düğme yerleşimi düzeldi. `558f353` ve `5ee5bb6`: indeksin masaüstü başlatıcısına bağı ile görünümün masaüstü oturumuna geri yolu kalktı. `6af2f2e` kanıt ve kapsam kaydı. |
| Dosya ve belge bağımlılıkları | `c5437d7` → `d1f259d` → `d666b5c`: çözümleme, yol/dosya kimliği ve güvenli Windows tutamaçları tek sahiplerine ayrıldı. Son üç modüllük döngü kalktı. Aynı yetki, dosya kimliği, içerik özeti, eski sonuç reddi, yerel indeks ve Windows dosya etki yolu korunuyor. |
| Klasörleme | `c2fe7c2` kod adayı, `8845b8d` kanıt kaydı. 34 modül, 8 ayrı commit, eski import yolu veya uyumluluk katmanı yok. `d666b5c` sonrasındaki 91 kaynak modülünün importlar dışındaki yapısı aynı; Brain farkı üç import. `file_changes.py`, `desktop_session.py`, `core_goals.py` ve `windows_device.py` bu taşıma boyunca bayt düzeyinde aynı. `document_runtime` yerinde; belge paketinin kaynak listesine yalnız iki boş paket işaretçisi eklendi. |

**Mimari çapraz kontrol:** Yazılı giriş ve Tk aynı oturum/katalog yoluna bağlı. Dosya istendiğinde tek Core yetkisi ve Worker kullanılır; seçili nesne ve kaynak yeniden doğrulanmadan okuma/başarı gösterilmez. Dosya etkileri Windows tutamacı üzerinden yapılır, değişen kaynak veya çakışan hedef korunur. Korunan belge işçisi mevcut dosya doğrulamasını, ağ yalıtımını ve işlem sınırlarını kullanır. Yol haritasındaki 15.1–15.5 sahipliği ile uyuşur; koşullu araştırmalardan ikinci Brain, indeks, görev deposu, Scheduler veya paket seçicisi getirilmedi.

**Statik kontrol:** İçe aktarma döngüsü grubu 4 → 2: pencere ve belge grupları kapandı, Core/zamanlayıcı ve ekran OCR grupları kaldı. Genel bağlantı sayısı `64b9869` tabanında 293; klasörleme öncesi/sonrası **404 → 404**. Taşınan 34 modülün çağıranı var. En az dört ifadeli birebir fonksiyon gövdesi taramasında tekrar çıkmadı; bu, dinamik kullanım veya anlamsal kopya olmadığının mutlak kanıtı değildir. Geliştirici fixture’ları ürün girişinden ayrı.

## Kabul: kanıtı nereye kadar taşıyoruz?

| SHA / ortam | Doğrulanan | Doğrulanmayan |
|---|---|---|
| `8845b8d`, ev Windows, imzalı OpenJS Node 26.13.1, kapanışta tekrar | Ana 866/867, belge 95/96, ses 62/62: **1.023 geçti, 2 beklenen atlama** (Windows dışı başlangıç ve yalıtımsız çalışma reddi). Ayrı geliştirici fixture koşusu: 15 testin 5’i geçti, 10’u sabit fixture varlıkları sunulmadığından atlandı; 1.023’e dahil değil. | Bu SHA’da İş PC, gerçek dağıtılmış belge işçisi ve canlı uzun OCR kabulü yeniden yapılmadı. CI çalıştırılmadı. |
| `c2fe7c2` / `8845b8d` klasörleme kanıtı, ev Windows | Sabit uv 0.13.13 ile temiz wheel, 34 yeni import ve eski importların yokluğu; ürün ve belge kurulum girişlerinin açılışı. Gerçek geçici dosyalarda yetki reddi, hedef çakışması, paylaşım kilidi, aynı adla dosya/klasör değişimi ve gerçek XLSX/SQLite eski sonuç reddi. | Temiz Python wheel, genel belge bileşeni dağıtımı veya canlı OCR kanıtı değildir. |
| `ccecfcb` / pencere izleme, ev Windows | Gerçek Tk; normal 1100×650 görüntü piksel piksel aynı, 44 düğme/24 Tab durağı. Excel-only dosya/klasör araması `Bakım!B4` ve iptal doğru. “Ekranda metin bul” aynı istek ve hedef bağı; 963 geçti/14 koşullu atlama. | Canlı ekran OCR ve yeni cihaz kabulü ölçülmedi. |
| `189048c` / `64b9869`, İş PC Windows 10 22H2 + Chrome; `e0c8897` / `7205517`, ev ve iş PC | Sekiz dönüşüm, kaynak PDF sayfası, gerçek iki CSV’den rapor/yeniden açma, çakışma/geri alma. `e0c8897`: iki PC’de 200 sayfa OCR, son sayfada eşleşme ve ayrı Durdur. `7205517`: iki PC’de otomatik 17/17 normal menü; uzun OCR tekrarlanmadı. Önceki [#74 Windows CI](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/51266407282) 860 ana + 22 paket/menü, 1 beklenen atlama. | Bu geçmiş adayların sonuçları yeni SHA, Edge, standart/düşük kapasiteli cihaz veya genel dağıtım için PASS sayılmaz. |

## Açık, ertelenmiş ve kapsam dışı

| Yol haritası | Kayıt ve karar |
|---|---|
| **03.1 / 12.2 — Yazılı bağlam ve kaynak seçimi** | **Açık araştırma, çalışma duraklatıldı.** Ana dal ve mevcut Brain / Memory / Core / görev bazlı router olduğu gibi kalır. `a81fd72` ilk belirti; karşılaştırmalar `379623a` (talimat), `cf9f38b` (ayrık seçim), `9ce105a` + `dc88288` (rol mesajı) ve `bf9f0ae` + `2d6b492` (kaynak doğrulama). Dört yerel aday ve sonuç kayıtları korunur; hiçbiri birleştirilmez veya kabul sayılmaz. Gemini ana Brain; yerel model zorunlu değil, otomatik ücretli geçiş yok. |
| **03.1 / 12.2 — Devam sorusu yanlışlıkla hafıza araması oluyor (24 Aralık)** | **Açık. Aşama 15’e başlamadan önce tekrar incelenecek.** Son iki inceleme birleştirilmedi: (1) Sohbet alıntısını yerelde doğrulama (`e3ffe5b`, not `153fa4f`): canlı Gemini 0/3 alıntı verdi ve üç ilk karar biçim denetiminde reddedildi. (2) Kayıt bulunamadığında yalnız yazılı oturumda tek kaynak seçimi (`d34f14c`): bir ham karar biçim denetiminde reddedildi; kontrollü kayıt yok adımından sonra kullanıcı sohbeti seçse de Gemini doğru değeri kalıcı kayıt yanıtı diye işaretledi, Jarvis değeri yayımlamadı. Üçüncü yöntem denenmeyecek. Bağlantısız sohbet kopyasından unutulan bilginin modele dönebilmesi ayrı açık hata (`153fa4f`). |
| **13.5 / 21 — Ekran OCR** | Ana dala alınan adayda ters bağımlılık kalktı: mevcut sistem PowerShell çözümleyicisi Windows’tan OCR’a geçiyor; betik, pencere kimliği ve güvenlik kontrolleri aynı. Ev Windows’ta yapay pencerenin piksel metni `ocr` ile bulundu; yardımcı başladıktan sonra gerçek pencere değişimi ve iptal sonuç vermeden durdu, süreç iki durumda da kapandı. Python 3.14.11: 682 başarılı, 1 atlama. Jarvis ekranından elle ekran okuma denenmedi. Başka cihazda denenmedi. Belge OCR’dan ayrı. |
| **17–20 — D05-04 Core ve Scheduler** | `core_goals ↔ device_resources ↔ scheduler` grubu mevcut; ayrı yetki veya durum otoritesi yok. İlgili aşamada tek GoalState, gerçek kaynak rezervi, iptal ve eski sonuç reddi korunarak ele alınır. |
| **21.4–21.6 — Pencere ve ses** | Dar pencerede sağ düğmeler kesiliyor (21.5). Tk kapanış zamanlayıcısı uyarısı tabanda ve adayda görüldü; son genel koşuda görülmedi, düzeltilmiş sayılmadı (21.4/21.6). Masaüstü/ses prototipleri saklı; V3 kabulü değil. |
| **Kullanıcı kararıyla kapsam dışı** | Taranmış PDF’den OCR **özeti** ve kalıcı OCR arama kaydı geri getirilmeyecek. Eski belge OCR yolu kaldırıldı; Aşama 13 ekran OCR’ı ayrı ve korunuyor. Yeni motor, ikinci okuyucu, Sandbox geri dönüşü, ikinci görev/izin yolu veya yeni özellik bu kapanışın işi değil. |

**24 Aralık — Oturum girişinden masaüstü komutlarını ayırma (yerel inceleme, taban `546525a`):** Kayıt öncesi gözlem ve kayıt sonrası yürütme ayrı değişikliklerle mevcut çağrı sırasından taşındı. Core, Scheduler, metin/ses yolları, kullanıcı mesajları ve onay/iptal kararı değiştirilmedi. `__main__.py` 1263 → 1157, `text_session` 612 → 506 satır; masaüstü işleyicisi 133 satır. Yerel Windows Python 3.14.11: 682 başarılı, 1 atlama. Komut satırında saat/tarih; gerçek Jarvis ekranında kayıt penceresinden vazgeçme, sentetik dosyayı kaydetme ve içeriğini geri okuma, ekran hedefini onaydan önce iptal etme ve oturumu kapatma doğrulandı. Not Defteri deneme sekmesi açıldı ancak tam yol doğrulaması tamamlanmadığından Jarvis sonucu kabul etmedi ve işlemi tekrarlamadı; kabul sayılmaz. Çalışan mikrofon ve başka cihaz bu adımda denenmedi. Ana dal onayı bekleniyor; hedef/zamanlayıcı döngüsüne dokunulmadı.

Madde listesi yeni bir yol haritası veya başlama talimatı değildir. Sonraki geliştirme ayrı kullanıcı kararıyla başlar.

**12.2 unutma adayı (yerel inceleme):** Mevcut `--delete-knowledge` komutu kayıt sürümü ve açıkça seçilen sohbet kimliğiyle çalışır. Kaydın kaynağı yalnız kayıtlı sohbet/istek kimliğiyle eşleşirse kapsama girer; metin aranmaz. Sohbet kimliği ve mesaj sayısı gösterilir, ikinci satırda “evet” olmadan silme yapılmaz. Kapsam değişirse veya seçilmeyen bir sohbet cevabı, bağlı işlem geri bildirimi ya da korunacak yerel kayıt etkilenirse işlem durur ve değişiklik uygulanmaz. Görevler, belgeler, diğer kayıtlar ve sohbet kimlikleri korunur. Başka sohbetlerdeki bağımsız kopyalar kalabilir. Bu yalnız mevcut yerel komut akışıdır; yeni sohbet, ses veya model yolu yok. 497beeb ana dal için onaylandı. Windows Python 3.14.11: 691 başarılı, 1 beklenen platform atlaması. 9 yeni sentetik test; gerçek yerel CLI, kapsam önizlemesi/onay, vazgeçme/boş girdi, işlem içi kesinti (benzetim), yeniden açılış, eski bağlamın ve geç yanıtın reddi, görev/belge/diğer kayıtların korunması. Fiziksel cihaz verisi ve canlı model kullanılmadı.

**Mimari temizlik kapandı (24 Aralık, ana dal `6245295`).** Kalan bulgular aşağıdaki açık listede; hedef/zamanlayıcı çalışması başlatılmadı. Ev PC ve iş PC’de işlem yapılabildi; bu, güncel sürümün iki cihazda uçtan uca kabul edildiği anlamına gelmez. Ses ayrı çalışmada izlenir; tarihî ses kanıtları korunur. Yeni Aşama 15 başlamadı.

## 00-14 açık listesi

24 Aralık 2026. Durum tabanı: `6737d2f`. “Kullanıma engel” yalnız belirtilen iş için geçerli; tüm Jarvis için değil. Yeni iş başlatma talimatı değildir.

1. **Unutulan bilginin geri gelmesi — kullanıma engel (kişisel hafıza).** Kaydı silmek, bağlantısız sohbet kopyasını temizlemiyor. Sentetik bilgiyle model girdisinde yeniden görülmesi kanıtlandı; kullanıcıya yayımlandığı kanıtlanmadı. Kişisel veriyle deneme yapılmasın.
   - **Açık (12.2, `497beeb` sonrası):** Onaylı unutma yalnız komut satırından kullanılabilir; Jarvis ekranında yok. Kaynağa göre toplu silme (`--forget-knowledge-source`) aynı kapsam önizlemesi ve onay korumasını almadı. Silme, göreve bağlı korunması gereken kayıt varsa reddedilebilir. Başka sohbetlerdeki bağımsız kopyalar kalabilir.
2. **Sohbet devamının hafıza araması sanılması — engel değil.** İki son yöntem ana dala alınmadı. Şimdilik bağlamı soruda yeniden belirt. Aşama 15 öncesi yeniden değerlendirilecek.
3. **Not Defteri tam yol doğrulaması — kullanıma engel (doğrulanmış açma).** `546525a` ve `42e2089` dosyayı açtı fakat ilk denemede tam yolu doğrulamadı. Elle: geçici TXT kaydet, “Kaydedileni aç”tan sonra imleci sekmede beklet; gerekiyorsa “Açılanı doğrula”yı dene, yeni sekme açılmamalı.
4. **Jarvis ekranından OCR — engel değil.** Cihaz düzeyinde okuma, pencere değişimi ve iptal denendi; Jarvis düğmesinden tam okuma ve başka cihaz doğrulanmadı. Elle: “Ekranda metin bul”, ayrı denemelerde pencere değişimi ve iptal.
5. **İş PC / Windows 10 kabulü — kullanıma engel (iş PC’de doğrulanmış kullanım).** Güncel sürümde uçtan uca kabul yok. Elle: normal Jarvis ekranında saat/tarih, Hesap Makinesi → Not Defteri ve geçici dosyayla iptal.
6. **Farklı profillerden eşzamanlı masaüstü işi — engel değil (tek oturum).** Oturumlar arası ortak sıra doğrulanmadı; ikinci iş beklemek yerine reddedilebilir. Şimdilik tek oturum kullan.
7. **Dar pencere ve aralıklı kapanış uyarısı — engel değil.** Sağ düğmeler kesilebiliyor; kapanış uyarısı düzeltilmiş sayılmadı. Elle: dar ve normal pencerede düğmelere erişim ve normal kapanış.
8. **Zamanlı dış kaynak takibi — engel değil.** 14.5 takibi Aşama 17’ye ertelendi.
9. **Kalan mimari ve performans denetimleri — engel değil.** Hedef/zamanlayıcı döngüsü açık ve çalışması başlatılmadı. 56 maddelik kayıttaki kapasite, tarayıcı, araştırma ve kaynak kullanımı başlıkları güncel sürümde yeniden doğrulanmayı bekliyor; kesin hata ya da tamamlandı sayılmaz.

## Tarihî kayıt: kaldırılan belge pilotunda açık kalanlar

Aşağıdaki satırlar kaldırma öncesi pilotu anlatır. Aktif dosya, güncel kabul veya uygulama taahhüdü değildir. Yol haritasındaki bağımsız aşama kayıtları korunur.

| Yol haritası | Eski pilot kaydı |
|---|---|
| **15.1 / 15.2 — Belge kalitesi** | Serbest Türkçe soruda doğru İngilizce teknik maddenin ilk sıraya gelmesi, konu verilmeden güvenilir genel PDF özeti ve teknik çeviri kabul edilmedi. Kaynaklı/odaklı özet bunların yerine geçmez. Önceki OMÜ PDF karşı örneğinde okuyucu uyumsuzluğu yeniden doğrulanmadı. |
| **15.2 / 29.2–29.3 — Dağıtım ve cihaz kabulü** | Güncel adayın normal iş PC menüsü, canlı 200 sayfa OCR/Durdur, Edge, diğer ve düşük kapasiteli cihazlar, genel kurulum/güncelleme ve gerçek dağıtım açık. Opsiyonel Office WASM’ın tam kaynak eşlemesi ve üçüncü taraf bildirimleri doğrulanmadı; ikili dosyalar yeniden dağıtılmadı. Word WASM test derlemesi npm baytlarıyla aynı değil; kaynak/lisans izi saklı, test pini dağıtım onayı değil. |
| **15.2 / 29.6 — Geliştirici doğrulaması** | `scripts/document_preparation` altında dört fixture test dosyası bilinçli ayrı koşuluyor. 10 varlık-bağımlı senaryo bu tur ölçülmedi; ürün paketiyle karıştırılmasın. Her aşamada ihtiyaç görülen gerçek fixture’la tekrar kanıtlanır. |
| **15.4 / 29.6 — Aralıklı taşıma/geri alma** | Klasörleme sırasında bir PDF geri alma alt testi bir kez başarısız oldu; önceki sürüm ve aday üçer hedefli tekrarda, aday ayrıca tam pakette geçti. Sebep kanıtlanmadı; test/koruma gevşetilmedi. Yeniden görülürse tanı ve regresyon kaydı alınmalı. |
| **15.5 / 17.4 / 21.2 — Klasör olayı** | Pilot yerel gözlemi, zamanlı/otomatik klasör işi değildir. Otomatik takip tek Scheduler’da; Dosya Masası tek sohbet/çıktı yolunda ilgili aşamasını bekler. |

## Tarihî kanıt dizini

Aşağıdaki değişmez Git sürümünde önceki **tüm satırlar** korunur: cihaz/ölçüm sonuçları, SHA’lar, önce/sonra ekran kayıtları, olumsuz denemeler, araştırma kaynakları, kabul sınırları ve önceki aşama devirleri. Eski durum kartları burada güncel bir talimat olarak tekrar edilmez.

- [Tam önceki PROGRESS](https://github.com/hamdkose-ctrl/Jarvis-V3/blob/8845b8d30ab4be46ab89d36458a855a76e56a1bd/PROGRESS.md) · [Temizlik, yazılı oturum, pencere ve cihaz kanıtları](https://github.com/hamdkose-ctrl/Jarvis-V3/blob/8845b8d30ab4be46ab89d36458a855a76e56a1bd/PROGRESS.md#L13-L112)
- [Aşama 15 tüm geliştirme ve deney kayıtları](https://github.com/hamdkose-ctrl/Jarvis-V3/blob/8845b8d30ab4be46ab89d36458a855a76e56a1bd/PROGRESS.md#L113-L497) · [Ek okuyucu/OCR/çeviri deneyleri](https://github.com/hamdkose-ctrl/Jarvis-V3/blob/8845b8d30ab4be46ab89d36458a855a76e56a1bd/PROGRESS.md#L1196)
- [14 ve 13 kabul/denetim kayıtları](https://github.com/hamdkose-ctrl/Jarvis-V3/blob/8845b8d30ab4be46ab89d36458a855a76e56a1bd/PROGRESS.md#L499-L744) · [12 ve daha önceki aşamalar](https://github.com/hamdkose-ctrl/Jarvis-V3/blob/8845b8d30ab4be46ab89d36458a855a76e56a1bd/PROGRESS.md#L745-L1195)
- [Önceki README ve komut örnekleri](https://github.com/hamdkose-ctrl/Jarvis-V3/blob/8845b8d30ab4be46ab89d36458a855a76e56a1bd/README.md) · [Temizliğin tam commit karşılaştırması](https://github.com/hamdkose-ctrl/Jarvis-V3/compare/64b9869...8845b8d)

**Açık hata (Aşama 14, eski davranış):** Ev Windows PC’de, Python 3.14.11 ve aynı Not Defteri sürümünde, ayrı temiz Jarvis profilleri ve aynı içerikli geçici TXT ile `546525a` ve `42e2089` karşılaştırıldı. İki sürümde de dosya kaydedildi ve Not Defteri’nde doğru içerikle açıldı. İmleç sekme üzerinde bekletilmeden yapılan ilk denemede Jarvis tam yolu doğrulayamadı; “Sonuç kabul edilmedi: etki belirsiz. İşlem tekrarlanmadı.” dedi. Belirti oturum akışı ayrılmadan önce de var. Sekme üzerinde bekleyerek doğrulama ve sonradan “Açılanı doğrula” bu karşılaştırmada denenmedi.

## Ses: tarihsel kabul kaydi (takip ayri)

| Başlık | Tarihî not |
|---|---|
| **11 / 19.2 / 21.6 — D11-03** | Arka plan sonucunun sesli okunması açık; yazılı, tek teslim yolu korunuyor. Yerel “Dur”, yankı/dolgu karşıtları, kısa Türkçe komutlar, gerçek cihazda ilk hece ve gecikme kabulü 21.6; eski Ses Final RC deneyini kabul sayma. |
| **#03 / 21.6 — Fiziksel mikrofon kabulü açık** | `3710400`: Sesli ön plan pencere okumasının masaüstü sırasını beklemesi, mikrofon yerine sentetik son konuşma metniyle Windows'ta doğrulandı. **Fiziksel mikrofonla denenmedi; gerçek ses kabulü açık.** |
