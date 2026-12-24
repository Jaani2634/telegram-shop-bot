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

print(f"\n{len(PASS)} pass, {len(FAIL)} fail")
sys.exit(1 if FAIL else 0)
