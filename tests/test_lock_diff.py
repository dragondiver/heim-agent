import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "lock_diff", Path(__file__).parent.parent / "deploy" / "lock_diff.py"
)
lock_diff = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lock_diff)


def lock(**pakete: str) -> str:
    teile = [
        'version = 1\n\n[[package]]\nname = "heim-agent"\nversion = "0.1.0"\nsource = { editable = "." }\n'
    ]
    for name, version in pakete.items():
        teile.append(f'[[package]]\nname = "{name}"\nversion = "{version}"\n')
    return "\n".join(teile)


def test_gleiche_locks_keine_aenderung():
    assert lock_diff.unterschiede(lock(anthropic="1.2.0"), lock(anthropic="1.2.0")) == []


def test_version_gehoben():
    assert lock_diff.unterschiede(lock(anthropic="1.2.0"), lock(anthropic="1.3.1")) == [
        "anthropic: 1.2.0 → 1.3.1"
    ]


def test_paket_neu():
    assert lock_diff.unterschiede(lock(a="1"), lock(a="1", b="2")) == ["b: neu 2"]


def test_paket_entfernt():
    assert lock_diff.unterschiede(lock(a="1", b="2"), lock(a="1")) == ["b: entfernt (war 2)"]


def test_editierbares_projekt_wird_ignoriert():
    assert lock_diff.pakete(lock()) == {}


def lock_mehrfach(name: str, *versionen: str) -> str:
    return "version = 1\n\n" + "\n".join(
        f'[[package]]\nname = "{name}"\nversion = "{v}"\n' for v in versionen
    )


def test_mehrfachversionen_werden_zusammen_verglichen():
    assert lock_diff.pakete(lock_mehrfach("numpy", "1.0", "2.0")) == {"numpy": {"1.0", "2.0"}}
    assert (
        lock_diff.unterschiede(
            lock_mehrfach("numpy", "1.0", "2.0"), lock_mehrfach("numpy", "1.0", "2.0")
        )
        == []
    )
    assert lock_diff.unterschiede(
        lock_mehrfach("numpy", "1.0"), lock_mehrfach("numpy", "1.0", "2.0")
    ) == ["numpy: 1.0 → 1.0, 2.0"]


def test_main_ohne_aenderung(tmp_path, capsys):
    alt = tmp_path / "alt.lock"
    neu = tmp_path / "neu.lock"
    alt.write_text(lock(a="1"), encoding="utf-8")
    neu.write_text(lock(a="1"), encoding="utf-8")
    assert lock_diff.main(["lock_diff.py", str(alt), str(neu)]) == 0
    assert "keine Paketänderung" in capsys.readouterr().out


def test_main_mit_aenderung(tmp_path, capsys):
    alt = tmp_path / "alt.lock"
    neu = tmp_path / "neu.lock"
    alt.write_text(lock(a="1"), encoding="utf-8")
    neu.write_text(lock(a="2"), encoding="utf-8")
    assert lock_diff.main(["lock_diff.py", str(alt), str(neu)]) == 0
    assert "a: 1 → 2" in capsys.readouterr().out


def test_main_falsche_argumente(capsys):
    assert lock_diff.main(["lock_diff.py"]) == 2
