from __future__ import annotations

import codecs
import re
from dataclasses import dataclass
from pathlib import Path

FORMATS = {".ass", ".srt"}
LINE_BREAK = re.compile(r"\r\n|\n|\r")
SRT_TIME = r"\d{2,}:\d{2}:\d{2}[,.]\d{3}"
SRT_RANGE = re.compile(rf"({SRT_TIME})[ \t]+-->[ \t]+({SRT_TIME})(?:[ \t]+.*)?")
ASS_TIME = re.compile(r"\d+:\d{2}:\d{2}\.\d{2}")
ASS_TAG = re.compile(r"\{[^{}]*\}|\\h")
SRT_TAG = re.compile(r"</?(?:i|b|u|s|font|ruby|rt|rp|span)\b[^<>\r\n]*>|\{[^{}\r\n]*\}", re.I)
ASS_EFFECT = re.compile(r"\\(?:pos|move|org|clip|iclip|fad|fade|t)\s*\(|\\(?:k[fo]?|kt|p)\s*\d", re.I)
TIMED_EFFECT = re.compile(r"\\(?:move|fad|fade|t)\s*\(|\\(?:k[fo]?|kt)\s*\d", re.I)
SPECIAL_STYLE = re.compile(r"signs?|karaoke|lyrics?|credits?|(?:^|[ _-])(?:op|ed|song|note)(?:$|[ _-])|招牌|歌词|注释|特效|署名", re.I)
CREDIT = re.compile(r"^(?:(?:翻译|校对|时轴|字幕(?:制作)?|压制|translated by|subtitles by)\s*[:：]\s*(.+)|(.{1,36}字幕组))$", re.I)


def time_ms(value: str) -> int:
    hours, minutes, rest = value.split(":")
    seconds, fraction = re.split(r"[.,]", rest)
    if int(minutes) >= 60 or int(seconds) >= 60:
        raise ValueError(f"无效时间码 {value}")
    return 3_600_000 * int(hours) + 60_000 * int(minutes) + 1000 * int(seconds) + int(fraction.ljust(3, "0"))


def timestamp(milliseconds: int, format_: str = ".srt", separator: str = ",") -> str:
    if milliseconds < 0:
        raise ValueError("时间码不能为负数")
    if format_ == ".ass":
        milliseconds = ((milliseconds + 5) // 10) * 10
    seconds, fraction = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if format_ == ".ass":
        return f"{hours}:{minutes:02d}:{seconds:02d}.{fraction // 10:02d}"
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{separator}{fraction:03d}"


@dataclass(frozen=True)
class Cue:
    id: str
    start: int
    end: int
    text: str
    text_span: tuple[int, int]
    start_span: tuple[int, int]
    end_span: tuple[int, int]
    style: str = ""
    speaker: str = ""
    special: bool = False
    timed_effect: bool = False

    @property
    def visible(self) -> str:
        text = ASS_TAG.sub("", SRT_TAG.sub("", self.text))
        return re.sub(r"\\[Nnh]|\n", " ", text).strip()


@dataclass
class Track:
    format: str
    raw: bytes
    text: str
    encoding: str
    bom: bytes
    cues: list[Cue]

    def replacement(self, cue: Cue, value: str, *, preserve_encoding: bool = True) -> str:
        if not value.strip() or re.search(r"[\x00-\x08\x0b-\x1f\x7f\u2028\u2029\ud800-\udfff]", value):
            raise ValueError(f"{cue.id} 的建议为空或含无效控制字符")
        tags = ASS_TAG if self.format == ".ass" else SRT_TAG
        if tags.findall(cue.text) != tags.findall(value):
            raise ValueError(f"{cue.id} 的替换改变了字幕标签")
        if [bool(part.strip()) for part in tags.split(cue.text)] != [bool(part.strip()) for part in tags.split(value)]:
            raise ValueError(f"{cue.id} 的替换改变了标签的文本范围")
        plain = tags.sub("", value)
        if self.format == ".ass":
            plain = re.sub(r"\\[Nn]", "", plain)
            if "\n" in value or re.search(r"[{}\\]", plain):
                raise ValueError(f"{cue.id} 的 ASS 正文须使用 \\N 换行，并保留控制结构")
        elif "-->" in plain or any(not line.strip() for line in value.split("\n")):
            raise ValueError(f"{cue.id} 的 SRT 正文含空行或时间轴分隔符")
        if not plain.strip():
            raise ValueError(f"{cue.id} 缺少可见文本")
        if preserve_encoding:
            try:
                value.encode(self.encoding)
            except UnicodeEncodeError as error:
                raise ValueError(f"{cue.id} 的译文无法用原字幕编码保存") from error
        return value

    def render(self, text_edits: dict[str, str] | None = None,
               times: dict[str, tuple[int, int]] | None = None, *, utf8: bool = False) -> bytes:
        text_edits = text_edits or {}
        times = times or {}
        if not text_edits and not times and not utf8:
            return self.raw
        cue_ids = {cue.id for cue in self.cues}
        if (text_edits.keys() | times.keys()) - cue_ids:
            raise ValueError("编辑引用了未知事件")
        default_break = LINE_BREAK.search(self.text)
        replacements = []
        for cue in self.cues:
            if cue.id in text_edits and text_edits[cue.id] != cue.text:
                value = self.replacement(cue, text_edits[cue.id], preserve_encoding=not utf8)
                line_break = LINE_BREAK.search(self.text, *cue.text_span) or default_break
                replacements.append((*cue.text_span, value.replace("\n", line_break[0] if line_break else "\n")))
            if cue.id in times and tuple(times[cue.id]) != (cue.start, cue.end):
                left, right = times[cue.id]
                if not isinstance(left, int) or not isinstance(right, int) or left < 0 or right <= left:
                    raise ValueError(f"{cue.id} 的起止时间无效")
                for span, value in zip((cue.start_span, cue.end_span), (left, right)):
                    previous = self.text[slice(*span)]
                    replacements.append((*span, timestamp(value, self.format, "." if "." in previous else ",")))
        chunks = []
        position = 0
        for start, end, value in sorted(replacements):
            chunks.extend((self.text[position:start], value))
            position = end
        chunks.append(self.text[position:])
        encoding = "utf-8" if utf8 else self.encoding
        result = (b"" if utf8 else self.bom) + "".join(chunks).encode(encoding)
        checked = read_track(self.format, result, encoding=encoding)
        if len(checked.cues) != len(self.cues):
            raise ValueError("写回后条目数量发生变化")
        return result


def read_track(format_: str, data: bytes, role: str = "c", encoding: str | None = None) -> Track:
    format_ = format_.lower()
    if format_ not in FORMATS:
        raise ValueError("目前支持 ASS 和 SRT")
    bom = b""
    for marker, codec in ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"),
                          (codecs.BOM_UTF16_BE, "utf-16-be")):
        if data.startswith(marker):
            bom, encoding = marker, codec
            break
    try:
        encoding = codecs.lookup(encoding or "utf-8").name
    except LookupError as error:
        raise ValueError("无法识别原字幕编码") from error
    if encoding not in {"utf-8", "utf-16-le", "utf-16-be", "gb18030", "big5", "cp932", "shift_jis", "cp1252"}:
        raise ValueError("请选择支持的字幕编码")
    try:
        text = data[len(bom):].decode(encoding)
    except UnicodeDecodeError as error:
        raise ValueError("字幕解码失败，请选定原文件编码后重新导入") from error
    if text.encode(encoding) != data[len(bom):] or "\x00" in text:
        raise ValueError("原文件编码无法安全往返，请导入 UTF-8 或原始正确编码的字幕")
    lines = [(match.start(), match[0].rstrip("\r\n"))
             for match in re.finditer(r"[^\r\n]*(?:\r\n|\n|\r|$)", text) if match[0]]
    cues = list(parse_ass(lines, role) if format_ == ".ass" else parse_srt(lines, len(text), role))
    if not cues or any(cue.end <= cue.start for cue in cues):
        raise ValueError("字幕缺少可解析事件，或存在结束早于开始的时间码")
    return Track(format_, data, text, encoding, bom, cues)


def parse_ass(lines: list[tuple[int, str]], role: str):
    in_events = False
    fields = []
    count = 0
    for offset, line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            in_events = stripped.lower() == "[events]"
            fields = []
        if not in_events:
            continue
        name, colon, body = line.partition(":")
        if not colon:
            continue
        kind = name.strip().lower()
        if kind == "format":
            fields = [key.strip().lower() for key in body.split(",")]
        if kind != "dialogue":
            continue
        required = {"start", "end", "style", "text"}
        if not required.issubset(fields) or fields[-1] != "text" or len(fields) != len(set(fields)):
            raise ValueError("ASS Events 的 Format 必须声明 Start、End、Style，并以 Text 结尾")
        parts = body.split(",", len(fields) - 1)
        if len(parts) != len(fields):
            raise ValueError("ASS Dialogue 与 Format 声明的字段数量不符")
        position = offset + len(name) + 1
        spans = {}
        for key, part in zip(fields, parts):
            spans[key] = (position + len(part) - len(part.lstrip()), position + len(part.rstrip()))
            position += len(part) + 1
        values = dict(zip(fields, parts))
        start, end = values["start"].strip(), values["end"].strip()
        if not ASS_TIME.fullmatch(start) or not ASS_TIME.fullmatch(end):
            raise ValueError(f"无效 ASS 时间码 {start!r} → {end!r}")
        count += 1
        value = values["text"]
        tags = "".join(ASS_TAG.findall(value))
        visible = re.sub(r"\\[Nn]", " ", ASS_TAG.sub("", value)).strip()
        style = values["style"].strip()
        special = not visible or bool(values.get("effect", "").strip() or ASS_EFFECT.search(tags)
                                     or SPECIAL_STYLE.search(style) or CREDIT.fullmatch(visible))
        right = offset + len(line)
        yield Cue(f"{role}{count}", time_ms(start), time_ms(end), value, (right - len(value), right),
                  spans["start"], spans["end"], style, values.get("name", values.get("actor", "")).strip(),
                  special, bool(TIMED_EFFECT.search(tags)))


def parse_srt(lines: list[tuple[int, str]], length: int, role: str):
    count = 0
    block = []
    for offset, line in [*lines, (length, "")]:
        if line.strip():
            block.append((offset, line))
            continue
        if not block:
            continue
        times = SRT_RANGE.fullmatch(block[1][1].strip()) if len(block) >= 3 else None
        if not block[0][1].strip().isdecimal() or times is None:
            raise ValueError(f"无效 SRT 字幕块，偏移 {block[0][0]}")
        count += 1
        base = block[1][0] + len(block[1][1]) - len(block[1][1].lstrip())
        start_span, end_span = (tuple(base + value for value in times.span(index)) for index in (1, 2))
        value = "\n".join(item for _, item in block[2:])
        plain = SRT_TAG.sub("", value).strip()
        yield Cue(f"{role}{count}", time_ms(times[1]), time_ms(times[2]), value,
                  (block[2][0], block[-1][0] + len(block[-1][1])), start_span, end_span,
                  special=not plain or bool(CREDIT.fullmatch(plain)))
        block = []


def srt_bytes(rows) -> bytes:
    return ("\n\n".join(f"{index}\n{timestamp(start)} --> {timestamp(end)}\n{text}"
                        for index, (start, end, text) in enumerate(rows, 1)) + "\n").encode()


def load(path: Path, role: str = "c", encoding: str | None = None) -> Track:
    return read_track(path.suffix, path.read_bytes(), role, encoding)
