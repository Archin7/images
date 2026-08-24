# Boot Counting

Boot counting is systemd-boot's automatic rollback mechanism for A/B
updates: if a newly installed OS version fails to boot N times, the
machine automatically falls back to the previous known-good version
instead of being bricked. This is what makes unattended `sysupdate` OTA
updates safe.

## How it works

The counter lives in the **UKI filename** on the ESP:

```
Operator_20260814185054_x86-64+3-0.efi
                                   ├─ tries left
                                   └─ tries done
```

- `mkosi.conf` sets `UnifiedKernelImageFormat=%i_%v_%a+@l-@d`.
- On each boot, systemd-boot renames the entry, decrementing tries left
  and incrementing tries done (`+3-0` -> `+2-1` -> `+1-2` -> `+0-3`).
- At `0` tries left the entry is "bad" and systemd-boot stops
  auto-selecting it, falling back to the previous good entry.

Only **numeric** counters (`+N-M` or `+N`) are counted. A filename
without a numeric counter is a plain, uncounted entry.

## The "mark good" chain

For a boot to be marked successful (counter reset), three pieces must
line up, all ordered around `boot-complete.target`:

1. `systemd-boot-check-no-failures.service` — health gate; fails if any
   unit failed. Enabled via `10-operator-core.preset`.
2. `boot-complete.target` — sync point, NOT part of the default boot
   transaction; it is only reached if something pulls it in.
3. `systemd-bless-boot.service` — runs `systemd-bless-boot good` after
   `boot-complete.target`, renaming the entry to drop the counter
   (state "good"). It has no `[Install]` section; it is activated
   dynamically by `systemd-bless-boot-generator`, which only fires when
   systemd-boot sets the `LoaderBootCountPath` EFI variable (i.e. when
   boot counting is in use).

So on a real boot: systemd-boot sets `LoaderBootCountPath` -> generator
pulls in `systemd-bless-boot.service` at `basic.target` -> it requires
`boot-complete.target` -> gated by `check-no-failures` -> if clean,
`bless-boot` drops the counter. If any unit failed, the target is never
reached and the counter keeps decrementing, eventually rolling back.

## The `+@l-@d` placeholder (important subtlety)

The shipped image names its UKI `Operator_..._x86-64+@l-@d.efi`:

- `@l` / `@d` are **systemd-sysupdate** specifiers (tries left / tries
  done), used in the sysupdate transfer `MatchPattern` to match any
  counter state.
- They are **not** mkosi specifiers. mkosi only expands `&`-prefixed
  specifiers (`&e`, `&k`, `&h`, and `&c` for the boot counter); `@l-@d`
  is passed through verbatim.
- systemd-boot therefore does not boot-count the factory entry: it boots
  it as a plain entry, never expands or decrements it, and never sets
  `LoaderBootCountPath` — so `check-no-failures` / `bless-boot` do not
  run on the freshly-flashed image.

Boot counting engages on the **first update**: sysupdate installs the new
UKI as `Operator_...+3-0.efi` (`TriesLeft=3 TriesDone=0`), which is
numeric and therefore counted, protected by the full rollback chain
above.

This is functionally correct: the factory entry has nothing to roll back
to on a fresh flash, so it does not need counting; updated entries do,
and they get it.

## Decision point

To make the **shipped** entry boot-counted too (counting machinery live
from day one), use mkosi's counter specifier instead:

```
UnifiedKernelImageFormat=%i_%v_%a+&c
```

This expands to `+3-0` at build time (from `/etc/kernel/tries`). For a
single-entry fresh install the practical difference is nil — a bricked
factory flash gets 3 tries before systemd-boot stops auto-selecting it,
rather than trying forever.

## Related files

- `mkosi.conf` — `UnifiedKernelImageFormat=%i_%v_%a+@l-@d`
- `components/operator-core/mkosi.extra/boot/loader/loader.conf` —
  no `default` (auto-selects the newest bootable entry), `timeout 10`,
  `editor no`.

  A `default @saved` would defeat `sysupdate` OTA: systemd-boot would keep
  booting the previously booted (old) entry even after an update is
  installed, since `config_find_entry()` matches the saved entry
  unconditionally. With no default, the fallback is "first suitable entry",
  which the version ordering puts newest-first — so an installed update is
  selected on the next reboot, and a counted entry with 0 tries left sorts
  last, giving automatic rollback.
- `mkosi.sysupdate/20-uki.transfer` — `TriesLeft=3 TriesDone=0 InstancesMax=2`
- `components/operator-core/mkosi.extra/etc/kernel/tries` — contains `3`;
  surfaced into `/etc` by the argument-less
  `L /etc/kernel/tries` rule in
  `components/operator-core/mkosi.extra/usr/lib/tmpfiles.d/etc.conf`
  (an argument-less `L` symlinks from `/usr/share/factory/`)
- `10-operator-core.preset` — enables
  `systemd-boot-check-no-failures.service`

## Verification status

Boot counting is **not verifiable end-to-end in the test VM**: `mkosi
vm` boots the UKI through systemd-boot, but the entry carries the literal
`+@l-@d` placeholder, so no counting occurs. Verification requires real
hardware, or forcing the VM through systemd-boot with a numeric-countered
entry (e.g. after a `sysupdate`, or `qemu -kernel systemd-bootx64.efi`).
