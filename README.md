# Jarvis-V3

Sıfırdan, bağımsız Windows-first JARVIS. Bağlayıcı mimari ve çalışma kuralları: [ARCHITECTURE.md](ARCHITECTURE.md), [AGENTS.md](AGENTS.md), [ROADMAP.md](ROADMAP.md), [PROGRESS.md](PROGRESS.md).

## Geliştirme ortamı (00.3 ev PC doğrulandı; üretim kabulü henüz yok)

- CPython 3.14 x64 (normal GIL), uv 0.13.13. Python 3.14.11, 8 Aralık 2026 bakım sürümü, güncel patch adayıdır; gerçek Windows kurulumu ve SQLite sürümü doğrulanacak. Kurulu 3.15 değiştirilmez.
- Tek kaynak paketi `src/jarvis`; tek başlangıç `python -m jarvis` 00.4 kodunda. Ev PC geliştirme doğrulaması ac62a494 üzerinde başarılı; o sürümde henüz anlama ve görev yürütme yoktu.
- 00.3 manifesti runtime bağımlılığı içermez. uv ve beraberindeki sabit uv_build backend geliştirici araçlarıdır. Python otomatik indirme kapalı. Kurulum ve uygulama başlatma ayrı işlemlerdir.
- Yerel geliştirme profili `%LOCALAPPDATA%\Jarvis-V3\development\profiles\default`; `config.toml`, `data`, `logs` bu kökün altında. Yol çözümü dosya/dizin oluşturmaz. Testler ayrı geçici kök kullanır. Sırlar bu TOML dosyasına yazılmaz; ileride gerçek OS korumalı sır deposu kullanılır.
- SQLite WAL, düzeltilmiş sürüm ve ihtiyaç doğrulanmadan açılmaz.

## Doğrulama sırası

Önce `git --version`, `uv --version`, `py -3.14 -c "import sys,sqlite3; print(sys.version); print(sqlite3.sqlite_version)"`. Kurulu yorumlayıcı ve uv sürümünü kontrol et; eksikse yalnız açık, kullanıcı kontrollü kurulum. [Python resmi bakım sürümü](https://www.python.org/doc/versions/) ve [uv kurulumu](https://docs.astral.sh/uv/getting-started/installation/).

`uv.lock` gerçek uv 0.13.13 ile ev PC'de üretildi ve kontrol edildi. Yalnız manifest değiştiğinde geliştirici gerçek uv ile yeniden üretir; elle düzenlenmez. Global uv farklıysa aşağıdaki gibi sabit araç izole çalıştırılır.

Kilit Git'e eklendikten sonra temiz geliştirme ortamında:

```powershell
uv tool run --python 3.14 --no-python-downloads --from "uv==0.13.13" uv lock --check --offline --no-python-downloads
if ($LASTEXITCODE -ne 0) { throw 'Lock check failed' }
uv tool run --python 3.14 --no-python-downloads --from "uv==0.13.13" uv sync --locked --offline --no-python-downloads
if ($LASTEXITCODE -ne 0) { throw 'Locked environment setup failed' }
& .\.venv\Scripts\python.exe -c "import sys, sqlite3, struct; import jarvis; print(sys.version); print(struct.calcsize('P')*8); print(sqlite3.sqlite_version)"
if ($LASTEXITCODE -ne 0) { throw 'Runtime check failed' }
& .\.venv\Scripts\python.exe -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw 'Path validation failed' }
```

İlk sync sırasında sabit uv_build backend önbellekte değilse offline kurulum hata verebilir; yalnız kullanıcı kontrollü resmi paket erişimiyle aynı locked sync'i offline bayrağı olmadan çalıştır, Python otomatik indirme kapalı kalsın. Bu komutlar proje çalışma ortamını oluşturabilir; normal ürün başlatması değildir. Ev PC'de d020aa2c üzerinde kilitli kurulum, import ve 3/3 profil testi doğrulandı. İş PC/Windows CI üretim kabulü henüz yok. Bekleyen işler PROGRESS.md'dedir.

## 00.4 ilk yazılı giriş (ev PC geliştirme kabulü)

```powershell
& .\.venv\Scripts\python.exe -m jarvis
$LASTEXITCODE
```

Bir serbest yazılı girdi gönder; uygulama benzersiz Request ID ile alındığını ama henüz işlenmediğini bildirir. Ctrl+C ile çık (130); stdin EOF normal çıkış (0). Aynı profil açıkken ikinci süreç 2 döndürür; hata 1. Yerel profilin `logs/events.jsonl` dosyası yalnız yapılandırılmış olayları içerir, ham metni içermez. Otomatik kurulum, model çağrısı ve sahte görev başarısı yok. Üretim kabulü değildir.

## 05.1 tek Core yetki sınırı (devam eden dilim)

`core.authorize(decision, catalog, TrustedScope)` tek yetki girişidir; yalnız `Authorization`, `PendingConfirmation` veya `Refused` döner, hiçbir etki yürütmez.

- Brain/uzman önerisi yetki değildir; Core istek metnini değil güvenilir `Request`i ve aynı kataloğu okur.
- Red gerekçeleri makine-okunur ve sınırlıdır (katalog dışı yetenek, desteklenmeyen yetenek, yanlış uzman/alan, eksik/fazla/yanlış tip argüman, eksik alan).
- Risk `read | local_change | external`; dış etki onaysız **park edilir**, af/geçici onay yok.
- Kanıtsız etki iddiası yasak: chat/açıklama yanıtında geçmiş zamanlı iş iddiası varsa CLI `Etki yok: hiçbir işlem yürütülmedi.` basar.
- Canlı: "Sesi yüzde 30'a düşür." → `Karar: task` → `Yürütülmedi: Eksik alanlar: device, channel`.

## 04.1–04.5 tek semantik Brain (04 kapandı)

Kesin refleks dışındaki model destekli yazılı istekte `brain.system_prompt` kısa katalog kartlarını, kırpılmış geçmişi, açık tercihleri, seçili referansları ve gözlenen adayları tek sınırlı istemde birleştirir; kullanıcı metni ayrı kullanıcı mesajı olarak gider. Model yalnız `brain_decision` JSON zarfı döndürür ve `wire.decode_brain_decision` bunu katı biçimde çözer.

- Karar sohbet/açıklama/görev/denetim ayrımını, hedef ilişkisini (`new|continue|add|change|pause|resume|cancel`), görev şeklini ve uzman seçimini taşır; `reply` tek sesin metnidir.
- Brain hiçbir eylem yürütmez ve hiçbir işi yaptığını iddia etmez; öneri yalnız `Yürütülmedi: …` satırıyla raporlanır.
- Sözleşmeye uymayan çıktı (düz metin, eksik alan, uydurma referans/uzman) karar sayılmaz: `brain.invalid` kaydı düşer, kullanıcıya kısa açıklama yapılır, model çağrısı tekrarlanmaz.
- İstek kimliği modelden istenmez; yerel taraf `Request`i kendisi bağlar, model yine de yanlış kimlik gönderirse reddedilir.
- Gerçek modelle (groq/openai/gpt-oss-20b) ölçülen istem 864 karakter; yanıt `Karar: chat` + doğal Türkçe metin, eylem yok.

## 03.1–03.4 bağlam, referans ve katalog (03 kapandı)

Yazılı oturumda her istek tek `context.build_context` paketine girer: mevcut Request, ilgili konuşmanın geçmişi, açık tercihler ve gerçek yerel gözlemlerden oluşan aday kümesi (`candidates.CandidateSnapshot`). Geçmiş bir kaynak değildir; yalnız gerçek yanıtlar aday olur ve hiçbiri kendiliğinden seçilmez.

- Aday yoksa uydurma yok: model çağrısı yapılır, geçmiş tahmin edilmez.
- Modele aday varken tek bir kaynak seçilmemişse JARVIS tek kısa soru sorar ("tek bir kaynak seçilmeden tahmin etmiyorum"), model çağrısı ve yeni bağlam oluşmaz (`reference.question` olayı `waiting`).
- Buz kümesi yalnız `RequestOrigin` tarafından gözlemlenmiş adayları kabul eder; model uydurduğu referansı `resolve` ile geçiremez (`resolved/ambiguous/not_found`).
- `catalog.Catalog` aynı `CapabilityHub` kayıtlarının kısa kartlarını ve yalnız literal veri aramasını sunar; niyet/uzman seçimi yapmaz.
- Bekleyen soru tek Memory'de gerçek kayıttır (`Memory.ask/open_question/answer_question`, şema v2). Yalnız açık yanıt kapatır; ilgisiz yeni istekler soruyu tüketmez, kendi işlerine devam eder ve hiçbiri bağlam/izin kaydına dönüşmez.
- Model görünümü kırpılmıştır (`SHORT_FIELD_LIMIT`): kaynak metin ile kullanıcı isteği ayrı alanlarda kalır, kayıtların kendisi değiştirilmez.

## 06.1 — kesin yazılı refleks

`sus` / `mute` (Jarvis'in sesi, görev iptali değil), `saat kaç`, `tarih ne` ve `sesi 20 yap` gibi 0–100 arası açık tam komutlar model çağrısı yapmadan Core'a tipli öneri olarak gider. Alıntı, olumsuzluk, birleşik istek, bağlamsal atıf ve aralık dışı değerler bu yola girmez. 06.2 ile bu giriş gerçek Windows Worker'a bağlandı. Kayıtlı yetenek yoksa sonuç açıkça `Yürütülmedi` olur.

## Windows PR doğrulaması

PR'larda `Windows acceptance` GitHub Actions iş akışı aynı depodaki güncel PR başının tam SHA'sını Windows ortamında test eder. Yanlış SHA ve kirli checkout reddedilir; geçici ortamda kilit ve zorunlu testler doğrulanır. Başarılı çalışma için `validation.exit_code=0` ve tamamlanmış JSON raporu gerekir. Her yeni SHA yeniden test edilir.

Yerel teşhis için temiz checkout'ta CPython 3.14.11 x64 (normal GIL) ve uv 0.13.13 ile aynı komut çalıştırılabilir:

```powershell
python -I scripts/validate_windows.py --repo . --sha <exact-sha> --uv <absolute-uv-exe>
```

Kilitli derleme paketi önbellekteyse `--offline` eklenebilir. Yerel sonuç GitHub Actions kanıtı değildir. Canlı model, gerçek cihaz etkisi ve kullanıcı kabulü gereken aşamalarda bu kanıtlar ayrıca doğrulanır.

## 06.2 — Windows Worker

`python -m jarvis` içinde `Saat kaç?` ve `Tarih ne?` yerel değerleri okur. **`Sesi 20 yap` gerçek varsayılan multimedya çıkışını değiştirir.** Sessiz durumu değişmez. `sus` ve `mute` için Jarvis ses yeteneği henüz yoktur.

Tek tipli Worker, Core kararıyla WMI üzerinden tek etkin ve desteklenen paneli ve standart Program Files kurulumlarındaki Chrome veya Edge'i de denetler. Açık bir pencere varsa yenisini başlatmaz. Kapatma yalnız tek doğrulanmış görünür pencereye normal kapatma isteği gönderir. Süreç zorla sonlandırılmaz. Doğrulanan durum pencere görünürlüğüdür. Arka plan süreçleri çalışabilir.

## 06.3 — Tipli terminal kontrolü

`python -m jarvis --control clock.read local` doğrudan Windows saatini okur. Aynı biçimle `pc.set_volume` ve `pc.set_brightness` bir tam sayı, `pc.open_app` ve `pc.close_app` ise `chrome` veya `edge` alır. Uygulama ve ayar kontrolleri gerçek PC'yi etkiler. Bu ayrı bir model veya yürütme yolu değildir: açık kontrol, aynı Core ve Windows Worker ile doğrulanır. Yalnız doğrulanmış sonuçta çıkış kodu 0'dır.

Etkileşimli Windows terminalinde desteklenen Brain rotasındaki serbest «Ekranı 45 yap ama sesi değiştirme» veya «Chrome'u aç» gibi açık tek komutlar ikinci onay istemez. Yalnız ses, parlaklık ve kayıtlı uygulamayı açma bu kapsamdadır; kapatma tipli kontroldür. Core gerçek istek, kapsam, hedef ve değeri kontrol eder, Windows'un okuduğu sonuçtan sonra başarı bildirir. Cümlenin anlamını tek Brain yorumlar; olası yorum hatası bağımsız ikinci bir modelle denetlenmez.

## 07 — Tek konuşma ekranı ve ses

Yerel konuşma ekranı aynı JARVIS oturumunu kullanır. Yazı, açık mikrofon turu, geçmiş ve doğrulanan sonuçlar aynı oturumdan geçer; arayüz kendi görevi veya izni üretmez. Yalnız yazılı ekran için `python -m jarvis --desktop` kullanılabilir. Kişisel JARVIS metin ve ses için önce Groq'u, kota veya geçici erişim engelinde Cloudflare'ı kullanır. Gemini otomatik rotaya girmez. Yerel Brain yalnız açıkça seçildiğinde kullanılır. Kayıtlı tercihler ve geniş hafızanın uzak modele paylaşımı varsayılan kapalıdır. Önceki oturumun metni de bu izin olmadan uzak modele gönderilmez. Kayıt sorularında doğrulanmış değer PC'de okunur. Açıkça geniş hafıza paylaşımı seçilse de alternatif sağlayıcı için ayrıca izin gerekir. Sesli giriş için yerel ses modellerini seç:

```powershell
uv sync --locked --extra voice
uv run --locked --extra voice python -m jarvis --desktop --voice-model-dir 'C:\Models\seda-v0.2' --speech-model-dir 'C:\Models\seda-tts-v0.1'
```

**Konuş** mikrofonu açar, **Konuşmayı bitir** tek son metni aynı oturuma verir. Sessizlik komut oluşturmaz. Konuşma bitmeden parçalar yürütülmez. Mikrofon sesi yerelde yazıya çevrilir; son metin seçili Brain modeline gönderilebilir. **Sesi kes**, **Sesi kapat** ve **Sesi aç** yalnız JARVIS'in sesini kontrol eder; iş ve Windows ses ayarı değişmez. Ses arızasında yazılı giriş ve doğrulanan sonuçlar çalışır. Geçmiş aynı profilde saklanır; önceki bir konuşma `--resume-conversation` ile yeniden açılır.

Terminal kullanılıyorsa `--desktop` verilmez. Mikrofon Enter ile açılır ve sonraki Enter ile kapanır; `m` JARVIS'i sessize alır, `u` geri açar, `q` oturumu kapatır. `--microphone` ve `--speaker` ile yerel aygıt numarası seçilebilir. Konuşma ekranındaki **Sesi kes** düğmesi yalnız etkin JARVIS yanıtını durdurur. Sesli giriş sohbet ve desteklenen salt okunur işlemler içindir. Windows ayarları ve uygulama açma için yazılı giriş kullanılır. SEDA eğitim sesi: Ahenk TTS, CC BY 4.0.


### İsteğe bağlı yerel model (Windows / NVIDIA)

Jarvis model veya motoru yüklemez ve bu rota varsayılan değildir. İstersen doğrulanmış
[llama.cpp b13085 Windows CUDA 13.5 paketini](https://github.com/ggml-org/llama.cpp/releases/tag/b13085)
manuel olarak ayrı bir dizine çıkar; resmî CUDA çalışma zamanı dosyaları aynı dizinde
hazır olmalıdır. Arşivin SHA-256 değerini sürüm sayfasıyla karşılaştır. Ollama'nın
program veya model dizinini değiştirme.

- JARVIS_LLAMA_HOME: llama-fit-params.exe ve llama-server.exe ile DLL'lerin mutlak dizini.
- JARVIS_LLAMA_MODEL: doğrulanmış Qwen2.5-Coder 7B GGUF dosyasının mutlak yolu.
  Ollama'da dosya zaten varsa salt okunur kullanılır; doğrulanan model SHA-256'sı
  60e05f2100071479f596b964f89f510f057ce397ea22f2833a0cfe029bfc2463.
- Komut: python -m jarvis --provider llama.cpp --model qwen2.5-coder:7b
- Desteklenen bu ilk profil: llama.cpp aa16847d7, tek CUDA0, 4096 bağlam. Uyum, kapasite
  veya ses önceliği doğrulanamazsa işlem başlamaz. Model veya bağlam sessizce değiştirilmez;
  ağ sağlayıcıya otomatik geçilmez. Diğer yerel modeller ve CPU-only bu profilde doğrulanmadı.
