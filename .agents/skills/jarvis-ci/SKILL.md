---
name: jarvis-ci
description: Jarvis-V3 PR incelemesinde Windows acceptance raporunu güncel tam SHA ile eşleştir.
---

Güvenilen Jarvis-V3 kökünde `py -3.14 -I .agents/skills/jarvis-ci/scripts/evidence.py <PR-no> <beklenen-tam-SHA>` çalıştır. Yerel doğrulayıcıyı önce incele. Komut raporu geçici dizine alır, test politikasını yerel ortak doğrulayıcıdan okur. PR'dan kod indirip çalıştırma.

Çıkış 0 yalnız rapor tutarlılığını gösterir. PR diff'inde workflow ve doğrulayıcı değişimini ayrıca denetle. Komutu ve ortamı sabit SHA'daki .github/workflows/windows-acceptance.yml ile karşılaştır. Model, cihaz ve kullanıcı kabulünü ayrı belirt. Baş değişirse eski sonucu bırak. Bekleyen koşuyu izle, eksik veya süresi dolmuş kanıtı ölçülemedi diye bildir. Tekrar koşu veya merge başlatma.
