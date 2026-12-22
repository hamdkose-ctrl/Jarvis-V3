# Jarvis-V3

Sıfırdan, bağımsız Windows-first JARVIS. Bağlayıcı mimari ve çalışma kuralları: [ARCHITECTURE.md](ARCHITECTURE.md), [AGENTS.md](AGENTS.md), [ROADMAP.md](ROADMAP.md), [PROGRESS.md](PROGRESS.md).

## Geliştirme ortamı

- CPython 3.14 x64 (normal GIL), uv 0.13.13. Windows doğrulaması CPython 3.14.11 x64 ile yapılır. Başka kurulu Python sürümünü değiştirmek gerekmez.
- Tek kaynak paketi `src/jarvis`; yazılı terminal girişi `python -m jarvis`, konuşma ekranı `python -m jarvis --desktop`.
- Temel kurulum ile isteğe bağlı ses bağımlılıkları ayrıdır. uv ve sabit uv_build backend geliştirici araçlarıdır. Python otomatik indirme kapalı. Kurulum ve uygulama başlatma ayrı işlemlerdir.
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

İlk sync sırasında sabit uv_build backend önbellekte değilse offline kurulum hata verebilir; aynı kilitli sync'i resmi paket erişimiyle offline bayrağı olmadan çalıştır, Python otomatik indirme kapalı kalsın. Bu komutlar geliştirme ortamını hazırlar; ürünü başlatmaz. Güncel kabul kanıtı [PROGRESS.md](PROGRESS.md) içindedir.

## Yazılı terminali açma

```powershell
& .\.venv\Scripts\python.exe -m jarvis
$LASTEXITCODE
```

Model seçmeden `Saat kaç?` veya `Tarih ne?` ile başlayabilirsin. Bazı açık komutlar gerçek Windows ayarını değiştirir; örneğin `Sesi 20 yap` varsayılan ses çıkışını ayarlar. Ctrl+C ile çık (130); stdin EOF normal çıkış (0). Aynı profil açıkken ikinci süreç 2 döndürür; hata 1. Yerel `logs/events.jsonl` yapılandırılmış olayları içerir, ham istek metnini içermez.

## İsteğe bağlı masaüstü web kurulumu

Windows'ta kurulu Google Chrome gerekir. `uv sync --locked --extra web --no-python-downloads` ile sabitlenmiş yerel tarayıcı desteği kurulur. Ses de kullanılacaksa `--extra voice` eklenir. Jarvis Chrome'u veya kullanıcı profilini değiştirmez; açık kaynak okumaları ayrı çevrimdışı sekmelerde incelenir. Form taslağı siteye gönderilmez.

## İsteğe bağlı çevrimdışı belge paketi (Aşama 15 pilotu)

Jarvis kuruluysa ve onaylı hazır paket klasörü elindeyse, `bridge.zip` ve `guest` içeren klasörü tek komutla kurabilirsin:

```powershell
& .\.venv\Scripts\python.exe -m jarvis.installed_documents 'C:\Ornek\JarvisBelgePaketi'
```

Komut iki bileşeni doğrulamadan kurulumu tamamlamaz; ağdan indirmez, Windows ayarlarını değiştirmez, Sandbox başlatmaz ve önceki kurulumun üzerine yazmaz. Paket yoksa veya gerekli Windows Sandbox komutu kullanılamıyorsa yapılandırılmış belge okuma etkinleşmez; temel Jarvis işlevleri ayrı çalışır. Kurulumdan sonra Jarvis'i yeniden aç. İlk belge işinde ağsız Sandbox açılır. Bu adım hazır okuyucu paketini kurar; paket dağıtımı ve isteğe bağlı Office→PDF motoru ayrı kalır.

Yeni belge paketi profil içindeki `documents-<paket-kimliği>` klasörüne kurulur. Eski `documents` klasörü olduğu gibi kalır; mevcut pilotun üzerine yazılmaz. Paket üretiminde Sandbox kaynakları izinli listeyle sınırlıdır; laboratuvar okuyucuları ve ölçüm araçları dahil edilmez.

## 05.1 tek Core yetki sınırı (tarihsel geliştirme notu)

`core.authorize(decision, catalog, TrustedScope)` tek yetki girişidir; yalnız `Authorization`, `PendingConfirmation` veya `Refused` döner, hiçbir etki yürütmez.

- Brain/uzman önerisi yetki değildir; Core istek metnini değil güvenilir `Request`i ve aynı kataloğu okur.
- Red gerekçeleri makine-okunur ve sınırlıdır (katalog dışı yetenek, desteklenmeyen yetenek, yanlış uzman/alan, eksik/fazla/yanlış tip argüman, eksik alan).
- Risk `read | local_change | external`; dış etki onaysız **park edilir**, af/geçici onay yok.
- Kanıtsız etki iddiası yasak: chat/açıklama yanıtında geçmiş zamanlı iş iddiası varsa CLI `Etki yok: hiçbir işlem yürütülmedi.` basar.
- Canlı: "Sesi yüzde 30'a düşür." → `Karar: task` → `Yürütülmedi: Eksik alanlar: device, channel`.

## 04.1–04.5 tek semantik Brain (04 kapandı)

Kesin refleks dışındaki model destekli yazılı istekte `brain.system_prompt` kısa katalog kartlarını, kırpılmış geçmişi, açık tercihleri, seçili referansları ve gözlenen adayları tek sınırlı istemde birleştirir; kullanıcı metni ayrı kullanıcı mesajı olarak gider. Model yalnız `brain_decision` JSON zarfı döndürür ve `wire.decode_brain_decision` bunu katı biçimde çözer.

- Karar sohbet/açıklama/görev/denetim ayrımını, hedef ilişkisini (`new|continue|add|change|pause|resume|cancel`), görev şeklini ve uzman seçimini taşır; `reply` tek sesin metnidir.
- Brain eylem yürütmez; öneri Core tarafından doğrulanır. Başarı yalnız gerçek yürütme kanıtıyla bildirilir.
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

`python -m jarvis` içinde `Saat kaç?` ve `Tarih ne?` yerel değerleri okur. **`Sesi 20 yap` gerçek varsayılan multimedya çıkışını değiştirir.** Windows'un sessiz durumu değişmez. `sus` ve `mute` yalnız Jarvis'in kendi ses çıkışını etkiler.

Tek tipli Worker, Core kararıyla WMI üzerinden tek etkin ve desteklenen paneli ve standart Program Files kurulumlarındaki Chrome veya Edge'i de denetler. Açık bir pencere varsa yenisini başlatmaz. Kapatma yalnız tek doğrulanmış görünür pencereye normal kapatma isteği gönderir. Süreç zorla sonlandırılmaz. Doğrulanan durum pencere görünürlüğüdür. Arka plan süreçleri çalışabilir.

## 06.3 — Tipli terminal kontrolü

`python -m jarvis --control clock.read local` doğrudan Windows saatini okur. Aynı biçimle `pc.set_volume` ve `pc.set_brightness` bir tam sayı, `pc.open_app` ve `pc.close_app` ise `chrome` veya `edge` alır. Uygulama ve ayar kontrolleri gerçek PC'yi etkiler. Bu ayrı bir model veya yürütme yolu değildir: açık kontrol, aynı Core ve Windows Worker ile doğrulanır. Yalnız doğrulanmış sonuçta çıkış kodu 0'dır.

Etkileşimli Windows terminalinde desteklenen Brain rotasındaki serbest «Ekranı 45 yap ama sesi değiştirme» veya «Chrome'u aç» gibi açık tek komutlar ikinci onay istemez. Yalnız ses, parlaklık ve kayıtlı uygulamayı açma bu kapsamdadır; kapatma tipli kontroldür. Core gerçek istek, kapsam, hedef ve değeri kontrol eder, Windows'un okuduğu sonuçtan sonra başarı bildirir. Cümlenin anlamını tek Brain yorumlar; olası yorum hatası bağımsız ikinci bir modelle denetlenmez.

## 07 — Tek konuşma ekranı ve ses

Yerel konuşma ekranı aynı JARVIS oturumunu kullanır. Yazı, açık mikrofon turu, geçmiş ve doğrulanan sonuçlar aynı oturumdan geçer; arayüz kendi görevi veya izni üretmez. Yalnız yazılı ekran için `python -m jarvis --desktop` kullanılabilir. Kişisel JARVIS yazı ve ses için Gemini 3.5 Flash-Lite Brain rotasını, kota veya geçici erişim hatasında izinli Cloudflare rotasını kullanır. Tipli araştırma/Hoca sınıfında Groq GPT-OSS 20B, kod/matematikte GPT-OSS 120B katalog tercihidir; bu sınıflar ayrı uzman uygulandığında onun tarafından seçilir. Özel istek veya çevrimdışı kullanım için baştan `python -m jarvis --local-only` (masaüstünde `--desktop --local-only`) kullan. Yerel model çalışmazsa buluta geçmez. Yerel modelle açılan konuşma daha sonra yalnız yerel rotayla açılır. Uzak oturumda etkin konuşma ve açıkça yeniden açılan konuşmanın hedef bağlamı sağlayıcıya gönderilebilir; serbest metindeki bütün kişisel verileri otomatik saptadığımız iddia edilmez. Kayıt sorularında doğrulanmış değer PC'de okunur; Gemini geniş kayıtlı hafızayı almaz. Diğer açık uzak rotalarda geniş hafıza ve alternatif paylaşım izinleri ayrıdır; yerel-only konuşma verileri ve ona bağlı kayıtlar uzak geri çağırmaya girmez. Sesli giriş için yerel ses modellerini seç:

```powershell
uv sync --locked --extra voice
uv run --locked --extra voice python -m jarvis --desktop --voice-model-dir 'C:\Models\seda-v0.2' --speech-model-dir 'C:\Models\seda-tts-v0.1'
```

**Konuş** mikrofonu açar, **Konuşmayı bitir** tek son metni aynı oturuma verir. Sessizlik komut oluşturmaz. Konuşma bitmeden parçalar yürütülmez. Mikrofon sesi yerelde yazıya çevrilir; son metin seçili Brain modeline gönderilebilir. **Sesi kes**, **Sesi kapat** ve **Sesi aç** yalnız JARVIS'in sesini kontrol eder; iş ve Windows ses ayarı değişmez. Ses arızasında yazılı giriş ve doğrulanan sonuçlar çalışır. Geçmiş aynı profilde saklanır; önceki bir konuşma `--resume-conversation` ile yeniden açılır.

Terminal kullanılıyorsa `--desktop` verilmez. Mikrofon Enter ile açılır ve sonraki Enter ile kapanır; `m` JARVIS'i sessize alır, `u` geri açar, `q` oturumu kapatır. `--microphone` ve `--speaker` ile yerel aygıt numarası seçilebilir. Konuşma ekranındaki **Sesi kes** düğmesi yalnız etkin JARVIS yanıtını durdurur. Sesli giriş sohbet ve desteklenen salt okunur işlemler içindir. Windows ayarları ve uygulama açma için yazılı giriş kullanılır. SEDA eğitim sesi: Ahenk TTS, CC BY 4.0.


### İsteğe bağlı dinamik yerel model (Windows)

Jarvis model veya motor indirmez; normal Gemini oturumu yerel modeli aramaz.
`python -m jarvis --local-only` (veya `--desktop --local-only`) kurulu uyumlu
GGUF dosyaları arasından oturum başında seçim yapar. Qwen ya da sabit bir model
gerekmiyor. Uygun aday yoksa hata verir, buluta geçmez.

- Motor: [llama.cpp b13085 Windows CUDA 13.5](https://github.com/ggml-org/llama.cpp/releases/tag/b13085)
  paketi önceden kurulmuş olmalı. Arşiv SHA-256 değerini sürüm sayfasıyla karşılaştır.
  `JARVIS_LLAMA_HOME`: doğrulanmış `llama-fit-params.exe`, `llama-server.exe` ve DLL'lerin mutlak yerel dizini.
- Envanter: varsa `JARVIS_LLAMA_MODEL` mutlak GGUF yolu tercih edilir; alternatif dosyalar
  için `JARVIS_LLAMA_MODELS` yerel dizin listesi (Windows'ta noktalı virgül).
  Varsayılan LM Studio model dizinleri ve Ollama manifesti/ağırlık blob'ları
  (`OLLAMA_MODELS` veya kullanıcı dizini) salt okunur aranır. Modeli kullanan
  Ollama/LM Studio servisini çağırmaz; yalnız uyumlu tek GGUF ağırlığını kullanır.
  Bölünmüş dosyalar, projektör/adaptör katmanları ve ağ sürücüleri desteklenmez.
- Seçim: ölçülen RAM/VRAM/CPU/GPU kapasitesi; CUDA0 önce, doğrulanabilir CPU ölçümü
  varsa CPU-only seçenek. Açıkça seçilen yol, ardından sığabilen büyük dosya tercih
  edilir (boyut kalite ölçütü değildir). Seçim başında sınırlı ön ölçüm; her kullanımda
  gerçek model ve kaynak lease'i tekrar doğrulanır. CPU/CUDA thread sayısı rezerve
  edilen çekirdekleri aşmaz. Motor ve yapı ölçülemiyorsa işlem başlamaz.
- Gerçek seçilen model kimliği ve çalışma profili ekranda gösterilir.
  `--local-only --model <kimlik>` veya `--provider llama.cpp --model <kimlik>`
  belirli kurulu modeli ister. Seçilen dosya değişirse oturum modeli sessizce değişmez.
- Motor profili aa16847d7 ve bağlam 4096; CPU profili ve farklı GGUF mimarilerinin
  gerçek Windows/kalite kabulü ayrı yapılır. JSON/Brain sözleşmesi hatası
  başka model tarafından başarılı gösterilmez; uzak yedek yok.
- Memory v9: Önceki profil kayıtları korunur, fakat v8 kodu yükseltilen profili açamaz.
  Paralel eski PR testlerinde aynı profili kullanma. Eski konuşmaların yerel-only
  etiketi yoktur; özel eski konuşmayı yerelde açarak kalıcı daralt.


### Kullanıcının özel API'si (isteğe bağlı, tek yazılı istek)

İlk bağlantı türü HTTPS OpenAI uyumlu Chat Completions. Aşağıdaki temsili
adres ve model yerine kendi sağlayıcının değerlerini gir:

    python -m jarvis --configure-custom-api code --api-base https://api.example.com/v1 --model model-id

Gerekirse bağlantı için `--token-field max_completion_tokens` veya
`--token-field max_tokens` seç; belirtilmezse mevcut sağlayıcı varsayılanı korunur.
Adres/model alanına anahtar yazma. Özel API yalnız doğrulanmış genel IP'ye
TLS adı korunarak bağlanır; özel IP ve yeniden çözümleme reddedilir.
Anahtar ayrı, gizli girişte alınır ve Windows kullanıcı korumasıyla şifrelenir.
Kaydetme, listeleme ve silme sağlayıcıya istek göndermez:

    python -m jarvis --list-custom-apis
    python -m jarvis --remove-custom-api code

Açık kullanım: python -m jarvis --use-custom-api code, sonra bir yazılı istek.
Görev seçenekleri brain, research, teacher, math ve code. Brain önizlemesi
araç çalıştırmaz; kayıtlı hafıza gönderilmez. Ücret doğabilir. Ücretsiz varsayılan,
bulut yedeği ve yerel-only değişmez. Hatalı yanıtta ücretli istek otomatik
tekrarlanmaz. Görsel/embedding, native Claude, masaüstü ayar ekranı ve otomatik
uzman çağrısı bu teslimde yoktur.

## CSV → Excel (isteğe bağlı)

Windows’ta `uv run --locked --extra documents python -m jarvis --desktop` ile normal ekranda **Belgeyi dönüştür** düğmesini kullan. CSV’deki değerler metin olarak saklanır; baştaki sıfırlar korunur, formül çalıştırılmaz. Kaynak değiştirilmez ve mevcut Excel dosyasının üzerine yazılmaz. Bu seçenek PDF, Word veya Excel girişini açmaz.
