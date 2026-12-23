# Boot Counting

Boot counting is systemd-boot's automatic rollback mechanism for A/B
updates: if a newly installed OS version fails to boot N times, the
machine automatically falls back to the previous known-good version
instead of being bricked. This is what makes unattended `sysupdate` OTA
updates safe.

## How it works

The counter lives in the **UKI filename** on the ESP as a `+tries-left-
tries-done` suffix. `mkosi.conf` names UKIs with a literal `+@l-@d`
placeholder. Each boot, systemd-boot renames the entry, decrementing tries
left; at zero tries left the entry is "bad" and systemd-boot stops
auto-selecting it, falling back to the previous good entry. Only **numeric**
counters are counted; a filename without a numeric counter is a plain,
uncounted entry.

## The "mark good" chain

For a boot to be marked successful (counter reset), three pieces line up,
all ordered around `boot-complete.target`:

1. `systemd-boot-check-no-failures.service` — health gate; fails if any
   unit failed. Enabled via the core preset.
2. `boot-complete.target` — sync point, NOT part of the default boot
   transaction; only reached if something pulls it in.
3. `systemd-bless-boot.service` — runs `systemd-bless-boot good` after
   `boot-complete.target`, renaming the entry to drop the counter (state
   "good"). It is activated dynamically by
   `systemd-bless-boot-generator`, which only fires when systemd-boot sets
   the `LoaderBootCountPath` EFI variable (i.e. when boot counting is in
   use).

So on a real boot: systemd-boot sets `LoaderBootCountPath` → the generator
pulls in `systemd-bless-boot.service` → it requires `boot-complete.target`
→ gated by `check-no-failures` → if clean, the counter is dropped. If any
unit failed, the target is never reached and the counter keeps
decrementing, eventually rolling back.

## The `+@l-@d` placeholder (important subtlety)

The shipped image names its UKI `Operator_..._x86-64+@l-@d.efi`. `@l`/`@d`
are **systemd-sysupdate** specifiers (tries left / tries done), used by the
sysupdate transfer to match any counter state. They are **not** mkosi
specifiers, so mkosi passes them through verbatim and systemd-boot boots
the factory entry as a plain, uncounted entry — it never sets
`LoaderBootCountPath`, so the mark-good chain never runs on the
freshly-flashed image.

Boot counting engages on the **first update**: sysupdate installs the new
UKI with a numeric `+3-0` counter, which is counted and protected by the
full rollback chain above. This is functionally correct: the factory entry
has nothing to roll back to on a fresh flash, so it does not need counting;
updated entries do, and they get it.

(If we ever want the shipped entry boot-counted too, mkosi would have to
bake a numeric counter into the UKI name at build time. The pinned mkosi
fork does not implement a boot-counter specifier, so this is not currently
possible without a fork change — hence the literal `@l-@d`.)

## Related files

- `mkosi.conf` — the `UnifiedKernelImageFormat` above
- `components/operator-core/mkosi.extra/boot/loader/loader.conf` — **no**
  `default` line (auto-selects the newest bootable entry), a boot menu
  timeout, and the editor disabled.

  A `default @saved` would defeat `sysupdate` OTA: systemd-boot would keep
  booting the previously booted (old) entry even after an update is
  installed. With no default, the fallback is "first suitable entry",
  which version ordering puts newest-first — so an installed update is
  selected on the next reboot, and a counted entry with 0 tries left sorts
  last, giving automatic rollback.
- `components/operator-core/mkosi.extra/etc/kernel/tries` — the shipped
  default tries budget (`3`), surfaced into `/etc` by the factory
  mechanism.
- The sysupdate UKI transfer — installs updates with a fresh `3`-try
  counter and keeps at most two installed UKIs.
- The core preset — enables `systemd-boot-check-no-failures.service`.

## Verification status

Verified end-to-end in the VM by `make test-bootcount`
(`tests/test_boot_counting.py`), which boots the built image through
systemd-boot repeatedly in one VM lifetime:

- The factory entry boots uncounted, and `loader.conf` has no
  `default` line throughout.
- Renaming it to the counted `+3-0` name sysupdate installs, a clean
  boot is selected, systemd-boot sets `LoaderBootCountPath`, and the
  health gate passes: bless-boot drops the counter and the journal
  records "Marked boot as 'good'".
- With one always-failing unit installed, three boots leave `+2-1`,
  `+1-2` and `+0-3`: the health check fails each time, so
  `boot-complete.target` is never reached and bless-boot never runs.
- The next boot selects the previous plain entry instead, which boots
  clean; the exhausted entry stays at `+0-3`, and a further reboot
  still selects the previous entry.

The OTA suite separately proves sysupdate itself installs the `+3-0`
entry (`tests/test_update.py`); this test proves what systemd-boot
does with such an entry once installed.