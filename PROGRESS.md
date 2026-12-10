# JARVIS — Canlı ilerleme ve ajan devir kaydı

**Güncelleme:** 10 Aralık 2026 · 00.5 — son Watcher CI PASS; kontrollü kurulum reçetesi hazır; iş PC erişim engeli sürüyor.
**Depo:** `hamdkose-ctrl/Jarvis-V3` — gizli depo, ID 1490690572.
**Yetki:** AGENTS.md çalışma usulü; ARCHITECTURE.md mimari; ROADMAP.md tek kapsam ve sıra. Bu kayıt canlı durum, aktif iş, kanıt ve devir otoritesidir; runtime hafızası değildir.

## 1. İlk okunacak özet

| Alan | Gerçek durum |
|---|---|
| Aktif aşama | 00 — Kuruluş (AKTİF) |
| Aktif alt görev | 00.5 — Windows CI, iş PC Watcher ve bağımsız ajan devri (AKTİF) |
| Tamamlanan üretim aşaması | 0/31 |
| Tamamlanan alt görev | 4/154; 00.3–00.4 geliştirme kabulü dalda, üretim kabulü değil |
| 00.1 doğrulanmış SHA | `5e96aa5c6ab44f987714061275701c6e9636de05` |
| 00.2 kanıt | [PR #1](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/1); head `696c8f2478b480437d5915326bdde7b2182b611c`, merge/main `1fb7dfb6a3a328e8d79effdd16013873423501fb`; beş dosyanın merge sonrası exact içeriği doğrulandı. |
| Teknoloji | CPython 3.14 x64, SQLite (stdlib), uv, asyncio. Bağlayıcı karar ARCHITECTURE.md'de. |
| Cihaz rolleri | Ev PC geliştirme/model deneyleri. Sürekli açık iş PC gerçek Windows kabul ve dayanıklılık ortamı; envanter/erişim/Watcher henüz doğrulanmadı. |
| Kod/Windows/PC | Ev PC ac62a494 8 PASS + 1 skip, manuel giriş/Ctrl+C 130. Windows CI bd48018a 16 PASS + 1 skip, exit 0; yeni belge checkpoint'i exact CI ister. İş PC erişimi yok; gerçek Watcher ve devir ÖLÇÜLEMEDİ. |
| Kesin sonraki işlem | Yeni belge checkpoint'i exact CI kontrolü; iş PC erişimi açılınca README envanter, kontrollü kurulum ve gerçek kabul. Bağımsız devir §6. Aynı SHA geçmeden merge yok. |

00.1: [başlangıç commit'i](https://github.com/hamdkose-ctrl/Jarvis-V3/commit/5e96aa5c6ab44f987714061275701c6e9636de05), dört belge eklendi, README korundu; exact SHA geri okuması PASS.

00.2: resmi destek/lisans/paket karşılaştırması ve ev PC envanteri yapıldı. Kullanıcı iş PC çıktısı alınamadığında ev PC ile devam kararını onayladı (10 Aralık 2026). Bu kararla CPython 3.14 x64 + SQLite + uv teknoloji temeli seçildi. İş PC uyumluluğu veya gelecekteki cihaz/ürün kabulü onaylanmış değildir. Python patch sürümü, kesin bağımlılıklar ve paketleme adayı gerçek kurulumda doğrulanır. Mevcut 3.50.4 SQLite WAL-reset düzeltme listesinde yok; WAL açılmayacak, uygun düzeltilmiş sürüm ve ihtiyaç kanıtlanana kadar standart rollback journal. [SQLite resmi açıklaması](https://sqlite.org/wal.html#the_wal_reset_bug). Gerekçe: Python ekosistemi, Windows API ve model/ses erişimi; .NET/Node ana runtime seçilmedi, ihtiyaç çıkmadıkça ek runtime yok. 00.2-01–03 tarihsel ayrıntıları PR #1 commit'lerinde korunur.

## 2. Aktif uygulama kartı — 00.5

**Amaç:** Gerçek Windows kabulünü tekrarlanabilir, exact SHA ve güvenilir kanıtla kur; sürekli açık iş PC'si gerçek fiziksel kabul ortamı, GitHub Windows CI bağımsız ortam. Ayrı ajan kesintiden doğru devam edebilsin. **Önkoşul:** 00.4 ev PC geliştirme PASS, exact `ac62a49400ccc5d9350b0ec4b1bc39386f7d31cb`; 00.3 d020aa2c. **Sahip:** Geliştirme ajanı. **Kapsam:** aynı PR #2, ROADMAP 00.5; üretim davranışı ekleme yok. **Kapsam dışı:** V2 watcher/kod taşıma, 00.6 ölçüm aşamasını erken kapatma, yeni Brain/Core/işlev, ikinci üretim yolu.

1. Mevcut repo/PR/HEAD, manifest/kilit, gerçek Windows testleri ve giriş zincirini denetle. CI için güvenilir resmi GitHub Actions ve Python/uv sürümünü ihtiyaca göre seç; eylem sürümü, SHA, lisans/kurulum komutları resmi kaynakla doğrulanacak. İlk temiz Windows kurulumu için güncel desteklenen 3.14.x x64 ve gerçek SQLite sürümü ölçülsün. Kurulu ev PC sürümünü zorunlu kılma. Ücretli servis veya ürün başlatmasında otomatik indirme yok.
2. Tek ortak doğrulama komutu/koşucusu: temiz/izole `.venv`, locked sync, lock check, Windows ve yorumlayıcı kimliği, gerçek unittest, gerçek giriş/EOF/çıkış/koruma testleri; test sonucunda ölçülmemiş/atlanan senaryoyu ayırt et. Hedef Windows testlerinin atlanması PASS olamaz; non-Windows reddi testi Windows'ta beklenen skip. Varsayılan kullanıcı profiline dokunma. Exact SHA, test türü, süre, gerçek exit code, güvenli log/kanıt; sıfırdan yeni dosyalar, sır/ham içerik rapora girmez. CI ve PC aynı doğrulama kaynağını çağırır, birbirinin sonucunu kopyalamaz.
3. `.github/workflows/` altında Windows CI; PR head SHA'yı gerçekten checkout et (merge ref değil), read-only repo izinleri, test hatasını maskeleme yok, artifact/iş kaydı exact SHA ve gerçek durum. Gereksiz iş akışı, eski test kapısı, self-hosted CI gerekmez. GitHub Actions workflow dosyası yazma yetkisi yoksa gerçek engeli kaydet; izin atlatma yok.
4. İş PC Watcher: kullanıcı yetkisiyle ayrı yeni çalışma dizini ve test verisi; hedef repo ve PR #2/ref sabit değil güncel yetkili işten gelir, yalnız izin verilen depo/dalın exact SHA'sını doğrula. Önceden kabul edilmiş SHA'yı yeni head için tekrar kullanma. Kontrollü fetch/checkout, lock/tek watcher, zaman aşımı/çakışma yönetimi, log ve atomik JSON rapor. İptal/başarısız kurulum/hata/kesinti PASS olmaz; `status=passed` ve `validation.exit_code=0` yalnız gerçek aynı SHA sonucu. Otomatik PR merge veya repo yazma yok. Yeni watcher'ın kurulum ve kaldırma yolu kullanıcı kontrollü; iş PC erişimi/envanteri doğrulanmadan kurulu sayma. CI ve iş PC doğrulaması birbirinden bağımsız. V2 dosyaları ve var olan görev/kurulum korunur.
5. Ayrı ajan devir deneyi (AGENTS ve bu belgenin §6): gerçek ayrı oturum/ajan, önceki sohbet ve hafıza olmadan yalnız dört belge + git/kanıt; doğru kart, exact SHA, eksik/çelişkili kanıt, sonraki gerçek işlemi belirle ve uygula/engeli bildir. Aynı ajan simülasyonu kabul değil. Ayrı ajan erişimi yoksa ÖLÇÜLEMEDİ, kullanıcıya gerçek devir adımı ver.
6. Üretim head'i dondur; Windows CI PASS ve iş PC exact SHA passed/exit_code=0 kanıtı, bağımsız devir kabulü ve gerçek diff denetimi. PR'a kanıtı yaz (salt rapor için test edilmiş SHA'yı değiştirme). Sonraki 00.6 gerçek kaynak ölçümü; 00 tam kabul olmadan 01 yok. Kullanıcının PR yetkisi ve kabul koşulları korunur.

**Risk/engel:** İş PC sürekli açık ama erişim, gerçek envanter ve yeni watcher kurulumu ölçülmedi. Ev PC PASS iş PC yerine geçmez. Bağımsız ajan deneyi yapılmadı. Mevcut 3.50.4 SQLite WAL düzeltmesi yok, DB açılmıyor; güncel patch/SQLite ölçümü gerekir. **Kesin sonraki işlem:** 00.5 adım 4–5; README envanter adımı iş PC erişimi açılınca; ayrı gerçek ajan devri §6. Bu checkpoint tamamlanma iddiası değildir.

### 00.5-08 checkpoint — kontrollü kurulum hazırlığı ve devir engeli

- Exact `bd48018ab69e1c6c765c96e7c25fe687e3a5ce7c` [CI 48544718014](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48544718014), job 149145689041: SUCCESS, 16 PASS + 1 beklenen platform skip, 0 hata, validation.exit_code=0, 13.642 s. Negatif SHA ve kirli checkout reddi gerçek; artifact 16406045387 exact SHA. Python 3.14.11 x64, uv 0.13.13, SQLite 3.50.4. Bu belgeler yeni commit oluşturur; yeni head CI tekrar kontrol edilir.
- README: salt okunur envanter, kontrollü temiz clone/exact SHA, araç sürümü, dış Watcher kopya hash'i, atomik açık onay, manuel çalışma ve Task Scheduler (normal interactive hesap, varsayılan 5 dk, IgnoreNew, 25 dk üst süre), durdurma ve kaldırma. ScheduledTasks cmdlet'leri resmi Microsoft belgeleriyle doğrulandı. Fiziksel komutlar çalıştırılmadı; kurum politikası, Git erişimi, araç sürümleri, oturum koşulu, kurulum, restart ve gerçek PC kabulü ÖLÇÜLEMEDİ. V2'ye dokunma, parola/token saklama, yükseltilmiş yetki yok.
- Ayrı ajan başlatma aracı bu oturumda bulunmadı; aynı ajanın okuması deney sayılmaz. §6'da bağımsız yeni oturum için giriş talimatı hazırlandı. Gerçek devir ÖLÇÜLEMEDİ. İş PC erişimi yok; erişim açıldığında README ilk envanter adımı. 4/154, merge yok, 01'e geçme.

### 00.5-07 checkpoint — Watcher son denetimi / iş PC erişim engeli

- Kullanıcı 10 Aralık 2026'da iş PC'ye erişemediğini bildirdi; gerçek kurulum, zamanlanmış görev ve fiziksel kabul ÖLÇÜLEMEDİ. Ev PC bunun yerine kullanılmayacak. Aktif aşama 00.5, 4/154; 01'e veya üretim merge'ine geçme.
- Exact `f8d31c466a6341c5c9fa2ed933692c4a815792dc` [CI 48475081821](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48475081821) SUCCESS; gerçek 15 PASS + 1 platform skip, exit_code=0, 7.887 s, Python 3.14.11 x64, SQLite 3.50.4. Bu eski head kanıtı yeni head yerine geçmez.
- Çapraz denetimde önceki tamamlanmış raporun yalnız status/request ID ile tekrar kabul edildiği, dış rapor zarfının eksik test/runtime bilgisiyle kabul edilebildiği ve timeout testinde alt sürecin başladığının kanıtlanmadığı görüldü. Kök neden ilgili sahiplerde düzeltildi: bağımsız dış zarf kimlik ve sayaç/tür/runtime/aşama bütünlüğünü doğrular; semantic suite policy ortak koşucuda kalır. Önceki terminal kayıt yalnız aynı SHA/ref/request ID ve eksiksiz kanıtla kullanılabilir; mevcut remote SHA ve onay yeniden kontrol edilir, yeni test gibi sunulmaz. Bozuk kayıt gerçek yeniden çalıştırma gerektirir. Timeout testi alt sürecin gerçek başlangıç marker'ını ve ardından yaşamadığını doğrular. Yeni olumsuz regresyon zorunlu test kimliği olarak eklendi. Aynı kullanıcı hesabı kötü niyetli kod sandbox'ı değildir; yalnız güvenilir açık onaylı kod.
- Yeni CI ve gerçek PC testi henüz çalışmadı. Kesin sonraki işlem yeni CI sonucu, kontrollü kurulum/kaldırma hazırlığı ve bağımsız devir. İş PC erişimi açılmadan fiziksel kabul veya 00.5 kapanışı yok.

### 00.5-06 checkpoint — bağımsız PC Watcher adayı

- Önceki exact `446899fdc50805a6609c9e0758e3a198e2396474` [Windows CI run 48474304296](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48474304296): SUCCESS; gerçek negatif SHA/kirli checkout reddi, 12 PASS, 1 beklenen platform skip, exit_code=0, 12.497 s, CPython 3.14.11 x64 normal GIL, SQLite 3.50.4. Artifact 16368100333 exact SHA ile saklandı. Kaynak ve keşfedilen testler eşleşti. WAL kapalı. Yeni kodla SHA değişir; bu kanıt yeni HEAD yerine kullanılmaz.
- `scripts/pc_watcher.py` bağımsız kurulum adayı: checkout dışındaki kullanıcı yetkili klasör, tek Windows dosya kilidi, yerel açık onay request.json (branch + exact SHA + benzersiz request ID), sabit yeni depo HTTPS origin, remote HEAD ön/son kontrol, ayrı geçici clone, ortak validation komutu, gerçek child exit ve rapor zarfı doğrulaması, running/final atomik JSON. Onay değişirse/başarısızlık/timeout/yanlış SHA/temizlik hatası PASS yok. Aynı tamamlanmış onay tekrar çalıştırılmaz; yeni request ID yeni gerçek çalıştırma. Otomatik merge veya depo yazma yok. Windows Job Object kill-on-close; bootstrap ancak job'a atandıktan sonra child başlatır. Ayrı process kontrolü, yeni üretim Scheduler veya ikinci test yolu değil. Aynı Windows hesabıyla çalışan yetkili kod için güven sınırı: bu bir kötü niyetli kod sandbox'ı değildir; yalnız açıkça güvenilen SHA, düşük yetki, ayrı test hesabı/klasörü.
- `tests/test_pc_watcher.py` rapor yanlış SHA/exit/eksik aşama, request ve atomik kayıt, gerçek Windows alt süreç timeout testi; ortak koşucuda zorunlu. Yeni gerçek Windows CI bekleniyor. İş PC erişim/envanteri, kullanıcı kontrollü kurulum, Windows Task Scheduler periyodik tetikleme/kaldırma, gerçek bağımsız rapor, kesinti/yeniden başlatma, ayrı ajan devri henüz yok. Kurulum komutları ancak aday doğrulandıktan sonra verilecek. Geçici klasör/log yaşam döngüsü ve iş PC koşullarında gerçek test ayrıca denetlenecek.
- Kapsam dışı: V2 kodu/kurulumu, üretim özelliği, otomatik ücretli servis. 4/154; merge yok. Sonraki kesin adım yeni CI ve gerçek PC kurulum kartı.

### 00.5-05 checkpoint — negatif kontrol CI çıkış durumu

- Exact `b04ba4d60987e0232eb847cd02e46086b9aa251a`, [CI run 48473916237](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48473916237), job 148904701290: FAIL. Checkout/Python/uv kurulum SUCCESS. Negatif kontrol adımı exit 1; asıl kabul SKIPPED, artifact yok. Önceki executable dizi hatası görülmedi. Logda PowerShell exception/throw yok; son negatif native komutun beklenen 1 kodunun GitHub Actions PowerShell shell çıkışına taşınması kaynak kod ve logla uyumlu kök neden adayı. Her iki kontrolün gerçekten geçtiği logda ayrı gösterilmediği için önceki negatif sonucu PASS sayma.
- Düzeltme yalnız CI: her negatif kontrolün gerçek nonzero exit, JSON exit ve beklenen hata kodu eşleşmesinden sonra açık başarı işareti yazılır. İki kontrol ve marker temizliği başarılıysa explicit exit 0; exception veya beklenmeyen sonuç hâlâ fail. Normal ortak kabulün exit code, test, SHA ve artifact kapıları aynen korunur. Üretim ve test kodu değişmedi. Yeni CI'da iki işaret ve gerçek test raporu aranacak.
- İş PC Watcher ve devir henüz ÖLÇÜLEMEDİ; 4/154, merge yok.

### 00.5-04 checkpoint — ilk CI kök neden düzeltmesi

- Exact `91ff1c91115244951bce807e4943975bdcaca65d`, [CI run 48472429218](https://github.com/hamdkose-ctrl/Jarvis-V3/actions/runs/48472429218), job 148899719962: FAIL. Checkout, CPython 3.14.11 x64 ve uv 0.13.13 kurulum adımları SUCCESS. İlk negatif test adımı Python'ı başlatamadı; asıl test SKIPPED, artifact yok. Test sonucu veya SQLite sürümü ölçülmedi.
- Kök neden: PowerShell `(Get-Command python.exe -CommandType Application).Source` üç farklı executable yolunu (3.14.11, 3.12.10, WindowsApps) dizi olarak verdi. Call operator bu diziyi tek komut adı saydı. Job logu doğrudan bu hatayı gösterdi.
- Düzeltme: her iki CI adımı setup-python'ın sağladığı `pythonLocation` üzerinden tek kesin python.exe seçer; uv için PATH önceliğindeki ilk Application, dosya varlığı kontrolü ve ortak koşucunun sürüm kontrolü. Test/exit/SHA/skip kuralları değiştirilmedi. Üretim kodu aynı. Eski FAIL raporunu kullanma; yeni exact HEAD CI sonucunu incele.
- İş PC Watcher henüz kurulmadı; CI gerçek doğrulaması öncelikli. 4/154; merge yok.

### 00.5-03 checkpoint — Windows CI aday akışı ve fail-closed denetimi

- Ortak koşucu bozuk rapor türü/sayı/başarı alanlarını katı kontrol eder; dört politika testi zorunlu kimliktir. Eksik alan, string başarı, negatif hata, boolean test sayısı reddedilir. Toplam test sayısı sabitlenmedi. Kaynak statik denetimi yapıldı; gerçek test henüz çalıştırılmadı.
- `.github/workflows/windows-acceptance.yml`: aynı depo PR exact head, read-only contents, checkout credential saklamaz, Windows 2025, 12 dk üst süre. Action tanımları ve commitleri GitHub'dan okundu: [checkout](https://github.com/actions/checkout/commit/d23441a48e516b6c34aea4fa41551a30e30af803), [setup-python](https://github.com/actions/setup-python/commit/6d4fd22b20465ccc0f7354476588e8df7c9ca0e0), [setup-uv](https://github.com/astral-sh/setup-uv/commit/36300bab3f61b84e19f32b6bd26b7897f3c7e951), [upload-artifact](https://github.com/actions/upload-artifact/commit/cf430e030ddbb5b0abf93d22962f4752f3646cd9). Python 3.14.11/uv 0.13.13 sabit. Cache paylaşımı kapalı. Yanlış SHA ve kirli checkout gerçek negatif test; sonra ortak koşucu. Exit code, SHA, eksiksiz kapanış ve JSON artifact zorunlu; 14 gün saklama. Fork çalışmaz. Ürün başlatmasında indirme yok.
- CI/SQLite/negatif testler henüz ÖLÇÜLEMEDİ. Beklenen 12 PASS ve 1 platform skip; gerçek sayı rapordan. Workflow yazma yetkisi ve run kontrol edilecek; engel varsa izin atlatma yok.
- Sonraki kesin işlem: CI run ID/head/conclusion ve güvenli rapor. Ardından yetkili ayrı iş PC dış Watcher, süreç ağacı timeout/atomik rapor ve bağımsız devir. 4/154; merge yok.

### 00.5-02 checkpoint — ortak Windows doğrulama koşucusu adayı (10 Aralık 2026)

- Resmi [Python 3.14.11](https://www.python.org/downloads/release/python-31411/) (8 Aralık 2026 bakım sürümü) ve [uv komutları](https://docs.astral.sh/uv/reference/cli/) doğrulandı. Hedef kabul runtime'ı CPython 3.14.11 x64 normal GIL, uv 0.13.13; bu bir aday seçim, gerçek temiz Windows/SQLite/bağımlılık testi henüz yok. Ev PC 3.14.7 kurulum kanıtı korunur ama hedef kabul değildir. Manifest 3.14 ailesi, lock değişmedi.
- Tek geliştirme doğrulama kaynağı: `scripts/validate_windows.py`. Girdi olarak ayrı yetkili checkout kökü, exact SHA ve önceden sağlanmış sabit uv executable; dış koşucu bunu çağırır. Runtime ve SHA/temiz checkout ön/son kontrol, pinned uv, offline lock check, locked sync ve ayrı geçici venv/profil; doğrudan gerçek unittest subprocess, beklenen tek platform skip harici skip/boş/eksik suite/başarısız test reddi. Gerçek paket import kaynağı doğrulanır. Runtime/SQLite, test sayısı/IDs, exit code, aşamalar/süre makine okunur JSON; ham stdout/stderr, kişisel yol/özel girdi yok. Timeout/interrupt hata kodu. Dış Watcher kendi gözlenen child exit ve rapor doğrulamasına sahip olacak; bu script PC PASS yetkisi veya PR merge değildir.
- `tests/test_validation_policy.py` üç bağımsız fail-closed davranış testi: beklenmeyen skip, boş/eksik/çalıştırılmamış keşif, hata/expected failure. Mevcut sekiz zorunlu davranış kimliği korunur, toplam sayıyı sabitleme yok. Yeni zorunlu davranışlar ilgili kabul politikası ile gelişir.
- Komut (yetkili Windows checkout ve 3.14.11 + pinned uv executable sağlandıktan sonra): `python -I scripts/validate_windows.py --repo . --sha <exact-head-sha> --uv <absolute-uv-exe>`. `--offline` yalnız backend önbellekteyse; normal uygulama başlatması değil, açık test kurulumu. `--suite` iç child modu test edilen venv'de gerçek keşif; ayrı kabul otoritesi değil.
- Kaynak kodu statik incelendi; hedef Windows üzerinde çalıştırılmadı. Yeni kaynak testleri, yanlış SHA/kirli checkout, gerçek runtime/SQLite ve timeout/bozuk rapor olumsuz deneyi ÖLÇÜLEMEDİ. GitHub CI ve dış Watcher henüz yok. Dış koşucu, yetkili commit seçimi, işlem ağacı zaman aşımı/sonlandırma, gerçek bağımsız kanıt ve atomik rapor kalan kapsamdır. 4/154, üretim merge yok.
- Sonraki kesin işlem: kaynak doğrulaması ve gerçek negatif testler; resmi pinlenmiş GitHub Actions sürümleriyle exact SHA Windows CI, ardından ayrı yetkili iş PC Watcher.

### 00.5-01 checkpoint — kuruluş son denetimi (10 Aralık 2026)

Kullanıcının isteğiyle `f415c2a8225b12e7561202ef24833bfe97f65df5` PR #2 üzerinden dört belge, mevcut kaynak giriş/profil yolu, gerçek uygulama testleri, .gitignore, manifest ve lock; 31 aşama/154 eşsiz alt görev ve kritik bağımlılık sırası karşılaştırıldı.

- Mimari: tek uygulama başlangıcı, profil yolu sahibi, Windows OS kilidi ve tek tanılama yazarı mevcut. Şu an Brain/Core/Scheduler vb. henüz oluşturulmadığından bunların gelecekteki mimari uygunluğu veya kullanılabilirliği test edilmiş sayılamaz. Runtime bağımlılığı 0; manifest CPython >=3.14,<3.15 ve uv 0.13.13, gerçek lock tek editable paket. Kodda V2 aktarımı veya ikinci çağrı yolu görülmedi; mevcut kaynak dosyaları küçük ve doğrudan. Kaynak testleri tekrar çalıştırılmadı; ev PC ac62a494 kanıtı tarihsel geliştirme kabulüdür.
- Belge tutarlılığı: ARCHITECTURE başlığı üretim kodu yok diyordu; mevcut aday uygulamayla çelişen durum metni kaldırıldı. ROADMAP özetindeki eski durum ve 00 kabulünde paketleyicinin kesinleşmesi belirsizliği düzeltildi; 29 kapsamı korunur. 00.3'te 3.14.7 ile kurulum ölçüldü fakat nihai bakım patch'i seçilmedi; 00.5 temiz Windows kabulü öncesinde resmi destek/güvenlik, gerçek bağımlılık ve SQLite doğrulamasıyla kapatılması gereken açık. Sistemde yüklü olanı seçme yok.
- Kabul güvenilirliği: exact HEAD tek başına yeterli değil; kirli checkout, boş test, beklenmeyen skip, yanlış/eskimiş SHA, timeout, kesinti, bozuk/yarım rapor ve test edilen kodun kendi kendine PC PASS yazması engellenmeli. AGENTS bağlayıcı kriterleri ve 00.5 kartı bu nedenle netleştirildi. CI ve iş PC aynı ortak test kaynağını ayrı çalıştırır. İş PC dış koşucusu test checkout'undan ayrı kontrollü kurulumda, yetkili repo/ref/commit ile ve en düşük gerekli Windows yetkisiyle çalışır. CI sonucu fiziksel PC raporunun yerine geçmez. Rapora yalnız güvenli özet/exit code/kimlik; ham kullanıcı içeriği ve sır yok. Watcher ve test politikası değiştirilirse gerçek dış koşucu kurulumu yeniden doğrulanır.
- Kaynak/yaşam döngüsü: mevcut JSONL olay kaydı append-only; uzun süreli kullanımda sınırsız büyüme riski var. 00.5 test rapor/log yaşam döngüsü ve 00.6 boşta kaynak ölçümü, 29 gerçek dayanıklılık kapsamı korunur. Olay kaydı rotasyonu/retention mevcut tek tanılama sahibinde gerçek ihtiyaca göre ele alınacak; kullanıcı verisi ve kalıcı effect makbuzu ile karıştırılmayacak. Gereksiz yeni motor açma. Ürün işlevleri henüz yok, standart PC performansı ölçülmedi.
- Açık: Windows CI yok, yeni iş PC Watcher yok, iş PC erişim/envanteri ölçülmedi, ayrı ajan devri yapılmadı. 00.5 uygulaması ve olumsuz kabul senaryoları bekliyor. 4/154; bu denetim alt görev veya üretim PASS'i artırmaz. Değişiklik yalnız bağlayıcı dört belgede; aynı PR. Sonraki kesin adım ortak doğrulama koşucusu, ardından CI ve Watcher; test edilen HEAD dondurulacak.

### 00.4 kapanış — ev PC geliştirme kabulü

- Kullanıcı gerçek Windows checkout `ac62a49400ccc5d9350b0ec4b1bc39386f7d31cb` (fast-forward ve `git rev-parse HEAD`). `& .\.venv\Scripts\python.exe -m unittest discover -s tests -v`: Ran 9 tests in 0.525s; OK (skipped=1). 8 PASS: 5 Windows uygulama davranışı, 3 profil testi; 1 non-Windows reddi testi beklenen platform skip. Gerçek ikinci süreç reddi/öldürme sonrası sahiplik geri kazanımı, log hatası ve geçersiz profil, EOF, içeriksiz Request ID doğrulandı.
- Manuel `python -m jarvis` çalıştı; gerçek yazılı giriş alındı ve işlenmediği dürüstçe bildirildi. Kullanıcı Ctrl+C sonrası PowerShell'de `$LASTEXITCODE` = 130 paylaştı. Ham girdi/kimlik/kişisel cihaz yolu rapora alınmadı. 00.4 geliştirme kabulü PASS; gerçek asistan anlama/yürütme henüz yok. Aynı SHA için iş PC/CI üretim kabulü değildir.
- Bu checkpoint'te yalnız belgeler değişiyor; sonraki head yeni kabul kanıtı gerektirir. Önceki 00.4 aday checkpoint tarihsel.

### 00.4-01 checkpoint — ilk uygulama adayı

- `src/jarvis/__main__.py` tek uygulama girişi: Windows kontrolü, mevcut development_profile, gerçek OS byte-range kilidi (msvcrt.LK_NBLCK; [resmi 3.14 dokümanı](https://docs.python.org/3.14/library/msvcrt.html#msvcrt.locking)). Kilit dosyası kalır, tutulan kilit sahipliktir; ikinci süreç 2, başlangıç/girdi/IO hatası 1, normal EOF 0, Ctrl+C 130. Süreç ölünce handle kapanır. Kilit ilk geliştirme profili için, farklı profil yolları ayrı.
- Girdi gerçek stdin'den, boş satır atlanır; her girdi benzersiz Request ID ve not_processed durumu. Ham metin ne çıktı ne log; kullanıcıya anlama/yürütmenin bağlı olmadığı bildirilir. Oturum kimliği, UTC zaman, bileşen, olay, durum, süre ve sabit hata kodu UTF-8 JSONL; flush, tek süreç sahibi. SQLite/Brain/Core/Scheduler/LLM/araç/ek bağımlılık yok. Profil açılışı ve log başlangıcı başarısızsa stderr; erişilemeyen loga olay yazılmış gibi davranılmaz. Ctrl+C testi manuel olarak ayrıca yapılacak.
- `tests/test_application.py`: gerçek subprocess normal EOF, iki doğal girdi/kimlik/gizlilik, ikinci süreç reddi + zorla sonlandırma sonrası yeniden açılma, geçersiz profil, log dizini hatası; Windows'ta 5 test. Ayrı non-Windows reddi kontrolü yalnız diğer platformda. Eski profil testleri korunur. Testler geçici LocalAppData, gerçek kullanıcı profiline dokunmaz.
- Bu checkpoint'te kaynak kod ve çağrı zinciri statik incelemesi yapıldı; yürütme, Windows kilidi, testlerin sonucu ve Ctrl+C henüz ÖLÇÜLEMEDİ. Yerel sahte Windows/mocking veya uydurulmuş PASS yok. Ev PC'de exact yeni head ile `git pull --ff-only`, kilitli sync, `& .\.venv\Scripts\python.exe -m unittest discover -s tests -v`; Windows'ta önceki 3 + 5 yeni test başarılı, non-Windows 1 atlanmış olmalı. Ardından `& .\.venv\Scripts\python.exe -m jarvis`, bir serbest metin yaz, Enter; dürüst not_processed cevabı gör, Ctrl+C ile kapanışı ve `$LASTEXITCODE` 130'u paylaş. Özel metin göndermeye gerek yok. Git SHA, test sonuçları ve çıkış kodunu paylaş. 00.4 kabulü yok, üretim merge yok.

### 00.3 kapanış — geliştirme kabulü

- Exact Windows checkout: `d020aa2c7c60ab412002efaea2cbcb537ffeb9cb`. Kullanıcının ev PC PowerShell çıktısı: fast-forward başarılı, uv 0.13.13 `sync --locked --no-python-downloads` CPython 3.14.7 ile .venv oluşturdu, tek editable jarvis-v3 0.1.0 kuruldu. `import sys,sqlite3,jarvis` başarılı, 64 bit AMD64, SQLite 3.50.4. `python -m unittest discover -s tests -v`: 3/3 OK, 0.005 s (profil/test ayrımı ve yan etki yok, eksik LocalAppData, göreli kök reddi).
- Gerçek lock üretimi ve kontrolü önceki checkpoint'te, Git içeriği exact geri okundu. 00.3 gereklilikleri (kaynak yapısı, manifest/lock, profil yolu, izole Windows geliştirme ortamı) PASS. Global araç veya sistem Python değişmediğine ilişkin ek ölçüm yok; komut yalnız izole sync kullandı. 3.14.7 güncel nihai sürüm kararı değildir; WAL düzeltmesi ve bakım patch'i takip edilecek. Henüz DB/secret store veya uygulama girişi yok, bunlar ilgili aşamalarda. Üretim kabulü değil, PR #2 açık. İş PC testi ve Windows CI bu SHA'da yapılmadı.
- Aşağıdaki 00.3 checkpoint'leri tarihsel; güncel devam noktası 00.4 kartıdır.

### 00.3 checkpoint — manifest ve profil yolu

- Kapsam: `pyproject.toml`, `.python-version`, `.gitignore`, `src/jarvis/__init__.py`, `src/jarvis/paths.py`, `tests/test_paths.py`, README ve bu kayıt. Runtime bağımlılığı 0; tek paket. Henüz `__main__.py`, Brain/Core/Scheduler, model, UI, DB şeması veya sahte araç yok.
- Uygulama kararı: standart uv_build backend, uv/uv_build 0.13.13 sabit; [uv resmi backend](https://docs.astral.sh/uv/concepts/build-backend/), [uv 0.13.13](https://pypi.org/project/uv/0.13.13/), [uv-build 0.13.13](https://pypi.org/project/uv-build/0.13.13/). Python 3.14.11 güncel bakım adayı ([Python resmi sürümler](https://www.python.org/doc/versions/)); kesin patch ve SQLite sürümü gerçek Windows kurulumuyla doğrulanacak. Kurulu Python 3.14.7 mevcut; sistem Python'ları değiştirilmedi. Otomatik Python indirme yasak.
- Tek profil yolu sahibi `jarvis.paths`: LocalAppData/Jarvis-V3/development/profiles/default, mutlak kök, config.toml/data/logs türetilir. Yol çözümleme yan etkisiz; eksik veya göreli LocalAppData açık hata. Test kökü geçici ve ayrı; sır saklama bu aşamada uygulanmadı. Dinamik kullanıcı profili ihtiyacında aynı sahibi genişlet.
- Yerel kaynak testi (Linux CPython 3.13.5; Windows veya hedef runtime kabulü DEĞİL): `PYTHONPATH=src python -m unittest discover -s tests -v` — 3 davranış testi OK (yol/yan etki, eksik env, göreli kök). Test edilen `paths.py` SHA256 09ced12e315b13d5eb278521e64d1818afb88cc7d0d13f0f14260b5d20de9ab8; test dosyası SHA256 853d62163d834dea6000acfb68def1d01183e608e8ac1284edcaa19e5f8060f0. Kaynak testi kurulum kabulü veya hedef interpreter testi değildir.
- Gerçek uv denemesi: mevcut araç uv 0.10.0, Linux CPython 3.13.5; ilk manifest taslağında `uv lock --offline --no-python-downloads` exit 2, “No interpreter found for Python 3.14”. Nihai manifest 0.13.13 gerektirir. `uv.lock` yok; elle üretilmedi. Bu ortamdan Windows erişimi yok. 00.3 kilit/kurulum ENGELLİ, üretim merge yok.
- Kullanıcıdan gereken ilk salt okunur kontrol: ev PC PowerShell'de `git --version` ve `uv --version`. Eksik/uyumsuz araç için resmi kaynaktan açık kurulum (kullanıcı kontrolünde). Ardından yeni veya mevcut temiz Jarvis-V3 checkout'unu ve doğru dal/HEAD'i doğrula; eski Jarvis-v2'ye dokunma. Gerçek `uv lock --offline --no-python-downloads` üret, `uv lock --check --offline --no-python-downloads` doğrula, gerçek lock içeriğini ajan/PR'a ilet; kilitli `uv sync --locked --offline --no-python-downloads`, doğrudan .venv Python kimliği/SQLite ve `-m unittest discover -s tests -v`. README komutları. İş PC henüz ölçülmedi.
- Çalışma dalı `build/00-kurulus`; PR #1 kapanmış, yeni tek kuruluş PR'ı 00.3–00.5 sırayla ilerleyecek. Bu checkpoint yalnız dalda; main üretim kabulü değil. 00.4/00.5 başlamadı.

### 00.3-02 checkpoint — ev PC araç envanteri (10 Aralık 2026)

- Kullanıcının gerçek PowerShell çıktısı: Git `2.55.0.windows.5`; uv `0.13.0 (4ecd0eff2 2026-10-09 x86_64-pc-windows-msvc)`. Git ve uv mevcut; manifestin gerektirdiği 0.13.13 farklı. Hedef Python 3.14.7 x64 önceden ölçüldü.
- uv 0.13.13 resmi paket kaynağı: https://pypi.org/project/uv/0.13.13/; izole sürüm çalıştırma: https://docs.astral.sh/uv/guides/tools/. Sistem/global uv veya Python değiştirilmeden, kullanıcı kontrollü olarak `uv tool run --python 3.14 --no-python-downloads --from "uv==0.13.13" uv --version` çalıştırılacak. İlk çağrı resmi paketi araç önbelleğine indirebilir. Bu kontrol 00.3-04 kaydında tamamlandı; lock hâlâ bekliyor.
- Sonraki işlem: doğru repo/dal için temiz yeni checkout (mevcut dizin varsa üzerine yazma); `uv tool run --python 3.14 --no-python-downloads --from "uv==0.13.13" uv lock --offline --no-python-downloads` ve aynı araçla `uv lock --check` (offline/no-python-downloads) çalıştır, gerçek uv.lock içeriğini paylaş. Sonrasında aynı araçla kilitli sync ve .venv testleri. Gereksiz global kurulum/güncelleme yok. Bu aşamada uygulama çalıştırma veya üretim merge yok.

### 00.3-03 checkpoint — bağlayıcı kullanıcı kararı (10 Aralık 2026)

- Kullanıcı: evde yüklü olanı değil gerekeni baz al; normal PC'lerde de rahat kullanım. Ev PC güçlü geliştirme/deney ortamı, iş PC sürekli açık gerçek test ortamıdır.
- Karar ARCHITECTURE.md, AGENTS.md, ROADMAP.md 00.5/00.6/29.3 ve bu kayda işlendi. Kurulu araçlar sadece envanterdir; gerekli teknoloji/sürüm doğruluk, bakım, lisans, platform ve gerçek iş yüküne göre seçilir. Normal PC temel işlevleri, GPU zorunluluğu olmaması, dinamik kapasite ve ses önceliği korunur. Sabit RAM sınırı yok; yüksek donanım gerektiren özel işin koşulları açıkça belirtilir.
- Ev PC'de gerçek uv.lock/izole geliştirme kurulumu doğrulaması 00.3 kapsamındadır. İş PC üzerinde 00.5'te gerçek envanter ve erişimi doğrula, kullanıcının yetkili kurulumuyla yeni watcher'ı kur, aynı PR HEAD Windows CI + iş PC passed ve validation.exit_code=0 kabulünü sağla. İş PC'nin sürekli açık olması erişim/kurulum/PASS anlamına gelmez; şu an ÖLÇÜLEMEDİ. Ev PC testi veya eski V2 watcher kanıtını yeniden kullanma. İş PC envanteri alındığında gerçek kapasiteye göre standart PC ölçümlerini yürüt; gerekirse ayrıca düşük kapasiteli cihaz/CPU-only doğrulama.
- Bu karar nedeniyle teknoloji seçimini baştan gereksiz değiştirme; mevcut seçimi kanıtla yeniden değerlendir, gerekiyorsa gerekçeli değiştir. uv 0.13.13 sabit araç adımı 00.3-04 kaydında tamamlandı; gerçek lock hâlâ bekliyor. 00.4'e geçilmedi, üretim merge yok.

### 00.3-04 checkpoint — izole uv doğrulaması (10 Aralık 2026)

- Kullanıcının PowerShell çıktısı: `uv tool run --python 3.14 --no-python-downloads --from "uv==0.13.13" uv --version` → Installed 1 package in 21ms; `uv 0.13.13 (f213d1e48 2026-12-04 x86_64-pc-windows-msvc)`. Araç sürümü PASS (kullanıcı çıktısı). Global uv 0.13.0 envanteri farklı; bu işlem onu yükseltme gerektirmedi.
- Sıradaki işlem ev PC'de ayrı yeni dizine yalnız `build/00-kurulus` dalını Git ile klonlamak, HEAD'i doğrulamak, izole uv 0.13.13 ile `lock --offline --no-python-downloads` ve `lock --check --offline --no-python-downloads` çalıştırmak, gerçek `uv.lock` içeriğini paylaşmak. Mevcut dizinin üstüne yazma, V2'ye dokunma, push isteme. Lock üretimi için mevcut CPython 3.14.7 kullanılabilir; bu, nihai patch seçimi veya üretim uyumluluğu kabulü değildir.
- Lock Git'e eklendikten sonra aynı sabit araçla kilitli sync ve gerçek import/yol testleri; uv_build ilk indirmede önbellekte yoksa offline sync başarısız olabilir. Sırf offline geçti demek için sahte backend/kilit ekleme; gerekli resmi sabit paket indirmesini kullanıcı kontrolünde yap. İş PC Watcher ve 00.5 kabulü ayrı. 00.3 henüz tamamlanmadı.

### 00.3-05 checkpoint — gerçek bağımlılık kilidi (10 Aralık 2026)

- Kullanıcının ev PC PowerShell çıktısı: yeni Jarvis-V3 checkout'u başarıyla klonlandı; `git rev-parse HEAD` = `7f96b68fbf79f783509f1802fc47f2a31a1752a3`. `uv tool run --python 3.14 --no-python-downloads --from "uv==0.13.13" uv lock --offline --no-python-downloads` CPython 3.14.7 ile 1 paket çözdü (4 ms); `lock --check --offline --no-python-downloads` 1 paket çözdü (0.96 ms). Kullanıcının paylaştığı gerçek kilit içeriği `uv.lock` olarak bu checkpoint'e eklendi; elle tasarlanan kilit değildir. Satır sonları LF olarak kaydedilir.
- Kilit v1/revision 5, Python ==3.14.*, editable jarvis-v3 0.1.0; mevcut runtime bağımlılığı yok. PEP 517 build backend `uv_build==0.13.13` manifestte ayrıca sabit. Lock üretimi backend kurulumunu veya gerçek uygulama importunu kanıtlamaz.
- Sonraki işlem: ev PC'de yerel untracked `uv.lock` içeriğini Git'teki yeni blob ile karşılaştır; yalnız bu üretilen kopya eşdeğerse güvenli biçimde yedeğe taşı ve `git pull --ff-only` ile doğru PR dalını güncelle. Kullanıcı/başka ajan değişikliğini silme, push/reset/force yok. Sabit izole uv 0.13.13 ile lock check ve `sync --locked --offline --no-python-downloads`; backend önbellekte yoksa hatayı kaydet, yalnız gereken sabit resmi backend için açık çevrimiçi kurulum yap. .venv Python sürümü, bit, SQLite, jarvis importu ve unittest testlerini çalıştır. README doğrulama sırası. Bu test ev PC geliştirme kanıtıdır, iş PC Watcher kabulü değildir.
- 00.3-01–04'teki lock bekliyor/engel ifadeleri tarihsel checkpoint'tir; bu kayıt lock engelini kapatır. 00.4 henüz başlamadı, 00.3 kabulü/üretim merge yok.

### 00.2 kaynak ve cihaz kanıtı (tarihsel)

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
| 10 Aralık / 00.2-04 | İş PC bilgisi alınamadı; kullanıcı ev PC ile devam etmeyi onayladı. CPython 3.14 x64 + SQLite + uv kararı ARCHITECTURE'a işlendi, ROADMAP ve PROGRESS aynı sıraya bağlandı. | PR #1 belge kabulü; iş PC ÖLÇÜLEMEDİ. 00.3 sırada. |

## 4. Kanıt ve engeller

| Kontrol | Durum | Kanıt / neden |
|---|---|---|
| 00.1 depo kaydı | PASS | 5e96aa5c6ab44f987714061275701c6e9636de05; dört dosya geri okundu |
| 00.2 teknoloji seçimi | Belge kabulü | PR #1; kullanıcı devam onayı, ev PC envanteri, resmi kaynaklar; merge ve exact geri okuma ile kapanır |
| Ev PC Python/SQLite/VRAM | PASS (envanter) | 3.14.7 x64, SQLite 3.50.4, 12227 MiB |
| SQLite WAL düzeltmesi | FAIL (mevcut sürüm) | WAL kapalı; ihtiyaç ve düzeltilmiş sürüm doğrulanmalı |
| İş PC | ÖLÇÜLEMEDİ | Kullanıcı sürekli açık gerçek test ortamı olarak belirledi; erişim/envanter/Watcher doğrulanmadı. 00.5 kabulü burada. |
| 00.3 manifest/profil yolu | Hazır (dal) | Kaynak düzeni ve 3 kaynak testi; hedef Windows testi değil |
| 00.3 sabit uv aracı | PASS (envanter) | Ev PC uv 0.13.13 izole çalıştırıldı |
| 00.3 gerçek uv.lock | PASS (üretim ve kontrol; kullanıcı çıktısı) | 7f96b68f üzerinde uv 0.13.13, CPython 3.14.7; gerçek içerik bu committe |
| 00.3 kilitli Windows kurulum/profil testi | PASS (ev PC geliştirme) | d020aa2c; sync, import, 3/3 OK, 0.005s |
| 00.4 ilk çalışan uygulama | PASS (ev PC geliştirme) | ac62a494; 8 PASS, 1 platform skip, 0.525 s; manuel giriş ve Ctrl+C 130 |
| 00.5 ortak kabul/CI/Watcher | AKTİF | Koşucu/CI/Watcher kodu, son CI ve kurulum reçetesi hazır; gerçek PC/devir bekliyor |
| Windows CI | PASS (tarihsel exact head) | bd48018a; run 48544718014, 16 PASS + 1 skip, exit 0; yeni head tekrar CI ister |
| İş PC kabulü | ÖLÇÜLEMEDİ | Erişim yok; README reçetesi uygulanmadı |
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

**Bağımsız oturum giriş talimatı:** `hamdkose-ctrl/Jarvis-V3` deposunda AGENTS.md kurallarına göre devam et. Önce salt okunur git/PR/kanıt denetimi yap; yalnız dört bağlayıcı belge ve gerçek repo/kanıtla aktif kartı seç. Uygun sonraki gerçek işi kapsam içinde yap veya engeli raporla. Önceki sohbet/özet/kişisel hafıza kullanılmamalı; ilk ajanın eşzamanlı yazması durmalıdır. Devir raporunda repo/HEAD/PR, aktif kart, önceki kanıt SHA'sı ve uyuşmazlık, somut işlem, ölçülmemiş kontroller, kesin devam noktası yer alır. İş PC erişimi yoksa gerçek blokajı kaydet. Bu giriş talimatı deney sonucu değildir.
