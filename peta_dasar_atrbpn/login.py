"""Halaman CAPTCHA portal untuk ditampilkan di dialog plugin. Hanya pustaka standar.

Plugin menampilkan gambar CAPTCHA apa adanya; jawabannya selalu diketik oleh pengguna.
Formulir dibaca dari halaman portal, jadi nama kolom tidak ditebak. Bila bentuknya tidak
dikenali, diagnosis() memberi ringkasan tanpa cookie, token, atau jawaban.
"""
import re
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from urllib.parse import urlencode, urljoin, urlsplit

from .i18n import tr

# Portal menolak foto udara (403) untuk identitas QGIS. Identitas peramban dipakai dengan izin ATR/BPN
# menurut konfirmasi pemilik plugin (28 Desember 2026), dan hanya untuk alamat portal.
# Satu sesi memakai satu identitas, jadi CAPTCHA dan tile mengirim teks yang sama.
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/159.0.0.0 Safari/537.36")
CAPTCHA_PATH = "/?cap/"
# Jenis lain dianggap teks, seperti di peramban: portal menulis type="ext" untuk kolom CAPTCHA.
OTHER_TYPES = ("hidden", "submit", "button", "reset", "image", "file", "checkbox", "radio", "password", "color",
               "date", "datetime-local", "month", "week", "time", "range", "email", "url")
MAP_PAGE = "90"   # halaman peta: halaman depan membukanya dengan POST m=90&app=&t=<waktu>
VARIABLE_RE = re.compile(r"""\b([A-Za-z_]\w*)\s*=\s*(['"])([^'"\n]*)\2\s*;""")
MAP_SCRIPT_RE = re.compile(r"""['"](\./\?js/map\d*/)['"]\s*\+\s*(\w+)""")
REJECTED_RE = re.compile(r"invalid\s+captcha", re.I)   # pesan portal untuk jawaban yang salah
CODE_RE = re.compile(r"\?cap\b|captcha|tileLayer|\?wms|\bbw\b|setRequestHeader", re.I)
# Rangkaian panjang yang memuat angka dianggap token; kata biasa dan nama berkas tetap terbaca.
SECRET_RE = re.compile(r"(?=[A-Za-z+_=-]*[0-9])[0-9A-Za-z+_=-]{16,}")


class LoginError(Exception):
    pass


class _Page(HTMLParser):
    """Kumpulkan formulir, gambar, dan skrip dari halaman."""

    def __init__(self, html):
        super().__init__()
        self.outside = {"action": "", "method": "", "fields": [], "images": []}
        self.forms = []
        self.scripts = []
        self.inline = []
        self.map_code = ""
        self.text = []
        self._form = self.outside
        self._in_script = False
        self._in_style = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag == "form":
            self._form = {"action": a.get("action", ""), "method": a.get("method", "get").lower(),
                          "fields": [], "images": []}
            self.forms.append(self._form)
        elif tag in ("input", "button"):
            kind = a.get("type", "submit" if tag == "button" else "text").lower()
            self._form["fields"].append({"name": a.get("name", ""), "id": a.get("id", ""), "type": kind,
                                         "value": a.get("value", ""), "checked": "checked" in a})
        elif tag == "img":
            self._form["images"].append(a.get("src", ""))
        elif tag == "style":
            self._in_style = True
        elif tag == "script":
            self._in_script = True
            if a.get("src"):
                self.scripts.append(a["src"])

    def handle_endtag(self, tag):
        if tag == "form":
            self._form = self.outside
        elif tag == "style":
            self._in_style = False
        elif tag == "script":
            self._in_script = False

    def handle_data(self, data):
        if self._in_script:
            self.inline.append(data)
        elif data.strip() and not self._in_style:
            self.text.append(data.strip())


def _is_captcha_image(src):
    return "?cap" in src.lower() or "captcha" in src.lower()


def _answer_field(form, page):
    if any(f["type"] == "password" for f in form["fields"]):
        return None   # formulir masuk akun, bukan CAPTCHA saja
    texts = [f for f in form["fields"] if f["type"] not in OTHER_TYPES and f["name"]]
    named = [f for f in texts if "cap" in (f["name"] + f["id"]).lower()]
    if len(named) == 1:
        return named[0]["name"]
    if len(texts) == 1:
        if any(_is_captcha_image(src) for f in page.forms + [page.outside] for src in f["images"]):
            return texts[0]["name"]
    return None


class CaptchaLogin:
    def __init__(self, base):
        self.base = base
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.pages = []
        self.form = None
        self.field = None
        self.rejected = False   # True: portal menyatakan jawabannya salah
        self.notes = []

    def _request(self, url, data=None):
        if urlsplit(url)[:2] != urlsplit(self.base)[:2]:
            raise LoginError(tr("Halaman portal mengarah ke alamat lain (%s).") % urlsplit(url).netloc)
        req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, "Referer": self.base + "/"})
        try:
            res = self.opener.open(req, timeout=15)
        except urllib.error.HTTPError as err:
            res = err
        except OSError as exc:
            raise LoginError(tr("Portal tidak bisa dihubungi: %s") % exc)
        with res:
            try:
                body = res.read()
            except OSError as exc:
                raise LoginError(tr("Jawaban portal terputus: %s") % exc)
            ctype = res.headers.get("Content-Type", "").split(";")[0]
            parts = urlsplit(url)
            self.notes.append("%s %s%s -> HTTP %s, %s, %d byte" % (
                "POST" if data is not None else "GET", parts.path, "?" + parts.query.split("=")[0] if parts.query else "",
                res.code, ctype, len(body)))
            return body

    def _visit(self, url, data=None):
        """Baca satu halaman; kembalikan True bila formulir CAPTCHA ada di sana."""
        page = _Page(self._request(url, data).decode("utf-8", "replace"))
        self.pages.append(page)
        self.form = next((f for f in page.forms if _answer_field(f, page)), None)
        self.field = _answer_field(self.form, page) if self.form else None
        return self.form is not None

    def open_map(self):
        """Buka halaman peta. Kembalikan True bila portal tidak meminta CAPTCHA (lagi)."""
        self._visit(self.base + "/", urlencode({"m": MAP_PAGE, "app": "", "t": str(int(time.time()))}).encode())
        self._read_map()
        return self.form is None

    def _read_map(self):
        """Muat skrip peta seperti yang dilakukan halaman portal. Kembalikan False bila ini bukan halaman peta."""
        page = self.pages[-1]
        code = "\n".join(page.inline)
        script = MAP_SCRIPT_RE.search(code)
        if not script:
            return False
        variables = {m.group(1): m.group(3) for m in VARIABLE_RE.finditer(code)}
        path = script.group(1) + variables.get(script.group(2), "")
        page.map_code = self._request(urljoin(self.base + "/", path)).decode("utf-8", "replace")
        return True

    def start(self):
        """Buka halaman portal sampai formulir CAPTCHA dan kembalikan isi gambarnya."""
        home = self.base + "/"
        if not self._visit(home):
            self.open_map()
        images = [src for page in reversed(self.pages) for f in page.forms + [page.outside] for src in f["images"]
                  if _is_captcha_image(src)]
        # Gambar diminta sekali saja: setiap permintaan bisa mengganti jawabannya.
        return self._request(urljoin(home, images[0] if images else CAPTCHA_PATH))

    def submit(self, answer):
        """Kirim jawaban pengguna. Kembalikan False bila portal menampilkan CAPTCHA lagi."""
        if not self.form:
            raise LoginError(tr("Formulir CAPTCHA portal belum dikenali plugin."))
        data = []
        for f in self.form["fields"]:
            if f["name"] == self.field:
                data.append((f["name"], answer))
            elif f["name"] and (f["checked"] or f["type"] not in ("checkbox", "radio", "button", "reset", "image", "file")):
                # Kolom lain dikirim dengan isi bawaan halaman, seperti yang dilakukan peramban.
                data.append((f["name"], f["value"]))
        url = urljoin(self.base + "/", self.form["action"])
        if self.form["method"] == "post":
            reply = self._request(url, urlencode(data).encode())
        else:
            reply = self._request(url.split("?")[0] + "?" + urlencode(data))
        page = _Page(reply.decode("utf-8", "replace"))
        self.pages.append(page)
        if any(_answer_field(f, page) for f in page.forms):
            self.rejected = bool(REJECTED_RE.search(" ".join(page.text)))
            return False
        return self._read_map() or self.open_map()

    def session(self):
        """Kembalikan (header Cookie, User-Agent) untuk permintaan tile."""
        return "; ".join("%s=%s" % (c.name, c.value) for c in self.jar), USER_AGENT

    @staticmethod
    def _excerpts(code, limit):
        """Potongan kode di sekitar hal yang berkaitan dengan CAPTCHA dan tile."""
        out, last = [], -1
        for m in CODE_RE.finditer(code):
            if m.start() > last and len(out) < limit:
                last = m.start() + 300
                out.append("  kode: %s" % re.sub(r"[ \t\r]*\n\s*", " ⏎ ", code[max(0, m.start() - 150):last]))
        return out

    def diagnosis(self):
        """Ringkasan struktur halaman untuk memperbaiki plugin; nilai rahasia disamarkan."""
        out, seen = [], set()
        for number, page in enumerate(self.pages, 1):
            out.append("== Halaman %d: %s" % (number, " ".join(page.text)[:300]))
            for form in page.forms + [page.outside]:
                out.append("Di luar formulir:" if form is page.outside
                           else "Formulir: action=%s method=%s" % (form["action"], form["method"]))
                out += ["  kolom name=%s id=%s type=%s isi=%s" % (f["name"], f["id"], f["type"], f["value"][:40])
                        for f in form["fields"]]
                out += ["  gambar %s" % src[:120] for src in form["images"]]
            out.append("Kode halaman: %s" % " ".join(" ".join(page.inline).split())[:5000])
            if page.map_code:
                out.append("Skrip peta:")
                out += self._excerpts(page.map_code, 20)
            for src in page.scripts:
                url = urljoin(self.base + "/", src)
                # Pustaka umum (.min.js) tidak memuat cara kerja portal.
                if url in seen or ".min.js" in src or urlsplit(url).netloc != urlsplit(self.base).netloc:
                    continue
                seen.add(url)
                out.append("Skrip: %s" % src[:120])
                if len(seen) > 8:
                    continue
                try:
                    code = self._request(url).decode("utf-8", "replace")
                except LoginError as exc:
                    out.append("  %s" % exc)
                    continue
                out += self._excerpts(code, 6)
        return SECRET_RE.sub("<disamarkan>", "\n".join(["Permintaan:"] + self.notes + out))
