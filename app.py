import os
import re
import json
import threading
import urllib.request

import requests
from flask import Flask, request, jsonify
from anthropic import Anthropic
from notion_client import Client
from youtube_transcript_api import YouTubeTranscriptApi
from youtube_transcript_api.proxies import WebshareProxyConfig

app = Flask(__name__)

ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]
NOTION_TOKEN = os.environ["NOTION_TOKEN"]
TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_API = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"

anthropic = Anthropic(api_key=ANTHROPIC_API_KEY)
notion = Client(auth=NOTION_TOKEN)

# номер -> (назва, page_id з env, опис для класифікації)
NOTION_DESTINATIONS = {
    "1": ("Podcasts", os.environ.get("NOTION_PAGE_1", ""),
          "загальні подкасти, розмовні епізоди на різні теми"),
    "2": ("AI Podcasts", os.environ.get("NOTION_PAGE_2", ""),
          "штучний інтелект, технології, AI-стартапи, машинне навчання"),
    "3": ("Business Ideas", os.environ.get("NOTION_PAGE_3", ""),
          "бізнес, підприємництво, стартапи, заробіток, маркетинг"),
    "4": ("Children", os.environ.get("NOTION_PAGE_4", ""),
          "виховання дітей, батьківство, розвиток дитини"),
    "5": ("Health", os.environ.get("NOTION_PAGE_5", ""),
          "здоров'я, фітнес, харчування, медицина, тіло"),
    "6": ("Trucking", os.environ.get("NOTION_PAGE_6", ""),
          "далекобійники, вантажівки, логістика, CDL, дальнобій"),
    "7": ("Психотерапія", os.environ.get("NOTION_PAGE_7", ""),
          "психологія, психотерапія, ментальне здоров'я, емоції, стосунки"),
}

YOUTUBE_URL_RE = re.compile(
    r'(https?://(?:www\.)?(?:youtube\.com/watch\?v=[\w-]+[^\s]*|youtu\.be/[\w-]+[^\s]*))'
)


def send_message(chat_id, text):
    try:
        requests.post(f"{TELEGRAM_API}/sendMessage",
                       json={"chat_id": chat_id, "text": text}, timeout=15)
    except Exception as e:
        print(f"⚠️ Не вдалось надіслати повідомлення в Telegram: {e}")


def extract_youtube_url(text):
    match = YOUTUBE_URL_RE.search(text or "")
    return match.group(1) if match else None


def get_video_id(video_url):
    if "youtu.be/" in video_url:
        return video_url.split("youtu.be/")[-1].split("?")[0].split("&")[0]
    return video_url.split("v=")[-1].split("&")[0]


def get_ytt_client():
    proxy_user = os.environ.get("WEBSHARE_PROXY_USERNAME")
    proxy_pass = os.environ.get("WEBSHARE_PROXY_PASSWORD")
    if proxy_user and proxy_pass:
        return YouTubeTranscriptApi(
            proxy_config=WebshareProxyConfig(
                proxy_username=proxy_user,
                proxy_password=proxy_pass,
            )
        )
    return YouTubeTranscriptApi()


def get_transcript(video_url):
    video_id = get_video_id(video_url)
    ytt = get_ytt_client()
    transcript_list = ytt.list(video_id)
    available = [t.language_code for t in transcript_list]
    transcript = transcript_list.find_transcript(available).fetch()
    return " ".join([t.text for t in transcript])


def get_video_info(video_url):
    video_id = get_video_id(video_url)
    oembed_url = (
        "https://www.youtube.com/oembed?url="
        f"https://www.youtube.com/watch%3Fv%3D{video_id}&format=json"
    )
    req = urllib.request.Request(oembed_url, headers={"User-Agent": "Mozilla/5.0"})
    data = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8"))
    return data.get("title", "Без назви"), data.get("author_name", "Невідомий канал")


def suggest_destination(video_title, channel_name):
    options_text = "\n".join(
        f'{key}. {name} — {desc}'
        for key, (name, _, desc) in NOTION_DESTINATIONS.items()
    )
    response = anthropic.messages.create(
        model="claude-opus-4-8",
        max_tokens=10,
        messages=[{
            "role": "user",
            "content": f"""Ось відео:
Назва: "{video_title}"
Канал: "{channel_name}"

Ось список категорій:
{options_text}

Визнач, до якої категорії найкраще підходить це відео.
Відповідай ТІЛЬКИ цифрою від 1 до 7, без жодного іншого тексту."""
        }]
    )
    raw = response.content[0].text.strip()
    digit = "".join(ch for ch in raw if ch.isdigit())
    if digit and digit[0] in NOTION_DESTINATIONS:
        return digit[0]
    return "1"


def analyze_with_claude(transcript, video_title):
    response = anthropic.messages.create(
        model="claude-opus-4-8",
        max_tokens=16000,
        messages=[{
            "role": "user",
            "content": f"""Зроби глибокий аналіз транскрипту відео "{video_title}".

Правила для кількості пунктів у кожному розділі:
- Короткий матеріал (до 10 хв): мінімум 5 пунктів
- Середній (10-30 хв): 7-10 пунктів
- Довгий (30+ хв): 10-15 пунктів
- НЕ обмежуй себе — якщо є більше важливих ідей, додавай. Краще більше ніж пропустити цінне.

Поверни результат ТІЛЬКИ у такому JSON форматі без зайвого тексту і без markdown backticks:
{{
  "key_elements": [
    {{"heading": "Назва інсайту", "text": "Точний інсайт або ідея — виділи **ключові слова** жирним через подвійні зірочки"}}
  ],
  "checklist": [
    {{"heading": "Назва кроку", "text": "Детальний опис кроку з **ключовими діями**"}}
  ],
  "how_to_apply": [
    {{"heading": "Назва застосування", "text": "Як конкретно застосувати з **практичними кроками**"}}
  ]
}}

Транскрипт:
{transcript}"""
        }]
    )
    raw = response.content[0].text.strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    raw = raw.strip()

    if response.stop_reason == "max_tokens":
        last_bracket = max(raw.rfind("]}"), raw.rfind("}]"))
        if last_bracket != -1:
            raw = raw[:last_bracket + 2]
        open_braces = raw.count("{") - raw.count("}")
        open_brackets = raw.count("[") - raw.count("]")
        raw = raw.rstrip(",").rstrip()
        raw += "}" * open_braces + "]" * open_brackets

    return json.loads(raw)


def make_rich_text(text):
    parts = text.split("**")
    rich_text = []
    for i, part in enumerate(parts):
        if not part:
            continue
        if i % 2 == 1:
            rich_text.append({"type": "text", "text": {"content": part},
                               "annotations": {"bold": True}})
        else:
            rich_text.append({"type": "text", "text": {"content": part}})
    return rich_text if rich_text else [{"type": "text", "text": {"content": text}}]


def split_text_chunks(text, limit=2000):
    return [text[i:i + limit] for i in range(0, len(text), limit)]


def make_toggle_with_items(title, items, item_type="bullet"):
    children = []
    for item in items:
        heading = item["heading"]
        text_ = item["text"]
        children.append({
            "type": "heading_3",
            "heading_3": {"rich_text": [{"type": "text", "text": {"content": heading},
                                          "annotations": {"bold": True}}]}
        })
        if item_type == "todo":
            children.append({"type": "to_do",
                              "to_do": {"rich_text": make_rich_text(text_), "checked": False}})
        else:
            children.append({"type": "bulleted_list_item",
                              "bulleted_list_item": {"rich_text": make_rich_text(text_)}})
    return {
        "type": "toggle",
        "toggle": {
            "rich_text": [{"type": "text", "text": {"content": title}, "annotations": {"bold": True}}],
            "children": children
        }
    }


def create_notion_entry(video_url, video_title, channel_name, analysis, transcript, page_id):
    page = notion.pages.create(
        parent={"page_id": page_id},
        properties={"title": {"title": [{"text": {"content": f"{channel_name} | {video_title}"}}]}},
        children=[
            {"type": "paragraph", "paragraph": {"rich_text": [{
                "type": "text",
                "text": {"content": "▶ Дивитись відео", "link": {"url": video_url}},
                "annotations": {"bold": True, "color": "red"}
            }]}},
            make_toggle_with_items("Ключові елементи", analysis["key_elements"], "bullet"),
            make_toggle_with_items("Чеклист / Інструкція", analysis["checklist"], "todo"),
            make_toggle_with_items("Як це застосувати", analysis["how_to_apply"], "bullet"),
        ]
    )
    page_id_new = page["id"]

    toggle_response = notion.blocks.children.append(
        block_id=page_id_new,
        children=[{"type": "toggle", "toggle": {
            "rich_text": [{"type": "text", "text": {"content": "Файл транскрипта"}, "annotations": {"bold": True}}],
            "children": []
        }}]
    )
    toggle_block_id = toggle_response["results"][0]["id"]

    transcript_chunks = split_text_chunks(transcript, 2000)
    transcript_blocks = [
        {"type": "paragraph", "paragraph": {"rich_text": [{"type": "text", "text": {"content": chunk}}]}}
        for chunk in transcript_chunks
    ]

    BATCH_SIZE = 95
    for i in range(0, len(transcript_blocks), BATCH_SIZE):
        batch = transcript_blocks[i:i + BATCH_SIZE]
        notion.blocks.children.append(block_id=toggle_block_id, children=batch)

    return page["url"]


def process_video(video_url, chat_id):
    try:
        video_title, channel_name = get_video_info(video_url)
        suggested_key = suggest_destination(video_title, channel_name)
        name, page_id, _ = NOTION_DESTINATIONS[suggested_key]

        if not page_id:
            send_message(chat_id, f"⚠️ Для категорії «{name}» не задано NOTION_PAGE_{suggested_key} у Render.")
            return

        send_message(chat_id, f"🎬 {video_title}\n📁 Категорія: {name}\n⏳ Витягую транскрипт...")
        transcript = get_transcript(video_url)

        send_message(chat_id, "🤖 Аналізую через Claude...")
        analysis = analyze_with_claude(transcript, video_title)

        notion_url = create_notion_entry(video_url, video_title, channel_name, analysis, transcript, page_id)
        send_message(chat_id, f"✅ Готово! Збережено в «{name}»:\n{notion_url}")
    except Exception as e:
        send_message(chat_id, f"❌ Помилка: {e}")


@app.route("/webhook", methods=["POST"])
def webhook():
    update = request.get_json(silent=True) or {}
    message = update.get("message") or update.get("edited_message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    text = message.get("text", "")

    if chat_id:
        url = extract_youtube_url(text)
        if url:
            threading.Thread(target=process_video, args=(url, chat_id), daemon=True).start()
        elif text.strip() == "/start":
            send_message(chat_id, "Привіт! Кидай мені посилання на YouTube відео — сам визначу категорію і занесу розбір у Notion.")

    return jsonify({"ok": True})


@app.route("/")
def health():
    return "OK"


def register_webhook():
    external_url = os.environ.get("RENDER_EXTERNAL_URL")
    if not external_url:
        return
    try:
        requests.get(f"{TELEGRAM_API}/setWebhook",
                     params={"url": f"{external_url}/webhook"}, timeout=15)
    except Exception as e:
        print(f"⚠️ Не вдалось зареєструвати webhook: {e}")


register_webhook()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
