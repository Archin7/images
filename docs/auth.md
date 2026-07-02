# Authentication & systemd-homed

## User setup

The `particleos` user is created at first boot by `systemd-homed-firstboot.service` using credentials passed from `mkosi.conf`:

```
Credentials=
    passwd.plaintext-password.root=particleos
    passwd.plaintext-password.particleos=particleos
```

The user record JSON is at `mkosi.credentials/home.create.particleos`. This is a **manual** file — mkosi does NOT generate it. It contains the full user record including groups, password hash, and secret.

## Password hashing (critical)

**The `privileged.hashedPassword` field MUST use SHA512 (`$6$` prefix).** MD5 (`$1$`) is not supported by Fedora 44's libxcrypt — `crypt()` returns NULL for MD5 hashes, causing systemd-homed to reject all passwords with "None of the supplied plaintext passwords unlock the user record's hashed passwords."

The file was originally shipped with an MD5 hash. It was changed to SHA512 using:
```
openssl passwd -6 particleos
```

The `secret.password` field contains the plaintext password. This is consumed during first-boot home creation (written to LUKS keyslot, then removed from the stored record).

## systemd-homed

- **Storage**: LUKS-encrypted loopback image (`/home/particleos.home`)
- **Authentication**: `pam_systemd_home.so` in the PAM stack verifies the password against the user record's `hashedPassword`, then unlocks the LUKS volume
- **First boot**: `systemd-homed-firstboot.service` runs, reads the `home.create.particleos` credential, creates the LUKS home, writes the user record, deactivates

## PAM stack

Authselect profile: `local` with `with-systemd-homed` feature enabled (see `mkosi.postinst.chroot`).

Generated `system-auth` includes:
```
-auth [success=done authtok_err=bad perm_denied=bad maxtries=bad default=ignore] pam_systemd_home.so
auth sufficient pam_unix.so
auth required pam_deny.so
```

- `pam_systemd_home.so` runs first — if it succeeds, skip the rest (`done`)
- If it fails/ignores, `pam_unix.so` tries `/etc/shadow`
- `pam_deny.so` rejects if nothing matched

Homed users are NOT in `/etc/shadow` — `pam_systemd_home.so` MUST succeed.

## systemd#20619 (first-boot login hang)

This is the central authentication bug. On first boot after home creation, the **very first** `pam_authenticate()` call to `pam_systemd_home.so` silently fails — the password is dropped before reaching homed. The homed log shows:

```
None of the supplied plaintext passwords unlock the user record's hashed passwords.
Activation failed: Password for home particleos is incorrect or not sufficient for authentication.
```

The second call succeeds (homed has cached the user record by then).

### Why COSMIC greeter hangs

- `login` (TTY) re-prompts after PAM failure → second call succeeds → user sees one retry and logs in
- GDM re-prompts after PAM failure → second call succeeds → user enters password twice
- COSMIC greeter does NOT re-prompt → sticks on "authenticating..." forever

### Fix applied

The COSMIC greeter PAM config (`mkosi.profiles/cosmic/mkosi.extra/etc/pam.d/cosmic-greeter`) adds a sacrificial first call before the real auth:

```
auth [default=ignore] pam_systemd_home.so   ← absorbs #20619 failure
auth substack system-auth                    ← real auth (second call succeeds)
auth include postlogin
```

`[default=ignore]` means "whatever happens, continue". The first call fails silently (drops password), the second call inside `system-auth` succeeds because the record is now cached.

## homed-prewarm.service

Was an attempted workaround for #20619. Located at `mkosi.profiles/cosmic/mkosi.extra/usr/lib/systemd/system/homed-prewarm.service`. Currently attempts to call `ActivateHome` via busctl before the display manager starts. **Not verified as functional** — the PAM-level fix above is the real solution.

Enabled via `mkosi.extra/usr/lib/systemd/system-preset/10-operator.preset`.
