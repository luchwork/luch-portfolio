#!/usr/bin/env python3
"""Удаляет выбранные блоки из HTML-файлов переписки.

Только стандартная библиотека Python 3.8+.
Ничего не скачивает, не запускает код из файлов и не меняет исходники:
результат пишется в отдельную папку (--out) только с флагом --apply.
Без --apply работает предпросмотр (dry-run) и пишет только report.json (без текстов сообщений).
"""

import argparse
import fnmatch
import html
import json
import os
import re
import sys
from html.parser import HTMLParser

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}

TOKEN_RE = re.compile(
    r"^(?P<tag>[a-zA-Z][\w:-]*|\*)?(?P<rest>(?:\.[\w:-]+|#[\w:-]+|\[[^\]]+\])*)$"
)
PART_RE = re.compile(r"\.([\w:-]+)|#([\w:-]+)|\[([^\]=]+)(?:=([^\]]+))?\]")


def parse_selector(selector):
    m = TOKEN_RE.match(selector.strip())
    if not m:
        raise ValueError("Неподдерживаемый селектор: %r" % selector)
    tag = (m.group("tag") or "*").lower()
    classes = []
    attrs = {}
    for cls, id_val, attr, val in PART_RE.findall(m.group("rest")):
        if cls:
            classes.append(cls)
        elif id_val:
            attrs["id"] = id_val
        else:
            val = val.strip() if val is not None else None
            if val and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            attrs[attr.strip().lower()] = val
    return tag, classes, attrs


class BlockParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.nodes = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        self._add(tag.lower(), attrs, self.getpos(), closed=(tag.lower() in VOID_TAGS))

    def handle_startendtag(self, tag, attrs):
        self._add(tag.lower(), attrs, self.getpos(), closed=True)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if not self.stack:
            return
        idx = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]["tag"] == tag:
                idx = i
                break
        if idx is None:
            return
        line, col = self.getpos()
        start_off = self.line_offsets[line - 1] + col
        m = re.match(r"</[^>]*>", self.raw[start_off:])
        end_off = len(self.raw) if not m else start_off + m.end()
        while len(self.stack) > idx:
            node = self.stack.pop()
            if node["end"] is None:
                node["end"] = end_off

    def _add(self, tag, attrs, pos, closed):
        line, col = pos
        start_off = self.line_offsets[line - 1] + col
        start_tag_text = self.get_starttag_text() or ""
        tag_end = start_off + len(start_tag_text) if start_tag_text else start_off
        attr_dict = {}
        for k, v in attrs:
            attr_dict.setdefault(k.lower(), "" if v is None else v)
        parent = self.stack[-1]["id"] if self.stack else None
        node = {
            "id": len(self.nodes),
            "parent": parent,
            "tag": tag,
            "attrs": attr_dict,
            "start": start_off,
            "end": tag_end if closed else None,
        }
        self.nodes.append(node)
        if not closed:
            self.stack.append(node)

    def feed_text(self, text):
        self.raw = text
        self.line_offsets = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self.line_offsets.append(i + 1)
        self.feed(text)
        end_off = len(text)
        while self.stack:
            node = self.stack.pop()
            if node["end"] is None:
                node["end"] = end_off
        return self.nodes


def read_html(path):
    raw_bytes = open(path, "rb").read()
    m = re.search(br"charset=[\"']?([a-zA-Z0-9_-]+)", raw_bytes[:4096], re.I)
    candidates = []
    if m:
        candidates.append(m.group(1).decode("ascii", "ignore"))
    candidates += ["utf-8", "cp1251"]
    for enc in candidates:
        try:
            return raw_bytes.decode(enc), enc
        except (UnicodeDecodeError, LookupError):
            continue
    return raw_bytes.decode("utf-8", errors="replace"), "utf-8-replace"


TAG_STRIP_RE = re.compile(r"<[^>]+>")


def visible_text(fragment):
    return html.unescape(TAG_STRIP_RE.sub(" ", fragment))


def matches(node, sel, raw):
    tag, classes, attrs = sel
    if tag != "*" and node["tag"] != tag:
        return False
    node_classes = node["attrs"].get("class", "").split()
    for cls in classes:
        if cls not in node_classes:
            return False
    for k, v in attrs.items():
        if k not in node["attrs"]:
            return False
        if v is not None and node["attrs"][k] != v:
            return False
    return True


def merge_intervals(intervals):
    merged = []
    for s, e in sorted(intervals):
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def process_file(src, dst, rules, apply, in_root):
    text, encoding = read_html(src)
    parser = BlockParser()
    nodes = parser.feed_text(text)
    by_id = {n["id"]: n for n in nodes}
    total_hits = 0
    remove_spans = []
    for rule in rules:
        sel = parse_selector(rule["selector"])
        needle = rule.get("contains")
        rule_files = rule.get("files")
        if rule_files:
            rel = os.path.relpath(src, rule["_in_root"])
            if not any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(os.path.basename(src), pat) for pat in rule_files):
                continue
        for n in nodes:
            if not matches(n, sel, text):
                continue
            if needle:
                fragment = visible_text(text[n["start"]:n["end"]])
                if needle not in fragment:
                    continue
            total_hits += 1
            remove_spans.append((n["start"], n["end"]))
    merged = merge_intervals(remove_spans)
    removed_chars = sum(e - s for s, e in merged)
    if apply and merged:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        out = []
        prev = 0
        for s, e in merged:
            out.append(text[prev:s])
            prev = e
        out.append(text[prev:])
        out_bytes = "".join(out).encode(encoding if encoding != "utf-8-replace" else "utf-8")
        with open(dst, "wb") as f:
            f.write(out_bytes)
    elif apply:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.abspath(src) != os.path.abspath(dst):
            with open(src, "rb") as fsrc, open(dst, "wb") as fdst:
                fdst.write(fsrc.read())
    return {
        "file": os.path.relpath(src, in_root),
        "matched_blocks": total_hits,
        "removed_fragments": len(merged),
        "removed_chars": removed_chars,
        "encoding": encoding,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Удаление выбранных HTML-блоков из архива переписки")
    ap.add_argument("--input", required=True, help="Папка с исходными HTML-файлами")
    ap.add_argument("--rules", required=True, help="JSON-файл с правилами удаления")
    ap.add_argument("--out", help="Папка для результата (обязательна для --apply)")
    ap.add_argument("--apply", action="store_true", help="Записать изменённые файлы в --out (без флага — только предпросмотр)")
    ap.add_argument("--pattern", default="*.html", help="Маска HTML-файлов, по умолчанию *.html (ищет рекурсивно)")
    ap.add_argument("--report", default="report.json", help="Путь к отчёту JSON без текстов сообщений")
    args = ap.parse_args(argv)

    if args.apply:
        if not args.out:
            ap.error("Для --apply укажите --out")
        if os.path.abspath(args.out) == os.path.abspath(args.input) or os.path.commonpath([os.path.abspath(args.out), os.path.abspath(args.input)]) == os.path.abspath(args.input):
            ap.error("--out не должна совпадать с --input или лежать внутри неё")

    with open(args.rules, "r", encoding="utf-8") as f:
        rules = json.load(f)
    for r in rules:
        parse_selector(r["selector"])
        r["_in_root"] = args.input

    matched_files = []
    for root, dirs, files in os.walk(args.input):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            if fnmatch.fnmatch(name, args.pattern) and not name.startswith("."):
                matched_files.append(os.path.join(root, name))

    results = []
    for src in matched_files:
        rel = os.path.relpath(src, args.input)
        dst = os.path.join(args.out, rel) if args.out else ""
        results.append(process_file(src, dst, rules, args.apply, args.input))

    summary = {
        "mode": "apply" if args.apply else "dry-run",
        "files_scanned": len(results),
        "files_with_matches": sum(1 for r in results if r["matched_blocks"] > 0),
        "matched_blocks_total": sum(r["matched_blocks"] for r in results),
        "removed_fragments_total": sum(r["removed_fragments"] for r in results),
        "removed_chars_total": sum(r["removed_chars"] for r in results),
    }
    with open(args.report, "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "files": results}, f, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
