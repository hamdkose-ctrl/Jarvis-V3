# Jarvis V3

Windows için Türkçe, ses ve yazı destekli kişisel asistan. Tek Brain isteği yorumlar; Core yetkiyi doğrular, Scheduler işi yönetir, Worker gerçek işlemi yapar. Başarı ancak doğrulanmış sonuçla bildirilir.

**Durum:** Son kabul edilen kapsam 14.1–14.4’tür. Eski Aşama 15 belge pilotu bu kod tabanından kaldırıldı. Yeni Aşama 15’in yerel PDF okuma ve arama pilotu #77 ile ana dalda; Aşama 15 tamamlanmadı, Aşama 16 ana dala alınmadı. Güncel kanıt ve açık işler [PROGRESS.md](PROGRESS.md) dosyasında.

## Geliştirme ve açılış

Windows x64, normal GIL’li CPython 3.14 ve sabit uv 0.13.13 kullanılır. Windows CI Python 3.14.11 ile doğrular. Başka Python sürümlerini değiştirme; kurulum ve açılış ayrıdır.

```powershell
uv tool run --python 3.14 --no-python-downloads --from "uv==0.13.13" uv lock --check --offline --no-python-downloads
if ($LASTEXITCODE -ne 0) { throw 'Lock check failed' }
uv tool run --python 3.14 --no-python-downloads --from "uv==0.13.13" uv sync --locked --offline --no-python-downloads
if ($LASTEXITCODE -ne 0) { throw 'Locked environment setup failed' }
& .\.venv\Scripts\python.exe -m jarvis
# Pencere:
& .\.venv\Scripts\python.exe -m jarvis --desktop
```

İlk kurulumda önbellek eksikse, resmi paket erişimiyle yalnız `--offline` bayrağını kaldır; kilit ve `--no-python-downloads` kalsın. `uv.lock` elle düzenlenmez. Yerel geliştirme profili `%LOCALAPPDATA%\Jarvis-V3\development\profiles\default` altındadır. Anahtarlar TOML’a yazılmaz; desteklenen anahtar kaydı Windows DPAPI kullanır. Testler ayrı geçici profillerde çalışır.

`Saat kaç?`, `Tarih ne?` veya `--control clock.read local` ile model çağırmadan dene. `Sesi 20 yap` gerçek Windows ayarını değiştirir; `sus` yalnız Jarvis’in sesini keser. `--help` diğer seçenekleri gösterir.

## İsteğe bağlı özellikler

- **Web:** Kurulu Chrome ve `uv sync --locked --extra web --no-python-downloads`. Varsayılan Chrome profili değiştirilmez; web içeriği izin olarak kullanılmaz.
- **Yerel ses:** `uv sync --locked --extra voice --no-python-downloads`. Pencereye `--voice-model-dir <SEDA-dizini>` ve `--speech-model-dir <SEDA-TTS-dizini>` ekle. **Konuşmayı bitir** tek son metni yollar; mikrofon sesi yerelde çözümlenir. Uzak oturumda son metin ve ilgili etkin bağlam seçili sağlayıcıya gidebilir. Otomatik kesme ve fiziksel ses kabulü 21.6’da açık. SEDA eğitim sesi: Ahenk TTS, CC BY 4.0.
- **Yerel model:** `--local-only` (pencerede `--desktop --local-only`) önceden kurulu, uygun GGUF ve sabit llama.cpp motoruyla çalışır. Aday yoksa buluta geçmez. Özel konuşmayı baştan yerel aç. Motor, seçim ve ortam değişkenleri için [sabitlenmiş ayrıntılar](https://github.com/hamdkose-ctrl/Jarvis-V3/blob/8845b8d30ab4be46ab89d36458a855a76e56a1bd/README.md#isteğe-bağlı-dinamik-yerel-model-windows).
- **Özel API:** `python -m jarvis --configure-custom-api --help` veya `python -m jarvis --use-custom-api --help`. Açıkça seçilen tek yazılı istek için; ücret doğabilir. Varsayılan akış otomatik olarak ücretli API’ye geçmez.

## Çevrimdışı Windows x64 PDF paketi

PDF okuma ve arama pilotu ana dalda. Yukarıdaki `uv sync` geliştirici kurulumu PDF işçisini içermez. Son kullanıcı paketi, aynı işçiyi içeren tek Windows x64 wheel dosyasıdır. Açılışta indirme veya ayrı okuyucu kurulumu yapılmaz. Bu pilot Windows x64, mevcut CPython 3.14 (Tk ve pip ile) gerektirir.

**Paket üretimi:** Temiz, commit edilmiş kaynak ve yerel girdiler kullanılır. Resmî pypdfium2 5.16.0 Windows x64 wheel dosyası ve CPython 3.14.11 Windows x64 embeddable ZIP dosyasının SHA-256 değerleri betikte doğrulanır. Yerel wheelhouse klasöründe Windows x64 uyumlu `uv_build==0.13.13`, `wheel==0.48.0` ve `packaging==26.4` wheel dosyaları bulunmalıdır.

```powershell
New-Item -ItemType Directory -Force dist | Out-Null
py -3.14 -I -B scripts/build_pdf_wheel.py <pdfium-wheel> <python-embed-zip> <yerel-wheelhouse> dist
```

Betik commit SHA’sını ve üretilen dosyanın SHA-256 değerini yazar. Var olan paketin üzerine yazmaz. İndirilen paketin SHA-256 değerini yayımcının verdiği değerle karşılaştırdıktan sonra, yeni bir klasörde:

```powershell
py -3.14 -m venv .venv
& .\.venv\Scripts\python.exe -m pip --isolated --disable-pip-version-check install --no-index --no-deps --no-compile .\jarvis_v3-0.1.0-py3-none-win_amd64.whl
& .\.venv\Scripts\python.exe -m jarvis --desktop
```

Jarvis penceresindeki **Yerel PDF** düğmesiyle açılır. Mevcut Jarvis kurulumuna, kullanıcı verilerine veya Windows ağ ayarlarına dokunmak gerekmez. OCR, özet, Office ve imzalı genel dağıtım bu pilotun kapsamında değil.

## Kaynak düzeni ve test

Tek kaynak paketi `src/jarvis`. Giriş, ortak sözleşmeler ve korunan çekirdek dosyaları kökte. İşlevler `analysis`, `providers`, `recall`, `sessions`, `voice`, `web` ve `windows` dizinlerinde gruplanır. Bu dizinler ikinci bir görev, güvenlik veya yürütme katmanı değildir.

```powershell
& .\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Bu komut temel test keşfidir; ses alt paketi ayrı koşulur. Bu sürüm eski belge paketini içermez. Durum ve tarihî kanıtlar PROGRESS.md’de. Olağan PR doğrulaması, tam PR SHA’sı ve `validation.exit_code=0` gerektiren **Windows acceptance** akışıdır. Yetkili yerel eşdeğer: `python -I scripts/validate_windows.py --repo . --sha <exact-sha> --uv <absolute-uv-exe>`. Yerel test, CI ve gerçek cihaz kabulü ayrı kanıtlardır.

- [ARCHITECTURE.md](ARCHITECTURE.md): sahiplik ve güvenlik sınırları.
- [ROADMAP.md](ROADMAP.md): aşamalar ve koşullu araştırma.
- [AGENTS.md](AGENTS.md): çalışma ve kabul kuralları.
- [Önceki README’nin eksiksiz sürümü](https://github.com/hamdkose-ctrl/Jarvis-V3/blob/8845b8d30ab4be46ab89d36458a855a76e56a1bd/README.md): eski geliştirme notları, kullanım ayrıntıları ve kurulum örnekleri.
