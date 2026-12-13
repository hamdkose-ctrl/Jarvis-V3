# Jarvis 07 — bağımsız ses deney hazırlığı

13 Aralık 2026. İncelenen main: `c2d2e89796ec80f66690083980d6ab5283663903`. PR #16 ve #18 açıkken hazırlanmış, depo dışında tutulmuş deney araçları. Üretim Voice, ikinci runtime veya yeni roadmap değildir. 06'nın entegrasyonu ve gerçek kabulü tamamlanmadan Jarvis koduna eklenmez.

## Kaynak ve karar notu

- SEDA v0.2 ve Tiny: https://github.com/atasoglu/seda ; https://huggingface.co/atasoglu/seda-v0.2-tiny . Model dosyaları CC BY-SA 4.0, kod Apache-2.0. Üreticinin aynı FLEURS-TR ölçümünde v0.2 fast/balanced/accurate WER %9.38 / %7.26 / %6.38; konuşma sonu medyanları 320 / 370 / 770 ms (VAD bekleme 250 ms). Normal varsayılan VAD bekleme 750 ms: <500 ms hedefi için aynen kullanma. Önce balanced ve fast; accurate kalite kontrolü, Tiny düşük cihaz yükü kontrolü. Değerler Jarvis ölçümü değildir.
- Mihu v2: https://huggingface.co/mihuai/turkish-stt-66m-v2 . 10.06% standart WER; 6.21% Damga normalizasyonu, birbirine eşit değil. Model özel topluluk lisanslı. Önceki v1 lisansında 500 bin USD yıllık gelir sınırı, atıf ve dağıtım kısıtları var: https://huggingface.co/mihuai/turkish-stt/blob/main/LICENSE . V2'nin tam lisansını edinip doğrulamadan dağıtım kararı alma. Paket ilk kullanımda ağırlık indirir; deneyde varsayılan model sürümü ve hash ayrıca kaydedilmeli.
- ufakzeka-kulak: https://huggingface.co/ufakai/ufakzeka-kulak . Apache-2.0, çevrimdışı klip referansı; TDT INT8 ve CTC için farklı ön işleme var. Bu pakette adapter yok; gerçek kaynakla sonraki karşılaştırma. Dosya WER ile gerçek endpoint gecikmesi ayrı.
- SEDA TTS: https://huggingface.co/atasoglu/seda-tts-v0.1 . ONNX Runtime, akışlı parça üretimi, tek sentetik ses ve duygular. Apache-2.0; eğitim sesi Ahenk TTS CC BY 4.0 atfı gerekli. Model yerel dizininden yüklenir.
- Antalia-2 Mini: https://huggingface.co/cloud0day3/antalia-mini . Apache-2.0, tek sentetik erkek sesi, 48 kHz, 7.62M parametre. Önemli ayrım: resmi Python paketi PyTorch kullanıyor, ONNX tarayıcı demosu Python ONNX adapter kanıtı değil. Ayrı deney ortamında CPU paketi doğrulanmalı; üretim bağımlılığına otomatik eklenmez. Model ilk kullanımda indirilebilir.
- Sherpa-ONNX: https://pypi.org/project/sherpa-onnx/ . 2.0.4 CPython 3.14 Windows x64 wheel mevcut; paketin varlığı import/çalışma veya seçilen model uyumu kanıtı değildir. SEDA'nın bağımlılık çözümlemesini temiz ortamda doğrula; en yeni sürümü sırf yeni diye zorlama.

## Çalıştırma (isteğe bağlı, henüz gerçek Windows/model çalıştırması yapılmadı)

Dosyalar stdlib ile ölçüm testini çalıştırır. Model deneyleri ayrı, geçici Windows CPython 3.14 x64 ortamında, kullanıcı seçimi ile kurulur. Paket ve model sürümleri, ağırlık hash'i, cihaz/işletim sistemi ve pip freeze kaydedilir. Kaynak lisansları kontrol edilmeden ağırlık indirip dağıtma. Kullanıcı özel ses kayıtları depoya girmez. Aşağıdaki komutlar üretim ortamını değiştirmemelidir.

```powershell
python -m unittest -v
# SEDA deney ortamında: sedalib (STT), sedalib[tts] (TTS)
# Mihu deney ortamında: turkish-stt (v2 sürümünü sabitle)
# Antalia deney ortamında: antalia-mini (CPU, bağımlılıklarını doğrula)
python voice_probe.py manifest.json --engine seda --model atasoglu/seda-v0.2 --revision <40-karakter-model-commit> --mode balanced --pause 0.25 > seda-balanced.json
python voice_probe.py manifest.json --engine seda --model atasoglu/seda-v0.2 --revision <40-karakter-model-commit> --mode fast --pause 0.25 > seda-fast.json
python voice_probe.py manifest.json --engine mihu > mihu-file.json
python tts_probe.py tts_texts.json --engine seda --model-dir <yerel-model-dizini> --wav-dir seda-samples > seda-tts.json
python tts_probe.py tts_texts.json --engine antalia --wav-dir antalia-samples > antalia-tts.json
```

Manifest örnek şemadır; WAV dosyaları dahil değildir. Gerçek, izinli konuşmacıdan 16 kHz mono PCM16 kayıt alın; konuşma bitişini WAV içinde elle etiketleyin ve en az bir saniyelik gerçek kayıt kuyruğu bırakın. Sessizlik/gürültü örneklerinde reference boş, speech_end_s null. Örnek cümleler kabul holdout'u değildir; bağımsız, ezberlenmemiş komutlar, farklı kişilerin konuşması, doğal duraklama, olumsuzlama, sayılar, farklı cihazlar, gürültü, TTS yankısı ve seslenmeyen ortam eklenmeli. Kritik doğru hedef ve argüman ayrıca Brain/Core üzerinden ölçülür. En az 100 bağımsız kritik deneme olmadan %99 hedefi anlamlı biçimde gözlenmez; 100/100 de güvenilirlik garantisi değildir.

SEDA probe gerçek zaman hızında WAV besler, doğal endpoint'i ve p50/p95'i ölçer; erken bölünme/EOF flush doğal endpoint başarısı sayılmaz. Mihu şu anda sadece offline doğruluk karşılaştırması; süreleri STT endpoint olarak kullanma. WER basit Türkçe harf ve noktalama normalizasyonudur, sayısal sözcük dönüşümü yapmaz. Kritik birebir transkript sayısı semantik başarı değildir. Ham transkript JSON'a yazılmaz. TTS probe ilk üretilen boş olmayan PCM parçasını ve üretim süresini ölçer, fiziksel hoparlör gecikmesini ölçmez. Ses dosyaları sadece açık `--wav-dir` seçimiyle yazılır; dinleme kullanıcıya aittir. Model probe'ları bu ortamda çalıştırılmadı; API'ler kaynak dokümana dayanır.

## Entegrasyon sınırı (06 kabulü sonrası güncel koda göre)

`RequestOrigin` zaten `RequestSource.VOICE` ve ortak Request sözleşmesine sahip. Final STT metni aynı profil/session ve ortak girişten geçmeli; partial/echo doğrudan etki üretemez. CLI'deki eski `asyncio.run` çevrimi ve Memory çağrıları henüz eşzamanlı ses akışına uygunluğu kanıtlamıyor; 06/02–05 birleşiminden sonra ortak session girişini yeniden incele. İkinci Brain veya Core oluşturma. İlk gerçek mikrofon başlangıcı için kullanıcı kontrollü konuşma (push-to-talk) uygun aday; wake word zorunlu değil. Ses nesnesinin iptali istek iptali değil; playback kimliğiyle geç chunk reddi ve mute/unmute. TTS arızasında yazılı sonuç, doğrulanmış Worker makbuzu ve görev devamı korunur. Minimal UI gerçek Voice/session durumundan okunur, ayrı karakter veya yürütme yetkisi yok.

Gerçek Windows kabulünde ayrı ayrı STT bitiş→final, Brain kararı, Core/Worker sonucu, TTS ilk duyulur ses, barge-in→fiziksel sessizlik, p50/p95, gürültü ve yankı yanlış tetikleme; normal cihaz CPU/RAM ve boşta CPU. 07.5 %99 kritik komut, STT <500 ms, ses kesme <200 ms deney hedefleri. Bunların hiçbiri bu paket ile PASS sayılmaz. Uzun görev sırasında iletişim 10'da yeniden kabul edilir. Mevcut AGENTS/ARCHITECTURE/ROADMAP/PROGRESS bağlayıcıdır.

## İkinci hazırlık — 07.1/07.2 eşzamanlılık sözleşmesi

İncelenen main değişmedi: `c2d2e89796ec80f66690083980d6ab5283663903`. #16 açık, #18 güncel baş `14111347f4a40baa2d190c8656d817db794c324d`; bu dalın text_session fonksiyonu hâlâ yazılı RequestOrigin ve asyncio.run kullanıyor. Üretim entegrasyonundan önce 06'nın son birleşmiş ortak girişini yeniden doğrula. Aktif PROGRESS kartına ve diğer ajanların dallarına dokunulmadı.

`voice_contract_candidate.py` üretim dışı, bağımsız sınır adayıdır. Gerçek cihaz adaptörü değildir. Tek Voice sahibinin içinde kullanılabilecek iki küçük parça: push-to-talk capture kimliği (yalnız açıkça bırakılmış, bozulmamış yakalamanın tek final metni; profile/session ayrımı; partial/boş/eski sonuç yok) ve seçili tek ses kimliğine bağlı PCM16 playback buffer (sınırlı kuyruk, geri basınç, mute, eski TTS chunk/finish/stop reddi, yeni cevabı eski callback kapatamaz). Buffer boyutu ses tamponu tasarım parametresidir, RAM kotası değildir. Deneyde 200 ms varsayılan kuyruk kullanıldı; gerçek ses kesme hedefini tek başına karşılamaz, cihaz ölçümüne göre ayarlanmalıdır. Barge-in yalnız ses sınırını değiştirir; hiçbir Goal/Worker iptal çağrısı yoktur.

Bu adayın gerçek driver callback'i, cihazda önceden teslim edilmiş tamponu kesme/abort işlemi, kaynak temizliği ve thread/CPU profili ayrıca uygulanmalı/ölçülmelidir. `render` sonucu duyulmuş ses kanıtı değildir. Python kilidi ve bellek tahsisi gerçek zamanlı callback için henüz doğrulanmadı; gerekirse gerçek driver yaklaşımıyla değiştir. CaptureGate yalnız kullanıcı kontrollü tek utterance deneyi içindir; VAD/echo, otomatik endpoint ve wake word kabulünü kanıtlamaz. `FinalSpeech` doğrudan yetki değildir; 06 sonrası tek ortak RequestOrigin/Memory/Brain/Core yolunda doğrulanır. Persona/UI, cihaz adaptörü, gerçek model ve entegrasyon henüz yok.

Yerel stdlib testleri: `python -m unittest discover -v` 19/19 PASS (5 önceki ölçüm testi, 14 yeni sınır testi). Linux container; Windows, gerçek STT/TTS, hoparlör, ses kesme süresi veya gerçek görev devamı ölçümü değildir. Üretim CI çalıştırılmadı; 07 tamamlandı sayılmadı.

Kaynak kontrolü: SEDA'nın gerçek API'sinde PTT release ile `end_utterance()` çağrısı veya ayrı `cut()` / `utterance.finalize()` kullanılabilir; ikincisi final beklerken yeni capture almayı destekleyebilir. https://github.com/atasoglu/seda . Fiziksel hoparlör tarafında sounddevice RawOutputStream için kendi stream abort/stop yaşam döngüsü kullanılmalı; global sounddevice.stop() bu stream'i durdurmaz. https://python-sounddevice.readthedocs.io/en/latest/api/streams.html .

## Üçüncü hazırlık — 07.3 görünüm ve 07.4 Request sınırı

13 Aralık 2026. Main `af70c79e73c9558a9746b36da66980518d2d1a89`; #18 artık açık PR listesinde değil, #16 (06.1) açık. Main PROGRESS 06 aktif, gerçek Worker/cihaz kabulü halen açık. `__main__.py` text_session içinde boş katalog, TEXT origin ve asyncio.run var; Worker çağrısı yok. Bu nedenle üretim Voice/UI entegrasyonu veya başka ajanın aktif kaydına yazma yapılmadı.

`conversation_view_candidate.py`: Tk/ttk (stdlib, aday, bağlayıcı UI seçimi değil) ile ana pencereye gömülebilen tek konuşma görünümü. Kendi mainloop'u, sahte cevap/Brain, görev yöneticisi, ikinci veritabanı veya izin otoritesi yoktur. Gerçek session owner'dan tam, kapsamı doğrulanmış, artan revizyonlu snapshot alır. Tek JARVIS kimliği; cevap ve hatayı değiştirmeden gösterir. Eşzamanlı dinleme/çalışma gibi gerçek durumların hepsi görünür, ses yoksa yazılı giriş kalır. Konuşmayı başlat/bitir, sesi kes, mute/unmute ayrı tipli kontroller; düğmeler görev iptal etmez ve yerel olarak başarı üretmez. Gönder düğmesi yalnız ortak giriş callback'ine metni olduğu gibi iletir; enqueue reddinde taslak kalır. Profil/oturum değişiminde owner eski view'i yok eder ve yeni scope açar. GUI thread'e snapshot iletimi, nonblocking callback, gerçek Memory geçmişi, voice cihazlarının ayrı hata durumları, gerçek persona/tercih sunumu ve Windows kullanım testi entegrasyonda gereklidir. Büyük geçmişin tamamını her güncellemede yeniden çizmek yerine bounded görünüm ve gerçek yük testi 07 entegrasyonunda değerlendirilmeli; Memory kaydı kırpılmaz.

`request_from_final`: yalnız CaptureGate tarafından döndürülen finali, ortak `jarvis.request.RequestOrigin` üzerinden VOICE Request'e çeviren aday. Sahip/scope trusted origin'den; başka profile/session veya TEXT origin reddedilir. Semantik yorumlama, yetki, katalog veya Worker çağrısı yok. Bir final nesnesinden yalnız bir Request üretilir (eşzamanlı claim kilidi ve sabit request kimliği). Ortak session sahibi kalıcı/yeniden teslim edilen isteklerin idempotent dispatch sorumluluğunu korur; yardımcı fonksiyon kalıcı replay store değildir. `check_request_boundary.py` mevcut gerçek Request sözleşmesine bağlı ayrı testtir; ikinci sözleşme kopyası pakete eklenmemiştir. Üretim entegrasyonundan önce güncel 06 HEAD ile yeniden doğrula:

```powershell
$env:PYTHONPATH = 'C:\path\to\Jarvis-V3\src'
python check_request_boundary.py
python -m unittest discover -v
```

Kanıt: Linux, CPython 3.13.5, Tk 8.6, sanal X ekranında `xvfb-run -a python -m unittest discover -v`: 29/29 PASS (önceki 19, yeni 6 görünüm sınır testi + 4 gerçek Tk widget testi); fiziksel Windows UI kabulü değil. Ayrıca gerçek main `request.py` blob `3e40c350ea735dea8747ce74537a1e47e37a19bf` kaynak içeriği ayrı geçici ortamda git hash-object ile birebir doğrulandı, `PYTHONPATH` ile `python check_request_boundary.py`: 3/3 PASS. Bu yalnız Request paritesi; Brain/Core/Worker uçtan uca paritesi, fiziksel ses, model, persona kabulü, Windows CI ve merge yapılmadı. 07 kapanmış değildir. Sonraki kesin adım: 06 gerçek kabulü ve merge başını doğrula, tek ortak session girişini mevcut koddan çıkar/yeniden kullan, gerçek mikrofon ve STT adaylarını izole Windows ortamında karşılaştır, sonra 07.1–07.5 sırasıyla üretime bağla. Bu hazırlık ayrı roadmap veya üretim PR'ı değildir.

## Dördüncü hazırlık — gerçek cihaz deney komutları ve kapanış koşulları

13 Aralık 2026. İncelenen main `af70c79e73c9558a9746b36da66980518d2d1a89`; #16 (06.1) hâlâ açık, #25 (09 hazırlık) ayrı iş. 06 kabulü yok. Üretim kodu, diğer ajanların kayıtları ve dalları değişmedi. Aşağıdaki araçlar doğrudan deney içindir; Jarvis görevlerini çalıştırmaz, ikinci runtime/otorite değildir.

### Yeni dosya ve davranış

- `live_device_probe.py`: PortAudio/sounddevice üzerinden açıkça seçilmiş mikrofonu mono PCM16, 16 kHz ve kısa bloklarla okur; SEDA akışına besler. Kullanıcı Enter ile başlatır/bitirir. VAD segmentleri tek açık konuşma oturumu içinde birleştirilir; taşma/eksik blokta final gönderilmez. Sessizliğin tanınması gerçek model testinde doğrulanmalı. Girdiler yalnız yerelde bellekte kalır, transkript veya WAV dosyası yazılmaz. Model klasörü dosyalarının SHA-256 parmak izi, paket sürümleri ve seçilmiş cihaz rapora eklenir.
- TTS deneyinde yerel SEDA sentetik sesi, aynı kuyruk ve geri basınç sınırından, gerçek RawOutputStream callback'ine akıtılır. Ölçümlü otomatik kesme seçeneği yalnız ilgili stream'i abort eder. Eski callback'in yeni sesi tüketmesini engelleyen generation-scoped `render_for` düzeltildi. Üretici hatası, bozuk PCM, boş ses, zaman aşımı veya kesmenin hiç gerçekleşmemesi başarılı cihaz sonucu değildir. Bu bir fiziksel sürücü deneyidir, entegre barge-in/mute kabulü değil; yerel model native çağrısının iptal süresi ayrıca ölçülmeli. Fiziksel sessizlik ve ilk duyulan ses alanları bağımsız akustik ölçüm olmadan null kalır.
- `voice_probe.py` artık ufakzeka-kulak INT8 TDT ve CTC dosya karşılaştırmasını da destekler; model kartının gain=8 ve CTC pad gereksinimlerine göre yerel dosyaları kullanır. Streaming modeli değildir; doğal VAD gecikmesi raporlanmaz. Mihu v2 dosya deneyi ve Antalia/SEDA TTS dosya üretimi önceki araçlarda korunur.
- `summary` aynı model dosyaları, cihaz, paket, işletim sistemi ve parametre kombinasyonundaki cihaz raporlarının p50/p95 değerlerini (nearest rank) ve ölçülemeyen sayısını verir. Farklı konfigürasyonları birleştirmez. Gerçek semantik/Windows etki doğruluğunu transkript doğruluğundan türetmez. Ham ses, profil, hesap veya kullanıcı metni Git'e yazılmamalı.

Kaynaklar: SEDA'nın streaming, VAD, PTT ve yerel model/TTS API'si https://github.com/atasoglu/seda ; PortAudio RawInputStream/RawOutputStream API'si https://python-sounddevice.readthedocs.io/en/latest/api/streams.html ; ufakzeka model kartı ve atıf https://huggingface.co/ufakai/ufakzeka-kulak . Model API'leri kaynak üzerinden incelendi, kurulum ve native çağrılar bu ortamda denenmedi.

### Windows'ta deney sırası

Önce CPython 3.14 x64 ayrı deney ortamında paket çözümlemesi, lisans ve sabit model revizyonu doğrulanır. Bu pakette otomatik indirme/kurulum yoktur. Örneğin SEDA için `sedalib[tts]`, sounddevice ve NumPy bağımlılıkları ilgili deney ortamına seçilip sürümleri kaydedilir. Mihu, Antalia, ufakzeka farklı bağımlılık ortamlarında denenebilir; üretim paket kilidine kazanan doğrulanmadan hiçbir aday eklenmez. Model klasörü sadece doğrulanmış ilgili model dosyalarını içermeli. PowerShell'de gerçek yolları ve cihaz numaralarını kullan:

```powershell
python live_device_probe.py devices
python live_device_probe.py mic --model-dir 'C:\models\seda-v0.2' --device 1 --mode balanced --pause 0.25 --reference 'Bugün hava nasıl' > mic-01.json
python live_device_probe.py speaker --model-dir 'C:\models\seda-tts-v0.1' --device 3 > speaker-01.json
python live_device_probe.py speaker --model-dir 'C:\models\seda-tts-v0.1' --device 3 --cut-after-ms 150 > cut-01.json
python live_device_probe.py summary mic-01.json mic-02.json
python voice_probe.py manifest.json --engine kulak --model-dir 'C:\models\ufakzeka-kulak' --decoder tdt > kulak-tdt.json
python voice_probe.py manifest.json --engine kulak --model-dir 'C:\models\ufakzeka-kulak' --decoder ctc > kulak-ctc.json
```

`--reference` için yalnız özel olmayan test cümlesi kullanılmalı. İkinci mikrofon raporunu ayrı gerçek tekrar ile oluştur; örnek cihaz indeksleri gerçek cihaz iddiası değil. `mic` ölçümü bırakmanın worker tarafından görülmesinden final metne kadardır; akustik konuşma sonu gecikmesi değildir. VAD doğal endpoint ölçümü WAV replay'de bağımsız etiketle yapılır; fiziksel akustik p50/p95 için ayrıca bağımsız ses zamanlaması gerekir. TTS kesme deneyi ilk cihaz handoff'undan sonra istenen kesmeyi uygular; API dönüşü akustik kesilme kanıtı değildir. CLI işlem sonlandırma ve bekleme süreleri deney korumalarıdır, üretim performans sınırı değil. Gerçek cihazın takılması/driver abort hatası üretim entegrasyonunda ayrıca sınanmalıdır.

### Üretime geçiş için kabul haritası (ROADMAP 07.1–07.5)

| Alt görev | Hazırlık kanıtı | 06 sonrasında gerekli gerçek kabul |
|---|---|---|
| 07.1 | STT karşılaştırma araçları + capture kimliği + fiziksel mikrofon komutu | Aynı doğal Türkçe corpus üzerinde aday karşılaştırması, cihaz seçimi, VAD, PTT, yanlış tetikleme ve gürültü/yankı; seçili adapter ortak Voice sahibinde |
| 07.2 | Tek ses tamponu + gerçek hoparlör deney komutu + generation/abort regresyonları | Antalia/SEDA dinleme, tek etkin ses kimliği, fiziksel barge-in, mute/unmute, hata durumunda işin/yazının devamı; üretim ses sahibi |
| 07.3 | Tk görünüm adayı, typed controls, snapshot regresyonları | Güncel session/Memory ile aynı konuşma; tekrar açmada aynı geçmiş, doğru gerçek durumlar, persona ve tercihler; Windows UI testi |
| 07.4 | Gerçek Request sözleşmesinde üç sınır testi | 06'nın son birleşmiş kodunda tek ortak ingress; text/voice/UI aynı Brain/Core/Worker ve aynı gerçek makbuz; eski TTS, yanlış profil ve sesi kesme sırasında bağımsız işin devamı |
| 07.5 | WAV ve cihaz raporları, WER ve p50/p95 araçları | Normal Windows cihazda gerçek mikrofon/hoparlör, kritik komut doğruluğu, doğal STT endpoint, fiziksel kesme, CPU/RAM, boşta yük ve kullanıcı testi; güncel PR SHA Windows acceptance ve `validation.exit_code=0` |

Sonraki kesin işlem: #16 ve 06.2–06.4 gerçek kabulü ile birleşmiş SHA'yı kontrol et; aktif 07.1 kartını ancak sahiplik uygunken güncelle. Adayları aynı veriyle gerçek Windows'ta ölç, üretim seçimini kanıta göre yap. Tek ortak girişin gerçek kodunu ve Worker makbuzunu incele, sonra Voice/Persona/UI'ı aynı akışa bağla. 07.4 için ikinci Brain/Core veya geçici uygulama kurma. 08'e geçme, merge için kullanıcı onayı şart.

**Bu paket testi:** Linux CPython 3.13.5, Xvfb/Tk 8.6, `xvfb-run -a python -m unittest discover -q`: 41/41 geçti (12 yeni deney/ölçüm testi; fake audio driver, gerçek GUI widget'ları ve ölçüm mantığı). Exact main Request blob `3e40c350ea735dea8747ce74537a1e47e37a19bf` üzerinde `PYTHONPATH=... python check_request_boundary.py`: 3/3 geçti. Toplam 44/44 hazırlık testi, Windows CI veya canlı model/gerçek cihaz kanıtı değildir. Bu container'da ses cihazı ve sedalib, sounddevice, Mihu, Antalia, Sherpa-ONNX, ONNX Runtime kurulu değil. Yeni fiziksel sürücü komutları ile ufakzeka inference gerçek ortamda **ÖLÇÜLEMEDİ**. Üretim entegrasyonu, gerçek cihaz ve kullanıcı kabulü açık; 07 aşaması tamamlanmadı.


## PR #29 öz denetimi ve düzeltme

- RED: gerçek Request kaynağıyla ardışık/yarışan final dönüşümü iki Request üretti; sahte sürücüde bırakmayla çakışan okuma kayboldu, yalnız ilk blok varsa final oluşmadı; ilk ses öncesi timeout no_audio olarak raporlandı. Beş başarısız kontrol (4 failure, 1 error). GREEN: aynı kontroller ve tüm hazırlık paketi Linux CPython 3.13.5 + Xvfb/Tk üzerinde 43/43 + exact Request blob `3e40c350ea735dea8747ce74537a1e47e37a19bf` ile 5/5 PASS. Yeni regresyonlar dahil 48 test.
- Bırakma esnasında başlamış tek blok tamamlanır; yeni blok okunmaz. Bloklayan deney sürücüsünde bırakmayı aşan en çok bir istek bloğu (20 ms, cihaz gecikmesi hariç) olabilir; üretimde gerçek capture zaman damgası ve iptal sınırı ayrıca doğrulanır. Taşma/eksik blok hâlâ finali engeller.
- Final nesnesi sabit Request kimliği ve atomik tek claim taşır. Yanlış origin başarılı claim'i tüketmez. Bu tek nesne sınırıdır; ortak session/kalıcı yeniden teslim idempotansı üretim entegrasyonunun görevidir.
- Timeout kök nedeni boş ses olarak ezilmez; üreticinin durup durmadığı ayrı raporlanır. Fiziksel sessizlik kanıtı değildir.
- `tests/test_voice_preparation.py` bütün 48 testi ortak keşfe ekler; `scripts/validate_windows.py` 48 gerçek test kimliğini zorunlu kılar, mevcut skip politikası korunur. Bu taslak dalda ortak kabul dosyası değişti; 06 ve sonraki dallarla entegrasyonda gereklilikler kaybedilmeden uzlaştırılmalıdır. GitHub exact HEAD raporu yeni baş için ayrıca okunur.
- 06 kabulü, canlı STT/TTS, gerçek mikrofon/hoparlör, gerçek görev devamı, tek üretim giriş ve Persona/Memory entegrasyonu halen açık. 07 tamamlanmadı; merge yok.

## İkinci öz denetim — final kimliği, endpoint ve bağımsız cihaz durumları

- Final yalnız CaptureGate tarafından oluşturulur; copy/deepcopy aynı yerel handle'ı döndürür, dataclasses.replace ve doğrudan oluşturma reddedilir. Tek claim kilidi ve Request kimliği korunur. Bu Python içi sözleşmedir, saldırgan kod veya kalıcı yeniden teslim için güvenlik sınırı değildir; ortak Core/session dispatch kabulü halen gereklidir.
- SEDA replay doğal endpoint kararı hem tüketilmiş örneklerin ses zamanına hem gerçek geçen süreye bağlıdır. Yavaş inference erken kesmeyi geçerli gecikmeye dönüştüremez; boş endpoint dahil fazladan bölünme ve EOF flush geçersiz ölçümdür. Rapor artık natural_endpoint_events alanını (boşlar dahil) kullanır. Gerçek akustik/model testi değildir.
- Mikrofon ve hoparlör kullanılabilirliği ayrıldı. Tek cihaz arızası diğerinin kontrollerini veya yazılı girişi kapatmaz. Açık capture ve aktif konuşma hata durumunda da sonlandırılabilir. UI yalnız tipli kontroller gönderir, gerçek iş durumunu değiştirmez.
- RED: 28 hedef testte 4 failure, 2 error (eski kod). GREEN: CPython 3.13.5 Linux/Xvfb, gerçek Request blob 3e40c350ea735dea8747ce74537a1e47e37a19bf, 55/55 tüm hazırlık testi, 0 skip. Yedi yeni test ortak Windows kabulünde zorunlu. Windows yeni SHA raporu ve gerçek 06 entegrasyonu/cihaz/model kabulü ayrıca doğrulanır. Önceki exact SHA 009e49792e18cfe4ff7b5dbe8117c4101bde6317 Windows CI: 192 test, 191 başarılı, 1 beklenen skip, 48 hazırlık testi, exit_code=0 (run 49055443036).
