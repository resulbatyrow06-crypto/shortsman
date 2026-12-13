"""SHORTSMAN AI v1: один Short -> Telegram."""
import json, os, random, re, subprocess, sys, time, wave
from pathlib import Path
import requests

VOICE = "en_US-joe-medium"          # мужской голос, датасет CC0
HISTORY = Path("history.json")
SCRIPTS = Path("scripts.json")
WORK = Path("work")
W, H, FPS = 1080, 1920, 30


def env(name):
    value = os.getenv(name, "").strip()
    if not value:
        sys.exit(f"Нет секрета {name}. Добавьте его в Settings > Secrets and variables > Actions.")
    return value


def request(method, url, what, **kw):
    """HTTP с повторами. Не печатает URL, чтобы токен не попал в лог."""
    error = ""
    for attempt in range(4):
        try:
            r = requests.request(method, url, timeout=180, **kw)
            if r.ok:
                return r
            error = f"HTTP {r.status_code}: {r.text[:300]}"
            if r.status_code not in (429, 500, 502, 503, 504):
                break
        except requests.RequestException as e:
            error = type(e).__name__
        time.sleep(15 * (attempt + 1))
        for f in kw.get("files", {}).values():
            f[1].seek(0)
    sys.exit(f"Ошибка: {what}. {error}")


def run(*cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode:
        sys.exit(f"Ошибка {cmd[0]}: {p.stderr[-1500:]}")
    return p.stdout


def load_history():
    return json.loads(HISTORY.read_text()) if HISTORY.exists() else []


def make_script(history):
    """Берёт следующий неиспользованный сценарий из scripts.json (ИИ-сервис не нужен)."""
    used = {h["topic"] for h in history}
    left = [s for s in json.loads(SCRIPTS.read_text(encoding="utf-8")) if s["topic"] not in used]
    if not left:
        sys.exit("Сценарии закончились. Добавьте новые в scripts.json.")
    data = left[0]
    data["left"] = len(left) - 1
    return data


def speak(text, out):
    run(sys.executable, "-m", "piper", "-m", VOICE, "--data-dir", "voices",
        "-f", str(out), "--", text)


def duration(wav):
    with wave.open(str(wav)) as w:
        return w.getnframes() / w.getframerate()


def find_clip(query, used, out):
    key = env("PIXABAY_API_KEY")
    for q in (query, "cat", "animal"):
        hits = request("GET", "https://pixabay.com/api/videos/", "Pixabay",
                       params={"key": key, "q": q[:100], "video_type": "film",
                               "safesearch": "true", "per_page": 20},
                       ).json().get("hits", [])
        hits = [h for h in hits if h["id"] not in used]
        # берём из самых подходящих, чтобы кадры соответствовали тексту
        top = hits[:6]
        random.shuffle(top)
        for h in top + hits[6:]:
            files = [f for f in h["videos"].values() if f.get("url") and f.get("width")]
            if not files:
                continue
            # высота около 1080 и выше, без тяжёлого 4K
            best = min(files, key=lambda f: abs(f["height"] - 1080) if f["height"] <= f["width"]
                       else abs(f["height"] - H))
            out.write_bytes(request("GET", best["url"], "скачивание видео").content)
            used.add(h["id"])
            return h["pageURL"]
    sys.exit(f"Pixabay не нашёл видео для: {query}")


def ass_time(t):
    cs = int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def write_subtitles(scenes, lengths, out):
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Main,DejaVu Sans,82,&H0000F0FF,&H0000F0FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,7,2,2,80,80,520,1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""
    lines, start = [], 0.0
    for scene, length in zip(scenes, lengths):
        words = re.sub(r"[{}\\]", "", scene["text"]).split()
        chunks = [words[i:i + 3] for i in range(0, len(words), 3)]
        total = sum(len(" ".join(c)) for c in chunks)
        t = start
        for chunk in chunks:
            text = " ".join(chunk)
            end = t + length * len(text) / total
            lines.append(f"Dialogue: 0,{ass_time(t)},{ass_time(end)},Main,,0,0,0,,"
                         f"{{\\fscx85\\fscy85\\t(0,120,\\fscx100\\fscy100)}}{text.upper()}")
            t = end
        start += length
    out.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")


def render(scenes):
    parts, lengths, sources, used = [], [], [], set()
    for i, scene in enumerate(scenes):
        wav, clip, part = WORK / f"{i}.wav", WORK / f"{i}_src.mp4", WORK / f"{i}.mp4"
        speak(scene["text"], wav)
        # выравниваем по кадрам, чтобы субтитры и звук не расходились
        frames = round((duration(wav) + 0.15) * FPS)
        length = frames / FPS
        sources.append(find_clip(scene["query"], used, clip))
        run("ffmpeg", "-y", "-stream_loop", "-1", "-i", str(clip), "-i", str(wav),
            "-filter_complex",
            f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
            f"fps={FPS},eq=saturation=1.15:contrast=1.05,setsar=1[v];"
            f"[1:a]aresample=48000,apad[a]",
            "-map", "[v]", "-map", "[a]", "-frames:v", str(frames), "-t", f"{length:.4f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
            "-c:a", "pcm_s16le", "-ac", "2", "-f", "matroska", str(part))
        parts.append(part)
        lengths.append(length)
    (WORK / "list.txt").write_text("".join(f"file '{p.name}'\n" for p in parts))
    write_subtitles(scenes, lengths, WORK / "subs.ass")
    final = WORK / "short.mp4"
    run("ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(WORK / "list.txt"),
        "-vf", f"ass={WORK / 'subs.ass'}", "-c:v", "libx264", "-preset", "veryfast",
        "-crf", "23", "-maxrate", "6M", "-bufsize", "12M", "-pix_fmt", "yuv420p",
        "-af", "loudnorm=I=-14:TP=-1.5", "-ar", "48000", "-c:a", "aac", "-b:a", "160k",
        "-movflags", "+faststart", str(final))
    return final, sources


def send(video, data, sources):
    base = f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}"
    chat = env("TELEGRAM_CHAT_ID")
    if video.stat().st_size > 49_000_000:
        sys.exit("Видео больше 49 МБ, Telegram его не примет.")
    with video.open("rb") as f:
        request("POST", f"{base}/sendVideo", "отправка видео в Telegram",
                data={"chat_id": chat, "caption": data["title"][:1000],
                      "supports_streaming": "true", "width": W, "height": H},
                files={"video": ("short.mp4", f, "video/mp4")})
    info = (f"ЗАГОЛОВОК:\n{data['title']}\n\nОПИСАНИЕ:\n{data.get('description', '')}\n\n"
            f"{' '.join(data.get('hashtags', []))}\n\nСЦЕНАРИЙ (проверьте факт):\n"
            + " ".join(s["text"] for s in data["scenes"])
            + f"\n\nОсталось сценариев: {data['left']}"
            + "\n\nИсточники (Pixabay):\n" + "\n".join(sources))
    request("POST", f"{base}/sendMessage", "отправка описания",
            data={"chat_id": chat, "text": info[:4000], "disable_web_page_preview": "true"})


def main():
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "PIXABAY_API_KEY"):
        env(name)
    WORK.mkdir(exist_ok=True)
    history = load_history()
    data = make_script(history)
    video, sources = render(data["scenes"])
    send(video, data, sources)
    history.append({"topic": data["topic"], "title": data["title"]})
    HISTORY.write_text(json.dumps(history, ensure_ascii=False, indent=1))
    print("Готово: видео отправлено в Telegram.")


if __name__ == "__main__":
    main()
