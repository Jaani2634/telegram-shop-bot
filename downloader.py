"""Media downloader engine — public link se image/video detect + download.

RetailShop bot (Telegram) aur website (pheonixshop.store/download) dono
yehi module use karte hain. Sirf public links: DRM/paid protection nahi
todta, private/login content bypass nahi karta. Errors Roman Urdu me.
"""
import ipaddress
import os
import re
import socket
import urllib.parse

import requests

try:
    import yt_dlp
except Exception:  # pragma: no cover - server pe install na ho to bhi bot chale
    yt_dlp = None

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif", ".svg"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".m4v", ".avi"}
AUDIO_EXTS = {".mp3", ".m4a", ".ogg", ".wav", ".opus"}
MAX_DIRECT_BYTES = 300 * 1024 * 1024  # direct file download cap
# In sites par asal cheez video hai: extraction fail ho to page ki
# og:image/thumbnail ko "image mil gayi" keh kar nahi dena, saaf error dena hai.
VIDEO_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com",
               "tiktok.com", "instagram.com", "facebook.com", "fb.watch",
               "twitter.com", "x.com", "vimeo.com", "dailymotion.com",
               "twitch.tv", "reddit.com")
# YouTube player clients jo baghair login/cookies chalte hain. Datacenter IP
# par default (web) client aksar bot-check me phans jata hai; baaki clients
# bari bari try karte hain. Kisi ka account/cookies istemal nahi hota.
YT_PLAYER_CLIENTS = (None, "tv_embedded", "android_vr", "ios", "mweb",
                     "web_safari", "tv")
BLOCKED_MSG = ("Is site ne hamare server ko rok diya hai (bot check), is liye "
               "video abhi yahan se nahi mil sakti. Dusra link try karein, "
               "ya yehi link Telegram bot mein bhej kar dekhein.")


def _host_of(url):
    return (urllib.parse.urlparse(url).hostname or "").lower()


def _is_video_host(url):
    h = _host_of(url)
    return any(h == v or h.endswith("." + v) for v in VIDEO_HOSTS)


def _is_youtube(url):
    h = _host_of(url)
    return any(h == v or h.endswith("." + v)
               for v in ("youtube.com", "youtu.be", "youtube-nocookie.com"))


def _client_opts(url, extra=None):
    """Har attempt ke liye opts ki list (YouTube: har player client)."""
    if not _is_youtube(url):
        return [_ytdlp_opts(extra)]
    out = []
    for client in YT_PLAYER_CLIENTS:
        e = dict(extra or {})
        if client:
            e["extractor_args"] = {"youtube": {"player_client": [client]}}
        out.append(_ytdlp_opts(e))
    return out


class DownloadError(Exception):
    """User ko dikhane wala Roman Urdu error."""


def extract_url(text):
    m = re.search(r"https?://[^\s<>'\"]+", text or "")
    return m.group(0).rstrip(").,") if m else ""


def _host_is_public(host):
    """SSRF guard: localhost/private/metadata addresses block."""
    if not host:
        return False
    host = host.strip("[]").lower()
    if host in ("localhost",) or host.endswith(".local") or host.endswith(".internal"):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        return False
    blocked = [ipaddress.ip_network(n) for n in (
        "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
        "169.254.0.0/16", "0.0.0.0/8", "::1/128", "fc00::/7", "fe80::/10")]
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_loopback or ip.is_link_local or ip.is_multicast:
            return False
        if any(ip in net for net in blocked if ip.version == net.version):
            return False
    return True


def validate_url(url):
    url = (url or "").strip()
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise DownloadError("Ye sahi link nahi lagta. Poora link bhejein, maslan https://… se shuru ho.")
    if not _host_is_public(p.hostname or ""):
        raise DownloadError("Ye link public nahi hai ya block hai, isay download nahi kar sakta.")
    return url


def _fmt_size(n):
    try:
        n = float(n)
    except Exception:
        return ""
    if n <= 0:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def _ext_of(url):
    path = urllib.parse.urlparse(url).path.lower()
    return os.path.splitext(path)[1]


def _probe_direct(url):
    """Direct media file hai to info do, warna None."""
    ext = _ext_of(url)
    kind = None
    if ext in IMAGE_EXTS:
        kind = "image"
    elif ext in VIDEO_EXTS:
        kind = "video"
    elif ext in AUDIO_EXTS:
        kind = "audio"
    ctype = ""
    size = 0
    for method in ("head", "get"):
        try:
            r = requests.request(method, url, timeout=15, allow_redirects=True,
                                 stream=(method == "get"),
                                 headers={"User-Agent": UA})
            ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            size = int(r.headers.get("Content-Length") or 0)
            if method == "get":
                r.close()
            if ctype:
                break
        except Exception:
            pass
    if not kind:
        if ctype.startswith("image/"):
            kind = "image"
        elif ctype.startswith("video/"):
            kind = "video"
        elif ctype.startswith("audio/"):
            kind = "audio"
    if not kind:
        return None
    name = urllib.parse.unquote(os.path.basename(urllib.parse.urlparse(url).path)) or "media"
    opt = {"kind": kind, "label": {"image": "🖼 Original image", "video": "🎬 Video",
                                   "audio": "🎵 Audio"}[kind],
           "quality": "original", "direct_url": url, "size": size,
           "size_text": _fmt_size(size)}
    return {"ok": True, "type": kind, "title": name, "thumbnail": url if kind == "image" else "",
            "duration": 0, "source": urllib.parse.urlparse(url).netloc,
            "options": [opt], "url": url}


def _ytdlp_opts(extra=None):
    opts = {"quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True,
            # Sirf local test env ke liye; production me cert check on rehta hai
            "nocheckcertificate": os.getenv("DOWNLOADER_NO_CHECK_CERT") == "1",
            "socket_timeout": 30, "retries": 2,
            # Botkeep pe Node maujood hai (start.sh), YouTube extraction ke liye
            "js_runtimes": {"node": {}},
            "http_headers": {"User-Agent": UA}}
    if extra:
        opts.update(extra)
    return opts


def _friendly_error(e):
    msg = str(e).lower()
    if any(k in msg for k in ("not a bot", "bot check", "confirm you", "http error 403",
                              "403: forbidden", "too many requests", "http error 429",
                              "precondition check failed", "po token", "sabr")):
        return BLOCKED_MSG
    if any(k in msg for k in ("private", "login", "sign in", "cookies", "age-restricted",
                              "age restricted", "members-only", "members only")):
        return ("Ye content private hai ya login mangta hai. Sirf public links download ho sakte hain, "
                "login bypass nahi hota.")
    if any(k in msg for k in ("drm", "protected", "widevine")):
        return "Ye video DRM/paid protection me hai, isay download nahi kar sakta."
    if any(k in msg for k in ("not available", "removed", "deleted", "404", "unavailable")):
        return "Ye link ab available nahi hai, shayad delete ho gaya hai. Dusra link try karein."
    if "unsupported url" in msg or "no suitable extractor" in msg:
        return "Is site/link me koi image ya video nahi mila. Post ka direct public link bhejein."
    return "Link se media nahi mila. Check karein link public hai aur sahi copy hua hai, phir dobara try karein."


def _detect_ytdlp(url):
    if yt_dlp is None:
        return None
    info, last_err = None, None
    for opts in _client_opts(url, {"skip_download": True}):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                cand = ydl.extract_info(url, download=False)
        except Exception as e:  # agla player client try karo
            last_err = e
            continue
        if cand and (cand.get("formats") or cand.get("url")
                     or cand.get("_type") == "playlist"):
            info = cand
            break
        if cand and cand.get("thumbnail"):
            last_err = Exception("bot check: sirf thumbnail mila, video formats nahi")
        else:
            last_err = last_err or Exception("no formats")
    if not info:
        if last_err is not None:
            raise last_err
        return None
    if info.get("_type") == "playlist" and info.get("entries"):
        entries = [e for e in info["entries"] if e]
        if not entries:
            return None
        info = entries[0]
    formats = info.get("formats") or []
    options = []
    # Video: har height ka best single-file (audio sath) format; merge/ffmpeg
    # pe depend nahi karte taake Botkeep pe bhi chale.
    by_height = {}
    for f in formats:
        h = f.get("height")
        if not h or f.get("vcodec") in (None, "none"):
            continue
        if f.get("protocol") in ("m3u8", "m3u8_native", "http_dash_segments"):
            continue
        cur = by_height.get(h)
        # mp4/avc pehle (phone pe chalta hai), audio sath wala pehle,
        # phir bitrate. Sirf-video format download pe bestaudio se merge hoga.
        score = (1 if (f.get("ext") == "mp4") else 0,
                 1 if str(f.get("vcodec") or "").startswith("avc") else 0,
                 1 if f.get("acodec") not in (None, "none") else 0,
                 f.get("tbr") or 0)
        if cur is None or score > cur[0]:
            by_height[h] = (score, f)
    heights = sorted(by_height.keys(), reverse=True)
    # Aam quality steps rakho: sab se bari + 1080/720/480/360 ke qareeb wali
    picked = []
    if heights and heights[0] > 1080:
        picked.append(heights[0])
    for target in (1080, 720, 480, 360, 240):
        cand = [h for h in heights if h <= target and h not in picked]
        if cand:
            picked.append(max(cand))
    for h in sorted(picked, reverse=True)[:5]:
        f = by_height[h][1]
        size = f.get("filesize") or f.get("filesize_approx") or 0
        if size and f.get("acodec") in (None, "none") and info.get("duration"):
            size += int(info["duration"] * 16000)  # ~128kbps audio approx
        options.append({"kind": "video", "label": f"🎬 {h}p video", "quality": str(h),
                        "format_id": f.get("format_id"), "direct_url": f.get("url") or "",
                        "size": size, "size_text": _fmt_size(size), "ext": f.get("ext") or "mp4"})
    if not options and info.get("url") and (info.get("ext") in ("mp4", "webm", "mov")):
        options.append({"kind": "video", "label": "🎬 Video", "quality": "best",
                        "direct_url": info["url"], "size": info.get("filesize") or 0,
                        "size_text": _fmt_size(info.get("filesize") or 0),
                        "ext": info.get("ext") or "mp4"})
    # Audio (MP3 option) — video ho to audio alag se
    has_audio = any(f.get("acodec") not in (None, "none") for f in formats) or bool(options)
    if has_audio:
        options.append({"kind": "audio", "label": "🎵 Audio (MP3)", "quality": "audio",
                        "size": 0, "size_text": "", "ext": "mp3"})
    thumb = info.get("thumbnail") or ""
    if thumb:
        options.append({"kind": "image", "label": "🖼 Thumbnail image", "quality": "thumb",
                        "direct_url": thumb, "size": 0, "size_text": "", "ext": "jpg"})
    if not options:
        return None
    kinds = {o["kind"] for o in options}
    if kinds == {"image"} and _is_video_host(url):
        # Sirf thumbnail mila, video formats nahi — ye extraction fail hai,
        # thumbnail ko result bana kar nahi dena.
        raise Exception("bot check: sirf thumbnail mila, video formats nahi")
    typ = "video" if "video" in kinds else ("image" if kinds == {"image"} else "media")
    return {"ok": True, "type": typ, "title": (info.get("title") or "Media")[:200],
            "thumbnail": thumb, "duration": int(info.get("duration") or 0),
            "source": info.get("extractor_key") or urllib.parse.urlparse(url).netloc,
            "options": options, "url": url}


def _detect_html(url):
    """Aam website: og:image / og:video / img / video tags se media nikalo."""
    r = requests.get(url, timeout=20, headers={"User-Agent": UA})
    r.raise_for_status()
    ctype = (r.headers.get("Content-Type") or "").lower()
    if "html" not in ctype:
        return None
    html = r.text[:2_000_000]
    base = r.url
    title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    title = re.sub(r"\s+", " ", title_m.group(1)).strip()[:200] if title_m else "Web page"
    videos, images = [], []

    def add(lst, u):
        u = urllib.parse.urljoin(base, (u or "").strip())
        if u.startswith("http") and u not in lst and _host_is_public(urllib.parse.urlparse(u).hostname or ""):
            lst.append(u)

    for m in re.finditer(r'<meta[^>]+(?:property|name)=["\'](?:og:video(?::url)?|twitter:player:stream)["\'][^>]+content=["\']([^"\']+)', html, re.I):
        if _ext_of(m.group(1)) in VIDEO_EXTS or ".m3u8" in m.group(1):
            add(videos, m.group(1))
    for m in re.finditer(r'<(?:video|source)[^>]+src=["\']([^"\']+)', html, re.I):
        if _ext_of(m.group(1)) in VIDEO_EXTS or ".m3u8" in m.group(1):
            add(videos, m.group(1))
    for m in re.finditer(r'<meta[^>]+(?:property|name)=["\'](?:og:image(?::url)?|twitter:image)["\'][^>]+content=["\']([^"\']+)', html, re.I):
        add(images, m.group(1))
    for m in re.finditer(r'<img[^>]+src=["\']([^"\']+)', html, re.I):
        u = m.group(1)
        if _ext_of(u) in IMAGE_EXTS and not any(k in u.lower() for k in ("logo", "icon", "sprite", "avatar", "favicon")):
            add(images, u)
    options = []
    for i, v in enumerate(videos[:3]):
        options.append({"kind": "video", "label": f"🎬 Video {i+1}" if len(videos) > 1 else "🎬 Video",
                        "quality": "original", "direct_url": v, "size": 0, "size_text": "",
                        "ext": (_ext_of(v) or ".mp4").lstrip(".")})
    for i, im in enumerate(images[:6]):
        options.append({"kind": "image",
                        "label": f"🖼 Image {i+1}" if len(images) > 1 else "🖼 Image",
                        "quality": "original", "direct_url": im, "size": 0, "size_text": "",
                        "ext": (_ext_of(im) or ".jpg").lstrip(".")})
    if not options:
        return None
    kinds = {o["kind"] for o in options}
    typ = "both" if kinds == {"video", "image"} else list(kinds)[0]
    return {"ok": True, "type": typ, "title": title,
            "thumbnail": images[0] if images else "", "duration": 0,
            "source": urllib.parse.urlparse(url).netloc, "options": options, "url": url}


def detect(url):
    """Link detect karo. Return dict ya DownloadError (Roman Urdu)."""
    url = validate_url(extract_url(url) or url)
    direct = _probe_direct(url)
    if direct:
        return direct
    err = None
    try:
        info = _detect_ytdlp(url)
        if info:
            return info
    except Exception as e:
        err = e
    if not _is_video_host(url):
        try:
            info = _detect_html(url)
            if info:
                return info
        except Exception:
            pass
    if err is not None:
        raise DownloadError(_friendly_error(err))
    if _is_video_host(url):
        raise DownloadError(BLOCKED_MSG)
    raise DownloadError("Is link me koi image ya video nahi mila. Post ka direct public link bhejein.")


def download_file(url, option, outdir):
    """Chosen option download karo, file path return. DownloadError Roman Urdu."""
    os.makedirs(outdir, exist_ok=True)
    kind = option.get("kind")
    direct = option.get("direct_url") or ""
    # Image / direct media: seedha stream download (original quality)
    if kind == "image" or (direct and option.get("quality") == "original"):
        if not direct:
            raise DownloadError("Image ka direct link nahi mila, dobara detect karein.")
        return _download_direct(direct, outdir)
    if yt_dlp is None:
        if direct:
            return _download_direct(direct, outdir)
        raise DownloadError("Downloader engine server pe available nahi, thori dair baad try karein.")
    if kind == "audio":
        fmt = "bestaudio[ext=m4a]/bestaudio/best"
        post = []
        import shutil
        if shutil.which("ffmpeg"):
            post = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                     "preferredquality": "192"}]
        opts = _ytdlp_opts({"format": fmt, "outtmpl": os.path.join(outdir, "audio.%(ext)s"),
                            "postprocessors": post})
    else:  # video
        fid = option.get("format_id")
        h = option.get("quality")
        if fid:
            fmt = (f"{fid}+bestaudio[ext=m4a]/{fid}+bestaudio/{fid}/"
                   "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best")
        elif h and str(h).isdigit():
            fmt = (f"bestvideo[height<={h}][ext=mp4]+bestaudio[ext=m4a]/"
                   f"best[height<={h}][ext=mp4]/best[height<={h}]/best")
        else:
            fmt = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"
        opts = _ytdlp_opts({"format": fmt, "outtmpl": os.path.join(outdir, "video.%(ext)s"),
                            "merge_output_format": "mp4"})
    # opts _ytdlp_opts se bana hai; YouTube par har player client bari bari.
    base_extra = {k: v for k, v in opts.items()
                  if k in ("format", "outtmpl", "postprocessors",
                           "merge_output_format")}
    last_err = None
    for attempt_opts in _client_opts(url, base_extra):
        try:
            with yt_dlp.YoutubeDL(attempt_opts) as ydl:
                ydl.download([url])
            last_err = None
            break
        except Exception as e:
            last_err = e
    if last_err is not None:
        e = last_err
        if direct:
            try:
                return _download_direct(direct, outdir)
            except Exception:
                pass
        raise DownloadError(_friendly_error(e))
    files = [os.path.join(outdir, f) for f in os.listdir(outdir)
             if os.path.isfile(os.path.join(outdir, f))]
    if not files:
        raise DownloadError("Download mukammal nahi hua, dobara try karein.")
    return max(files, key=os.path.getsize)


def _download_direct(url, outdir):
    validate_url(url)
    name = urllib.parse.unquote(os.path.basename(urllib.parse.urlparse(url).path)) or "media"
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:80] or "media"
    if "." not in name:
        name += ".bin"
    path = os.path.join(outdir, name)
    got = 0
    with requests.get(url, timeout=60, stream=True, headers={"User-Agent": UA}) as r:
        r.raise_for_status()
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype.startswith("text/html"):
            raise DownloadError("Ye direct media file nahi hai, post ka link bhejein.")
        ext_map = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
                   "image/webp": ".webp", "video/mp4": ".mp4", "video/webm": ".webm",
                   "audio/mpeg": ".mp3", "audio/mp4": ".m4a"}
        if name.endswith(".bin") and ctype in ext_map:
            name = name[:-4] + ext_map[ctype]
            path = os.path.join(outdir, name)
        with open(path, "wb") as f:
            for chunk in r.iter_content(1024 * 256):
                got += len(chunk)
                if got > MAX_DIRECT_BYTES:
                    f.close()
                    os.remove(path)
                    raise DownloadError("File bohat bari hai (300 MB se zyada), download nahi kar sakta.")
                f.write(chunk)
    if got == 0:
        raise DownloadError("File khaali aayi hai, dobara try karein.")
    return path
