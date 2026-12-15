# JARVIS — Canlı ilerleme ve ajan devir kaydı

**Güncelleme:** 15 Aralık 2026 · 11 tamamlandı. 12 aktif, #31.
**Depo:** `hamdkose-ctrl/Jarvis-V3` — gizli, ID 1490690572.
**Yetki:** AGENTS.md çalışma usulü; ARCHITECTURE.md mimari; ROADMAP.md tek sıra. Bu belge canlı kayıt, runtime hafızası değildir.

## 12 aktif kartı — #31

- 15 Aralık · 03, 08 ve 11 kabul edildi. #30 başı 57968cd, Windows 49550624245 (400 geçti, 1 beklenen atlama), merge af47eea ile ağaç farkı yok. #31 d8533ac hazırlığı eski 86f4917 tabanında, yedi dosya çakıştı. İlk fark: eski context_data iki alan bekliyor, main dört alan ve soru kaynağı istiyor. Core v5 ve Memory'nin ayrı şema sürümünü karıştırma.
- 12.1–12.2 · Tek profil Memory, context.py, retrieval.py, brain.py ve __main__.py ile gerçek yazı/ses girişini bütünleştir. Önce atomik geçmiş, tarih, soru ve kaynak görüntüsü. Sonra düzeltme, unutma ve geç yanıt, eski şema ve diğer profil karşıtları. Core işlemleri korunmalı.
- 12.3–12.5 · Yalnız Core kanıtı ve açık geri bildirim. Öğrenme yetki vermez. Kaynak, zaman ve kullanıcı yönetimi. scripts/measure_memory.py ile sentetik karşılaştırma. Eğitim, ikinci motor, UI genişletme ve 13 yok.
- Windows Python 3.14.11, geçici SQLite. Önce unittest test_memory test_brain test_core_goals test_application, sonra gerçek CLI ve kontrollü Türkçe, bağımsız inceleme ve tek son Windows kabulü. Riskler: silinen kaynağın türevi, uzak alternatif, ilgisiz geçmiş. Özgün araştırma defteri yok, ROADMAP §5 2/7/11, BRAIN-04/05 ve Harness² esas. Main'e yazma veya merge yok.

- 12.1 · İlk denemede 100 test, 19 hata ve bir başarısızlık. Eski testte 11 yetki zinciri eksikti. Gerçek dosya testi mevcut verified_read, begin_direct ve finish_direct üzerinden işlem kimliğiyle geçti. İzin politikası tek yerde, belirsiz rota için varsayılan kapalı. Eski altı test çiftinin yeni seçenek imzası düzeltildi. Şema v6 Memory'ye ait, GoalCore v5 değişmedi. Sonraki adım eşzamanlı unutma, sızıntı ve yönetim denetimi.
