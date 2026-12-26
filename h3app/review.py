"""Üretilen videonun Gemini ile otomatik izlenmesi: video sesiyle birlikte bir kontrol listesine göre izlenir ve
zaman damgalı kusur listesi döner (fazladan el/kişi, nesne ışınlanması, bakış açısı sıçraması, kimlik, yazı, stil,
replikler ve dudak uyumu, ilk/son 2 saniye).

16.11.2026 kör testi (ipucu verilmeden, gerçek bir Pika videosu): gemini-2.5-flash 0–2 sn'deki fazladan eli doğru
zamanla buldu, gemini-3-flash-preview de buldu, gemini-3.5-flash-lite "kusursuz" dedi. Bu yüzden izleme kendi
model sırasını kullanır ve lite modeller burada kullanılmaz. Gemini'ye ulaşılamazsa None döner; üretim engellenmez.
"""

import difflib
import os
import re
import subprocess
import tempfile
import unicodedata

from . import config, prompt_writer

CHECKLIST = """You are a strict video QA reviewer for AI-generated video clips. Watch the whole clip frame by frame and
LISTEN to the audio. Compare it with the generation prompt and the reference pictures. Report every defect you can see
or hear, with timestamps. Check at least:
1. Anatomy and physical logic: extra or missing hands/arms/fingers, disembodied body parts, objects floating or
   teleporting between hands, objects changing size, people or objects appearing/disappearing without a cause.
2. Camera logic: unexplained point-of-view shots, sudden jumps or cuts the prompt did not ask for.
3. Identity: does each character match the reference picture / description for the whole clip?
4. Scene and style consistency over time; text or lettering that should not be there.
5. Speech: transcribe every spoken line EXACTLY as heard, word by word, in the "transcript" field.
   Do not correct what you hear toward the prompt; if a word sounds wrong, write the wrong word.
   Write spoken numbers as words, not digits. Leave out laughs, sighs and other wordless sounds.
   Also check: right language, right character, lips in sync?
6. The first 2 seconds and the last 2 seconds specifically (models often glitch there).
Severity: "high" = a viewer would clearly notice and the clip should be regenerated; "medium" = noticeable but
usable; "low" = minor. Do not invent defects: report only what you actually see or hear.
Answer ONLY with JSON: {"verdict": "pass" | "fail", "transcript": [{"start_s": number, "end_s": number,
"speaker": string, "text": string}], "defects": [{"start_s": number, "end_s": number,
"severity": "high" | "medium" | "low", "category": string, "description": string}], "summary": string}"""

# Kör dinleme: beklenen replikler ve prompt BİLEREK verilmez. 26.12.2026'da izleyici prompt'taki "boş"u gördüğü için
# söylenen "bos"u da "boş" yazdı ve hatalı videoyu seçtirdi.
LISTEN = """You are a phonetic transcriber checking a pronunciation recording. You get only the audio; the script is unknown.
Write exactly the sounds that are spoken, using %s spelling. The speaker may mispronounce words.
- Never replace an odd or meaningless word with a real word that would fit the sentence. Write the odd word.
- Listen separately to every s/ş, c/ç, z/s, g/ğ, ı/i, o/ö and u/ü. If you hear a plain s, write s, even if ş would make
  a real word.
- Write dropped sounds as dropped ("bi", not "bir", when no r is heard).
- Write numbers as words. Leave out laughs, sighs, noises and music.
Answer ONLY with JSON: {"transcript": [{"start_s": number, "end_s": number, "speaker": string, "text": string}]}
Use an empty list when nobody speaks."""

SEVERITIES = ("high", "medium", "low")
SEVERITY_TR = {"high": "yüksek", "medium": "orta", "low": "düşük"}
TIMEOUT_MS = 240_000


def _proxy(path, dest_dir):
    """İzleme için küçük kopya (540p, düşük bit hızı): istek hızlı ve satır içi gönderilebilir boyutta kalır."""
    out = os.path.join(dest_dir, "inceleme.mp4")
    try:
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", path, "-vf", "scale=-2:540",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-c:a", "aac", "-b:a", "96k", out],
                       check=True, timeout=180)
        return out
    except Exception:
        return path


def _num(value, default=0.0):
    try:
        return round(float(value or 0), 2)
    except (TypeError, ValueError):
        return default


def normalize(raw):
    """Model çıktısını tutarlı bir sözlüğe çevirir; karar, yüksek önemde kusur olup olmamasından türetilir."""
    defects = []
    for d in (raw or {}).get("defects") or []:
        if not isinstance(d, dict):
            continue
        sev = str(d.get("severity", "medium")).lower()
        try:
            start = float(d.get("start_s", 0) or 0)
            end = float(d.get("end_s", start) or start)
        except (TypeError, ValueError):
            start = end = 0.0
        defects.append({"start_s": round(start, 2), "end_s": round(max(start, end), 2),
                        "severity": sev if sev in SEVERITIES else "medium",
                        "category": str(d.get("category") or "").strip(),
                        "description": str(d.get("description") or "").strip()})
    defects.sort(key=lambda d: (SEVERITIES.index(d["severity"]), d["start_s"]))
    transcript = []
    for t in (raw or {}).get("transcript") or []:
        if isinstance(t, dict) and str(t.get("text") or "").strip():
            transcript.append({"start_s": _num(t.get("start_s")), "end_s": _num(t.get("end_s")),
                               "speaker": str(t.get("speaker") or "").strip(),
                               "text": str(t["text"]).strip()})
    return {"verdict": "fail" if any(d["severity"] == "high" for d in defects) else "pass",
            "transcript": transcript, "defects": defects, "summary": str((raw or {}).get("summary") or "").strip()}


# Arka planda kendiliğinden çıkan tabela/yazı. Altyazı ve filigran bu kurala girmez: bütün görüntüyü bozarlar.
_SIGN_RE = re.compile(r"\b(?:text|lettering|letters|sign|signs|signage|signboards?|storefront|logos?|banners?|tabela\w*|yazı\w*)\b", re.I)
_NOT_SIGN_RE = re.compile(r"\b(?:subtitles?|captions?|watermarks?|overlay|altyazı\w*|hands?|fingers?|arms?|limbs?|legs?|faces?|"
                          r"lips?|identity|teleport\w*|morph\w*|duplicat\w*|disappear\w*|vanish\w*)\b", re.I)


def soften_background_text(prompt, defects):
    """İstenmeyen arka plan yazısını en fazla orta önemde tutar, böylece tek başına yeniden üretim başlatmaz: H3 yasağa
    rağmen tabela çizebiliyor ve yeni seed bunu düzeltmiyor (17.11 ve 26.12.2026 denemeleri). Prompt ekranda belirli bir
    yazı istiyorsa (çift tırnak) dokunulmaz. Aynı kusur el, yüz ya da kaybolan nesne de anlatıyorsa dokunulmaz."""
    if re.search(r'"[^"\n]+"', re.sub(r"<d>.*?</d>", "", prompt or "", flags=re.S)):
        return defects
    for d in defects:
        if (d["severity"] == "high" and "speech" not in d["category"].lower() and _SIGN_RE.search(d["description"])
                and not _NOT_SIGN_RE.search(d["description"])):
            d["severity"] = "medium"
    return defects


def dialogue_lines(prompt):
    """Prompttaki <d> replikleri, [Turkish] gibi dil etiketi olmadan."""
    lines = []
    for m in re.findall(r"<d>(.*?)</d>", prompt or "", re.S):
        line = re.sub(r"^\s*\[[^\]]+\]\s*", "", m).strip()
        if line:
            lines.append(line)
    return lines


def words(text):
    """[(yazıldığı gibi, anahtar)]. Türkçe harfler korunur: "boş" ile "bos" farklı sayılır, amaç da bu. Söylenişi
    değiştirmeyen yazım farkları anahtarda kaybolur: büyük/küçük harf (İ/i, I/ı), kesme işareti (Paşa'nın/Paşanın),
    düzeltme işareti (Vâli/Vali)."""
    out = []
    for w in re.findall(r"[^\W_]+(?:['’‘`][^\W_]+)*", unicodedata.normalize("NFC", text or "")):
        k = re.sub(r"['’‘`]", "", w).translate(str.maketrans("âîûÂÎÛ", "aiuAİU")).replace("İ", "i")
        out.append((w, (k.replace("I", "ı").lower(), k.casefold())))     # (Türkçe, genel) küçük harf
    return out


_ONES = ("", "bir", "iki", "üç", "dört", "beş", "altı", "yedi", "sekiz", "dokuz")
_TENS = ("", "on", "yirmi", "otuz", "kırk", "elli", "altmış", "yetmiş", "seksen", "doksan")


def _spoken_words(text):
    """words(), ama 0-999 arası rakamlar yazıyla: dinleyici "üç"ü "3" yazabilir."""
    out = []
    for w, k in words(text):
        if re.fullmatch(r"[0-9]{1,3}", w):
            n = int(w)
            h, t, o = n // 100, n // 10 % 10, n % 10
            names = ([_ONES[h]] if h > 1 else []) + (["yüz"] if h else []) + [_TENS[t], _ONES[o]] if n else ["sıfır"]
            out += [(x, (x, x)) for x in names if x]
        else:
            out.append((w, k))
    return out


def _natural(exp, got):
    """İki kelime dizisi doğal söyleyişte aynı mı? Bitişik/ayrı yazım (kır atını/kıratını), yumuşak g'nin erimesi
    (doğru/doru), -yor/-yo ve uzayan son ünlü (şıra/şıraa) hata değildir. ş/s, ç/c, ı/i ve ğ/g farkı hatadır."""
    def joined(keys):
        return "".join(re.sub(r"yor$", "yo", k) for k in keys)
    e, h = joined(exp), joined(got)
    if not e or not h:
        return False
    long_vowel = r"([aeıioöuü])\1+"
    forms = {h, re.sub(long_vowel + "$", r"\1", h)}
    if e in forms:
        return True
    if "ğ" not in e:
        return False
    soft = h.replace("ğ", "")
    return e.replace("ğ", "") in {soft, re.sub(long_vowel, r"\1", soft)}


def word_diff(expected, transcript):
    """Beklenen repliklerle duyulanların kelime farkları: [{'beklenen', 'duyulan', 'saniye', 'konusan'}].
    Boş 'duyulan': kelime söylenmemiş; boş 'beklenen': fazladan söylenmiş. saniye: o repliğin başlangıcı."""
    exp = [w for line in expected for w in _spoken_words(line)]
    got = [(w, k, t) for t in transcript or [] for w, k in _spoken_words(t["text"])]
    known, said = {}, {k[0] for _, k in exp}
    for _, k in exp:                      # Türkçe ya da genel küçük harfte eşitse aynı kelimedir ("IS" = "is")
        known.setdefault(k[0], k)
        known.setdefault(k[1], k)
    a = [k for _, k in exp]
    # Günlük konuşmada "bir"in r'si düşer ("bi numara"): doğal söyleyiş, hata değil
    b = [known["bir"] if k[0] == "bi" and "bir" in said and "bi" not in said
         else known.get(k[0]) or known.get(k[1]) or k for _, k, _ in got]
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if _natural([k[0] for k in a[i1:i2]], [k[0] for k in b[j1:j2]]):
            continue
        near = got[min(j1, len(got) - 1)][2] if got else {}
        pairs = ([(i, i + 1, j, j + 1) for i, j in zip(range(i1, i2), range(j1, j2))] if i2 - i1 == j2 - j1
                 else [(i1, i2, j1, j2)])
        for x1, x2, y1, y2 in pairs:
            if _natural([k[0] for k in a[x1:x2]], [k[0] for k in b[y1:y2]]):
                continue
            seg = got[y1][2] if y2 > y1 else near
            out.append({"beklenen": " ".join(w for w, _ in exp[x1:x2]), "duyulan": " ".join(g[0] for g in got[y1:y2]),
                        "saniye": seg.get("start_s", 0), "konusan": seg.get("speaker", "")})
    return out


def diff_text(diff, limit=8):
    """'boş → bos, kızım → (söylenmedi)'"""
    text = ", ".join(f"{d['beklenen'] or '(fazladan)'} → {d['duyulan'] or '(söylenmedi)'}" for d in diff[:limit])
    return text + (f" (+{len(diff) - limit} fark daha)" if len(diff) > limit else "")


def compare_transcript(prompt, transcript):
    """Beklenen repliklerle duyulanları kelime kelime karşılaştırır; uyuşmazlık yüksek kusur. Kusurun 'words' alanı
    hangi kelimelerin nasıl duyulduğunu taşır."""
    expected = dialogue_lines(prompt)
    heard = [t["text"] for t in transcript or []]
    if not expected and not heard:
        return []
    base = {"severity": "high", "category": "speech", "words": []}
    if expected and not heard:
        return [{"start_s": 0, "end_s": 0, **base,
                 "description": "Replik duyulmadı ya da transkript boş. Beklenen: " + " / ".join(expected)}]
    full = "Beklenen: %s | Duyulan: %s" % (" / ".join(expected) or "(replik yok)", " / ".join(heard))
    if not expected:
        start = transcript[0]["start_s"]
        extra = [{"beklenen": "", "duyulan": t["text"], "saniye": t["start_s"], "konusan": t.get("speaker", "")}
                 for t in transcript]        # işaretlenebilsin diye her duyulan söz ayrı fark
        return [{"start_s": start, "end_s": start, **base, "words": extra, "description": "Replik uyuşmuyor. " + full}]
    diff = word_diff(expected, transcript)
    if not diff:
        return []
    start = diff[0]["saniye"]
    return [{"start_s": start, "end_s": start, **base, "words": diff,
             "description": f"Replik uyuşmuyor, yanlış kelimeler: {diff_text(diff)}. {full}"}]


def _audio(path, dest_dir):
    """Videonun sesi (16 kHz tek kanal wav); ses yoksa None."""
    out = os.path.join(dest_dir, "ses.wav")
    try:
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", path, "-vn", "-ac", "1",
                        "-ar", "16000", out], check=True, timeout=120)
        return out if os.path.getsize(out) > 1000 else None
    except Exception:
        return None


def transcribe(path, api_key, language="Turkish", models=None, log=None):
    """Kör dinleme: yalnızca sesi verir, prompt'u ve beklenen replikleri vermez. {'transcript', 'model'} ya da None."""
    from google.genai import types
    with tempfile.TemporaryDirectory(prefix="h3app_dinleme_") as tmp:
        wav = _audio(path, tmp)
        if not wav:
            return None
        with open(wav, "rb") as f:
            data = f.read()
    cfg = types.GenerateContentConfig(system_instruction=LISTEN.replace("%s", language), temperature=0.0,
                                      response_mime_type="application/json")
    for m in prompt_writer.available(models or config.REVIEW_MODELS):
        try:
            client = prompt_writer._client(api_key, TIMEOUT_MS)
            resp = client.models.generate_content(
                model=m, contents=[types.Part.from_bytes(data=data, mime_type="audio/wav"), "Transcribe this audio."], config=cfg)
            raw = prompt_writer._parse_json(resp.text or "")
            if not isinstance(raw, dict) or not isinstance(raw.get("transcript"), list):
                raise ValueError("transkript listesi gelmedi")
            return {"transcript": normalize(raw)["transcript"], "model": m}
        except Exception as e:
            if prompt_writer.gone(e):
                prompt_writer.mark_gone(m, log)
            elif log:
                log(f"   👂 {m} sesi yazıya dökemedi ({str(e)[:120]}).")
    return None


def _language(prompt):
    m = re.search(r"<d>\s*\[([A-Za-z ]+)\]", prompt or "")
    return m.group(1).strip() if m else "Turkish"


def review_video(path, prompt, api_key, images=(), roles=None, models=None, log=None):
    """Videoyu izletir. {'verdict', 'transcript', 'defects', 'summary', 'model'} ya da (hiçbir model yanıt vermezse) None döner."""
    from google.genai import types
    models = prompt_writer.available(models or config.REVIEW_MODELS)
    with tempfile.TemporaryDirectory(prefix="h3app_inceleme_") as tmp:
        data = open(_proxy(path, tmp), "rb").read()
    parts = [types.Part.from_bytes(data=data, mime_type="video/mp4")]
    if images:
        parts += ["Reference pictures:"] + prompt_writer._image_parts(images, roles)
    parts.append("Generation prompt:\n" + (prompt or "").strip())
    cfg = types.GenerateContentConfig(system_instruction=CHECKLIST, temperature=0.1,
                                      response_mime_type="application/json")
    for m in models:
        try:
            client = prompt_writer._client(api_key, TIMEOUT_MS)   # değişkende tutulmalı (bkz. prompt_writer)
            resp = client.models.generate_content(model=m, contents=parts, config=cfg)
            result = normalize(prompt_writer._parse_json(resp.text or ""))
            soften_background_text(prompt, result["defects"])
            result["kor_dinleme"] = None
            if dialogue_lines(prompt):      # replik yoksa beklenen cevap da yoktur, izleyicinin duyduğu yeterli
                heard = transcribe(path, api_key, _language(prompt), models, log)
                if heard:
                    result["transcript"], result["kor_dinleme"] = heard["transcript"], heard["model"]
                elif log:
                    log("   ⚠️ Kör dinleme yapılamadı; replikler prompt'u gören izleyicinin duyduğuyla karşılaştırıldı, "
                        "telaffuz hatası kaçabilir.")
            result["defects"] += compare_transcript(prompt, result.get("transcript"))
            result["defects"].sort(key=lambda d: (SEVERITIES.index(d["severity"]), d["start_s"]))
            result["verdict"] = "fail" if any(d["severity"] == "high" for d in result["defects"]) else "pass"
            result["model"] = m
            return result
        except Exception as e:
            if prompt_writer.gone(e):
                prompt_writer.mark_gone(m, log)
                continue
            if log:
                log(f"   🔍 {m} videoyu izleyemedi ({str(e)[:120]}); sıradaki izleyici deneniyor.")
    return None


def blocking(result):
    """Yeniden üretim gerektiren (yüksek önemde) kusur var mı?"""
    return bool(result) and any(d["severity"] == "high" for d in result.get("defects") or [])


def score(result):
    """Adayları karşılaştırmak için: daha az yüksek, sonra orta, sonra düşük kusur daha iyidir. İzlenemeyen en sona."""
    if not result:
        return (99, 99, 99)
    counts = [sum(1 for d in result["defects"] if d["severity"] == s) for s in SEVERITIES]
    return tuple(counts)


def short(result):
    """Çok kısa özet: 'kusur yok', '1 yüksek, 2 düşük kusur' ya da 'izlenemedi'."""
    if result is None:
        return "izlenemedi"
    parts = [f"{n} {SEVERITY_TR[s]}" for s, n in zip(SEVERITIES, score(result)) if n]
    return (", ".join(parts) + " kusur") if parts else "kusur yok"


def summary(result):
    """Günlük için tek satır Türkçe özet."""
    if result is None:
        return "🔍 Otomatik izleme yapılamadı (Gemini yanıt vermedi); video yine de kaydedildi."
    model = result.get("model", "")
    heard = " / ".join(t["text"] for t in result.get("transcript") or [])
    shown = any("Duyulan: " in d["description"] for d in result["defects"][:4])     # kusur satırında zaten var
    heard = " Duyulan: " + heard if heard and not shown else ""
    if not result["defects"]:
        return f"🔍 İzleme ({model}): kusur bulunmadı." + heard
    items = [f"[{d['start_s']:.1f}–{d['end_s']:.1f} sn, {SEVERITY_TR[d['severity']]}] {d['description']}"
             for d in result["defects"][:4]]
    more = f" (+{len(result['defects']) - 4} kusur daha)" if len(result["defects"]) > 4 else ""
    return f"🔍 İzleme ({model}): {len(result['defects'])} kusur — " + " · ".join(items) + more + heard
