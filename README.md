# Малика

Сизнинг шахсий Telegram аккаунтингизга келган қўнғироқларга ўзи жавоб беради:
Gapi билан эшитади, Claude (энг тез Haiku) билан ўйлайди, Gapi'нинг **malika** овозида ўзбекча гапиради.
Суҳбат тугагач, ёзувини Telegram'даги «Сақланган хабарлар»га юборади.

## Ўрнатиш (Ubuntu ёки Debian сервер)

Серверга кириб, шу битта буйруқни юборинг (шу буйруқ кейин янгилайди ҳам, калитлар сақланади):

```bash
curl -fsSL https://raw.githubusercontent.com/shavkatovmuhammadsolih007-cyber/malika/main/install.sh | sudo bash
```

Охирида битта ҳавола чиқади. Уни очинг ва:

1. Gapi токенини қўйинг → «Улаш».
2. Claude (Anthropic) калитини қўйинг → «Улаш».
3. my.telegram.org/apps дан api_id ва api_hash, телефон рақамингиз → «Код юбориш» → Telegram юборган код.

Ҳавола эсдан чиқса: `sudo malika-link`. Журнал: `sudo journalctl -u malika -f`.

## Қандай ишлайди

- Кирувчи шахсий қўнғироқни py-tgcalls 3 қабул қилади, овоз 48 кГц моно кадрлар билан келади.
- Гап тугаганини webrtcvad топади (0,75 с жимлик), бўлак 16 кГц WAV қилиб Gapi `POST /v1/transcribe`га юборилади, сўнг аудио `DELETE /v1/jobs/{id}/audio` билан ўчирилади.
- Claude жавоби оқим билан келади, гапларга бўлинади, ҳар гап алоҳида `POST /v1/tts` (malika, assistant, calm, wav, 48000) билан овоз қилинади.
- Одам Малика гапираётганда гапирса, Малика тўхтайди ва тинглайди.
- Бир вақтда битта суҳбат, энг кўпи 10 дақиқа.
- Claude ёки Gapi хато берса, Малика «Kechirasiz, qaytarib ayta olasizmi?» дейди.
- Сервер ёқилганда интернет кечикса, Telegram'га ўзи қайта уланади.
- Gapi баланси тугаса: қўнғироқ олинмайди, журналга «Gapi баланси тугади» ёзилади.

Калитлар фақат серверда, `/opt/malika/data/config.json` да (фақат egasi ўқий олади).

## Синовлар

Telegram, Gapi ва Claude'сиз ишлайди (пул сарфламайди):

```bash
python tests/test_split.py
python tests/test_call.py
```
