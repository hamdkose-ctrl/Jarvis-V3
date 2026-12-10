# JARVIS — Canlı ilerleme ve ajan devir kaydı

**Güncelleme:** 10 Aralık 2026 · 00.4 ilk çalışan uygulama aday kodu hazır; gerçek Windows testi bekliyor.
**Depo:** `hamdkose-ctrl/Jarvis-V3` — gizli depo, ID 1490690572.
**Yetki:** AGENTS.md çalışma usulü; ARCHITECTURE.md mimari; ROADMAP.md tek kapsam ve sıra. Bu kayıt canlı durum, aktif iş, kanıt ve devir otoritesidir; runtime hafızası değildir.

## 1. İlk okunacak özet

| Alan | Gerçek durum |
|---|---|
| Aktif aşama | 00 — Kuruluş (AKTİF) |
| Aktif alt görev | 00.4 — ilk çalışan uygulama (AKTİF; kod ve davranış testleri hazır, gerçek Windows ölçümü bekliyor) |
| Tamamlanan üretim aşaması | 0/31 |
| Tamamlanan alt görev | 3/154; 00.3 geliştirme kabulü dalda, üretim kabulü değil |
| 00.1 doğrulanmış SHA | `5e96aa5c6ab44f987714061275701c6e9636de05` |
| 00.2 kanıt | [PR #1](https://github.com/hamdkose-ctrl/Jarvis-V3/pull/1); head `696c8f2478b480437d5915326bdde7b2182b611c`, merge/main `1fb7dfb6a3a328e8d79effdd16013873423501fb`; beş dosyanın merge sonrası exact içeriği doğrulandı. |
| Teknoloji | CPython 3.14 x64, SQLite (stdlib), uv, asyncio. Bağlayıcı karar ARCHITECTURE.md'de. |
| Cihaz rolleri | Ev PC geliştirme/model deneyleri. Sürekli açık iş PC gerçek Windows kabul ve dayanıklılık ortamı; envanter/erişim/Watcher henüz doğrulanmadı. |
| Kod/Windows/PC | Ev PC exact d020aa2c üzerinde locked sync, jarvis import ve 3 profil testi başarılı. 00.4 aday kodu ve davranış testleri dalda; Windows çalıştırması henüz ölçülmedi. Windows CI, iş PC Watcher ve bağımsız devir testi yok. |
| Kesin sonraki işlem | 00.4 aday HEAD'i doğrula, ev PC'de git pull --ff-only, locked sync (manifest değişmedi), gerçek unittest ve python -m jarvis yazılı giriş/çıkış testi. 00.4 doğrulamasından önce 00.5'e geçme. |

00.1: [başlangıç commit'i](https://github.com/hamdkose-ctrl/Jarvis-V3/commit/5e96aa5c6ab44f987714061275701c6e9636de05), dört belge eklendi, README korundu; exact SHA geri okuması PASS.

00.2: resmi destek/lisans/paket karşılaştırması ve ev PC envanteri yapıldı. Kullanıcı iş PC çıktısı alınamadığında ev PC ile devam kararını onayladı (10 Aralık 2026). Bu kararla CPython 3.14 x64 + SQLite + uv teknoloji temeli seçildi. İş PC uyumluluğu veya gelecekteki cihaz/ürün kabulü onaylanmış değildir. Python patch sürümü, kesin bağımlılıklar ve paketleme adayı gerçek kurulumda doğrulanır. Mevcut 3.50.4 SQLite WAL-reset düzeltme listesinde yok; WAL açılmayacak, uygun düzeltilmiş sürüm ve ihtiyaç kanıtlanana kadar standart rollback journal. [SQLite resmi açıklaması](https://sqlite.org/wal.html#the_wal_reset_bug). Gerekçe: Python ekosistemi, Windows API ve model/ses erişimi; .NET/Node ana runtime seçilmedi, ihtiyaç çıkmadıkça ek runtime yok. 00.2-01–03 tarihsel ayrıntıları PR #1 commit'lerinde korunur.

## 2. Aktif uygulama kartı — 00.4

**Amaç:** Tek çalıştırılabilir minimal Windows uygulaması, gerçek yazılı giriş, dürüst hazır/durum bildirimi, doğru hata ve çıkış kodu, tek süreç sahipliği ve ilk Request korelasyonu. **Önkoşul:** 00.3 geliştirme kabulü, exact `d020aa2c7c60ab412002efaea2cbcb537ffeb9cb` ev PC çıktısı; 00.1/00.2 main'de. **Sahip:** Geliştirme ajanı. **Kapsam:** ROADMAP 00.4; aynı kuruluş PR #2. **Kapsam dışı:** Brain/Core/Scheduler/LLM, gerçek asistan yetenekleri, model/arayüz/ses, üretim dağıtımı, iş PC Watcher (00.5). Sahte niyet veya başarı yok.

1. Tek giriş `src/jarvis/__main__.py`: `python -m jarvis`, mevcut profil yol sahibini kullan, standart kütüphane dışında runtime bağımlılığı ekleme. Gerçek Windows çalıştırma; kullanıcı girdisi gelirse işlenmediğini açık söyle. İlk yazılı girdi için benzersiz Request ID; kullanıcı metni loga yazılmaz. EOF ve Ctrl+C ile güvenli kapanış; uygun çıkış kodu.
2. Profil başına tek uygulama sahipliği, Windows'ta işletim sistemi tarafından süreç ölümüyle bırakılan kilit. Çakışan ikinci süreç açık hata/çıkış; geçici dosya varlığı tek başına sahiplik sayılmaz. Profil/test izolasyonu korunur. Windows dışı gerçek çalışma desteklenmiyorsa dürüst hata; testler için sahte üretim davranışı yok.
3. Yapılandırılmış tanılama: mevcut profil log dizininde olay adı, zaman, Request korelasyonu (varsa), durum, süre, hata sınıfı/kodu; ham kullanıcı metni, ortam değişkenleri, sır ve dosya içeriği yok. Başlatma hatası stderr ve sıfır olmayan çıkış; log yazma hatasını başarı gibi gizleme. Gereksiz teşhis motoru/otorite yok.
4. Doğrudan davranış testleri: normal başlangıç/durum/EOF, yazılı girdi ve log korelasyonu, sır/içerik sızıntısı yok, ikinci süreç reddi ve ilk süreç kapanınca yeniden başlama, hatalı profil, çıkış kodu; Windows'a özgü testler Windows üzerinde. Kaynak testi ve gerçek Windows testi ayrı raporlanır.
5. Ev PC'de aynı 00.4 head ile locked ortam, unittest ve doğrudan giriş/çıkış doğrulaması. Kullanıcıya tek çalıştırma komutu. 00.4 PASS olmadan 00.5 başlama. İlk üretim merge'i ancak aynı HEAD Windows CI + iş PC Watcher passed, validation.exit_code=0 ile; bağımsız ajan devri ve 00.6 ölçümü tamamlanmadan 01'e geçilmez.

**Risk:** SQLite 3.50.4 WAL düzeltmesi yok; DB henüz açılmıyor, WAL kapalı. CPython 3.14.7 yalnız ölçülmüş geliştirme sürümüdür, tercih mevcut kuruluma göre yapılmaz; güncel bakım patch'i, uyumluluk ve düzeltme gereksinimi kesin kurulum seçiminde doğrulanır. İş PC envanteri/Watcher henüz yok. **Sıradaki işlem:** 00.4 adım 4–5 gerçek Windows kanıtı al; başarısızsa kök nedeni çöz.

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
| 00.4 ilk çalışan uygulama | ÖLÇÜLEMEDİ | Aday kod ve testler dalda; gerçek Windows sonuçları bekliyor |
| Windows CI/PC | UYGULANMAZ (bu belge PR'ı) | 00.5'te kurulacak; üretim merge kapısı korunur |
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
