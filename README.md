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

## 05.1 tek Core yetki sınırı (devam eden dilim)

`core.authorize(decision, catalog, TrustedScope)` tek yetki girişidir; yalnız `Authorization`, `PendingConfirmation` veya `Refused` döner, hiçbir etki yürütmez.

- Brain/uzman önerisi yetki değildir; Core istek metnini değil güvenilir `Request`i ve aynı kataloğu okur.
- Red gerekçeleri makine-okunur ve sınırlıdır (katalog dışı yetenek, desteklenmeyen yetenek, yanlış uzman/alan, eksik/fazla/yanlış tip argüman, eksik alan).
- Risk `read | local_change | external`; dış etki onaysız **park edilir**, af/geçici onay yok.
- Kanıtsız etki iddiası yasak: chat/açıklama yanıtında geçmiş zamanlı iş iddiası varsa CLI `Etki yok: hiçbir işlem yürütülmedi.` basar.
- Canlı: "Sesi yüzde 30'a düşür." → `Karar: task` → `Yürütülmedi: Eksik alanlar: device, channel`.

## 04.1–04.5 tek semantik Brain (04 kapandı)

Yazılı girişte her istek tek bir Brain çağrısına gider: `brain.system_prompt` kısa katalog kartlarını, kırpılmış geçmişi, açık tercihleri, seçili referansları ve gözlenen adayları tek sınırlı istemde birleştirir; kullanıcı metni ayrı kullanıcı mesajı olarak gider. Model yalnız `brain_decision` JSON zarfı döndürür ve `wire.decode_brain_decision` bunu katı biçimde çözer.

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

## 00.5 ortak Windows kabul koşucusu (aday)

Yetkili, temiz checkout'ta CPython 3.14.11 x64 normal GIL ve uv 0.13.13 executable ayrı olarak sağlanır. Uygulamanın açılması kurulum başlatmaz. Ortak kabul komutu:

```powershell
python -I scripts/validate_windows.py --repo . --sha <exact-sha> --uv <absolute-uv-exe>
```

Gerçek Windows ortamı, SHA, lock, yeni geçici venv, test keşfi ve beklenmeyen skip/hata denetlenir. JSON özet ve gerçek exit code üretir; dış iş PC Watcher kanıtı ayrıca bağımsız doğrular. İlk sync gerekli sabit build paketini indirebilir; `--offline` önbellek varsa. Windows CI üzerinde doğrulandı; fiziksel iş PC kabulü henüz yok.

PR'larda `Windows acceptance` iş akışı exact PR head'i test eder, yanlış SHA/kirli checkout'u reddeder ve güvenli JSON artifact'i saklar. Önceki head'lerde CI başarılı; her yeni SHA yeniden doğrulanır. İş PC kabulü ayrıdır.

İş PC Watcher adayı `scripts/pc_watcher.py` checkout dışına kullanıcı kontrollü kurulacak. Yerel onay dosyası exact SHA/ref belirtir; Watcher aynı ortak test komutunu ayrı Windows ortamında çağırır. Henüz kurulu veya doğrulanmış değildir. Sadece güvenilen kod ve düşük yetkiyle çalıştırılır.

İş PC erişimi şu an yok. Kurulum ancak erişim ve envanter doğrulanınca kullanıcı kontrolünde yapılacak. Önceki tamamlanmış onay yalnız eşleşen, eksiksiz kanıtla tekrar okunur; yeni bir test sonucu gibi sunulmaz. Güncel HEAD ve onay yeniden kontrol edilir.


### İş PC Watcher — kontrollü kurulum ve kaldırma

İş PC'ye erişim açılınca uygulanacak reçete. Henüz fiziksel cihazda çalıştırılmadı. Kurum politikası ve normal yetkili test hesabı doğrulanmalı; ayrı kullanıcı verisi, GitHub'a salt okunur erişim. Bu test aracı kötü niyetli kod için sandbox değildir; yalnız incelenmiş, kullanıcı onaylı commit çalıştırılır. Eski V2 kurulumu ve görevleri değiştirilmez.

**1. Önce yalnız envanter:**

~~~powershell
Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version, OSArchitecture
Get-CimInstance Win32_ComputerSystem | Select-Object TotalPhysicalMemory, NumberOfLogicalProcessors
git --version
py -0p
uv --version
~~~

Sürüm ve donanım bilgileri yeterli; kişisel yollar, hesap adı, parola ve token paylaşılmaz. Resmi CPython 3.14.11 x64 normal GIL, uv 0.13.13 ve Git eksikse ayrı, açık kullanıcı kontrollü kurulum yapılır. Başka Python sürümleri kaldırılmaz. Özel depo kimlik doğrulaması Git kimlik bilgisi yöneticisinden; komutta veya onay dosyasında sır yok.

**2. İlk kontrollü kurulum:** GitHub'daki güncel PR HEAD ve aynı SHA CI sonucu doğrulandıktan sonra yer tutucuları değiştir. Mevcut V3 kurulumu varsa otomatik üzerine yazma.

~~~powershell
$ErrorActionPreference = 'Stop'
$origin = 'https://github.com/hamdkose-ctrl/Jarvis-V3.git'
$branch = '<authorized-branch>'
$approved = '<40-char-ci-passed-head>'
if ($approved -cnotmatch '^[0-9a-f]{40}$' -or $branch -notmatch '^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$') { throw 'Set approved branch and SHA' }
$python = (& py -3.14 -c "import sys; print(sys.executable)").Trim()
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Python missing' }
& $python -I -c "import sys,struct,sysconfig,platform; assert sys.platform=='win32' and sys.implementation.name=='cpython' and sys.version_info[:3]==(3,14,11) and struct.calcsize('P')==8 and platform.machine().lower() in ('amd64','x86_64') and not sysconfig.get_config_var('Py_GIL_DISABLED')"
if ($LASTEXITCODE -ne 0) { throw 'Wrong Python runtime' }
$uv = (Get-Command uv.exe -CommandType Application | Select-Object -First 1).Source
$uvVersion = & $uv --version
if ($LASTEXITCODE -ne 0 -or $uvVersion -notmatch '^uv 0\.13\.13(\s|$)') { throw 'Wrong uv version' }
$root = Join-Path $env:LOCALAPPDATA 'Jarvis-V3-PC-Acceptance'
$task = 'Jarvis V3 PC Acceptance Watcher'
if ((Test-Path -LiteralPath $root) -or (Get-ScheduledTask -TaskName $task -TaskPath '\' -ErrorAction SilentlyContinue)) { throw 'Existing V3 installation: inspect first' }
$remote = & git ls-remote --exit-code $origin "refs/heads/$branch"
if ($LASTEXITCODE -ne 0 -or $remote -cne ($approved + [char]9 + "refs/heads/$branch")) { throw 'Approved SHA is not current' }
$source = Join-Path $env:TEMP ('jarvis-v3-setup-' + [guid]::NewGuid().ToString('N'))
& git -c core.hooksPath=NUL clone --depth 1 --single-branch --branch $branch $origin $source
if ($LASTEXITCODE -ne 0) { throw 'Clone failed' }
$actual = & git -C $source rev-parse HEAD
if ($LASTEXITCODE -ne 0 -or $actual -cne $approved) { throw 'Wrong checkout SHA' }
$dirty = & git -C $source status --porcelain=v1 --untracked-files=all
if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'Dirty checkout' }
New-Item -ItemType Directory -Path $root | Out-Null
$watcher = Join-Path $root 'pc_watcher.py'
Copy-Item -LiteralPath (Join-Path $source 'scripts\pc_watcher.py') -Destination $watcher
if ((Get-FileHash -LiteralPath $watcher -Algorithm SHA256).Hash -cne (Get-FileHash -LiteralPath (Join-Path $source 'scripts\pc_watcher.py') -Algorithm SHA256).Hash) { throw 'Watcher copy mismatch' }
$approved | Set-Content -LiteralPath (Join-Path $root 'installed-source-sha.txt') -Encoding ascii
~~~

Watcher'sız yeni checkout kendi dış Watcher'ını otomatik güncellemez. Kaynak değişirse yeni CI, bağımsız inceleme ve kontrollü yeniden kurulum; önceki kanıt korunur. Kurulum için oluşturulan benzersiz geçici clone inceleme sonrası kullanıcı tarafından kaldırılabilir.

**3. Açık onay ve gerçek manuel deneme:** Aynı PowerShell oturumunda, adım 2 tamamlandıysa:

~~~powershell
& $python -I -c "import runpy,sys,uuid; from pathlib import Path; w=runpy.run_path(sys.argv[1]); p=Path(sys.argv[1]).parent/'request.json'; w['atomic_json'](p,{'branch':sys.argv[2],'sha':sys.argv[3],'request_id':uuid.uuid4().hex}); w['read_request'](p)" $watcher $branch $approved
if ($LASTEXITCODE -ne 0) { throw 'Approval failed' }
& $python -I $watcher --uv $uv
$code = $LASTEXITCODE
$report = Get-Content -LiteralPath (Join-Path $root "reports\$approved.json") -Raw | ConvertFrom-Json
$report | Select-Object sha,branch,request_id,attempt_id,status,duration_ms,validation,error | ConvertTo-Json -Depth 12
if ($code -ne 0 -or $report.sha -cne $approved -or $report.status -ne 'passed' -or $report.validation.exit_code -ne 0) { throw 'Physical acceptance not passed' }
~~~

Yeni commit için önce güvenilir HEAD/CI incelemesi, sonra yeni branch/SHA ve yeni request ID ile aynı onay komutu. Onaysız değişiklik çalıştırılmaz. Tekrar okunan tamamlanmış rapor yeni test sayılmaz. Gerçek yeni attempt ID, runtime, test ve dış exit code kanıtı incelenir.

**4. Periyodik çalıştırma:** İlk gerçek deneme ve kullanıcı yetkisi sonrasında. Varsayılan 5 dakika (değiştirilebilir); 25 dk toplam görev süresi, çakışma IgnoreNew. Bu geliştirme aracı ürün Scheduler'ı değildir. Yalnız açık normal kullanıcı oturumunda çalışır; SYSTEM, yükseltilmiş yetki, parola kaydı yok.

~~~powershell
$action = New-ScheduledTaskAction -Execute $python -Argument ('-I "{0}" --uv "{1}"' -f $watcher,$uv) -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 25) -StartWhenAvailable
Register-ScheduledTask -TaskName $task -TaskPath '\' -Action $action -Trigger $trigger -Principal $principal -Settings $settings
Get-ScheduledTask -TaskName $task -TaskPath '\' | Select-Object TaskName,State
Get-ScheduledTaskInfo -TaskName $task -TaskPath '\' | Select-Object LastRunTime,LastTaskResult,NextRunTime
~~~

[Microsoft tetikleyici](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasktrigger), [principal](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtaskprincipal), [ayarlar](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasksettingsset). Gerçek periyodik tekrar, çakışma, kesinti, oturum yeniden açılması, yanlış SHA, stale onay ve alt süreç temizliği iş PC'de ölçülecek. LastTaskResult tek başına kabul kanıtı değildir.

**5. Durdurma / kaldırma:** Yalnız V3 görevi; kullanıcı açık talimatıyla, kanıtları silmeden.

~~~powershell
$task = 'Jarvis V3 PC Acceptance Watcher'
Disable-ScheduledTask -TaskName $task -TaskPath '\'
Stop-ScheduledTask -TaskName $task -TaskPath '\'
Unregister-ScheduledTask -TaskName $task -TaskPath '\' -Confirm:$true
~~~

Görev ve alt süreçlerin durduğu doğrulanır. Korunacak raporlar ayrı yerel kanıt alanına alınmadan ve kullanıcı izin vermeden kurulum klasörü silinmez. V2'ye dokunma. Bu adımlar henüz fiziksel cihazda uygulanmamıştır.
