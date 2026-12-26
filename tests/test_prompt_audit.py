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
    ("<Subject 2> (S1) asks", "<Subject 2> (S3) asks", "S1 hiç geçmeden S3"),
    ("<Subject 2> (S1) asks", "<Subject 2> asks", "konuşmacısı (Sx)"),
    ("[Turkish] İsterim", "İsterim", "dil etiketi"),
    ("<Subject 2> (appears in [Shot 1]):", "<Subject 2>:", "'(appears in [Shot N])' yok: <Subject 2>"),
    ("<Subject 2> (appears in [Shot 1]): fully", "<Subject 2> (S1) (appears in [Shot 1]): fully", "(Sx) olmaz"),
    ("the young woman in <Picture 2>", "a young woman", "referans görsele dayanmıyor"),
    ("<Subject 3> (appears in [Shot 1], [Shot 2]): fully_preserved - the room is retained.\n", "", "<Subject 3> satırı yok"),
    ("asks <Subject 1> a question", "asks <Subject 7> a question", "<Subject 7> kullanılmış"),
    ("overall_soundscape:\n", "", "Eksik bölüm"),
])
def test_rule_violations_are_errors(old, new, expected):
    assert old in GOOD
    assert any(expected in e for e in errs(GOOD.replace(old, new))), errs(GOOD.replace(old, new))


def test_estimates_and_style_points_are_only_warnings():
    cases = [
        (GOOD.replace(FILL, "Short."), "kelime"),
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
    locked = {}
    fixed = [{"block": b["block"], "prompt": prompt_audit.lock_definitions(b["prompt"], locked)} for b in blocks]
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
