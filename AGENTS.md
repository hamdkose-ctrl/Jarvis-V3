# JARVIS — Geliştirme kuralları
10 Aralık 2026 • Sıfırdan, bağımsız proje.

- ARCHITECTURE.md mimari ve yetki sınırlarının, ROADMAP.md kapsam ve yapım sırasının, PROGRESS.md canlı iş durumu/devir kaydının tek kaynağıdır. AGENTS.md zorunlu geliştirme usulüdür. Sohbet hafızası bunların yerine geçmez.
- V2'nin tasarım tecrübesi kullanılır; kodu, testleri, geçiş mekanizmaları ve PR tarihçesi taşınmaz.
- Windows, voice-first, tek JARVIS; ücretsiz/yerel model seçenekleri. Ücretli servis otomatik seçilmez.
- Küçük çalışan uçtan uca dilimler; sağlam temel sırasını bozma. Zorunlu bağımlılık ve gerçek kabul eksikken üzerine özellik kurma. Geçici çalışan ikinci sistem yok. Kullanıcı mümkün olan ilk aşamada gerçek çalışan dilimi özgür ifadelerle dener. İhtiyaç olmadan modül, framework, katman veya ajan ekleme. Mükerrer otorite, geçici yama ve geriye uyum için eski yol yok.
- Mimari/kapsam değişikliğini gerekçesiyle kullanıcıya sun; uygulama ayrıntılarında inisiyatif al ve raporla.
- Açık, yetkili, kapsamı belirli kullanıcı talimatı o işlemin onayıdır. Tekrar onay isteme; gerçek belirsizlik, yetkisizlik veya kapsamı aşan ciddi riskte dur. Core arka planda doğrular.
- Genel doğal dil/niyet/uzman/plan/bağlam için kelime kalıbı, regex, anahtar kelime kuralı ve gizli router/fallback yasaktır. Yalnız dar kesin hızlı refleks istisnadır. Literal veri arama ve tipli yürütme kodu semantik kural değildir.
- Hedefi kullanıcı belirler, yolu JARVIS bulur. OTO-SER ayrı modlar değil doğal inisiyatif ve kalıcı devam yeteneğidir. Uygun görevde kota/bağlantı/restart sonrasında otomatik devam; kapsam dışı eylem, kör tekrar ve kullanıcı iptalinden sonra uyanma yok.
- Basit işte gereksiz LLM, DAG, ayrı motor yok. Uzman gerektikçe muhakeme eder, kesin iş kodla; Core alan kodunu üstlenmez. Doğru sonuç ve dürüst hata, sahte başarıdan önceliklidir.
- Yeni araç, model ve bağımlılık geliştirici/kullanıcı denetiminde. JARVIS kendi kodunu, mimarisini, izinlerini ve dağıtımını kendiliğinden değiştirmez.
- Kullanıcı verisi, anahtar, model ağırlığı, günlük ve sanal ortam depoya girmez.

## Git ve kabul
- Güncel main ve açık işleri incele. İlk dört başlangıç belgesi kullanıcının açık yetkisiyle tek main commit'inde; sonraki değişiklikler odaklı PR'a. Gizli depoda sır veya kullanıcı verisi yayınlama. Çakışan iş açma.
- Kullanıcı ihtiyacı → mimari → üretim kodu → gerçek kullanıcı akışı → gerekli doğrulama. Test sayısı amaç değildir; test için üretim yoluna özel istisna/yama ekleme.
- Gerçek davranış, görülmemiş Türkçe, yanlış hedef, hata, iptal ve eşzamanlılık gerektiği ölçüde test edilir. Mock, canlı model ve gerçek cihaz ayrı kanıttır. Ölçülemeyen PASS değildir. Önceden ezberlenmemiş gerçek kullanıcı ifadeleri, serbest keşif ve regresyon birlikte; kullanıcı değerlendirmesi mimari ve gerçek davranış kabulünün yerini almaz, tamamlar.
- İlk üretim diliminde Windows CI ve gerçek PC kabul düzeneği kur. Üretim merge/kabulü için aynı PR head SHA'da Windows CI başarılı, PC kabulü passed ve validation.exit_code=0; kullanıcı yetkisi ve kapsam kontrolü. Düzenek kurulmadan üretim kabulü iddia edilmez.
- Kök nedeni doğru sahibinde çöz; geçerli kullanıcı işlevi, veri ve gerekli güvenliği koru. Gereksiz kapıları ve mükerrer yolları kaldır.
- Her anlamlı adımda PROGRESS.md kaydını güncelle; değişiklik, karar, hata ve kanıtı sonraki ajana bırak. Yeni belge yığını veya ikinci görev listesi oluşturma.

## Güncel yol haritası ve performans
Brain, OTO-SER, genel hedefler ve araştırmalar ROADMAP.md içinde tek 00–30 sırasıdır; ayrı iş kuyruğu açma. Araştırma adayları ilgili aşamada koşullu ölçülür, yayımlanmamış veya gerekli olmayan aday geliştirmeyi durdurmaz. Sabit RAM hedefi veya üst sınırı koyma; kaynakları ihtiyaca ve gerçek kapasiteye göre yönet, kaliteyi koru, boşta gereksiz tüketimi azalt. Ev PC'de kurulu araçları veya güçlü donanımı seçim gerekçesi sayma; ürün gereksinimine göre gerekli sürümü kanıtla seç ve izole ortamda sağla. Normal Windows PC öncelikli. Ev PC geliştirme/deney, sürekli açık iş PC gerçek kabul/dayanıklılık ortamıdır; cihazları, kanıtları ve veri dizinlerini karıştırma. ARCHITECTURE.md cihaz ve kaynak kuralları bağlayıcıdır. İş PC erişimini/Watcher'sız durumu PASS sayma.

## Zorunlu ajan devam ve devir protokolü

**Amaç:** Yeni ajan, önceki sohbeti görmeden `devam et` talimatıyla doğru ve doğrulanmış noktadan başlayabilsin. Kullanıcıya projeyi yeniden anlattırma. Bir çalışma turunu bitirmek, kota dolmasını beklemek veya oturumun kesilmesini beklemek kayıt için şart değildir.

### Başlangıç ve gerçek durum kontrolü (her tur)
1. Doğru depo `hamdkose-ctrl/Jarvis-V3` (gizli depo; kimlik 1490690572) ve erişim; güncel main SHA, mevcut çalışma dalı/HEAD, açık PR ve ilgili kayıtları salt okunur kontrol et. Eski Jarvis-v2'ye yazma. Yerel değişiklikler varsa kullanıcı/başka ajan işi olduğunu varsay ve sahipliğini doğrula; silme/reset/force push yok.
2. Main'deki AGENTS.md ve ARCHITECTURE.md'yi, ROADMAP.md'nin sıra tablosunu ve aktif aşamasını, PROGRESS.md'nin güncel özetini oku. Açık PR varsa dalındaki checkpoint ve son kanıtları da incele. Diğer aşamaları yalnız bağımlılık veya çelişki çözmek için oku; tüm tarihçeyi her tur isteme doldurma.
3. Aktif görev kimliğini ve doğrulanmış son adımı gerçek kod/diff/CI/PC raporu ile karşılaştır. Kaydı geçmişteki iddia olarak değerlendir, PASS'i yeniden kullanma; çelişkiyi kanıtla düzelt. Açık başka işin kapsamını değiştirme. Aynı işe iki ajan yazmasın; güncel HEAD ve sahiplik/koordinasyon doğrulanmıyorsa salt okunur incelemede kal.
4. Önceki zorunlu bağımlılıkların gerçek kabulü eksikse yeni özellik açma. Sıradaki işi ROADMAP'ten seç; PROGRESS kaydı yalnız mevcut sıra içindeki uygulama ayrıntılarını gösterir. Belirsiz olmayan `devam et` için ek onay isteme. Mevcut yetki, araç veya gerçek kanıt yoksa blokajı belirt; yapılmış gibi raporlama.

### Her alt görev için uygulama kartı (koda dokunmadan önce)
PROGRESS.md'de tek aktif kartı güncelle: yol haritası kimliği, amaç/başarı koşulu, önkoşullar ve kanıt, sorumlu bileşen, değişecek dosyalar/çağrı zinciri (incelemeden sonra), kapsam dışı, mimari kısıtlar, sıralı somut adımlar, doğrulama komutları/ortamı/beklenen sonuç, açık riskler ve kesin ilk adım. Bilinmeyen dosya veya komut uydurma; keşif adımı olarak yaz. Kart yalnız alt görevi ayrıntılandırır, yeni yol haritası değildir. Gerektiğinde planı güncelle ve nedeni yaz; mimari/kapsam değişimi için kullanıcı kararı gerekir.

### Uygulama, checkpoint ve denetim
- Önce mevcut davranışı ve gerçek çağrı zincirini kanıtla. En küçük tutarlı değişikliği doğru sahipte yap. Üretim testleri için özel kod yolu, paralel otorite, geçici yama ve genel dilde kalıp yok.
- Her anlamlı adımın ardından tarih/sıra, eylem, neden, dosyalar veya commit, doğrulama sonucu, açık sorun, sonraki kesin işlem kaydet. Erişim varsa aynı çalışma dalında güvenli checkpoint commit/push yap; sır, kullanıcı verisi ve ham log yükleme. Yalnız yerel kalan kayıt açıkça işaretlenir. Çalışma dalındaki kayıt main'deki kapanış iddiası değildir. Atomik yazma mümkünse kullan; kısmi dosyayı tam kabul etme. Bir kesinti sonrası kayıt ile git durumunu yeniden karşılaştır.
- Düz denetim: kullanıcı girişinden gerçek sonucu izle. Ters denetim: sonuç/effect'ten yetki, owner ve isteğe geri izle. Çapraz denetim: alternatif girişler, çağıranlar/dinamik kayıtlar, mükerrer/ölü yollar, etkilenen kullanıcı davranışları; ilgili iptal, restart, yarış ve kaynak/performans riskleri. Gereksiz kapsam genişletme yok.
- Bir hata için önce kök neden, sonra doğru sahipte çözüm; aynı davranışın farklı doğal ifadeleri ve ilgili regresyonları doğrula. Test sayısı amaç değil. Kanıtlar ölçülebilir: PASS / FAIL / ÖLÇÜLEMEDİ / UYGULANMAZ (neden). Kullanıcıdan test gerekirse tek net senaryo veya komut, çalışma ortamı, beklenen gözlem ve hangi çıktıyı paylaşacağı yazılır; gerçek PC sonucu uydurulmaz.
- Kota/geçici bağlantı/araç engelinde son başarılı adımı, denenen yöntemleri, engel ve devam koşulunu kaydet. Güvenli bağımsız inceleme varsa aktif kapsam içinde ilerle; gerekli kabulü atlama. Kota bekleyişi otomatik arka plan çalışması vaadi değildir; sonraki ajan/oturum gerçek koşulu doğrular.

### Kabul, commit ve devir
- Üretim değişikliğini doğrulanacak HEAD üzerinde dondur; CI ve PC kabul kanıtı bu tam SHA'yı göstermeli. Testten sonra HEAD değişirse yeni head'in kabulü yeniden gerekir. Test raporu/PR yorumu kanıt referansı olabilir; yalnız rapor yazmak için test edilmiş PR head'ini değiştirip eski PASS kullanma. Merge yetki ve kabul şartlarıyla yapılır; son doğrulanmış SHA, merge SHA ve varsa yalnız belge kaydı farklı tutulur. Kapanış kanıtını testli head'e sonradan ekleme zorunluluğu yaratma; mevcut PR kanıtı ve sonraki yetkili kayıt güncellemesiyle PROGRESS'i uzlaştır. Belge-only değişikliği üretim kabulü değildir; üretimi etkilemediğini diff ile doğrula.
- Her tur sonunda PROGRESS.md'de aktif kart, yapılan/bekleyen, doğrulama kanıtı, engel, gereken kullanıcı eylemi ve tam sonraki adımı güncelle. Yol haritasındaki aşama durumunu PROGRESS'in doğrulanmış özetiyle tutarlı tut; ikinci bağımsız durum üretme. Geçmiş ayrıntılar git/PR/kanıt referanslarında; güncel özet kısa, aktif adımlar ayrıntılı olsun.
- Kullanıcıya her çalışma sonunda aktif aşama/alt görev, tamamlanan/kalan, ne ve neden değişti, denetim/test (çalıştırılmayan dahil), SHA/PR, engel ve sıradaki kesin adımı göster. Erişilemeyen araç veya bitmeyen işi gizleme. Kullanıcı kararını ilgili bağlayıcı belgeye işle; sohbetle çelişki varsa açıkça çöz, yeni kapsamı kendiliğinden açma.
- Aşama 00 kabulü: ayrı bir ajan, geçmiş sohbet ve kişisel hafıza olmadan yalnız dört belge, gerçek git ve kanıtları okuyarak bırakılan alt adımı doğru seçip uygulamalı; kesinti, kayıt/HEAD uyuşmazlığı ve engel senaryolarını da doğrulamalı. Aynı ajanın kendi metnini okuması bağımsız devir kabulü değildir.

## Geliştirme ortamı ve izlenebilirlik
Tek kod tabanı; geliştirme/test çalışma alanları birbirinden ve gerçek kullanıcı verilerinden ayrılır. Günlük kullanım için ayrı dağıtım kanalını şimdi kurma; kalite ve doğru mimari öncelikli. Paket güncelleme/geri alma ürün olgunlaşınca, 29'da. Eski kodu uyumluluk adına tutma; veri kaybına yol açma. İlk çalışan dilimden itibaren ARCHITECTURE.md'deki ortak korelasyon ve yapılandırılmış teşhis kaydı; sır/özel içerik maskeleme, uygun log yaşam döngüsü, debug gerektiğinde. Her gerçek hata ilgili davranış regresyonuna dönüşür, ancak sırf sayı için test yazılmaz.
