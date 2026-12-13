"""ADR-0007: root-Zähldienst ``pwairplay_counters`` – Regeln aus cgroup-Pfaden, Pfadprüfung, ``nft -j``-Parser,
Abgleich und atomares Schreiben. Nur Fakes: kein echtes nft, kein root, cgroup-Baum unter tmp_path.

Die Fixture ``nft-list-table-pwairplay.json`` ist echte Ausgabe von nftables 1.0.9 (Wegwerf-Namensraum,
Adressen/Pfad nachträglich ersetzt, siehe ``tests/fixtures/README.md``).
"""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import json
import os
import re
import stat
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"
if importlib.util.find_spec("pwairplay_counters") is None:  # pragma: no cover - nur ohne PYTHONPATH=src
    sys.path.insert(0, str(SRC))

import pwairplay_counters as pc  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "nft-list-table-pwairplay.json"
REL = "user.slice/user-1000.slice/user@1000.service/session.slice/pipewire-airplay-gui-discover.service"


def make_tree(root: Path, uid: int = 1000, sl: str = "session.slice") -> Path:
    p = root / "user.slice" / f"user-{uid}.slice" / f"user@{uid}.service" / sl / pc.UNIT
    p.mkdir(parents=True)
    return p


@pytest.fixture
def cgroot(tmp_path: Path) -> Path:
    root = (tmp_path / "cgroup").resolve()
    root.mkdir()
    return root


# ---------------------------------------------------------------- Pfadprüfung


def test_check_path_accepts_session_and_app_slice(cgroot: Path) -> None:
    p = make_tree(cgroot)
    cg = pc.check_path(str(p), root=str(cgroot))
    assert cg == pc.Cgroup(uid=1000, slice="session.slice", cgid=p.stat().st_ino)
    assert cg.rel == REL
    assert cg.level == 5
    a = make_tree(cgroot, 1001, "app.slice")
    assert pc.check_path(str(a), root=str(cgroot)) is not None


@pytest.mark.parametrize(
    "suffix",
    [
        "user.slice/user-1000.slice/user@1001.service/session.slice/"
        + "pipewire-airplay-gui-discover.service",
        "user.slice/user-1000.slice/user@1000.service/other.slice/pipewire-airplay-gui-discover.service",
        "user.slice/user-1000.slice/user@1000.service/session.slice/pipewire-airplay-gui-discover.service/",
        "user.slice/user-1000.slice/user@1000.service/session.slice/../session.slice/"
        "pipewire-airplay-gui-discover.service",
        "user.slice/user-1000.slice/user@1000.service/session.slice/x.service",
        "user.slice/user-01000.slice/user@01000.service/session.slice/pipewire-airplay-gui-discover.service",
        "user.slice/user-1000 .slice/user@1000 .service/session.slice/pipewire-airplay-gui-discover.service",
        'user.slice/user-1000".slice/user@1000".service/session.slice/pipewire-airplay-gui-discover.service',
        "user.slice/user-1000.slice/user@1000.service/session.slice/pipewire-airplay-gui-discover.service\n",
        "user.slice/user-١٠٠٠.slice/user@١٠٠٠.service/session.slice/pipewire-airplay-gui-discover.service",
        "user.slice/user-.slice/user@.service/session.slice/pipewire-airplay-gui-discover.service",
        "system.slice/pipewire-airplay-gui-discover.service",
    ],
)
def test_check_path_rejects_attacks(cgroot: Path, suffix: str) -> None:
    p = cgroot / suffix
    with contextlib.suppress(OSError):
        p.mkdir(parents=True, exist_ok=True)
    assert pc.check_path(str(cgroot) + "/" + suffix, root=str(cgroot)) is None


def test_check_path_rejects_outside_root_and_missing(cgroot: Path, tmp_path: Path) -> None:
    other = make_tree(tmp_path / "anders")
    assert pc.check_path(str(other), root=str(cgroot)) is None
    assert pc.check_path(str(cgroot / REL), root=str(cgroot)) is None  # existiert nicht


def test_check_path_rejects_symlinks_anywhere(cgroot: Path, tmp_path: Path) -> None:
    real = make_tree((tmp_path / "echt").resolve())
    # letzter Teil als Symlink
    leaf_parent = cgroot / "user.slice/user-1000.slice/user@1000.service/session.slice"
    leaf_parent.mkdir(parents=True)
    (leaf_parent / pc.UNIT).symlink_to(real)
    assert pc.check_path(str(cgroot / REL), root=str(cgroot)) is None
    # Zwischenteil als Symlink
    root2 = (tmp_path / "cg2").resolve()
    (root2 / "user.slice/user-1000.slice").mkdir(parents=True)
    (root2 / "user.slice/user-1000.slice/user@1000.service").symlink_to(
        real.parent.parent, target_is_directory=True
    )
    assert (root2 / REL).is_dir()  # über den Link erreichbar …
    assert pc.check_path(str(root2 / REL), root=str(root2)) is None  # … wird aber abgelehnt


def test_check_path_rejects_regular_file(cgroot: Path) -> None:
    parent = cgroot / "user.slice/user-1000.slice/user@1000.service/session.slice"
    parent.mkdir(parents=True)
    (parent / pc.UNIT).write_text("x")
    assert pc.check_path(str(cgroot / REL), root=str(cgroot)) is None


def test_find_cgroups_only_valid_users(cgroot: Path) -> None:
    make_tree(cgroot, 1000, "session.slice")
    make_tree(cgroot, 1002, "app.slice")
    (cgroot / "user.slice" / "user-abc.slice").mkdir()
    (cgroot / "user.slice" / 'user-1"; drop.slice').mkdir()
    (cgroot / "user.slice" / "user-1003.slice").mkdir()  # ohne Suchdienst
    found = pc.find_cgroups(str(cgroot))
    assert [(c.uid, c.slice) for c in found] == [(1000, "session.slice"), (1002, "app.slice")]
    assert pc.find_cgroups(str(cgroot / "fehlt")) == []


# ---------------------------------------------------------------- Regeln


def test_rule_lines_exact() -> None:
    cg = pc.Cgroup(1000, "session.slice", 4242)
    out, inn = pc.rule_lines(cg)
    assert out == (
        f'add rule inet pwairplay out meta l4proto {{ tcp, udp }} socket cgroupv2 level 5 "{REL}" '
        'update @tx { ip daddr . meta l4proto } comment "pwairplay-counters uid=1000 slice=session.slice cgid=4242"'
    )
    assert inn == (
        f"add rule inet pwairplay in meta l4proto {{ tcp, udp }} ip saddr . meta l4proto @tx "
        f'socket cgroupv2 level 5 "{REL}" '
        'update @rx { ip saddr . meta l4proto } comment "pwairplay-counters uid=1000 slice=session.slice cgid=4242"'
    )


def test_rules_script_only_counts() -> None:
    cgs = [pc.Cgroup(1000, "session.slice", 1), pc.Cgroup(1001, "app.slice", 2)]
    script = pc.rules_script(cgs)
    assert script.startswith(pc.TABLE_TEMPLATE)
    assert "flush chain inet pwairplay out\nflush chain inet pwairplay in\n" in script
    assert script.count("add rule ") == 4
    words = set(re.findall(r"[a-z_]+", script))
    assert not words & {
        "drop",
        "reject",
        "mark",
        "queue",
        "redirect",
        "dnat",
        "snat",
        "masquerade",
        "jump",
        "goto",
    }
    assert script.count("policy accept") == 2
    assert "policy drop" not in script
    # leere Liste: nur Tabelle und leere Chains
    assert "add rule" not in pc.rules_script([])


def test_rules_are_sorted_comments() -> None:
    cgs = [pc.Cgroup(1001, "app.slice", 2), pc.Cgroup(1000, "session.slice", 1)]
    want = pc.desired_comments(cgs)
    assert want["out"] == want["in"] == sorted(c.comment for c in cgs)


# ---------------------------------------------------------------- nft -j


def test_parse_table_fixture() -> None:
    st = pc.parse_table(json.loads(FIXTURE.read_text()))
    assert st.sets_ok and st.chains_ok
    assert st.comments == {
        "out": ["pwairplay-counters uid=1000 slice=session.slice cgid=4242"],
        "in": ["pwairplay-counters uid=1000 slice=session.slice cgid=4242"],
    }
    assert st.tx["192.0.2.197"] == {
        "tcp": {"bytes": 322, "packets": 6},
        "udp": {"bytes": 902, "packets": 9},
    }
    assert st.rx["192.0.2.77"] == {"udp": {"bytes": 390, "packets": 5}}
    assert set(st.tx) == {"192.0.2.197", "192.0.2.77", "192.0.2.50"}


def _fixture() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text())


def test_parse_table_detects_tampering() -> None:
    doc = _fixture()
    for it in doc["nftables"]:
        if "chain" in it and it["chain"]["name"] == "in":
            it["chain"]["policy"] = "drop"
    assert not pc.parse_table(doc).chains_ok
    doc = _fixture()
    doc["nftables"] = [it for it in doc["nftables"] if it.get("set", {}).get("name") != "rx"]
    assert not pc.parse_table(doc).sets_ok
    # S6: Größe, Flags, Timeout gehören zur Vorlage
    for key, value in (("size", 65535), ("timeout", 3600), ("flags", ["dynamic"]), ("flags", "x")):
        doc = _fixture()
        for it in doc["nftables"]:
            if it.get("set", {}).get("name") == "tx":
                it["set"][key] = value
        assert not pc.parse_table(doc).sets_ok, (key, value)
    doc = _fixture()
    doc["nftables"].append(
        {
            "chain": {
                "family": "inet",
                "table": "pwairplay",
                "name": "x",
                "hook": "forward",
                "policy": "accept",
            }
        }
    )
    assert not pc.parse_table(doc).chains_ok
    with pytest.raises(ValueError):
        pc.parse_table({"kein": "nft"})


def test_parse_set_elements_robust() -> None:
    def el(ip: Any, proto: Any, b: Any = 10, p: Any = 1) -> dict[str, Any]:
        return {"elem": {"val": {"concat": [ip, proto]}, "counter": {"bytes": b, "packets": p}}}

    elems = [
        el("192.0.2.1", "udp"),
        el("192.0.2.1", 17, 5, 1),  # Zahl statt Name → udp, wird addiert
        el("192.0.2.1", "tcp", 7, 2),
        el("2001:db8::1", "udp"),
        el("192.0.2.300", "udp"),
        el("192.0.2.2", "udp", True, 1),
        el("192.0.2.2", "udp", -1, 1),
        el("192.0.2.2", "u dp"),
        el("192.0.2.3", 132, 1, 1),  # sctp als Zahl
        {"elem": {"val": "192.0.2.4"}},
        "unsinn",
    ]
    assert pc.parse_set_elements(elems) == {
        "192.0.2.1": {"udp": {"bytes": 15, "packets": 2}, "tcp": {"bytes": 7, "packets": 2}},
        "192.0.2.3": {"132": {"bytes": 1, "packets": 1}},
    }
    assert pc.parse_set_elements(None) == {}


# ---------------------------------------------------------------- Abgleich mit Fake-nft


class FakeNft:
    """Merkt sich, ob die Tabelle existiert und welche Regel-Kommentare sie hat; antwortet wie nft."""

    def __init__(self, *, exists: bool = False, fail_apply: bool = False, conflict: bool = False) -> None:
        #: conflict: von außen angelegtes Set mit anderer Größe – „add set“ scheitert, bis die Tabelle weg ist
        self.conflict = conflict
        self.exists = exists
        self.comments: list[str] = []
        self.fail_apply = fail_apply
        self.calls: list[tuple[tuple[str, ...], str | None]] = []
        self.policy_in = "accept"

    def __call__(self, args: Sequence[str], stdin: str | None = None) -> pc.NftResult:
        self.calls.append((tuple(args), stdin))
        if list(args) == ["-j", "list", "table", "inet", "pwairplay"]:
            if not self.exists:
                return pc.NftResult(1, "", "Error: No such file or directory\n")
            doc = _fixture()
            items = [it for it in doc["nftables"] if "rule" not in it]
            for it in items:
                if "chain" in it and it["chain"]["name"] == "in":
                    it["chain"]["policy"] = self.policy_in
            for chain in ("out", "in"):
                for c in self.comments:
                    items.append(
                        {"rule": {"family": "inet", "table": "pwairplay", "chain": chain, "comment": c}}
                    )
            return pc.NftResult(0, json.dumps({"nftables": items}), "")
        if list(args) == ["-f", "-"] and stdin is not None:
            if self.fail_apply and "add rule" in stdin:
                return pc.NftResult(1, "", "Error: cgroupv2 path fails: No such file or directory\n")
            if "delete table inet pwairplay" in stdin:
                self.conflict = False
                self.exists = False
                self.comments = []
                self.policy_in = "accept"
                return pc.NftResult(0, "", "")
            if self.conflict and "add set" in stdin:
                return pc.NftResult(1, "", "Error: Could not process rule: File exists\n")
            self.exists = True
            if "flush chain" in stdin:
                self.comments = re.findall(r'^add rule inet pwairplay out .* comment "([^"]+)"$', stdin, re.M)
            return pc.NftResult(0, "", "")
        return pc.NftResult(2, "", "unerwartet")


def _counters(fake: FakeNft, cgroot: Path, out: Path, logs: list[str]) -> pc.Counters:
    return pc.Counters(
        fake,
        cgroup_root=str(cgroot),
        out_file=out,
        clock=lambda: 1000.5,
        mono=lambda: 77.0,
        logger=logs.append,
    )


def test_step_creates_table_rules_and_file(cgroot: Path, tmp_path: Path) -> None:
    p = make_tree(cgroot)
    fake = FakeNft()
    out = tmp_path / "run" / "traffic.json"
    logs: list[str] = []
    c = _counters(fake, cgroot, out, logs)
    assert c.step()
    scripts = [s for a, s in fake.calls if s]
    assert len(scripts) == 1 and f"cgid={p.stat().st_ino}" in scripts[0]
    assert fake.comments == [f"pwairplay-counters uid=1000 slice=session.slice cgid={p.stat().st_ino}"]
    doc = json.loads(out.read_text())
    assert doc["schema"] == 1 and doc["generated_at"] == 1000.5 and doc["uids"] == [1000]
    assert doc["mono"] == 77.0 and doc["ok"] is True and doc["error"] is None
    assert doc["tx"]["192.0.2.197"]["udp"] == {"bytes": 902, "packets": 9}
    assert stat.S_IMODE(out.stat().st_mode) == 0o644
    assert stat.S_IMODE(out.parent.stat().st_mode) == 0o755
    assert sorted(os.listdir(out.parent)) == ["traffic.json"]  # keine tmp-Reste
    assert logs == []
    # zweiter Durchlauf: nichts zu ändern → nur lesen
    fake.calls.clear()
    assert c.step()
    assert [a for a, _ in fake.calls] == [("-j", "list", "table", "inet", "pwairplay")]


def test_step_follows_cgroup_restart_and_removal(cgroot: Path, tmp_path: Path) -> None:
    p = make_tree(cgroot)
    fake = FakeNft()
    c = _counters(fake, cgroot, tmp_path / "t.json", [])
    c.step()
    old = fake.comments[0]
    # Dienst-Neustart: neue cgroup mit neuer ID (nft hatte die alte ID gespeichert)
    p.rmdir()
    keep = cgroot / "platzhalter"
    keep.mkdir()  # sorgt dafür, dass das neue Verzeichnis sicher eine andere Inode bekommt
    p.mkdir()
    assert p.stat().st_ino != int(old.rsplit("=", 1)[1])
    c.step()
    assert fake.comments == [f"pwairplay-counters uid=1000 slice=session.slice cgid={p.stat().st_ino}"]
    # Dienst weg: Regeln weg, Datei bleibt (leere uids)
    p.rmdir()
    c.step()
    assert fake.comments == []
    assert json.loads((tmp_path / "t.json").read_text())["uids"] == []


def test_step_replaces_tampered_table(cgroot: Path, tmp_path: Path) -> None:
    make_tree(cgroot)
    fake = FakeNft()
    c = _counters(fake, cgroot, tmp_path / "t.json", [])
    c.step()
    fake.policy_in = "drop"
    fake.calls.clear()
    assert c.step()
    scripts = [s for _, s in fake.calls if s]
    assert scripts[0] == pc.REMOVE_TEMPLATE and "add rule" in scripts[1]
    assert fake.policy_in == "accept"


def test_step_logs_errors_once_and_keeps_running(cgroot: Path, tmp_path: Path) -> None:
    make_tree(cgroot)
    fake = FakeNft(fail_apply=True)
    logs: list[str] = []
    c = _counters(fake, cgroot, tmp_path / "t.json", logs)
    assert not c.step()
    assert not c.step()
    assert len(logs) == 1 and "Regeln nicht gesetzt" in logs[0]
    doc = json.loads((tmp_path / "t.json").read_text())  # trotzdem geschrieben, mit Fehler
    assert doc["ok"] is False and "Regeln nicht gesetzt" in doc["error"]
    fake.fail_apply = False
    assert c.step()
    assert logs[-1].endswith("wieder in Ordnung")


def test_step_retries_once_after_failed_transaction(cgroot: Path, tmp_path: Path) -> None:
    """S6: Set von außen mit anderer Größe angelegt → Transaktion scheitert → einmal löschen, neu anlegen."""
    make_tree(cgroot)
    fake = FakeNft(conflict=True)
    logs: list[str] = []
    c = _counters(fake, cgroot, tmp_path / "t.json", logs)
    assert c.step()
    scripts = [st for _, st in fake.calls if st]
    assert len(scripts) == 3 and scripts[1] == pc.REMOVE_TEMPLATE and scripts[0] == scripts[2]
    assert fake.comments and logs == []


def test_step_repairs_table_flushed_from_outside(cgroot: Path, tmp_path: Path) -> None:
    """K6: ``nft flush chain``/``flush ruleset`` von außen → nächster Durchlauf legt Regeln bzw. Tabelle neu an."""
    make_tree(cgroot)
    fake = FakeNft()
    c = _counters(fake, cgroot, tmp_path / "t.json", [])
    c.step()
    want = list(fake.comments)
    fake.comments = []  # Chains geleert
    assert c.step() and fake.comments == want
    fake.exists, fake.comments = False, []  # ganze Tabelle weg
    assert c.step() and fake.exists and fake.comments == want


def test_traffic_doc_keeps_top_ips_by_bytes() -> None:
    tx = {f"192.0.2.{i}": {"udp": {"bytes": i, "packets": 1}} for i in range(1, 255)}
    tx.update({f"198.51.100.{i}": {"udp": {"bytes": 1000 + i, "packets": 1}} for i in range(1, 101)})
    rx = {"192.0.2.1": {"udp": {"bytes": 10**9, "packets": 1}}}  # viel rx zählt mit
    st = pc.TableState(True, True, {}, tx, rx)
    doc = pc.traffic_doc(st, [], 1.0, 2.0)
    assert len(set(doc["tx"]) | set(doc["rx"])) == pc.MAX_IPS == 256
    assert "192.0.2.1" in doc["tx"] and "198.51.100.1" in doc["tx"]
    assert "192.0.2.2" not in doc["tx"]  # kleinste fallen weg
    none = pc.traffic_doc(None, [], 1.0, 2.0)
    assert none["ok"] is False and none["error"] == "Tabelle nicht lesbar"


def test_remove_deletes_table_file_and_empty_dir(tmp_path: Path) -> None:
    fake = FakeNft(exists=True)
    out = tmp_path / "run" / "t.json"
    out.parent.mkdir()
    out.write_text("{}")
    c = pc.Counters(fake, out_file=out, logger=lambda _m: None)
    assert c.remove()
    assert fake.calls == [(("-f", "-"), pc.REMOVE_TEMPLATE)]
    assert not fake.exists and not out.exists() and not out.parent.exists()
    assert c.remove()  # zweites Mal: auch ok (Vorlage legt erst an, dann löscht sie)
    # Ordner mit fremdem Inhalt bleibt
    out.parent.mkdir()
    (out.parent / "anderes").write_text("x")
    assert c.remove() and (out.parent / "anderes").exists()


# ---------------------------------------------------------------- atomares Schreiben


def test_write_atomic_replaces_and_fixes_mode(tmp_path: Path) -> None:
    d = tmp_path / "run"
    d.mkdir(mode=0o700)
    f = d / "traffic.json"
    f.write_text("alt")
    os.chmod(f, 0o600)
    pc.write_atomic(f, b'{"neu":1}')
    assert f.read_bytes() == b'{"neu":1}'
    assert stat.S_IMODE(f.stat().st_mode) == 0o644
    assert stat.S_IMODE(d.stat().st_mode) == 0o755
    assert os.listdir(d) == ["traffic.json"]


def test_write_atomic_refuses_symlinked_dir(tmp_path: Path) -> None:
    real = tmp_path / "woanders"
    real.mkdir()
    link = tmp_path / "run"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(PermissionError):
        pc.write_atomic(link / "traffic.json", b"{}")
    assert os.listdir(real) == []


def test_write_atomic_does_not_follow_planted_tmp_symlink(tmp_path: Path) -> None:
    d = tmp_path / "run"
    d.mkdir()
    victim = tmp_path / "opfer"
    victim.write_text("bleibt")
    (d / f".traffic.json.tmp-{os.getpid()}").symlink_to(victim)
    pc.write_atomic(d / "traffic.json", b"{}")
    assert victim.read_text() == "bleibt"
    assert (d / "traffic.json").read_bytes() == b"{}"


# ---------------------------------------------------------------- Aufruf und Sicherheit (statisch)


def test_main_rejects_unknown_args() -> None:
    assert pc.main(["--bogus"]) == 2
    assert pc.main(["--once", "--remove"]) == 2


def test_run_nft_uses_fixed_path_no_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_popen(argv: list[str], **kw: Any) -> None:
        seen["argv"], seen["kw"] = argv, kw
        raise FileNotFoundError("nft fehlt")

    monkeypatch.setattr(pc.subprocess, "Popen", fake_popen)
    assert pc.run_nft(["-j", "list", "table", "inet", "pwairplay"]).rc == 127
    assert seen["argv"] == ["/usr/sbin/nft", "-j", "list", "table", "inet", "pwairplay"]
    assert seen["kw"].get("shell", False) is False
    assert seen["kw"]["env"] == {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


PY = sys.executable


def test_run_nft_real_process_stdin_env_and_rc() -> None:
    """Echter Kindprozess (Python statt nft): Eingabe, Ausgabe, Umgebung, Rückgabewert."""
    code = "import os,sys; d=sys.stdin.read(); print(d.upper()); print(sorted(os.environ), file=sys.stderr); sys.exit(3)"
    r = pc.run_nft(["-I", "-c", code], "add table", argv0=PY)
    assert r.rc == 3 and r.out == "ADD TABLE\n"
    assert "'LC_ALL', 'PATH'" in r.err


def test_run_nft_limits_oversized_output() -> None:
    """S3: übergroße Ausgabe → Prozess beendet, rc 126, nichts ausgewertet (auch bei endloser Ausgabe)."""
    r = pc.run_nft(
        ["-I", "-c", "import sys\nwhile True: sys.stdout.write('x'*65536)"], argv0=PY, max_out=1 << 20
    )
    assert r == pc.NftResult(126, "", "nft: Ausgabe zu groß")
    r = pc.run_nft(["-I", "-c", "import sys\nwhile True: sys.stderr.write('e'*65536)"], argv0=PY)
    assert r.rc == 126
    ok = pc.run_nft(["-I", "-c", "print('x'*1000)"], argv0=PY, max_out=1001)
    assert ok.rc == 0 and len(ok.out) == 1001


def test_run_nft_timeout() -> None:
    r = pc.run_nft(["-I", "-c", "import time; time.sleep(30)"], argv0=PY, timeout=0.3)
    assert r == pc.NftResult(124, "", "nft: Zeitlimit")


def test_step_with_oversized_listing_is_an_error(cgroot: Path, tmp_path: Path) -> None:
    make_tree(cgroot)
    fake = FakeNft()

    def runner(args: Sequence[str], stdin: str | None = None) -> pc.NftResult:
        if list(args)[:2] == ["-j", "list"]:
            return pc.NftResult(126, "", "nft: Ausgabe zu groß")
        return fake(args, stdin)

    logs: list[str] = []
    c = pc.Counters(runner, cgroup_root=str(cgroot), out_file=tmp_path / "t.json", logger=logs.append)
    assert not c.step()
    doc = json.loads((tmp_path / "t.json").read_text())
    assert doc["ok"] is False and doc["tx"] == {} and "nicht lesbar" in doc["error"]


def test_counters_module_is_standalone() -> None:
    """Nur Standardbibliothek, kein Import aus pwairplay, subprocess nur in run_nft, kein shell=True."""
    src_file = SRC / "pwairplay_counters" / "__init__.py"
    tree = ast.parse(src_file.read_text(encoding="utf-8"))
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    assert mods <= set(sys.stdlib_module_names) | {"__future__"}, mods
    assert "shell" not in {kw.arg for n in ast.walk(tree) if isinstance(n, ast.Call) for kw in n.keywords}
    callers = {
        fn.name
        for fn in ast.walk(tree)
        if isinstance(fn, ast.FunctionDef)
        for n in ast.walk(fn)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "subprocess"
    }
    assert callers == {"run_nft"}


def test_unit_template_hardening() -> None:
    unit = (SRC / "pwairplay_counters" / "systemd" / "pipewire-airplay-gui-counters.service").read_text()
    lines = {
        ln.split("=", 1)[0]: ln.split("=", 1)[1] for ln in unit.splitlines() if "=" in ln and ln[0] != "#"
    }
    assert lines["CapabilityBoundingSet"] == "CAP_NET_ADMIN"
    assert lines["AmbientCapabilities"] == "CAP_NET_ADMIN"
    assert lines["DynamicUser"] == "yes"  # S2: nicht als root
    assert "User" not in lines
    assert lines["ProtectSystem"] == "strict"
    assert lines["ReadWritePaths"] == "/run/pipewire-airplay-gui"
    assert lines["NoNewPrivileges"] == "yes"
    assert lines["PrivateTmp"] == "yes" and lines["ProtectHome"] == "yes"
    assert lines["ExecStart"] == "/usr/bin/python3 -I -m pwairplay_counters"
    assert "PrivateNetwork" not in lines and "PrivateUsers" not in lines
    # S1 (MUSS): Code nur aus Systempfaden – keine Umgebung, die den Suchpfad verbiegt
    body = "\n".join(ln for ln in unit.splitlines() if not ln.startswith("#"))
    assert "PYTHONPATH" not in body and "Environment" not in body
    assert "$HOME" not in body and "%h" not in body and "~" not in body and "/home" not in body
    assert lines["ExecStart"].split()[0] == "/usr/bin/python3" and " -I " in lines["ExecStart"]
