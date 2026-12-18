"""Menu edits with real Solo approval, dispatch and recovery, and a simulated catalog."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest

from solo.ledger import Ledger
from solo.runtime import Engine
from tests.support import Fixture, answer, call
from tests.test_delivery import wait
from tests.test_verified_delivery import CrashBox


@contextmanager
def catalog(root):
    with closing(sqlite3.connect(root / "menu.sqlite")) as db, db:
        yield db


def setup_menu(root):
    with catalog(root) as db:
        db.execute("CREATE TABLE latte(price INTEGER, stock INTEGER, version INTEGER)")
        db.execute("INSERT INTO latte VALUES (2500, 7, 1)")
        db.execute("CREATE TABLE writes(actor TEXT, price INTEGER)")


def write_price(root, actor, price):
    with catalog(root) as db:
        db.execute("UPDATE latte SET price=?, version=version+1", (price,))
        db.execute("INSERT INTO writes VALUES (?, ?)", (actor, price))


def snapshot(root):
    with catalog(root) as db:
        return (db.execute("SELECT * FROM latte").fetchone(),
                db.execute("SELECT * FROM writes ORDER BY rowid").fetchall())


def price_edit(ident, cents):
    return call(ident, "edit_patch", path="latte.txt", operation="create", old="", new=str(cents))


def menu_box(root, crash=None):
    class MenuBox(CrashBox):
        # Stand in for a tool that commits independently of Solo's local receipt.
        def fs(self, action, args):
            assert action == "edit_patch" and args["path"] == "latte.txt"
            if crash == "before_commit":
                os._exit(71)
            write_price(root, "solo", int(args["new"]))
            if crash == "after_commit":
                os._exit(71)
            return super().fs(action, args)

    MenuBox.marker = root / "writes.txt"
    return MenuBox


def pending_vote(engine, turn):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        approval = engine.pending(turn)
        if approval:
            return approval
        time.sleep(0.01)
    pytest.fail("No approval request")


def test_correction_during_approval_requires_a_new_vote(tmp_path):
    setup_menu(tmp_path)
    ledger = Ledger(tmp_path / "state")
    ledger.settings({**ledger.settings(), "policy": "strict_approval"})
    correction = "改成26元，库存不动"

    def revise(messages, tools):
        assert any(m.get("role") == "user" and m["content"] == correction for m in messages)
        return [price_edit("new", 2600)]

    model = Fixture([price_edit("old", 2800)], revise, [answer("已更新")])
    engine = Engine(ledger, model, sandbox=menu_box(tmp_path))
    turn = engine.submit("大杯拿铁改成28元", {})
    try:
        old = pending_vote(engine, turn)
        assert engine.control(turn, "insert", correction)
        assert engine.vote(turn, old, True)
        new = pending_vote(engine, turn)
        assert new != old and not engine.vote(turn, old, True)
        assert snapshot(tmp_path) == ((2500, 7, 1), [])
        assert engine.vote(turn, new, True)
        record = wait(engine, turn)
        assert record["turn"]["state"] == "completed"
        old_result = next(e["payload"] for e in record["events"]
                          if e["kind"] == "trace.tool_result" and e["payload"]["call"] == "old")
        assert old_result["failure_code"] == "tool_plan_superseded"
        assert [e["payload"]["call"] for e in record["events"]
                if e["kind"] == "trace.tool_dispatch"] == ["new"]
        assert snapshot(tmp_path) == ((2600, 7, 2), [("solo", 2600)])
    finally:
        engine.cancel(turn)


def crash_during_edit(root, phase):
    model = Fixture([price_edit("change", 2600)])
    engine = Engine(Ledger(root / "state"), model, sandbox=menu_box(root, phase))
    engine.submit("大杯拿铁改成26元", {})
    engine.worker.join(15)


@pytest.mark.parametrize("phase,actor", [("before_commit", "merchant"), ("after_commit", "solo")])
def test_same_price_cannot_prove_who_committed(tmp_path, phase, actor):
    setup_menu(tmp_path)
    child = subprocess.run(
        [sys.executable, "-B", "-m", "tests.test_menu_recovery", str(tmp_path), phase],
        cwd=Path(__file__).resolve().parents[1], timeout=20, capture_output=True,
    )
    assert child.returncode == 71, child.stderr
    if phase == "before_commit":
        assert snapshot(tmp_path) == ((2500, 7, 1), [])
        write_price(tmp_path, "merchant", 2600)
    expected = ((2600, 7, 2), [(actor, 2600)])
    assert snapshot(tmp_path) == expected

    ledger = Ledger(tmp_path / "state")
    turn = ledger.turns()[0]["id"]
    model = Fixture([price_edit("retry", 2600)])
    engine = Engine(ledger, model, sandbox=menu_box(tmp_path))
    with pytest.raises(ValueError, match="不能安全续跑"):
        engine.recover(turn)
    events = ledger.events(turn, 0)
    assert [(e["call"], e["state"]) for e in events if e["kind"] == "trace.effect_reconciled"] == [
        ("change", "unknown")
    ]
    assert [e["call"] for e in events if e["kind"] == "trace.tool_dispatch"] == ["change"]
    assert ledger.turns()[0]["state"] == "interrupted"
    assert not model.requests and not ledger.blob(turn)
    assert snapshot(tmp_path) == expected


if __name__ == "__main__":
    crash_during_edit(Path(sys.argv[1]), sys.argv[2])
