"""Otomatik izleme (Gemini videoyu izler) ve kusurda yeni seed ile yeniden üretim döngüsü."""

import json
import os
import sys
import types as pytypes

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from h3app import config, prompt_writer, review  # noqa: E402
from tests.test_assemble import _make_av_clip  # noqa: E402

HAND = {"start_s": 0, "end_s": 2, "severity": "high", "category": "anatomy",
        "description": "Disembodied hand holds the tea glass."}


def _res(*defects, model="gemini-2.5-flash"):
    r = review.normalize({"defects": list(defects), "summary": "x"})
    r["model"] = model
    return r


def test_normalize_score_and_summaries():
    r = review.normalize({"verdict": "pass", "defects": [
        {"start_s": "5", "end_s": 7, "severity": "Medium", "description": "finger blur"},
        HAND, {"start_s": None, "severity": "weird", "description": "?"}]})
    assert r["verdict"] == "fail"                      # karar modelin sözünden değil, yüksek kusurdan türetilir
    assert [d["severity"] for d in r["defects"]] == ["high", "medium", "medium"]
    assert review.blocking(r) and review.score(r) == (1, 2, 0)
    assert review.short(r) == "1 yüksek, 2 orta kusur" and review.short(_res()) == "kusur yok"
    assert review.short(None) == "izlenemedi" and review.score(None) == (99, 99, 99)
    assert "0.0–2.0 sn, yüksek" in review.summary(r) and "kusur bulunmadı" in review.summary(_res())


def test_review_video_falls_back_between_models_and_never_blocks(monkeypatch, tmp_path):
    vid = _make_av_clip(str(tmp_path / "v.mp4"), "red", seconds=1)
    calls = []

    class Models:
        def generate_content(self, model, contents, config):
            calls.append((model, config.system_instruction))
            if model == "gemini-3-flash-preview":
                raise RuntimeError("503 UNAVAILABLE")
            return pytypes.SimpleNamespace(text=json.dumps({"verdict": "fail", "defects": [HAND], "summary": "el"}))

    monkeypatch.setattr(prompt_writer, "_client", lambda key, timeout_ms=0: pytypes.SimpleNamespace(models=Models()))
    logs = []
    r = review.review_video(vid, "prompt", "k", log=logs.append)
    assert r["model"] == "gemini-3.8-flash" and review.blocking(r)
    assert [c[0] for c in calls] == ["gemini-3-flash-preview", "gemini-3.8-flash"]
    assert "frame by frame" in calls[0][1] and any("izleyemedi" in m for m in logs)
    assert not any("lite" in m for m in config.REVIEW_MODELS)

    class Down:
        def generate_content(self, model, contents, config):
            raise RuntimeError("429 RESOURCE_EXHAUSTED")
    monkeypatch.setattr(prompt_writer, "_client", lambda key, timeout_ms=0: pytypes.SimpleNamespace(models=Down()))
    assert review.review_video(vid, "prompt", "k") is None


def test_404_model_is_skipped_for_the_rest_of_the_session(monkeypatch, tmp_path):
    """17.11.2026: gemini-2.5-flash yeni kullanıcılara 404 NOT_FOUND veriyordu; her izlemede boşa çağrı gitmesin."""
    vid = _make_av_clip(str(tmp_path / "v.mp4"), "red", seconds=1)
    monkeypatch.setattr(prompt_writer, "_gone_models", set())
    calls = []

    class Models:
        def generate_content(self, model, contents, config):
            calls.append(model)
            if model == "old-model":
                raise RuntimeError("404 NOT_FOUND. models/old-model is no longer available to new users")
            return pytypes.SimpleNamespace(text=json.dumps({"verdict": "pass", "defects": [], "summary": ""}))

    monkeypatch.setattr(prompt_writer, "_client", lambda key, timeout_ms=0: pytypes.SimpleNamespace(models=Models()))
    logs = []
    for _ in range(3):
        r = review.review_video(vid, "p", "k", models=("old-model", "new-model"), log=logs.append)
        assert r["model"] == "new-model"
    assert calls == ["old-model", "new-model", "new-model", "new-model"]
    assert sum("404" in m for m in logs) == 1

    # Metin zinciri de 404'te durmaz, sıradaki modele geçer ve yedek kullanıldığını kaydeder
    def fake_stream(key, m, system, contents, temperature):
        if m == "gone-text":
            raise RuntimeError("404 NOT_FOUND")
        return "ok"
    monkeypatch.setattr(prompt_writer, "_stream_text", fake_stream)
    monkeypatch.setattr(config, "GEMINI_MODEL", "gone-text")
    monkeypatch.setattr(config, "GEMINI_FALLBACK_MODELS", ("alive-text",))
    assert prompt_writer._generate("k", "gone-text", "s", ["c"], 0.3) == "ok"
    assert prompt_writer.last_model == {"name": "alive-text", "fallback": True}
    assert "gone-text" not in prompt_writer.available(["gone-text", "alive-text"])


def _ui(monkeypatch, tmp_path, results):
    monkeypatch.setitem(sys.modules, "gradio", pytypes.SimpleNamespace(update=lambda **kw: kw))
    from h3app import ui
    monkeypatch.setattr(ui, "FAKE", True)
    monkeypatch.setattr(ui, "REAL_GEMINI", True)            # video sahte, izleme "gerçek" (aşağıda taklit)
    monkeypatch.setenv("H3APP_FAKE_VIDEO", _make_av_clip(str(tmp_path / "fake.mp4"), "blue", seconds=1))
    monkeypatch.setattr(ui.config, "OUTPUT_DIR", str(tmp_path / "out"))
    ui._state["drive_dir"] = None
    seen = []

    def fake_review(path, prompt, key, images=(), roles=None, log=None):
        seen.append(os.path.basename(path))
        return results[min(len(seen) - 1, len(results) - 1)]
    monkeypatch.setattr(ui.review, "review_video", fake_review)
    return ui, seen


def test_high_defect_triggers_new_seed_and_best_candidate_is_kept(monkeypatch, tmp_path):
    ui, seen = _ui(monkeypatch, tmp_path, [_res(HAND), _res()])
    steps = list(ui.generate(prompt_writer.EXAMPLE_OUTPUT, ["pika"], "16:9 yatay · 1344×768", 5, 22, "fikir", "", None,
                             "real", [], {}, None, True, 2, "k"))
    log, left, _right, files, _sheets = steps[-1]
    assert seen == ["%s_pika_h3_flex_seed22.mp4" % seen[0].split("_pika")[0], seen[1]] and "seed1022" in seen[1]
    assert "🔁 Yüksek önemde kusur var; yeni seed (1022)" in log and "⭐ Seçilen:" in log and "kusur yok" in log
    assert left.endswith("seed1022.mp4") and sum(f.endswith(".mp4") for f in files) == 2
    info = json.load(open(next(f for f in files if f.endswith("_bilgi.json")), encoding="utf-8"))
    assert info["videolar"]["pika"]["dosya"].endswith("seed1022.mp4") and len(info["videolar"]["pika"]["adaylar"]) == 2

    # Bağlantı koptuysa: "Son Üretimleri Yükle" iki adaydan seçileni gösterir
    rec = ui.load_last_outputs()
    assert rec[1].endswith("seed1022.mp4") and "2 aday, seçilen" in rec[0]


def test_retries_are_capped_and_least_bad_candidate_wins(monkeypatch, tmp_path):
    worse = _res(HAND, dict(HAND, start_s=4, end_s=5))
    ui, seen = _ui(monkeypatch, tmp_path, [worse, _res(HAND), worse])
    log, left, *_ = list(ui.generate(prompt_writer.EXAMPLE_OUTPUT, ["pika"], "16:9 yatay · 1344×768", 5, 22, "f", "",
                                     None, "real", [], {}, None, True, 2, "k"))[-1]
    assert len(seen) == 3 and left.endswith("seed1022.mp4")          # 1 yüksek kusurlu aday, 2'liden iyi
    assert "Denemelerin hepsinde yüksek önemde kusur kaldı" in log

    ui, seen = _ui(monkeypatch, tmp_path, [_res(HAND)])
    log = list(ui.generate(prompt_writer.EXAMPLE_OUTPUT, ["pika"], "16:9 yatay · 1344×768", 5, 22, "f", "", None,
                           "real", [], {}, None, True, 0, "k"))[-1][0]
    assert len(seen) == 1 and "🔁" not in log                          # deneme sayısı 0: yeniden üretim yok

    ui, seen = _ui(monkeypatch, tmp_path, [_res(HAND)])
    log = list(ui.generate(prompt_writer.EXAMPLE_OUTPUT, ["pika"], "16:9 yatay · 1344×768", 5, 22, "f", "", None,
                           "real", [], {}, None, False, 2, "k"))[-1][0]
    assert seen == [] and "🔍" not in log                              # izleme kapalı


def test_quick_status_reports_review_result(monkeypatch, tmp_path):
    ui, _ = _ui(monkeypatch, tmp_path, [_res()])
    monkeypatch.setattr(ui.prompt_writer, "expand", lambda *a, **k: "brief")
    monkeypatch.setattr(ui.prompt_writer, "rewrite", lambda *a, **k: (prompt_writer.EXAMPLE_OUTPUT, []))
    status = list(ui.quick_generate("fikir", 8, "real", "pika", "16:9 yatay · 1344×768", 22, "gemini-x", "k"))[-1][0]
    assert status.startswith("✅ Hazır: ") and status.endswith("izleme: kusur yok")


def test_staging_rule_and_pov_check():
    assert "never shows a character's point of view" in prompt_writer.DIRECTION_RULES
    assert "Staging and hands" in prompt_writer.direction_rules("anime", 1)
    pov = prompt_writer.EXAMPLE_OUTPUT.replace("[Shot 1] ", "[Shot 1] A point-of-view shot from his eyes: ", 1)
    assert any("POV" in p for p in prompt_writer.check(pov, prompt_writer.EXAMPLE_INPUT))
    assert not any("POV" in p for p in prompt_writer.check(pov, "Kadının gözünden, bakış açısı çekimi"))


def test_transcript_mismatch_is_high_defect():
    prompt = "says: <d>[Turkish] Dede, (S1) numaralı koltuk boş mu?</d>"
    heard = [{"start_s": 1, "end_s": 3, "speaker": "woman",
              "text": "Dede, ismin numaralı koltuk bos mu?"}]
    defects = review.compare_transcript(prompt, heard)
    assert len(defects) == 1 and defects[0]["severity"] == "high"
    assert "ismin" in defects[0]["description"]


def test_transcript_match_and_empty():
    prompt = "<d>[Turkish] Boş kızım, buyur otur.</d>"
    ok = [{"start_s": 0, "end_s": 2, "speaker": "man", "text": "Boş kızım buyur otur"}]
    assert review.compare_transcript(prompt, ok) == []
    assert review.compare_transcript(prompt, [])[0]["severity"] == "high"
    assert review.compare_transcript("replik yok", []) == []


def test_spelling_differences_that_sound_the_same_are_not_defects():
    def ok(said, heard):
        return review.compare_transcript(f"<d>[Turkish] {said}</d>", [{"start_s": 0, "end_s": 1, "speaker": "", "text": heard}]) == []
    assert ok("İsterim kızım. IŞIK yandı!", "isterim kızım ışık yandı")
    assert ok("Vâli Paşa Hazretleri'nin emri", "Vali Paşa Hazretlerinin emri")
    assert ok("It is INSIDE.", "it is inside")
    assert not ok("koltuk boş mu", "koltuk bos mu") and not ok("sınır", "sinir") and not ok("gel buraya", "gel")


def test_review_video_turns_wrong_line_into_blocking_defect(monkeypatch, tmp_path):
    vid = _make_av_clip(str(tmp_path / "v.mp4"), "red", seconds=1)
    heard = {"text": "koltuk bos mu"}

    class Models:
        def generate_content(self, model, contents, config):
            return pytypes.SimpleNamespace(text=json.dumps({"verdict": "pass", "defects": [], "summary": "", "transcript": [
                {"start_s": 1, "end_s": "x", "speaker": "woman", **heard}, "bozuk", {"text": " "}]}))
    monkeypatch.setattr(prompt_writer, "_client", lambda key, timeout_ms=0: pytypes.SimpleNamespace(models=Models()))
    prompt = "<d>[Turkish] Koltuk boş mu?</d>"
    r = review.review_video(vid, prompt, "k")
    assert r["verdict"] == "fail" and review.blocking(r) and len(r["transcript"]) == 1
    assert "Duyulan: koltuk bos mu" in review.summary(r)
    heard["text"] = "Koltuk boş mu"
    r = review.review_video(vid, prompt, "k")
    assert r["verdict"] == "pass" and review.summary(r).endswith("kusur bulunmadı. Duyulan: Koltuk boş mu")


def _speaking_models(monkeypatch, seen, blind):
    class Models:
        def generate_content(self, model, contents, config):
            seen.append((model, contents, config.system_instruction))
            if config.system_instruction.startswith("You are a phonetic"):
                return blind()
            return pytypes.SimpleNamespace(text=json.dumps({"defects": [], "transcript": [{"start_s": 1, "text": "Koltuk boş mu"}]}))
    monkeypatch.setattr(prompt_writer, "_client", lambda key, timeout_ms=0: pytypes.SimpleNamespace(models=Models()))


def test_blind_listener_never_sees_the_script_and_overrules_the_watcher(monkeypatch, tmp_path):
    vid = _make_av_clip(str(tmp_path / "v.mp4"), "red", seconds=1)
    seen = []
    _speaking_models(monkeypatch, seen, lambda: pytypes.SimpleNamespace(
        text=json.dumps({"transcript": [{"start_s": 1, "text": "Koltuk bos mu"}]})))
    r = review.review_video(vid, "<d>[Turkish] Koltuk boş mu?</d>", "k")
    assert review.blocking(r) and r["defects"][0]["words"][0]["duyulan"] == "bos" and r["kor_dinleme"] == r["model"]
    model, contents, system = seen[1]
    assert contents[0].inline_data.mime_type == "audio/wav" and "Turkish spelling" in system
    assert "oltuk" not in system + str(contents[1:]) and len(contents) == 2
    seen.clear()
    review.review_video(vid, "replik yok", "k")
    assert len(seen) == 1                                   # repliksiz videoda ek istek yok


def test_failed_blind_listening_falls_back_and_says_so(monkeypatch, tmp_path):
    vid = _make_av_clip(str(tmp_path / "v.mp4"), "red", seconds=1)

    def fail():
        raise RuntimeError("503 UNAVAILABLE")
    logs = []
    _speaking_models(monkeypatch, [], fail)
    r = review.review_video(vid, "<d>[Turkish] Koltuk boş mu?</d>", "k", log=logs.append)
    assert r["kor_dinleme"] is None and r["defects"] == [] and any("Kör dinleme yapılamadı" in m for m in logs)


def test_helium_thinks_at_medium_level(monkeypatch):
    seen = {}

    class Models:
        def generate_content_stream(self, model, contents, config):
            seen[model] = config.thinking_config
            yield pytypes.SimpleNamespace(text="ok")
    monkeypatch.setattr(prompt_writer, "_client", lambda *a, **k: pytypes.SimpleNamespace(models=Models()))
    for m in ("gemini-helium", "gemini-3.8-flash"):
        assert prompt_writer._stream_text("k", m, "s", ["c"], 0.3) == "ok"
    assert seen["gemini-helium"].thinking_level.value == "MEDIUM" and seen["gemini-3.8-flash"] is None
    assert config.FIRST_CHUNK_SECONDS == 45


def _defect(text, category="Scene and style consistency"):
    return {"start_s": 0, "end_s": 1, "severity": "high", "category": category, "description": text}


REAL_SIGNS = (
    "Readable text 'Cahve' and 'Baklava' visible on a shop sign through the doorway, violating the prompt's negative constraint.",
    'Readable text and signboards are visible on buildings outside the window (e.g., "MEATY RESTAURANT", "Eczane", "Saray"), '
    "which directly violates the prompt's negative constraint to have no readable text or lettering.",
    "Readable Turkish text 'GENÇ AYAK' and 'AYAKKABI' is visible on a red storefront sign through the train window, violating "
    "the negative constraint against readable text.")


def test_unwanted_background_text_never_triggers_regeneration():
    prompt = "A train. No readable text anywhere. <d>[Turkish] Koltuk boş mu?</d>"
    for text in REAL_SIGNS:                                  # 26.12.2026 izleme çıktıları
        assert review.soften_background_text(prompt, [_defect(text)])[0]["severity"] == "medium"
    asked = prompt + ' A sign reads "ÇAY EVİ".'
    assert review.soften_background_text(asked, [_defect("The sign text is misspelled")])[0]["severity"] == "high"
    for text in ("Burned-in subtitles with garbled text", "Extra hand appears next to the sign", "The man's face morphs",
                 "The glass vanishes", "A watermark logo covers the corner"):
        assert review.soften_background_text(prompt, [_defect(text)])[0]["severity"] == "high", text
    assert review.soften_background_text(prompt, [_defect("Spoken text differs", "speech")])[0]["severity"] == "high"


def test_sign_only_video_passes_review(monkeypatch, tmp_path):
    vid = _make_av_clip(str(tmp_path / "v.mp4"), "red", seconds=1)

    class Models:
        def generate_content(self, model, contents, config):
            return pytypes.SimpleNamespace(text=json.dumps({"verdict": "fail", "defects": [_defect(REAL_SIGNS[0])]}))
    monkeypatch.setattr(prompt_writer, "_client", lambda key, timeout_ms=0: pytypes.SimpleNamespace(models=Models()))
    r = review.review_video(vid, "A quiet room.", "k")
    assert r["verdict"] == "pass" and not review.blocking(r) and r["defects"][0]["severity"] == "medium"
