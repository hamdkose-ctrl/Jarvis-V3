---
name: jarvis-resume
description: Jarvis-V3 oturum devri, “devam et” veya kesinti sonrası dal ve açık PR uyuşmazlıklarını doğrula.
---

Yeni oturum, devir, gerçek kesinti veya ilgili dış durum değişikliği olduğunda depo kökünde `py -3.14 -I .agents/skills/jarvis-resume/scripts/snapshot.py` bir kez çalıştır. Her alt adımda veya beklerken yeniden sorgulama. Çıktı anlıktır. Erişim, kimlik, kirli alan veya eksik main nesnesi uyarısını çözmeden yazma. Yerel main eskiyse yalnız main'i fetch edip tekrar kontrol et. Dal sahibini ayrıca doğrula.

AGENTS.md başlangıç adımlarını uygula. Çıktıdaki main SHA ile `git show <sha>:<dosya>` kullan. Aynı oturumda okunan aynı blob'u tekrar yükleme. Yeni oturumda AGENTS ve ARCHITECTURE tamamını, ROADMAP sıra tablosu ve etkin aşamayı, PROGRESS güncel özetini oku. Gösterilen satır aralıkları okuma yardımıdır. Başlıklar değişmişse belgeyi incele.

İlgili PR başında aktif kartı, son checkpoint'i, PR açıklamasını ve değişen dosyaları karşılaştır. Kullanıcı CI sonucunu bildirdiğinde veya kabul incelemesi istediğinde jarvis-ci ile tek kontrol yap; koşuyu izleme. Geçmiş birleştirmeler, çakışma veya farklı kapsam varsa eski özete göre işe başlama. Son doğrulanmış adım, engel ve ilk güvenli işlemi bildir. Devri AGENTS usulüyle tek yerde tut. Oturum önbelleği veya yeni liste oluşturma.
