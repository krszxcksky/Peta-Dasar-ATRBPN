"""Bahasa antarmuka. Teks Indonesia di kode adalah kuncinya; terjemahannya ada di english.py. Hanya pustaka standar."""
from .english import WORDS

LANGUAGES = ("id", "en")
_now = "id"


def language():
    return _now


def use(code):
    global _now
    _now = code if code in LANGUAGES else "id"


class Text(str):
    """Teks yang tahu cara menyusun dirinya lagi, jadi yang sedang tampil bisa ikut berganti bahasa."""

    def __new__(cls, make):
        text = super().__new__(cls, make())
        text.make = make
        return text

    def now(self):
        return Text(self.make)

    def __str__(self):      # supaya str(galat) tetap membawa cara menyusunnya
        return self

    def __mod__(self, values):
        if isinstance(values, tuple):
            values = tuple(str(v) if isinstance(v, Exception) else v for v in values)
        elif isinstance(values, Exception):
            values = str(values)
        return Text(lambda: str.__mod__(self.make(), _fresh(values)))

    def __add__(self, other):
        return Text(lambda: str.__add__(self.make(), _fresh(other)))

    def __radd__(self, other):
        return Text(lambda: str.__add__(_fresh(other), self.make()))


def _fresh(value):
    if isinstance(value, tuple):
        return tuple(_fresh(v) for v in value)
    return value.make() if isinstance(value, Text) else value


def tr(text):
    return Text(lambda: WORDS.get(text, text) if _now == "en" else text)


def joined(separator, items):
    items = tuple(items)
    return Text(lambda: str.join(_fresh(separator), _fresh(items)))


def number(value):
    """Angka dengan pemisah ribuan: titik di Indonesia, koma di Inggris."""
    return Text(lambda: "{:,}".format(value) if _now == "en" else "{:,}".format(value).replace(",", "."))
