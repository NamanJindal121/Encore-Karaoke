"""Devanagari lyrics -> Hinglish (romanized Hindi), for songs with no romanized version on LRCLIB.

    "तू जो नज़रों के सामने कल होगा नहीं" -> "Tu jo nazron ke saamne kal hoga nahin"

Rule-based, in the spelling style Hinglish lyrics use (aa/ee/oo for long vowels, no diacritics).
The hard part is the inherent "a" that written Hindi carries on every consonant but speech often
drops: it goes at the end of a word (कल -> kal, not kala) and in the middle where the standard
schwa-deletion rule says so (नज़रों -> nazron, समझना -> samajhna). Compounds sometimes come out a
little off; a few very common words that the rules get wrong are listed by hand.
"""
import re
import unicodedata

# Consonants. A nukta (़) after a base letter selects the second form.
_CONS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh",
    "ञ": "n", "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d",
    "ध": "dh", "न": "n", "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r",
    "ल": "l", "ळ": "l", "व": "v", "श": "sh", "ष": "sh", "स": "s", "ह": "h",
}
_NUKTA_CONS = {"क": "q", "ख": "kh", "ग": "gh", "ज": "z", "ड": "d", "ढ": "dh", "फ": "f", "य": "y"}
# Vowel signs and independent vowels share these keys. "aa", "ii" and "uu" are long vowels whose
# spelling depends on where they fall in the word (see _vowel).
_SIGNS = {"ा": "aa", "ि": "i", "ी": "ii", "ु": "u", "ू": "uu", "ृ": "ri", "ॅ": "e", "े": "e", "ै": "ai",
          "ॉ": "o", "ो": "o", "ौ": "au"}
_INDEPENDENT = {"अ": "a", "आ": "aa", "इ": "i", "ई": "ii", "उ": "u", "ऊ": "uu", "ऋ": "ri", "ऍ": "e",
                "ए": "e", "ऐ": "ai", "ऑ": "o", "ओ": "o", "औ": "au"}
NUKTA, VIRAMA, ANUSVARA, CHANDRABINDU, VISARGA = "़", "्", "ं", "ँ", "ः"
_DIGITS = {chr(0x0966 + i): str(i) for i in range(10)}
INHERENT = "A"  # the unwritten "a" on a bare consonant, which may be dropped

# Common words the rules get wrong, or spell differently from how Hinglish lyrics usually do.
_WORDS = {
    "हूँ": "hoon", "हूं": "hoon", "क्यों": "kyun", "क्यूँ": "kyun", "क्यूं": "kyun", "यूँ": "yun", "यूं": "yun",
    "वो": "wo", "वह": "woh", "यह": "yeh", "ये": "ye", "नहीं": "nahi", "ज़िन्दगी": "zindagi",
    "ज़िंदगी": "zindagi", "ज़िन्दगानी": "zindagani", "हमसफ़र": "humsafar", "ॐ": "om",
}

_DEVANAGARI_RUN = re.compile(r"[ऀ-ॿ‌‍]+")


def has_devanagari(text: str) -> bool:
    return bool(re.search(r"[ऀ-ॿ]", text))


def _syllables(word: str) -> list[dict]:
    """Split a Devanagari word into syllables: {onset: consonant cluster, vowel, nasal, cluster}."""
    chars = [c for c in unicodedata.normalize("NFD", word) if c not in "‌‍"]
    out: list[dict] = []
    i = 0
    while i < len(chars):
        c = chars[i]
        if c in _CONS:
            onset, n_cons = "", 0
            while True:
                nukta = i + 1 < len(chars) and chars[i + 1] == NUKTA
                onset += _NUKTA_CONS.get(chars[i], _CONS[chars[i]]) if nukta else _CONS[chars[i]]
                n_cons += 1
                i += 2 if nukta else 1
                # A virama joins the next consonant into this cluster (क्य -> ky).
                if i + 1 < len(chars) and chars[i] == VIRAMA and chars[i + 1] in _CONS:
                    i += 1
                    continue
                break
            vowel = INHERENT
            if i < len(chars) and chars[i] == VIRAMA:  # a bare consonant with no vowel at all
                vowel, i = "", i + 1
            elif i < len(chars) and chars[i] in _SIGNS:
                vowel, i = _SIGNS[chars[i]], i + 1
            syl = {"onset": _cluster(onset), "vowel": vowel, "nasal": False, "cluster": n_cons > 1}
        elif c in _INDEPENDENT:
            syl, i = {"onset": "", "vowel": _INDEPENDENT[c], "nasal": False, "cluster": False}, i + 1
        else:
            i += 1  # danda, avagraha, stray marks: nothing to say
            continue
        while i < len(chars) and chars[i] in (ANUSVARA, CHANDRABINDU, VISARGA):
            if chars[i] == VISARGA:
                syl["visarga"] = True
            else:
                syl["nasal"] = True
            i += 1
        out.append(syl)
    return out


def _cluster(onset: str) -> str:
    # ज्ञ is said "gy" (ज्ञान -> gyaan); च्छ is written "chh", not "chchh" (अच्छा -> achha).
    return onset.replace("jn", "gy").replace("chchh", "chh")


def _drop_schwas(syls: list[dict]):
    """Drop the inherent 'a' where Hindi speech does (right to left, the standard rule)."""
    if len(syls) > 1 and syls[-1]["vowel"] == INHERENT and not syls[-1]["nasal"]:
        syls[-1]["vowel"] = ""  # word-final: कल -> kal
    for i in range(len(syls) - 2, 0, -1):
        s, prev, nxt = syls[i], syls[i - 1], syls[i + 1]
        if (
            s["vowel"] == INHERENT and not s["nasal"] and s["onset"]
            and prev["vowel"] and not prev["nasal"]  # a vowel before it, and no nasal cluster (ज़िंदगी)
            and nxt["onset"] and nxt["vowel"] and not nxt["cluster"]  # and a plain consonant + vowel after
        ):
            s["vowel"] = ""


def _vowel(v: str, final: bool) -> str:
    if v == INHERENT:
        return "a"
    if v in ("aa", "ii", "uu"):  # long vowels: doubled inside a word, single at its end
        return {"aa": "a", "ii": "i", "uu": "u"}[v] if final else {"aa": "aa", "ii": "ee", "uu": "oo"}[v]
    return v


def word(w: str) -> str:
    """One Devanagari word in Latin letters."""
    if w in _WORDS:
        return _WORDS[w]
    syls = _syllables(w)
    _drop_schwas(syls)
    out = []
    for i, s in enumerate(syls):
        final = i == len(syls) - 1
        # A vowel on its own is a sung sound ("आ आ" -> "aa aa"): keep it long.
        v = _vowel(s["vowel"], final and not (len(syls) == 1 and not s["onset"]))
        if s["nasal"]:
            nxt = syls[i + 1]["onset"] if not final else ""
            if final and s["vowel"] == "e":
                v = "ei"  # में -> mein, आँखें -> aankhein
            v += "m" if nxt[:1] in ("p", "b", "m") else "n"
        if s.get("visarga") and final:  # silent inside a word (दुःख -> dukh)
            v += "h"
        out.append(s["onset"] + v)
    return "".join(out)


def text(s: str) -> str:
    """Romanize every Devanagari run in a string, leaving anything else (Latin, punctuation) as is."""
    s = _DEVANAGARI_RUN.sub(lambda m: word(m.group(0)), s.replace("।", "").replace("॥", ""))
    s = "".join(_DIGITS.get(c, c) for c in s)
    return re.sub(r"\s{2,}", " ", s).strip()


def lyrics(lines: list[dict]) -> list[dict]:
    """Romanize lyric lines and their words, keeping all timing. The first letter of each line is capitalised,
    as Hinglish lyrics usually are."""
    out = []
    for line in lines:
        words = [{**w, "text": text(w["text"])} for w in line["words"]]
        words = [w for w in words if w["text"]] or words
        line_text = text(line["text"])
        if words and words[0]["text"]:
            words[0]["text"] = words[0]["text"][:1].upper() + words[0]["text"][1:]
        out.append({**line, "text": line_text[:1].upper() + line_text[1:], "words": words})
    return out
