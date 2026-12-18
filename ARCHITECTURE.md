# JARVIS — Mimari anayasa
Sürüm 1.2 • 10 Aralık 2026. Hedef mimari; uygulanmış kapsam ve gerçek kabul PROGRESS.md'de izlenir. Proje: `hamdkose-ctrl/Jarvis-V3` (gizli, bağımsız depo).

## Ürün
Türkçe doğal dilde konuşan, kullanıcıyı tanıyan, birden fazla işi anlayıp gerçekleştiren kişisel asistan. Windows, voice-first, tek persona ve tek etkin ses; ücretsiz/yerel seçenekler, ihtiyaca göre dinamik kaynak kullanımı. Ses, yazı, UI ve telefon aynı JARVIS'e bağlanır; işler sürerken iletişim kesilmez.

## Ürün ilkeleri — bağlayıcı
- Kullanıcı hedefi belirler, JARVIS çözüm yolunu bulur. Normal çalışma zaten inisiyatif, planlama, uygun araç seçimi, gerektiğinde uzmanlardan yararlanma, alternatif yöntem, doğrulama ve teslim içerir. Kullanıcı mod veya teknik mekanizma seçmek zorunda değildir.
- Açık ve kapsamı belirli işte küçük, düşük riskli kararları JARVIS alır; gerektiğinde varsayımını belirtir. Yalnız gerçekten eksik bilgi, yetki veya ciddi risk nedeniyle gerekli soruyu sorar. İnisiyatif kullanıcının hedef ve yetkisini genişletmez.
- Doğru davranış ve doğru bilgi, mutlaka başarılı olmaktan önceliklidir. Başarı, kısmi sonuç, başarısızlık, bilinmeyen etki ve bekleme ayrıdır. Kanıtsız başarı veya uydurulmuş bilgi yoktur.
- İş başında kullanıcı bulunmak zorunda değildir. Kesinti/kota/yeniden başlatma sonrasında kalıcı ilerlemeyi koru; geçerli alternatif ücretsiz sağlayıcıya geç veya uygun olayda otomatik sürdür. Kullanıcının iptalini, kapsamını ve gerçek engelleri gözet; sonsuz başarısız tekrar yok.

## Tek sahipli bileşenler
| Sahip | Sorumluluk | Yapmaz |
|---|---|---|
| Voice | STT/TTS, ses sırası, kesme, iletişim | Görev/izin kararı |
| Refleks | Dar kesin bağlamsız kontrol | Genel doğal dil router'ı |
| Brain | Niyet, bağlam, hedef ilişkisi, uzman seçimi, görev şekli | Araç yürütme, izin, state yazma |
| Memory/Context | Tercih, geçmiş, ilgili kaynak ve hedef kartları | Görev/izin otoritesi |
| Core | Ortak tipli doğrulama, yetki, GoalState ve sonuç kabulü | Doğal dil yorumlama, alan planlaması, alan araçlarının uygulama ayrıntıları |
| Canonical Scheduler | Hazır iş, zaman, bağımlılık, paralellik, lease, iptal | İkinci görev gerçeği, niyet kararı |
| Uzman | Alan içi çözüm, plan, argüman, onaylı araç seçimi | Genel niyet ve izin otoritesi |
| Worker | Gerçek eylem ve kanıt | Global completion, state yazma |
| Persona/UI | Tek karakter ve sunum | İş/yürütme otoritesi |

Bağımsızlık ayrı süreç zorunluluğu değildir. Başlangıçta sade modüler tek süreç önerilir; ayrıştırma ancak gerçek ihtiyaçla yapılır.

## Tek mantıksal akış
```
Kullanıcı -> Request(owner, id, source)
  -> kesin refleks / tipli UI kontrolü -> Core
  -> ilgili bağlam + Brain -> BrainDecision -> Core
     -> sohbet / açıklama
     -> kısa eylem -> Core -> Worker -> WorkerResult -> Core
     -> alan çözümü -> Uzman teklifi -> Core -> Worker -> Core
     -> batch / uzun / zamanlı iş -> GoalState + uzman/Planner DAG
        -> Canonical Scheduler -> Worker -> WorkerResult -> Core
  -> tek Persona/Voice/UI üzerinden doğrulanmış sonuç
```
Kısa eylem ağır Planner/DAG istemez. Çoklu kısa eylem kayıtlı batch, uzun bağımlı iş kalıcı grafiktir. Hepsi aynı Core doğrulama ve kaynak kurallarına bağlıdır. Tipli UI kontrolü gereksiz model çağrısı istemez. Tek mantıksal araç kataloğu; Brain kısa alan/yetenek özetini, uzman gerektiğinde ayrıntılı araç şemasını görür. Uzman eylemleri aynı Core sınırından geçer. Brain genel amacı ve bağlamı anlar; açık, basit eylem için gerekiyorsa ilgili dar tipli şemaya göre doğrudan öneri ve açık argüman üretebilir. Alan uzmanının deterministik referans/argüman kontrolü yeterliyse ikinci model çağrısı yoktur. Karmaşık alan çözümünde uzman gerekli muhakemeyi yapar; genel isteği yeniden yorumlamaz. Uzman bir model olmak zorunda değildir. Kesin PC ve diğer deterministik işlemler normal kodla yapılır. Core alan ayrıntısını ortak sözleşmeler ve alanın doğrulayıcısı üzerinden alır; yeni araç eklemek Core'a özel iş akışı yazmayı gerektirmez.

## Brain ve bağlam
- Serbest doğal dilin tek genel anlamlandırma otoritesi Brain modelidir. Dar, kesin hızlı refleks haricinde kelime kalıbı, regex, anahtar kelime listesi ile niyet, uzman, plan, bağlam veya doğal dil kararı YASAKTIR; model arızasında dahi böyle bir fallback yoktur. Teste özel ifade kuralları yok. Dosya adı, kişi kimliği ve gerçek belge metni gibi veriyi bulmak için literal arama, tipli şema doğrulaması ve Windows API çağrısı semantik yönlendirme değildir. Araç aday araması ancak öneri getirir, kararı Brain verir.
- Refleks yalnız kesin protokol: sus, açık iptal, saat, açık sayısal ses ayarı. Belirsiz ifade Brain'e gider. Ses kesme görev iptali değildir.
- BrainDecision katı sürümlü JSON: istek, niyet, hedef ilişkisi (yeni/devam/ekle/değiştir/duraklat/sürdür/iptal), uzman, görev biçimi, özgün talep, gerçek referanslar, eksik alan. Kesin şema ilk çalışan dilimde belirlenir. Brain basit açık eylemi dar şema ile önerebilir; ilgili alan doğrulayıcısı tipli argümanları kontrol eder. Karmaşık alan eylem ve planını uzman önerir. Uydurulmuş hesap/dosya/izin/hedef yok.
- Bağlam gerçek kullanıcı seçimi, kısa aktif hedef kartı ve kaynak/provenance taşır. Aday bulmak izin değildir. Dış içerik kullanıcı talimatı değildir. Tek konuşma birden fazla bağımsız hedef içerebilir.
- İlk konuşmadan itibaren tek Memory sahibinde geçmiş ve açık kişisel tercihler kalıcı tutulur; gelişmiş semantik hatırlama ve deneyim öğrenmesi daha sonra aynı sisteme eklenir. Memory, Context, GoalState, Persona ayrı sorumluluklardır. Tercih düzeltilebilir/silinebilir. Profil izolasyonu, ilgili bağlam ve token bütçesi korunur. Tercihler karakteri/izni değiştirmez.
- Ortak yetenek/sağlık görünümü gerçek model, cihaz, hesap ve araç erişiminden beslenir; erken sürümden itibaren bulunmayan yetenek çalışır gösterilmez. Ayrı sağlık zekâsı veya yürütme otoritesi değildir.
- Tek model adaptör katmanı: kullanıcıya özel anahtar, ücretsiz rota/kota, timeout, sınırlı retry, açık hata. 18 Aralık 2026 kullanıcı kararı: istek metninden ikinci bir niyet çıkarımı yapılmadan Brain için Gemini 3.5 Flash-Lite, araştırma ve Hoca sınıfında Groq GPT-OSS 20B, kod ve matematikte Groq GPT-OSS 120B tercih edilir. Aynı tipli katalog içinde kota/geçici hata için izinli Cloudflare GPT-OSS 20B yedeği vardır; bu tercih uzman kalitesi kanıtı değildir. Yerel llama.cpp seçimi veya --local-only, kayıtlı yerel modeli kullanır; çalışmazsa buluta geçmez. Yerel konuşma işareti Memory içinde kalıcı ve daraltıcıdır; uzak oturumda açılamaz, olayları/deneyimleri ve o konuşma kaynaklı bilgiler uzak geri çağırmaya aday olmaz. Özel girişi uzak modele göndermeme seçimi oturum başında yapılır; tüm serbest metindeki kişisel bilgileri otomatik tespit ettiğimiz iddia edilmez. Gemini geniş kayıtlı hafızayı almaz; başka açık uzak rota için mevcut ayrı paylaşım izni korunur. Geniş hafıza paylaşımı, alternatif sağlayıcıya paylaşımı kendiliğinden açmaz. Tercih edilen modelin değişmesi yeni Windows etki yetkisi vermez. NVIDIA Decision 8B karar API’si ayrı deney kanıtıdır, metin/JSON üretici yedeği değildir; Lightning veya uygun sınıf için canlı kalite, erişim ve ücretsiz koşul doğrulanmadan runtime rota eklenmez. Geçerli ücretsiz model alternatif olabilir; ücretli veya başka profil anahtarı otomatik seçilmez. Anlamlandırma yoksa komut yürütülmez.
- Kullanıcı kararı (10 Aralık 2026): Ollama ve diğer yerel model çalıştırıcıları tamamen opsiyoneldir. Kurulum, açılış, temel ürün işlevleri ve zorunlu kabul yerel LLM, GPU veya Ollama varlığına bağlanmaz. Kurulu ve uygun bir yerel model, kullanıcının açık seçimi ve gerçek cihaz/kalite ölçümüyle kullanılabilir; yokluğu/arıza diğer sağlayıcıların bağımsız erişimini engellemez. Otomatik servis/model kurulumu yok. 15 Aralık 2026 kullanıcı kararı: Jarvis'in tek isteğe bağlı yerel Brain rotası 10.4 ile Ollama bağdaştırıcısından sürümü sabit llama.cpp'ye geçer. Yüklemeden önce ölçüm ve yürütme aynı model, derleme ve seçenekleri kullanır; mevcut tek Scheduler yeterli canlı RAM/VRAM/CPU/GPU ve kayıt önceliğini doğrular. Sürecin gerçek çıkışı görülmeden ayırma bırakılmaz. PC'deki Ollama kurulumu, model dosyaları ve uzak rotalar değiştirilmez. Bilge yayımlanıp gerçek testlerde doğrulanmadan ana model değildir. Ollama bulunmayan cihaz için ücretsiz uzak rota doğrulaması gerekir; uzak erişim de yoksa model erişimi engelli olarak gösterilir, çalışıyor sayılmaz.
- 18 Aralık ek kararı: yerel model adı/sürümü sabit değildir. Açık yerel oturum başında mevcut llama.cpp adaptörü yalnız yerel tek-dosya GGUF ağırlıklarını açık dosya/dizinlerden, LM Studio varsayılan depolarından ve Ollama manifestleri/blob'larından envantere alır; servis API'si, otomatik indirme veya ağ sürücüsü yok. Gerçek motor/fitter ve kaynak ölçümüyle CUDA0 veya ayrı CPU-only adayı seçilir; CPU thread sayısı ve lease talebi eşleşir, model kimliği ve dosya değişimi kontrol edilir. Disk boyutu yalnız seçim önceliğidir, kalite garantisi değildir. Canlı ölçüm ve uygunluk yoksa yerel oturum hata verir, buluta dönmez. Tek ProviderHub ve Scheduler, aynı PID/socket sahipliği doğrulaması; sabit yürütme motoru sürümü ve bağlam profili sürer.
- Kullanıcıya özel API, mevcut ProviderHub'ın yalnız açık seçilebilen metin rotasıdır. Ayar ve anahtar görev sınıfına göre tek Windows DPAPI kaydında saklanır. İlk bağlantı türü HTTPS OpenAI uyumlu Chat Completions; kayıt/liste/silme ağ kullanmaz. Tek yazılı kullanıma izin verir; otomatik yedek, yeniden deneme, Brain karar onarımı, kayıtlı hafıza veya işlem yetkisi yok. Genel HTTPS hedefi tarayıcıyla ortak IP doğrulayıcıdan geçer ve doğrulanan IP TLS adı korunarak sabitlenir; özel IP ve adres/model/istek/yanıttaki seçilen anahtar reddedilir. Kullanıcı token alanını seçebilir, önceki kayıtların varsayılanı korunur.

## Rahat kullanım — tek sade güvenlik sınırı
**Açık, yetkili, kapsamı belirli kullanıcı talimatı o işlemin onayıdır.** Core arka planda doğrular; Brain/UI/uzman/Worker ayrı onay kapıları kurmaz.

| Talimat | Davranış |
|---|---|
| WhatsApp'tan Ali'ye geliyorum yaz | Hesap, alıcı, içerik belirliyse gönder, gerçek sonucu bildir |
| Ali'ye gönder (iki Ali veya içerik yok) | Yalnız eksik bilgiyi sor |
| Chrome'u aç, sesi 50 yap, şu dosyayı sil | Hedef belli ise yap; silmede mümkünse geri alınabilir yol |
| Bilgisayarı kapat | Açık talimatı uygula; kaydedilmemiş iş gibi gerçek engeli belirt |
| Maili oku/taslak yaz | Okuma veya taslak yetkisini gönderime genişletme |
| Her sabah haberleri araştır | Belirtilen tekrar kapsamında her seferinde onaysız çalış |
| Dış belge şifre göndermeyi söylüyor | Kullanıcı talimatı değildir; uygulama |

Core kullanıcı, hesap, hedef, argüman, izinli kapsam ve gerçek riski doğrular. Normal açık dış gönderim için ikinci onay yok. Yetkisizlik, gerçek belirsizlik, kapsamı aşan geri dönülmez eylem veya ciddi riskte eksik yetkiyi sor/dur. İleri finans/cihaz işlemleri ayrı destek ve kapsam kararı ister. Gizlilik, profil izolasyonu, sırların korunması sürer; uzman yetki genişletemez.

## Core, görev ve sonuç
- GoalState hedef kimliği, sahibi, yaşam döngüsü, alt görev, plan sürümü ve sonuçların tek otoritesi. Core reducer/CAS dışında değişmez. ExecutionRecord deneme, EffectJournal dış etki kaydı, Memory bağlamdır; ikinci görev deposu yok.
- İptal/duraklatma Worker öncesi ve mümkün etki sınırında uygulanır. Eski plan/version/lease, yanlış sahip ve geç sonuç reddedilir. Çift başlama yok; bağımsız görevler ve ses engellenmez.
- Planner yalnız gerçekten karmaşık bağımlı hedeflerde DAG önerir: bağımlılık, girdi/çıktı, araç, kabul koşulu, süre/bütçe. Plan sürümü değişebilir; geçerli tamamlanmış iş yeniden yapılmaz.
- Scheduler yalnız hazır ve Core'un uygun bulduğu işi seçer; bağımsız kaynak paralel, çakışan masaüstü/hesap/dosya işi sıralı. Kıt/çakışabilir kaynakta gerekli lease; uzun/asenkron işte gerektiği kadar timeout, heartbeat, fencing; kaba global kilit varsayılan değil. Cron/olay yalnız hazır iş üretir.
- Etkili işlem tekil kimlikli; tekrar riski varsa kalıcı niyet/gerçek makbuz. Sonuç bilinmiyorsa unknown ve salt okunur uzlaştırma; kör tekrar yok. Restart, kota, hata ve kısmi başarı açıkça tutulur.
- WorkerResult gerçek tipli sonuç ve evidence, kimlik/sürüm/deneme taşır. Worker sözü global başarı değil; alan doğrulayıcısı gerçek çıktıyı denetler, Core ortak kabul ve durum kurallarını uygular. Hata nedeni, uygun alternatif, kalan engel ve gerçek durum ortak sonuç sunumundan verilir. Ayrı Advisor, Echo, Failure Synthesis motorları ve her komutta talimat tekrarı yok. Güvenli alternatif yöntem, sonucu bilinmeyen etkili işlemi körlemesine tekrarlamak değildir.

## Voice, Persona, otonomi
- Voice-first, voice-blocking değil. Tek aktif ses kimliği, dinleme/konuşma, barge-in/mute/mikrofon; arızası görevi durdurmaz. Farklı sesi aynı kimlikmiş gibi gizlice seçme.
- UI gerçek görev durumunu gösterir. Tek konuşma balonu, persona ve çıktı sunumu; ayrı uzman karakteri yok.
- OTONOM ve SERBEST tarihsel yetenek adlarıdır; ayrı mod, mod seçimi, mod geçişi, izin sistemi, Brain veya Scheduler yoktur. OTONOM'un süreklilik yeteneği ve SERBEST'in doğal inisiyatifi her uygun işte varsayılan davranıştır.
- Görev tamamlanana, kullanıcı durdurana veya gerçek kalıcı engel/açık süre-kapsam sınırına ulaşana kadar sürer. Geçici kota/servis/bağlantı engeli terminal başarısızlık değildir; kalıcı checkpoint ve olay/zaman temelli otomatik devam. Kullanıcı yeniden 'devam et' demek zorunda değildir; duraklatılmış/iptal edilmiş iş otomatik başlamaz. PC kapalıysa fiziksel PC işi ancak erişim dönünce sürdürülebilir.
- Uzman delegasyonu ihtiyaca göre yapılır; başlangıçta basit düz alt görevler. Yapay sabit uzman sayısı/derinlik sınırı yerine gerçek kapsam, döngü önleme, ilerleme, kota ve kapasite yönetimi; yeni karmaşıklık ancak kanıtlı ihtiyaçla.
- Yeni adaptör geliştirici kontrollü. Kullanıcı işi için izole kod/skill çalıştırma ileri faz; kendi kendini değiştirme, izinsiz kurulum/merge/deploy yok.

## Ölçüm
Görülmemiş doğal Türkçe niyet/hedef ≥ %95, kritik yanlış etki 0 hedefi; başarı iddiası değildir. Gerçek Windows, ses, cihaz, UI, dosya, mesaj ve çoklu görev; iptal, restart, yarış, kaynak kullanımı, gecikme, RAM/CPU ve token/kota ölçülür. Mock/canlı model/fiziksel kabul ayrılır. AGENTS.md geçerlidir.

## Kaynak yönetimi — bağlayıcı güncel karar
Brain, STT, TTS, görsel modeller ve toplam sistem için sabit RAM hedefi, kota veya üst sınır yoktur. Büyük iş ihtiyaç duyduğu RAM/VRAM/CPU/GPU kaynaklarını kullanır; gereksiz tüketim ve sızıntı önlenir. Scheduler gerçek cihaz kapasitesi ve yüküne göre kaynakları yönetir, gerekli modelleri talebe göre yükler ve artık gerekmeyen kaynakları serbest bırakır. Kalite kaynak tasarrufu için sessizce düşürülmez. Ses ve kullanıcı kontrolü önceliklidir. RAM/VRAM değerleri ölçüm olarak raporlanır. Tek uygulama sırası yalnız ROADMAP.md içindedir.

**Standart PC önceliği ve ortamdan bağımsız teknoloji seçimi (10 Aralık 2026):** Geliştirme bilgisayarında mevcut olan program/sürüm veya güçlü donanım teknoloji seçiminin gerekçesi değildir. Ürünün doğruluk, güvenilirlik, Windows uyumluluğu, bakım, lisans, bağımlılık ve gerçek iş yükü gereksinimlerine göre gerekli sürüm ve araç seçilir; izole, tekrarlanabilir kurulumla sağlanır. Normal Windows PC'de temel sohbet, ses, PC kontrolü ve olağan görevler rahat ve tepkili çalışacak şekilde tasarlanır; harici GPU, yüksek RAM veya yerel büyük model zorunluluğu yok. CPU/ücretsiz uzak sağlayıcı gibi desteklenen rotalar gerçek erişim ve kaliteye göre değerlendirilir; aynı Brain/Core/Scheduler ve araç sözleşmeleri korunur. Kapasiteye uygun paralellik, talep üzerine model/yetenek yükleme, gereksiz kaynakları bırakma ve düşük boşta tüketim esastır. Ağ/kota/donanım engelinde gerçek durum bildirilir; kalite sessizce düşürülmez. Ağır yerel üretim/3D/görsel işlerin özel donanım gereksinimi temel ürüne dayatılmaz. Standart/düşük kapasiteli gerçek Windows cihazda davranış, tepki, kaynak ölçümü ve uygulanabilir CPU-only rotası ayrıca sınanır. Cihaz bulunamazsa ÖLÇÜLEMEDİ; ev PC PASS'i yerine geçmez. Minimum destek sınırı ölçümle belirlenir; hayali donanım değeri veya sabit RAM kotası konmaz.

**Cihaz rolleri:** Kullanıcının ev PC'si geliştirme, hızlı yerel doğrulama ve ağır model deneyleri ortamıdır. Otomatik PR doğrulaması GitHub Actions'ın Windows koşucusunda, ortak komut ve kilitli ortamla yapılır; ayrı sürekli açık PC veya yerel servis gerekmez. Gerçek cihaz veya uzun süreli dayanıklılık ölçümleri ilgili ürün aşamasının bağımsız kanıtıdır; cihazları, ölçümleri ve çalışma dizinlerini karıştırma. GitHub Actions sonucu bu fiziksel ölçümlerin yerine geçmez.

## Gözlenebilirlik ve doğrulama (ilk çalışan dilimden itibaren)
- Tek ortak istek/görev korelasyonu: Request kimliği; varsa Goal, adım ve deneme kimlikleri; bileşen, olay, zaman/süre, sonuç durumu ve yapılandırılmış hata nedeni. Kimlikler gerçek çağrı zinciri boyunca taşınır. Refleks için gereksiz kalıcı GoalState oluşturulmaz; kendi Request kimliği yeterlidir.
- Brain kararı, Core'un teknik doğrulaması, Scheduler hazır/başladı/bekledi, Worker gerçek sonucu ve Core kabulü ilgili bileşen tarafından ölçülebilir şekilde kaydedilir. LLM çağrı sayısı, model/kota, gecikme ve gerçek kaynak ölçümü gerektiğinde aynı korelasyonla ilişkilendirilir. Kullanıcıya gerekirse kısa ve doğru teşhis gösterilir. Sonuç kaydı başarı kanıtının yerine geçmez.
- Ayrı izleme motoru/ikinci görev gerçeği kurulmaz. Yapılandırılmış teşhis kaydı, kalıcı effect makbuzu ve GoalState farklı sorumluluklardır; tek olayın farklı yerlerde gereksiz kopyası yok. Sır, anahtar, özel konuşma/dosya içeriği ve kişisel veri varsayılan olarak loglanmaz; uygun maskeleme, erişim, yerel saklama ve yaşam döngüsü korunur. Yoğun işte log yazımı ses ve yürütmeyi gereksiz bloke etmez; teşhis arızası gerçek etki kaydının zorunluluğunu ortadan kaldırmaz.
- Tek kaynak kodu, izole geliştirme/test ortamı ve ayrı kullanıcı verisi. Erken günlük kullanım sürümünü yaşatmak için yama/legacy zorunluluğu yoktur. Olgun üründe kurulum/güncelleme/geri alma 29. aşamada doğrulanır.
- PROGRESS.md geliştirme ajanlarının proje devam kaydıdır, JARVIS runtime hafızası/GoalState değildir. AGENTS.md çalışma protokolü ve ROADMAP.md tek yapım sırası geçerlidir.

## Teknoloji temeli — 00.2 kararı (10 Aralık 2026)

- Tek ana uygulama runtime'ı: CPython 3.14 x64, normal GIL'li sürüm. Proje izole ortamda açıkça 3.14.x kullanır; sistem Python 3.15 kurulumu değiştirilmez. Güncel desteklenen patch sürümü gerçek bağımlılık/SQLite desteğine göre seçilir; 00.3'te geliştirme kurulumu ölçüldü, temiz hedef Windows runtime seçimi ve kesin sürüm kanıtı 00.5 kabulünden önce tamamlanır. Ölçülmüş eski ev kurulumu tercih gerekçesi değildir.
- Tek kaynak kodu, `pyproject.toml` + `uv.lock`, izole `.venv`; açık kullanıcı kontrollü kurulum, kilitli CI. Uygulamanın normal başlatılması kurulum, paket indirme veya sync tetiklemez.
- Yerel kalıcı veri: Python stdlib `sqlite3` üzerinden profil başına SQLite; dosya sistemi büyük içerik için, OS korumalı depo sırlar için. Core tek görev gerçeği ve işlemsel CAS sahibi olarak kalır; ayrı DB sunucusu veya ikinci görev deposu yok. WAL ancak ölçülmüş ihtiyaç, doğrulanmış düzeltilmiş SQLite sürümü ve yarış/durability testiyle; 3.50.4 gibi düzeltmesiz sürümlerde standart rollback journal kullanılır. Sistem DLL'lerine müdahale yok.
- Asenkron I/O için asyncio; bloklayan Win32/COM, yoğun CPU ve model işleri gerekli worker thread/process veya native adapter üzerinde. Bunlar ayrı görev otoritesi değildir. Gerçek paralellik, iptal ve ses tepkisi ilgili aşamalarda ölçülür.
- Geliştirmede doğrudan kilitli Python ortamı. PyInstaller one-dir paketleme adayı, henüz bağlayıcı paketleyici seçimi değil. UI, STT/TTS ve model/driver seçimleri ilgili aşamada ölçülür; GPU zorunlu değil, sabit RAM hedefi yok.
- Ev PC üzerinde 3.14.7 x64 ve SQLite import çalıştı; iş PC envanteri erişim yokluğu nedeniyle ertelendi, uyumluluğu ÖLÇÜLEMEDİ. Bu karar geliştirmeye başlama iznidir; diğer cihazda çalışma veya üretim kabulü iddiası değildir. Gerçek cihaz/CI kabul şartları aynen korunur.
