# Navox AI Pro — Siri-Grade Bilingual Desktop Agent (Linux / KDE Plasma 6 Wayland)

**Navox AI Pro** — Google Gemini Live (Native Audio + Vision) asosida qurilgan, faqat chaqirganda uyg'onadigan, o'ng tepa burchakdan minimal chiqib natija topganda pastga kengayadigan va Wayland tizimida sichqoncha/klaviaturagacha boshqara oladigan PRO darajadagi shaxsiy AI yordamchi.

## PRO Imkoniyatlar
- **Oflayn Wake-Word va Avto-Uyqu (`vosk`):** Qolgan vaqtlarda internetsiz tinch kutadi (`0` API sarfi). `"Hey Navox"`, `"Salom Navox"`, `"Jarvis"` yoki `Alt+Space` / `Super+A` bosilganda uyg'onadi; sukunatdan keyin (`25s`) yoki *"uxla"* deganda yana minimal burchak rejimiga qaytadi.
- **Ovoz Tiniqlashtirish DSP (`scipy`):** 85–7400 Hz nutq filtri, shovqin darvozasi (*noise gate*) va avtomatik ovoz kuchaytirish (*AGC*) orqali ovozingiz aniq va ravon uzatiladi.
- **O'ng Tepa Burchakdagi Dinamik Siri Dizayni:**
  - Uyqu rejimida o'ng tepa burchakda ixcham kapsula ko'rinishida turadi.
  - Uyg'onganda 60 FPS Siri plazma sferasi + 24 polosali jonli ovoz ekvalayzeri chiqadi.
  - Internetdan manba (`web_search`), rasm (`image_search`), ob-havo (`get_weather`), ekran surati (`capture_screen`) yoki tizim holati (`get_system_status`) topilganda tagidan bosiladigan boy kartochkalar (*Rich Cards*) bilan kengayadi!
- **Jonli Ekran Ko'rish (Live Screen Vision):** `👁 Live` tugmasi yoki *"ekranimni jonli kuzat"* buyrug'i bilan ekran o'zgarishlarini real-time Gemini Live'ga uzatadi.
- **Wayland Sichqoncha va Klaviatura Boshqaruvi (`evdev.UInput`):** Piksel koordinatali sichqoncha harakati, klik, skroll, drag, matn yozish (o'zbekcha Unicode ham) va tezkor klaviatura kombinatsiyalari (`ctrl+c`, `alt+tab`, `super`, ...).

## Ishga tushirish
```bash
/home/shamshodbek/Projects/navox-ai/run.sh
```
Yoki terminal rejimida:
```bash
/home/shamshodbek/Projects/navox-ai/run.sh --cli
```
