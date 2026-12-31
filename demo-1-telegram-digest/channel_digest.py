import argparse
import csv
import json
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import Request, urlopen

STOPWORDS = {
    "это", "как", "что", "для", "или", "при", "все", "его", "она", "они", "мы", "вы",
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "were", "will",
    "https", "http", "com", "www", "будет", "можно", "если", "через", "после", "более",
}


class ChannelParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.posts = []
        self.current = None
        self.depth = 0
        self.in_text = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        classes = values.get("class", "")
        if tag == "div" and "tgme_widget_message" in classes and values.get("data-post"):
            if self.current is None:
                self.current = {
                    "id": values["data-post"],
                    "link": "https://t.me/" + values["data-post"],
                    "date": "",
                    "parts": [],
                }
                self.depth = 1
                return
        if self.current is not None:
            if tag == "div":
                self.depth += 1
            if "tgme_widget_message_text" in classes and tag in {"div", "span"}:
                self.in_text = True
            if tag == "time" and values.get("datetime"):
                self.current["date"] = values["datetime"]

    def handle_data(self, data):
        if self.current is not None and self.in_text:
            self.current["parts"].append(data)

    def handle_endtag(self, tag):
        if self.current is None:
            return
        if tag in {"div", "span"} and self.in_text and tag == "div":
            self.in_text = False
        if tag == "div":
            self.depth -= 1
            if self.depth == 0:
                text = " ".join(" ".join(self.current["parts"]).split())
                self.posts.append({
                    "id": self.current["id"],
                    "date": self.current["date"],
                    "link": self.current["link"],
                    "text": text,
                })
                self.current = None
                self.in_text = False


def load_posts(html_text):
    parser = ChannelParser()
    parser.feed(html_text)
    unique = {}
    for post in parser.posts:
        unique[post["id"]] = post
    return list(unique.values())


def write_outputs(posts, out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "posts.csv").open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=["id", "date", "link", "text"])
        writer.writeheader()
        writer.writerows(posts)
    (out_dir / "posts.json").write_text(
        json.dumps(posts, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    dates = [post["date"][:10] for post in posts if post["date"]]
    by_day = Counter(dates)
    words = re.findall(r"[A-Za-zА-Яа-яЁё]{4,}", " ".join(post["text"] for post in posts))
    top_words = Counter(word.lower() for word in words if word.lower() not in STOPWORDS).most_common(10)
    longest = sorted(posts, key=lambda post: len(post["text"]), reverse=True)[:3]

    summary_lines = [
        "# Дайджест канала",
        "",
        f"- Постов в выборке: {len(posts)}",
        f"- Период дат: {min(dates) if dates else 'неизвестно'} — {max(dates) if dates else 'неизвестно'}",
        f"- Средняя длина поста: {round(sum(len(post['text']) for post in posts) / max(len(posts), 1))} знаков",
        "",
        "## Публикации по датам",
        *[f"- {day}: {count}" for day, count in sorted(by_day.items())],
        "",
        "## Частые слова (эвристика, не полноценный NLP)",
        ", ".join(f"{word} ({count})" for word, count in top_words) or "нет данных",
        "",
        "## Самые длинные публикации выборки",
    ]
    for post in longest:
        preview = post["text"][:240] + ("…" if len(post["text"]) > 240 else "")
        summary_lines.append(f"- [{post['date'][:16]}]({post['link']}): {preview}")

    (out_dir / "summary.md").write_text("\n".join(summary_lines) + "\n", encoding="utf-8")
    return len(posts)


def main():
    parser = argparse.ArgumentParser(description="Дайджест публичного Telegram-канала")
    parser.add_argument("--url", default="https://t.me/s/telegram", help="Публичная страница канала t.me/s/...")
    parser.add_argument("--html-file", help="Локальный HTML для офлайн-проверки")
    parser.add_argument("--limit", type=int, default=20, help="Сколько последних постов взять")
    parser.add_argument("--out-dir", default="output", help="Папка результатов")
    args = parser.parse_args()

    if args.html_file:
        html_text = Path(args.html_file).read_text(encoding="utf-8")
    else:
        request = Request(args.url, headers={"User-Agent": "Mozilla/5.0 channel-digest-demo"})
        with urlopen(request, timeout=30) as response:
            html_text = response.read().decode("utf-8", errors="replace")

    posts = load_posts(html_text)
    selected = posts[-args.limit:] if args.limit > 0 else posts
    count = write_outputs(selected, Path(args.out_dir))
    print(f"Saved {count} posts to {args.out_dir}")


if __name__ == "__main__":
    main()
