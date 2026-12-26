"""Rehber denetimi: kesin kurallar hata, tahminler uyarı; otomatik düzeltme, blok kilidi, üretim kapısı."""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from h3app import prompt_audit, prompt_writer  # noqa: E402
from tests.test_rewrite_mock import install  # noqa: E402
from tools import h3_rehber_kontrol  # noqa: E402

FILL = " ".join(["The warm lamplight moves slowly over the copper pots and the wooden shelves."] * 25)
GOOD = f"""subject_definitions:
<Subject 1> is the old man in <Picture 1>, with a white moustache and a grey cap.
<Subject 2> is the young woman in <Picture 2>, with a mustard cardigan.
<Subject 3> is the tea house in <Picture 3>, an environment reference.

summary:
[reference generation] <Subject 2> asks <Subject 1> a question in <Subject 3>.

retention_analysis:
<Subject 1> (appears in [Shot 1], [Shot 2]): fully_preserved - his face is retained.
<Subject 2> (appears in [Shot 1]): fully_preserved - her face is retained.
<Subject 3> (appears in [Shot 1], [Shot 2]): fully_preserved - the room is retained.

detailed_description:
The target video is a photorealistic period film with warm light.
[Shot 1] A static medium shot shows <Subject 1> and <Subject 2> in <Subject 3>. {FILL} At about 1 seconds, <Subject 2> (S1) asks in a soft, clear voice: <d>[Turkish] Dede, çay ister misin?</d> The lips of <Subject 1> stay closed.
[Shot 2] At 00:06.000, the camera cuts to <Subject 1> in <Subject 3>. <Subject 1> (S2) answers in a deep, gravelly voice: <d>[Turkish] İsterim kızım.</d>

overall_soundscape:
Quiet room tone and a soft clink of glass.

non_diegetic_music:
N/A"""


def errs(p, **kw):
    return prompt_audit.audit(p, 10, **kw)["errors"]


def warns(p, sec=10):
    return prompt_audit.audit(p, sec)["warnings"]


def test_good_prompts_are_clean():
    assert prompt_audit.audit(GOOD, 10) == {"errors": [], "warnings": []}
    assert errs(prompt_writer.EXAMPLE_OUTPUT) == []


@pytest.mark.parametrize("old,new,expected", [
    ("[Shot 1] A static", "[Shot 1] At 00:00.000, a static", "[Shot 1] zaman damgası"),
    ("[Shot 2] At 00:06.000, the", "[Shot 2] The", "[Shot 2] kesme zamanı eksik"),
    ("At 00:06.000", "At 00:12.000", "dışında"),
    ("<Subject 2> (S1) asks", "<Subject 2> (S3) asks", "S1 konuşmadan S3"),
    ("<Subject 2> (S1) asks", "<Subject 2> asks", "konuşmacısı (Sx)"),
    ("[Turkish] İsterim", "İsterim", "dil etiketi"),
    ("<Subject 2> (appears in [Shot 1]):", "<Subject 2>:", "'(appears in [Shot N])' yok: <Subject 2>"),
    ("<Subject 2> (appears in [Shot 1]): fully", "<Subject 2> (S1) (appears in [Shot 1]): fully", "(Sx) olmaz"),
    ("the young woman in <Picture 2>", "a young woman", "referans görsele dayanmıyor"),
    ("<Subject 3> (appears in [Shot 1], [Shot 2]): fully_preserved - the room is retained.\n", "", "<Subject 3> satırı yok"),
    ("asks <Subject 1> a question", "asks <Subject 7> a question", "<Subject 7> kullanılmış"),
    ("overall_soundscape:\n", "", "Eksik bölüm"),
    ("[reference generation]", "[banana]", "görev türü geçersiz"),
    ("non_diegetic_music:\nN/A", "non_diegetic_music:", "Boş bölüm"),
    ("non_diegetic_music:\nN/A", "non_diegetic_music:\nN/A\n\nsummary:\nx", "Yinelenen bölüm"),
    ("subject_definitions:\n", "İşte prompt:\nsubject_definitions:\n", "fazladan metin"),
    ("<Subject 3> is the tea", "<Subject 1> is a cat in <Picture 1>.\n<Subject 3> is the tea", "birden çok kez"),
    ("Quiet room tone", "Quiet room tone near <Subject 8>", "<Subject 8> kullanılmış"),
    ("At 00:06.000", "At 00:75.000", "kesme zamanı eksik ya da biçimi"),
    ("[Shot 1], [Shot 2]): fully_preserved - his", "[Shot 1], [Shot 5]): fully_preserved - his", "olmayan bir çekime"),
    ("fully_preserved - his", "kept - his", "geçerli işaret yok"),
    ("[Shot 1] A static", "A static", "[Shot"),
    ("<Subject 2> (S1) asks in a soft, clear voice:", "<Subject 2> asks <Subject 1> (S1):", "konuşmacısı (Sx)"),
    ("<Subject 2> (S1) asks", "<Subject 1> (S1) sits still. <Subject 2> asks", "konuşmacısı (Sx)"),
    ("with a mustard cardigan.", "with a mustard cardigan, speaker (S2).", "tanımda S2, açıklamada S1"),
    ("[Shot 2] At 00:06.000, the", "[Shot 2] the", "[Shot 2] kesme zamanı eksik"),
])
def test_rule_violations_are_errors(old, new, expected):
    assert old in GOOD
    assert any(expected in e for e in errs(GOOD.replace(old, new))), errs(GOOD.replace(old, new))


def test_estimates_and_style_points_are_only_warnings():
    cases = [
        (GOOD.replace(FILL, "Short."), "kelime"),
        (GOOD.replace("[reference generation] ", ""), "görev türüyle"),
        (GOOD.replace("Quiet room tone", "Quiet room tone; only <Subject 1> speaks"), "ana açıklamada"),
        (GOOD.replace(" in a deep, gravelly voice", ""), "S2 için ses tarifi"),
        (GOOD.replace("the camera cuts to", "a view of"), "kesme ifadesiyle"),
        (GOOD.replace("İsterim kızım.", "İsterim kızım, " * 10), "sıkışık"),
        (GOOD.replace("The lips of <Subject 1> stay closed.", ""), "Konuşma kilidi"),
        (GOOD.replace("A static medium", "Exactly two people are present from the first frame to the last. A clerk enters. A static medium"),
         "Kişi sayısı"),
    ]
    for p, expected in cases:
        assert p != GOOD and errs(p) == []
        assert any(expected in w for w in warns(p)), (expected, warns(p))


def test_back_reference_to_a_shot_is_not_a_cut():
    p = GOOD.replace("the camera cuts to <Subject 1>", "the camera cuts to <Subject 1>, the man from [Shot 1],")
    assert errs(p) == []


def test_autofix_repairs_format_without_touching_dialogue():
    bad = (GOOD.replace("[Shot 1] A static", "[Shot 1] At 00:00.000, a static").replace("(S2)", "(S9)").replace("(S1)", "(S4)")
           .replace("<Subject 1> (appears in [Shot 1], [Shot 2]):", "<Subject 1>:"))
    assert len(errs(bad)) >= 3
    assert prompt_audit.autofix(bad) == GOOD
    assert prompt_audit.autofix(GOOD) == GOOD and prompt_audit.autofix("serbest metin") == "serbest metin"


def test_definitions_are_locked_across_blocks_by_picture():
    # İkinci blokta aynı kişi başka numarayla ve başka sözlerle tanımlanmış
    second = GOOD.replace("<Subject 1> is the old man in <Picture 1>, with a white moustache and a grey cap.",
                          "<Subject 1> is an elderly man from <Picture 1> in a black hat.")
    blocks = [{"block": 1, "prompt": GOOD}, {"block": 2, "prompt": second}]
    assert any("Blok 2" in e and "<Picture 1>" in e for e in prompt_audit.audit_blocks(blocks))
    locked = []
    fixed = [{"block": b["block"], "prompt": prompt_audit.lock_definitions(b["prompt"], locked)[0]} for b in blocks]
    assert prompt_audit.audit_blocks(fixed) == [] and fixed[1]["prompt"] == GOOD
    # Bir karakterin blokta hiç olmaması hata değildir
    alone = GOOD.replace("<Subject 2> is the young woman in <Picture 2>, with a mustard cardigan.\n", "")
    assert prompt_audit.audit_blocks([blocks[0], {"block": 2, "prompt": alone}]) == []


def test_rewrite_retries_on_guide_error(monkeypatch, tmp_path):
    bad = GOOD.replace("[Turkish] İsterim", "İsterim")
    fake = install(monkeypatch, [bad, GOOD], tmp_path)
    prompt, problems = prompt_writer.rewrite("a tea house", 10, "k", "m", log=lambda m: None, images=())
    # görselsiz çağrıda referanslı yanıt bölüm hatası verir; dil etiketi hatası ikinci isteğe yazılmıştır
    assert "dil etiketi" in fake.calls[1][1] and prompt == GOOD and problems


def test_continuity_review_formats_and_rejects_bad_answers(monkeypatch, tmp_path):
    blocks = [{"block": i, "seconds": 10, "prompt": GOOD} for i in (1, 2)]
    ans = {"issues": [{"blocks": [2], "type": "props", "severity": "low", "problem": "Bardak yok"}, "bozuk",
                      {"blocks": [1, 2], "type": "posture", "severity": "high", "problem": "Duruş farklı", "fix": "Oturt"}]}
    fake = install(monkeypatch, [json.dumps(ans), '{"sonuc": 1}'], tmp_path)
    got = prompt_writer.continuity_review(blocks, "k", "m", log=lambda m: None)
    assert got == ["Blok 1-2 (yüksek): Duruş farklı → Oturt", "Blok 2 (düşük): Bardak yok"]
    assert "=== BLOCK 2 (10 s) ===" in fake.calls[0][1]
    with pytest.raises(ValueError):
        prompt_writer.continuity_review(blocks, "k", "m", log=lambda m: None)
    assert prompt_writer.continuity_review(blocks[:1], "k", "m") == []


def test_generation_is_blocked_only_by_errors(monkeypatch):
    from h3app import ui
    monkeypatch.setattr(ui, "FAKE", False)
    bad = GOOD.replace("[Shot 1] A static", "[Shot 1] At 00:00.000, a static")
    log = list(ui._generate_job(bad, ["pika"], list(ui.config.RESOLUTIONS)[0], 10, 1, "fikir", "", None))[-1][0]
    assert "❌ Üretim başlatılmadı" in log and "[Shot 1] zaman damgası" in log and not ui._lock.locked()
    text = f"=== BLOK 1 (10 sn) ===\n{GOOD}\n\n=== BLOK 2 (10 sn) ===\n{bad}"
    log = list(ui._generate_long_job(text, "", [], "speech", None, False, ["pika"], list(ui.config.RESOLUTIONS)[0], 1,
                                     "fikir", None))[-1][0]
    assert "❌ Üretim başlatılmadı" in log and "Blok 2: [Shot 1]" in log
    state = {"blocks": {1: {"seconds": 10, "prompt": bad}}}
    log = list(ui._reroll_job(1, 5, "pika", "", "speech", None, False, state))[-1][0]
    assert "❌ Üretim başlatılmadı" in log
    said = []
    assert ui._audit_gate([{"block": 1, "seconds": 10, "prompt": GOOD.replace(FILL, "Short.")}], 3, said.append)
    assert any("kelime" in s for s in said)
    monkeypatch.setattr(ui.config, "AUDIT_BLOCKS_GENERATION", False)
    assert ui._audit_gate([{"block": 1, "seconds": 10, "prompt": bad}], 3, said.append) and "yine de" in said[-1]


def test_cli_exit_codes_and_multi_block_files(tmp_path, capsys):
    f = tmp_path / "p.txt"
    bar = "=" * 20
    f.write_text(f"Başlık\n{bar}\nBLOK 1 PROMPTU\n{bar}\n\n(not)\n\n{GOOD}\n\n{bar}\nBLOK 2 PROMPTU\n{bar}\n\n{GOOD}\n", encoding="utf-8")
    assert h3_rehber_kontrol.main([str(f), "--saniye", "10"]) == 0
    assert "Blok 2: GEÇTİ" in capsys.readouterr().out
    f.write_text(GOOD.replace("(S1) asks", "asks"), encoding="utf-8")
    assert h3_rehber_kontrol.main([str(f)]) == 1


# --- 26.12.2026 bağımsız denetiminin bulguları -----------------------------------------------------------------------

DEF2 = "<Subject 2> is the young woman in <Picture 2>, with a mustard cardigan."


@pytest.mark.parametrize("new", [
    "<Subject 2>: the young woman in <Picture 2>, with a mustard cardigan.",
    "<Subject 2> denotes the young woman in <Picture 2>, with a mustard cardigan.",
    "<Subject 2> (Reference role: identity anchor) is the young woman in <Picture 2>.",
    "<Subject 2> is the young woman with a mustard cardigan,\nwhose face comes from <Picture 2>.",
    "- <Subject 2> is the young woman in <Picture 2>.",
])
def test_every_valid_way_to_write_a_definition_is_accepted(new):
    assert errs(GOOD.replace(DEF2, new)) == []


def test_autofix_never_touches_dialogue_or_screen_text_but_renumbers_everywhere_else():
    p = (GOOD.replace("(S2)", "(S9)").replace("(S1)", "(S4)")
         .replace("Dede, çay ister misin?", "(S4) numaralı koltuk, (S9) değil.")
         .replace("A static medium", 'A sign reads "(S9) KAPISI". A static medium')
         .replace("asks <Subject 1> a question", "(S4) asks <Subject 1> (S9) a question")
         .replace("cardigan.", "cardigan, voiced as (S4)."))
    out = prompt_audit.autofix(p)
    assert "(S4) numaralı koltuk, (S9) değil." in out and '"(S9) KAPISI"' in out
    assert "<Subject 2> (S1) asks <Subject 1> (S2) a question" in out and "voiced as (S1)" in out
    assert "<Subject 1> (S2) answers" in out and errs(out) == []


def test_autofix_shot1_timestamp_with_unit():
    for ts in ("At 00:00.000s, a", "At 00:00.000 seconds, a", "At 00:00, a"):
        assert prompt_audit.autofix(GOOD.replace("[Shot 1] A static", f"[Shot 1] {ts} static")) == GOOD


def test_autofix_places_subjects_only_where_visible():
    p = (GOOD.replace("<Subject 2> (appears in [Shot 1]):", "<Subject 2>:").replace("<Subject 3> (appears in [Shot 1], [Shot 2]):", "<Subject 3>:")
         .replace("cuts to <Subject 1> in <Subject 3>.", "cuts to <Subject 1>. <Subject 2> has left the room."))
    out = prompt_audit.autofix(p)
    assert "<Subject 2> (appears in [Shot 1]):" in out                 # yalnızca 'çıktı' diye anıldığı çekim yazılmaz
    assert "<Subject 3> (appears in [Shot 1], [Shot 2]):" in out       # mekân her çekimdedir


def test_lock_keeps_block_numbers_and_deliberate_changes():
    locked = []
    first = GOOD.replace("cardigan.", "cardigan, sitting beside <Subject 1>, speaker (S1).")
    prompt_audit.lock_definitions(first, locked)
    # Bu blokta kadın <Subject 1> (S2), adam <Subject 2>
    second = """subject_definitions:
<Subject 1> is a girl from <Picture 2>, speaker (S2).
<Subject 2> is a man from <Picture 1>.

summary:
x

retention_analysis:
<Subject 1> (appears in [Shot 1]): fully_preserved - x
<Subject 2> (appears in [Shot 1]): fully_preserved - x"""
    out, changed = prompt_audit.lock_definitions(second, locked)
    assert changed == [1, 2]
    assert "<Subject 1> is the young woman in <Picture 2>, with a mustard cardigan, sitting beside <Subject 2>, speaker (S2)." in out
    assert prompt_audit.audit_blocks([{"block": 1, "prompt": first}, {"block": 2, "prompt": out}]) == []
    # Bilerek değişen görünüm (partially_preserved) ezilmez ve hata sayılmaz
    wet = second.replace("<Subject 2> (appears in [Shot 1]): fully_preserved", "<Subject 2> (appears in [Shot 1]): partially_preserved")
    out, changed = prompt_audit.lock_definitions(wet, locked)
    assert changed == [1] and "<Subject 2> is a man from <Picture 1>." in out
    assert prompt_audit.audit_blocks([{"block": 1, "prompt": first}, {"block": 2, "prompt": out}]) == []


def test_lock_replaces_whole_multiline_definition():
    locked = []
    prompt_audit.lock_definitions(GOOD, locked)
    p = GOOD.replace(DEF2, "<Subject 2> is a woman in <Picture 2>,\nwearing a red coat.")
    assert prompt_audit.lock_definitions(p, locked) == (GOOD, [2])


def test_drift_is_found_when_pictures_are_shared_or_combined():
    shared = GOOD.replace("<Picture 2>", "<Picture 1>")                # iki kişi aynı görselden
    drift = shared.replace("a mustard cardigan", "a green coat")
    assert any("<Subject 2>" in e for e in prompt_audit.audit_blocks([{"block": 1, "prompt": shared}, {"block": 2, "prompt": drift}]))
    combined = GOOD.replace("in <Picture 1>, with", "in <Picture 1> and <Picture 4>, with")   # bir kişi iki görselden
    assert any("<Subject 1>" in e for e in prompt_audit.audit_blocks([{"block": 1, "prompt": GOOD}, {"block": 2, "prompt": combined}]))
    # Aynı görselden alınan mekân, kişinin tanımıyla karıştırılmaz
    only_room = "subject_definitions:\n<Subject 1> is the room in <Picture 1>, an environment reference.\n\nsummary:\nx"
    assert prompt_audit.lock_definitions(only_room, _seed(GOOD))[1] == []


def _seed(prompt):
    locked = []
    prompt_audit.lock_definitions(prompt, locked)
    return locked


def test_reference_audio_and_style_subjects_follow_the_guide():
    bgm = (GOOD.replace("<Subject 3> is the tea", "<Audio 1> is the background song.\n<Subject 3> is the tea")
           .replace("<Subject 3> (appears", "<Audio 1>: partially_copy - the chorus is reused.\n<Subject 3> (appears")
           .replace("[Shot 2] At", "When <Audio 1> reaches the phrase <d>[English] so lonely</d>, she nods.\n[Shot 2] At"))
    assert errs(bgm) == []
    assert any("<Audio 1>" in e for e in errs(bgm.replace("partially_copy", "banana")))
    style = (GOOD.replace("<Subject 3> is the tea", "<Subject 4> is the watercolour style of <Picture 4>.\n<Subject 3> is the tea")
             .replace("<Subject 3> (appears", "<Subject 4> (appears in [Shot 1]): weak_reference - x\n<Subject 3> (appears"))
    assert errs(style) == [] and any("<Subject 4>" in w for w in warns(style))


def test_listener_and_shot_references_are_not_misread():
    p = GOOD.replace("<Subject 2> (S1) asks in", "<Subject 2> (S1) says to <Subject 1> (S2) in")
    assert errs(p) == []
    p = GOOD.replace("[Shot 2] At", "[Shot 1] lighting stays the same, and [Shot 2] follows it.\n[Shot 2] At")
    assert errs(p) == []


def test_mode_and_picture_count_are_checked_when_known():
    assert errs(GOOD, n_images=3) == []
    assert any("<Picture 3>" in e for e in errs(GOOD, n_images=2))
    assert any("hiç görsel" in e for e in errs(GOOD, n_images=0))
    i2v = ("For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.\n\n"
           + prompt_writer.EXAMPLE_OUTPUT)
    assert errs(i2v) == []


def test_word_count_is_not_sent_back_to_gemini():
    w = warns(GOOD.replace(FILL, "Short."))
    assert w and prompt_audit.retry_hints(w) == []


def test_reroll_is_checked_against_other_blocks(monkeypatch):
    from h3app import ui
    monkeypatch.setattr(ui, "FAKE", False)
    drift = GOOD.replace("a mustard cardigan", "a green coat")
    said = []
    other = [{"block": 1, "prompt": GOOD}]
    assert not ui._audit_gate([{"block": 2, "seconds": 10, "prompt": drift}], 3, said.append, others=other)
    assert "aynı değil" in said[-1]
    # Diğer iki blok arasındaki eski fark, üçüncü bloğun yenilenmesini durdurmaz
    assert ui._audit_gate([{"block": 3, "seconds": 10, "prompt": GOOD}], 3, said.append,
                          others=other + [{"block": 2, "prompt": drift}])


def test_subject_named_only_by_pronoun_is_reported():
    p = GOOD.replace("cuts to <Subject 1> in <Subject 3>. <Subject 1> (S2) answers", "cuts to a close-up in <Subject 3>. He (S2) answers")
    assert any("<Subject 1> [2]" in w and "zamir" in w for w in warns(p))
    p = GOOD.replace("[Shot 2] At", "[Shot 2] At 00:05.000, the camera cuts to a close-up as she smiles.\n[Shot 3] At")
    assert any("[Shot 2] kişileri yalnızca zamirle" in w for w in warns(p))


def test_blocks_get_earlier_definitions_and_unsure_subjects_are_reported(monkeypatch, tmp_path):
    img = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "referans.png")
    twins = GOOD.replace("<Picture 2>", "<Picture 1>").replace("the old man", "the person").replace("the young woman", "the person")
    # İkinci blokta aynı görselden, numarası tutmayan bir kişi: tahmin edilmez, bildirilir
    lone = (twins.replace("<Subject 2>", "<Subject 9>").replace("<Subject 1>", "<Subject 8>")
            .replace(", with a white moustache and a grey cap", "").replace(", with a mustard cardigan", ""))
    fake = install(monkeypatch, [twins, lone], tmp_path)
    plan = {"world_anchor": "x", "shots": [{"block": b, "shot": 1, "duration": 10, "action": "x"} for b in (1, 2)]}
    monkeypatch.setattr(prompt_writer, "check", lambda *a, **k: [])
    out = prompt_writer.rewrite_blocks(plan, "k", "m", images=[img] * 3, log=lambda m: None)
    assert "Definitions already used" not in fake.calls[0][1]
    assert "Definitions already used" in fake.calls[1][1] and "with a mustard cardigan" in fake.calls[1][1]
    assert any("belirsiz" in p and "<Subject 8>" in p and "<Subject 9>" in p for p in out[1]["problems"])
    assert not any("belirsiz" in p for p in out[0]["problems"])


# --- İkinci denetimin bulguları --------------------------------------------------------------------------------------

@pytest.mark.parametrize("old,new", [
    ("<Subject 2> (S1) asks in", "<Subject 2> (S1) answers him (S2) in"),
    ("<Subject 2> (S1) asks in", "<Subject 2> (S1) whispers softly to <Subject 1> (S2) in"),
    ("[Shot 2] At 00:06.000, the", "; [Shot 2] At 00:06.000, the"),
    ("the young woman in <Picture 2>", "the young woman from the second reference image"),
    ("the young woman in <Picture 2>", "the young woman with a determined expression in <Picture 2>"),
])
def test_valid_variations_do_not_block(old, new):
    assert old in GOOD and errs(GOOD.replace(old, new)) == []


def test_laughter_counts_only_for_the_one_who_laughs():
    p = GOOD.replace("<Subject 2> (S1) asks", "<Subject 1> (S1) laughs softly while <Subject 2> (S2) asks").replace(
        "<Subject 1> (S2) answers", "<Subject 1> (S1) answers")
    assert errs(p) == [] and not any("sırasına" in w for w in warns(p))
    q = p.replace("(S1) laughs softly while", "(S1) hears laughter while")
    assert errs(q) == [] and any("S1 konuşmadan S2" in w for w in warns(q))     # emin olunamaz: uyarı, durdurmaz


@pytest.mark.parametrize("sign", ["'(S9) KAPISI'", "“(S9) KAPISI”", "‘(S9) KAPISI’", '"(S9) KAPISI ' + "uzun yazı " * 30 + '"'])
def test_autofix_keeps_every_kind_of_quoted_text(sign):
    p = GOOD.replace("(S2)", "(S9)").replace("(S1)", "(S4)").replace("A static medium", f"The officials' door reads {sign}. A static medium")
    out = prompt_audit.autofix(p)
    assert sign in out and "<Subject 1> (S2) answers" in out


def test_autofix_scene_and_absence_placement():
    p = GOOD.replace("<Subject 3> (appears in [Shot 1], [Shot 2]):", "<Subject 3>:").replace("<Subject 2> (appears in [Shot 1]):", "<Subject 2>:")
    away = p.replace("cuts to <Subject 1> in <Subject 3>.", "cuts to <Subject 1> on a busy street. <Subject 2> is missing from the scene.")
    out = prompt_audit.autofix(away)
    assert "<Subject 3> (appears in [Shot 1]):" in out and "<Subject 2> (appears in [Shot 1]):" in out
    assert "<Subject 3> (appears in [Shot 1], [Shot 2]):" in prompt_audit.autofix(p.replace("<Subject 1> in <Subject 3>. ", "<Subject 1>. "))


def _brothers(a, b):
    return (f"subject_definitions:\n<Subject 1> is {a} in <Picture 1>.\n<Subject 2> is {b} in <Picture 1>.\n\nsummary:\nx\n\n"
            "retention_analysis:\n<Subject 1> (appears in [Shot 1]): fully_preserved - x\n<Subject 2> (appears in [Shot 1]): fully_preserved - x")


def test_same_picture_brothers_are_matched_by_description_not_number():
    tall, short = "the tall brother with a black beard and blue shirt", "the short brother with round glasses and green jacket"
    locked = _seed(_brothers(tall, short))
    swapped = _brothers(short, tall)
    assert prompt_audit.lock_definitions(swapped, locked) == (swapped, []) and prompt_audit.unmatched(swapped, locked) == []
    vague = _brothers("a brother", "another brother")
    assert prompt_audit.lock_definitions(vague, _seed(_brothers(tall, short)))[1] == []
    assert prompt_audit.unmatched(vague, _seed(_brothers(tall, short))) == [1, 2]


def test_known_definitions_carry_no_speaker_numbers_and_include_changed_first_look():
    p = GOOD.replace("with a mustard cardigan.", "with a mustard cardigan, speaker (S1).").replace(
        "<Subject 1> (appears in [Shot 1], [Shot 2]): fully", "<Subject 1> (appears in [Shot 1], [Shot 2]): partially")
    known = prompt_audit.known_definitions(_seed(p))
    assert "(S" not in known and "with a mustard cardigan." in known and "a white moustache" in known


def test_sound_sections_follow_guide_length():
    assert any("N/A" in w for w in warns(GOOD.replace("Quiet room tone and a soft clink of glass.", "N/A")))
    assert any("1-3 cümle" in w for w in warns(GOOD.replace("non_diegetic_music:\nN/A", "non_diegetic_music:\nA. B. C. D.")))
