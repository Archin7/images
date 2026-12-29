# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure tests for the shared smokeenv helpers (no guest boot).

These cover the stale-VM guard, strict-mode switches, and the pcrlock
token-inventory proof. The pcrlock cases double as the negative control
for the guest pcrlock tests: an inventory where enrolment did not
complete (value token present, no recovery token, zero policy hash,
missing NV policy) must be flagged, never accepted.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from _pytest.outcomes import Skipped

from smokeenv import (
    capability_skip,
    is_pcrlock_token,
    pcrlock_enrollment_problems,
    stale_machine_blocker,
    strict_tests,
)


def _tok(**kw):
    base = {"type": "systemd-tpm2", "tpm2_pcrs": "0"}
    base.update(kw)
    return base


def _good_pcrlock():
    return _tok(
        tpm2_pcrlock=True,
        tpm2_pcrlock_nv="deadbeef" * 8,
        **{"tpm2-policy-hash": "a" * 64},
    )


def _recovery():
    return {"type": "systemd-recovery"}


def test_pcrlock_enrollment_accepts_complete_inventory() -> None:
    tokens = {0: _good_pcrlock(), 1: _recovery()}
    assert pcrlock_enrollment_problems(tokens) == []


def test_pcrlock_enrollment_flags_value_token_masking() -> None:
    tokens = {0: _good_pcrlock(), 1: _recovery(), 2: _tok(tpm2_pcrlock=False)}
    problems = pcrlock_enrollment_problems(tokens)
    assert any("value-based" in p for p in problems)


def test_pcrlock_enrollment_flags_missing_recovery() -> None:
    problems = pcrlock_enrollment_problems({0: _good_pcrlock()})
    assert any("recovery" in p for p in problems)


def test_pcrlock_enrollment_flags_zero_policy_hash() -> None:
    bad = _tok(
        tpm2_pcrlock=True,
        tpm2_pcrlock_nv="deadbeef" * 8,
        **{"tpm2-policy-hash": "0" * 64},
    )
    problems = pcrlock_enrollment_problems({0: bad, 1: _recovery()})
    assert any("policy hash" in p for p in problems)


def test_pcrlock_enrollment_accepts_list_policy_hash() -> None:
    # systemd 262 guest shape: tpm2-policy-hash is a list of hashes.
    tok = _tok(
        tpm2_pcrlock=True,
        tpm2_pcrlock_nv="deadbeef" * 8,
        **{"tpm2-policy-hash": ["a" * 64, "b" * 64]},
    )
    assert pcrlock_enrollment_problems({0: tok, 1: _recovery()}) == []


def test_pcrlock_enrollment_flags_all_zero_list_policy_hash() -> None:
    tok = _tok(
        tpm2_pcrlock=True,
        tpm2_pcrlock_nv="deadbeef" * 8,
        **{"tpm2-policy-hash": ["0" * 64, "0" * 64]},
    )
    problems = pcrlock_enrollment_problems({0: tok, 1: _recovery()})
    assert any("policy hash" in p for p in problems)


def test_pcrlock_enrollment_flags_empty_list_policy_hash() -> None:
    tok = _tok(
        tpm2_pcrlock=True,
        tpm2_pcrlock_nv="deadbeef" * 8,
        **{"tpm2-policy-hash": []},
    )
    problems = pcrlock_enrollment_problems({0: tok, 1: _recovery()})
    assert any("policy hash" in p for p in problems)


def test_pcrlock_enrollment_flags_missing_nv_policy() -> None:
    bad = _tok(tpm2_pcrlock=True, **{"tpm2-policy-hash": "a" * 64})
    problems = pcrlock_enrollment_problems({0: bad, 1: _recovery()})
    assert any("NV policy" in p for p in problems)


def test_pcrlock_flag_requires_explicit_true_not_nv_key() -> None:
    # NV blob present but flag absent/false: a value token, not pcrlock.
    # (The old key-presence fallback misclassified exactly this shape.)
    assert not is_pcrlock_token(_tok(tpm2_pcrlock_nv="deadbeef"))
    assert not is_pcrlock_token(_tok(tpm2_pcrlock=False, tpm2_pcrlock_nv="x"))
    assert is_pcrlock_token(_tok(tpm2_pcrlock="true"))
    assert is_pcrlock_token(_tok(tpm2_pcrlock=True))


def test_strict_tests_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPERATOR_TEST_STRICT", raising=False)
    assert not strict_tests()
    monkeypatch.setenv("OPERATOR_TEST_STRICT", "1")
    assert strict_tests()
    monkeypatch.setenv("OPERATOR_TEST_STRICT", "0")
    assert not strict_tests()


def test_capability_skip_fails_in_strict_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPERATOR_TEST_STRICT", "1")
    with pytest.raises(AssertionError, match="strict mode"):
        capability_skip("synthetic missing capability")


def test_capability_skip_skips_when_not_strict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPERATOR_TEST_STRICT", raising=False)
    with pytest.raises(Skipped):
        capability_skip("synthetic missing capability")


def _state_file(tmp_path: Path, machine: str, pid: int) -> Path:
    path = tmp_path / f"{machine}.json"
    path.write_text(json.dumps({"Machine": machine, "Pid": pid}))
    return path


def test_stale_blocker_flags_live_smoke_vm(tmp_path: Path) -> None:
    machine = "operator-smoke-test1234"
    path = _state_file(tmp_path, machine, os.getpid())
    cmd = f"mkosi vm --machine {machine} --ephemeral=yes"
    blocker = stale_machine_blocker(machine, state_path=path, cmdline=cmd)
    assert blocker is not None
    assert machine in blocker and str(os.getpid()) in blocker


    machine = "operator-smoke-test1234"
    path = _state_file(tmp_path, machine, 424242)
    assert stale_machine_blocker(machine, state_path=path) is None


def test_stale_blocker_ignores_unrelated_process(tmp_path: Path) -> None:
    machine = "operator-smoke-test1234"
    path = _state_file(tmp_path, machine, os.getpid())
    blocker = stale_machine_blocker(
        machine, state_path=path, cmdline="sleep 1000"
    )
    assert blocker is None


def test_stale_blocker_ignores_other_machine(tmp_path: Path) -> None:
    path = _state_file(tmp_path, "operator-smoke-other", os.getpid())
    blocker = stale_machine_blocker(
        "operator-smoke-test1234",
        state_path=path,
        cmdline="mkosi vm --machine operator-smoke-test1234",
    )
    assert blocker is None


def test_stale_blocker_ignores_missing_state(tmp_path: Path) -> None:
    assert (
        stale_machine_blocker(
            "operator-smoke-test1234", state_path=tmp_path / "nope.json"
        )
        is None
    )
