"""Media downloader tests — mock network, koi asal download nahi.
Run: python tests-downloader.py"""
import os, sys, tempfile
_tmp = tempfile.mkdtemp(prefix="dl-test-")
os.environ["DB_PATH"] = os.path.join(_tmp, "test-shop.db")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import downloader as dl
import bot

PASS, FAIL = [], []
def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (f" — {extra}" if extra and not cond else ""))

# URL validation / SSRF
check("extract_url", dl.extract_url("ye lo https://youtu.be/abc123 dekho") == "https://youtu.be/abc123")
for bad in ("hello", "ftp://x.com/a.mp4", "http://127.0.0.1/admin",
            "http://169.254.169.254/latest/meta-data/", "http://192.168.1.1/x.jpg"):
    try:
        dl.validate_url(bad)
        check(f"block {bad[:28]}", False)
    except dl.DownloadError:
        check(f"block {bad[:28]}", True)

# Direct image detect (mock HEAD)
class FakeResp:
    def __init__(self, ctype, length=12345):
        self.headers = {"Content-Type": ctype, "Content-Length": str(length)}
    def close(self):
        pass

dl.requests.request = lambda method, url, **kw: FakeResp("image/jpeg", 54321)
r = dl.detect("https://cdn.example.com/photo.jpg")
check("direct image type", r["type"] == "image" and r["options"][0]["kind"] == "image")
check("direct image size", "53" in r["options"][0]["size_text"], r["options"][0]["size_text"])

dl.requests.request = lambda method, url, **kw: FakeResp("video/mp4", 10 * 1024 * 1024)
r = dl.detect("https://cdn.example.com/clip.mp4")
check("direct video type", r["type"] == "video")

# HTML fallback: og:image + video tag, og:video embed ignore
class FakePage:
    status_code = 200
    url = "https://example.com/post"
    headers = {"Content-Type": "text/html"}
    text = """<html><head><title>Test Post</title>
    <meta property="og:image" content="https://cdn.example.com/cover.jpg">
    <meta property="og:video" content="https://www.youtube.com/embed/abc">
    </head><body><video src="https://cdn.example.com/movie.mp4"></video>
    <img src="https://cdn.example.com/logo.png">
    <img src="https://cdn.example.com/pic1.jpg"></body></html>"""
    def raise_for_status(self):
        pass

dl.requests.request = lambda method, url, **kw: FakeResp("text/html")
dl.requests.get = lambda url, **kw: FakePage()
_orig_ytdlp = dl._detect_ytdlp
dl._detect_ytdlp = lambda url: None
r = dl.detect("https://example.com/post")
kinds = [o["kind"] for o in r["options"]]
check("html both detect", r["type"] == "both", str(kinds))
check("html embed ignore", all("youtube.com/embed" not in o["direct_url"] for o in r["options"]))
check("html logo ignore", all("logo" not in o["direct_url"] for o in r["options"]))
dl._detect_ytdlp = _orig_ytdlp

# Friendly errors
check("private error", "private" in dl._friendly_error(Exception("This is a private video")))
check("drm error", "DRM" in dl._friendly_error(Exception("DRM protected")))

# Bot wiring
check("menu button", any("menu_download" in str(b.callback_data)
                           for row in bot.menu_kb(1).inline_keyboard for b in row))
check("download cmd exists", callable(bot.download_cmd))

# Website API handler (mock detect)
bot._dl.detect = lambda url: {"ok": True, "type": "video", "title": "T", "thumbnail": "",
                              "duration": 61, "url": url,
                              "options": [{"kind": "video", "label": "🎬 720p video",
                                           "quality": "720", "size_text": "10 MB",
                                           "direct_url": "https://cdn.example.com/v.mp4"}]}
bot.WEB_API_SECRET = ""
status, out = bot.handle_download_detect({"url": "https://youtu.be/x"}, {}, "1.2.3.4")
check("web detect ok", status == 200 and out["options"][0]["file_url"].startswith("/api/download/file/"))
status, out = bot.handle_download_detect({"url": ""}, {}, "1.2.3.4")
check("web detect empty 400", status == 400)
status, out, _f, _t = bot.handle_download_file("ghalat-token")
check("web file bad token 404", status == 404)

# --- Fix round: YouTube thumbnail-only / bot-check / player clients ---
import importlib
dl = importlib.reload(dl)  # upar web test ne dl.detect mock kar diya tha
check("bot-check friendly", "server ko rok" in dl._friendly_error(
    Exception("Sign in to confirm you're not a bot")))
check("403 friendly blocked", "server ko rok" in dl._friendly_error(
    Exception("HTTP Error 403: Forbidden")))
check("video host pehchan", dl._is_video_host("https://www.youtube.com/watch?v=x")
      and dl._is_video_host("https://youtu.be/x")
      and not dl._is_video_host("https://example.com/post"))
clients = dl._client_opts("https://youtu.be/x", {"skip_download": True})
names = [c.get("extractor_args", {}).get("youtube", {}).get("player_client", [None])[0]
         for c in clients]
check("player clients sequence", names[0] is None and "tv_embedded" in names
      and "android_vr" in names and len(names) >= 5, str(names))
check("non-youtube single attempt", len(dl._client_opts("https://example.com/v", {})) == 1)

# yt-dlp fail + og:image maujood: YouTube par thumbnail result NAHI, error aaye
dl.requests.request = lambda method, url, **kw: FakeResp("text/html")
dl.requests.get = lambda url, **kw: FakePage()
_orig = dl._detect_ytdlp
dl._detect_ytdlp = lambda url: (_ for _ in ()).throw(
    Exception("Sign in to confirm you're not a bot"))
try:
    dl.detect("https://www.youtube.com/watch?v=abc123")
    check("youtube fail par thumbnail nahi", False)
except dl.DownloadError as e:
    check("youtube fail par thumbnail nahi", "server ko rok" in str(e), str(e))
dl._detect_ytdlp = _orig

# Client retry: pehla client fail, dusra formats de to video options banein
class FakeYDL:
    calls = []
    def __init__(self, opts): self.opts = opts
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def extract_info(self, url, download=False):
        FakeYDL.calls.append(self.opts)
        if len(FakeYDL.calls) == 1:
            raise Exception("Sign in to confirm you're not a bot")
        return {"title": "Test Video", "duration": 60, "thumbnail": "https://i.ytimg.com/x.jpg",
                "extractor_key": "Youtube",
                "formats": [{"height": 720, "vcodec": "avc1", "acodec": "mp4a",
                             "ext": "mp4", "format_id": "22", "url": "https://cdn.example.com/v.mp4",
                             "filesize": 1000000, "tbr": 800}]}
class FakeYtDlp: YoutubeDL = FakeYDL
_real = dl.yt_dlp
dl.yt_dlp = FakeYtDlp
r = dl._detect_ytdlp("https://youtu.be/abc123")
check("dusra client video de", r["type"] == "video"
      and any(o["kind"] == "video" and o["quality"] == "720" for o in r["options"]))
check("retry hua", len(FakeYDL.calls) == 2)

# Sirf thumbnail mile (formats khaali) to error, image result nahi
class ThumbYDL(FakeYDL):
    def extract_info(self, url, download=False):
        return {"title": "T", "thumbnail": "https://i.ytimg.com/x.jpg",
                "formats": [], "extractor_key": "Youtube"}
class FakeYtDlp2: YoutubeDL = ThumbYDL
dl.yt_dlp = FakeYtDlp2
try:
    dl._detect_ytdlp("https://youtu.be/abc123")
    check("thumbnail-only reject", False)
except Exception as e:
    check("thumbnail-only reject", "thumbnail" in str(e), str(e))
dl.yt_dlp = _real

# Logging mask: token pattern log me plain na aaye
import logging as _logging
_rec = _logging.LogRecord("httpx", _logging.INFO, __file__, 1,
                          "POST https://api.telegram.org/bot123456789:AAEfakefakefakefakefakefake12/sendMessage", (), None)
bot._MaskSecrets().filter(_rec)
check("log token mask", "AAEfake" not in _rec.getMessage()
      and "MASKED" in _rec.getMessage(), _rec.getMessage())
check("httpx warning level", _logging.getLogger("httpx").level == _logging.WARNING)


print(f"\n{len(PASS)} pass, {len(FAIL)} fail")
sys.exit(1 if FAIL else 0)
