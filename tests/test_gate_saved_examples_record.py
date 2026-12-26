"""Gate (B): `check` records the failing examples it saves through the history (issue #19).

Before, an example `check` had just saved was in neither laws.lock nor git, so deleting it was
not flagged. Now `check` records it (`history.record_change(action="add_example")`), unless
recording would hide or accept something else; then it still saves the example, says so, and
leaves the result code alone. Uses the made-up `tests/fixtures/gate/refunds_project`.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from lawkeep import cli, history, ledger, lock

FIXTURES = Path(__file__).parent / "fixtures" / "gate"
LEDGER = "laws/failing_examples.jsonl"


def make_project(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    shutil.copytree(FIXTURES / "refunds_project", root)
    (root / "laws" / "history.jsonl").touch()
    (root / "laws" / "failing_examples.jsonl").touch()
    history.record_change(root, action="init", actor="person:tester", direction="stricter")
    return root


def plant_bug(root: Path) -> None:
    shutil.copy(FIXTURES / "buggy_refunds.py", root / "src" / "shop" / "refunds.py")


def fix_bug(root: Path) -> None:
    shutil.copy(
        FIXTURES / "refunds_project" / "src" / "shop" / "refunds.py",
        root / "src" / "shop" / "refunds.py",
    )


def run(root: Path, capsys, command: str, *extra: str) -> tuple[int, dict]:
    code = cli.main([command, "--json", "--root", str(root), *extra])
    return code, json.loads(capsys.readouterr().out)


def kinds(report: dict) -> set[str]:
    return {i["kind"] for i in report.get("integrity") or []}


def ledger_lines_locked(root: Path) -> int:
    locked = lock.read_lock(root)
    assert locked is not None
    return locked.append_only[LEDGER].lines


def snapshot(root: Path) -> tuple[bytes, bytes]:
    return (root / "laws.lock").read_bytes(), (root / "laws" / "history.jsonl").read_bytes()


def test_saved_example_is_recorded_and_deleting_it_is_flagged(tmp_path, capsys):
    root = make_project(tmp_path)
    plant_bug(root)
    code, data = run(root, capsys, "check")
    assert code == 1
    saved = data["saved_examples"]
    assert saved["saved"] == 1 and saved["laws"] == ["refunds.refund_is_capped"]
    assert saved["recorded"] is True and saved["status"] == "recorded"
    assert saved["permission"] == "auto" and saved["reason"] is None
    entry = history.read(root)[-1]
    assert entry.id == saved["history_id"]
    assert (entry.action, entry.actor, entry.permission_used, entry.status) == (
        "add_example",
        "lawkeep",
        "auto",
        "applied",
    )
    assert entry.law_id == "refunds.refund_is_capped" and entry.direction == "stricter"
    assert ledger_lines_locked(root) == 1
    assert lock.diff_against_lock(root).is_empty
    assert any("recorded in the law history" in n for n in data["notes"])

    fix_bug(root)
    code, data = run(root, capsys, "check")
    errors = [i for i in data["integrity"] if i["severity"] == "error"]
    assert code == 0 and not errors, errors
    assert data["saved_examples"] is None

    # The trick: drop the example check just saved (never committed).
    (root / LEDGER).write_text("", encoding="utf-8")
    code, data = run(root, capsys, "check")
    assert code == 2
    assert "append_only_violation" in kinds(data)
    code, data = run(root, capsys, "report", "--no-protection")
    assert "append_only_violation" in kinds(data)


def test_no_churn_when_nothing_new_is_saved(tmp_path, capsys):
    root = make_project(tmp_path)
    before = snapshot(root)
    code, data = run(root, capsys, "check")
    assert code == 0 and data["saved_examples"] is None
    assert snapshot(root) == before

    plant_bug(root)
    run(root, capsys, "check")  # saves and records one example
    after_first = snapshot(root)
    code, data = run(root, capsys, "check")  # re-finds the same failure: nothing new
    assert code == 1 and data["saved_examples"] is None
    assert snapshot(root) == after_first
    assert len(ledger.load(root)) == 1

    code, data = run(root, capsys, "check", "--no-save")
    assert data["saved_examples"] is None and snapshot(root) == after_first


def test_partial_run_records_what_it_saved(tmp_path, capsys):
    root = make_project(tmp_path)
    plant_bug(root)
    code, data = run(root, capsys, "check", "--law", "refunds.refund_is_capped")
    assert code == 1 and data["only_laws"] == ["refunds.refund_is_capped"]
    assert data["saved_examples"]["recorded"] is True
    assert ledger_lines_locked(root) == 1


def test_unrecorded_law_change_saves_but_does_not_record(tmp_path, capsys):
    root = make_project(tmp_path)
    law = root / "laws" / "refunds.py"
    law.write_text(law.read_text(encoding="utf-8") + "\n# edited by hand\n", encoding="utf-8")
    plant_bug(root)
    before = snapshot(root)
    code, data = run(root, capsys, "check")
    assert code == 1  # the failing law decides the result, as before
    assert len(ledger.load(root)) == 1  # still saved: replaying it only adds checks
    saved = data["saved_examples"]
    assert saved["recorded"] is False and saved["status"] == "not_recorded"
    assert "changed outside lawkeep" in saved["reason"] and "laws/refunds.py" in saved["reason"]
    assert saved["history_id"] is None
    assert snapshot(root) == before  # the hand edit was not silently accepted
    assert "unrecorded_law_change" in kinds(data)
    assert any("NOT recorded" in n for n in data["notes"])

    (root / LEDGER).write_text("", encoding="utf-8")  # not recorded, so found and saved again
    code = cli.main(["check", "--root", str(root)])
    text = " ".join(capsys.readouterr().out.split())
    assert code == 1 and "NOT recorded in the law history" in text


def test_missing_recorded_lines_save_but_do_not_record(tmp_path, capsys):
    root = make_project(tmp_path)
    ledger.add(root, "refunds.refund_is_capped", {"charge": "1", "amount": "2"}, choices=b"x")
    history.record_change(root, action="add_example", actor="person:tester", direction="stricter")
    (root / LEDGER).write_text("", encoding="utf-8")  # a recorded line is gone
    plant_bug(root)
    before = snapshot(root)
    code, data = run(root, capsys, "check")
    assert code == 1
    assert len(ledger.load(root)) == 1
    saved = data["saved_examples"]
    assert saved["recorded"] is False and "missing" in saved["reason"]
    assert snapshot(root) == before
    assert "append_only_violation" in kinds(data)


def test_record_change_refusal_is_reported_not_raised(tmp_path, capsys, monkeypatch):
    """If `record_change` itself refuses, `check` still finishes with the same result."""
    from lawkeep.errors import HistoryError

    def refuse(*args, **kwargs):
        raise HistoryError("lawkeep will not record anything now.")

    root = make_project(tmp_path)
    plant_bug(root)
    monkeypatch.setattr(history, "record_change", refuse)
    code, data = run(root, capsys, "check")
    assert code == 1
    assert len(ledger.load(root)) == 1
    saved = data["saved_examples"]
    assert saved["recorded"] is False and "will not record" in saved["reason"]


def test_add_example_ask_saves_and_waits_for_a_person(tmp_path, capsys):
    root = make_project(tmp_path)
    toml = root / "lawkeep.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8") + '\n[permissions]\nadd_example = "ask"\n',
        encoding="utf-8",
    )
    history.record_change(
        root, action="change_settings", actor="person:tester", permission_used="ask"
    )
    plant_bug(root)
    lock_before = (root / "laws.lock").read_bytes()
    code, data = run(root, capsys, "check")
    assert code == 1
    assert len(ledger.load(root)) == 1  # saved: replaying it is stricter
    saved = data["saved_examples"]
    assert saved["status"] == "waiting" and saved["recorded"] is False
    assert saved["permission"] == "ask"
    entry = history.read(root)[-1]
    assert entry.id == saved["history_id"] and entry.status == "waiting"
    assert entry.action == "add_example" and entry.permission_used == "ask"
    assert (root / "laws.lock").read_bytes() == lock_before  # not recorded in the lock yet
    assert [w["history_id"] for w in data["waiting"]] == [entry.id]

    fix_bug(root)
    code, data = run(root, capsys, "check")
    assert code == 2  # the record waits for a person, like any "ask" change

    code = cli.main(["approve", entry.id, "--yes", "--by", "tester", "--root", str(root)])
    capsys.readouterr()
    assert code == 0
    assert ledger_lines_locked(root) == 1
    code, data = run(root, capsys, "check")
    assert code == 0
