# Jarvis-V3

Sıfırdan, bağımsız Windows-first JARVIS. Bağlayıcı mimari ve çalışma kuralları: [ARCHITECTURE.md](ARCHITECTURE.md), [AGENTS.md](AGENTS.md), [ROADMAP.md](ROADMAP.md), [PROGRESS.md](PROGRESS.md).

## Geliştirme ortamı (00.3 ev PC doğrulandı; üretim kabulü henüz yok)

- CPython 3.14 x64 (normal GIL), uv 0.13.13. Python 3.14.11, 8 Aralık 2026 bakım sürümü, güncel patch adayıdır; gerçek Windows kurulumu ve SQLite sürümü doğrulanacak. Kurulu 3.15 değiştirilmez.
- Tek kaynak paketi `src/jarvis`; tek başlangıç `python -m jarvis` 00.4 kodunda. Ev PC geliştirme doğrulaması ac62a494 üzerinde başarılı; henüz anlama ve görev yürütme yok.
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

## 00.5 ortak Windows kabul koşucusu (aday)

Yetkili, temiz checkout'ta CPython 3.14.11 x64 normal GIL ve uv 0.13.13 executable ayrı olarak sağlanır. Uygulamanın açılması kurulum başlatmaz. Ortak kabul komutu:

```powershell
python -I scripts/validate_windows.py --repo . --sha <exact-sha> --uv <absolute-uv-exe>
```

Gerçek Windows ortamı, SHA, lock, yeni geçici venv, test keşfi ve beklenmeyen skip/hata denetlenir. JSON özet ve gerçek exit code üretir; dış iş PC Watcher kanıtı ayrıca bağımsız doğrular. İlk sync gerekli sabit build paketini indirebilir; `--offline` önbellek varsa. Windows CI üzerinde doğrulandı; fiziksel iş PC kabulü henüz yok.

PR'larda `Windows acceptance` iş akışı exact PR head'i test eder, yanlış SHA/kirli checkout'u reddeder ve güvenli JSON artifact'i saklar. Önceki head'lerde CI başarılı; her yeni SHA yeniden doğrulanır. İş PC kabulü ayrıdır.

İş PC Watcher adayı `scripts/pc_watcher.py` checkout dışına kullanıcı kontrollü kurulacak. Yerel onay dosyası exact SHA/ref belirtir; Watcher aynı ortak test komutunu ayrı Windows ortamında çağırır. Henüz kurulu veya doğrulanmış değildir. Sadece güvenilen kod ve düşük yetkiyle çalıştırılır.

İş PC erişimi şu an yok. Kurulum ancak erişim ve envanter doğrulanınca kullanıcı kontrolünde yapılacak. Önceki tamamlanmış onay yalnız eşleşen, eksiksiz kanıtla tekrar okunur; yeni bir test sonucu gibi sunulmaz. Güncel HEAD ve onay yeniden kontrol edilir.
