# lts-gate: the long-term kernel goes to stable only after a VM boots it

The ISO installs `linux-big-lts`, so its kernel goes from testing to stable
without anyone moving it by hand, but only after it has booted with Secure
Boot and loaded every module package. `lts_gate.py` does that on a machine
with KVM, run by a systemd timer every half hour:

1. It reads the BigLinux testing and stable databases. The series is the one
   `linux-big-lts` depends on (`linux-big73`). A package testing holds at the
   version stable already has is ignored. Nothing new of the series or of the
   metapackages (`linux-big`, `linux-big-*`) in testing: nothing to do. When
   only metapackages are new, they move without the VM (step 5).
2. It waits until every module package of the series carries the kernel's
   release in its pkgrel (`7030901` for 7.3.9-1) and the headers match the
   kernel. The CI builds the modules after the kernel, over a few hours.
3. It downloads the series (testing's packages where testing has them,
   stable's otherwise), checks each against the database's sha256, and builds
   a fresh disk image of BigLinux stable as users have it (`image.sh`, in a
   podman or docker container, without privileges).
4. It boots the image three times in QEMU with edk2, a TPM (swtpm) and the
   BigLinux key already in MokList, as on a machine where the user enrolled
   it:

   | Boot | Secure Boot | Kernel | Script | Checks |
   |---|---|---|---|---|
   | 1 | off | stable | `guest/setup.sh` | GRUB and `big-secureboot enable` |
   | 2 | on | stable | `guest/upgrade.sh` | `big-secureboot status`, then installs the kernel and headers under test |
   | 3 | on | under test | `guest/check.sh` | the kernel, lockdown, `big-secureboot status`, every module package |

   Boot 3 loads each module package's modules with `modprobe`. The VM has
   none of their hardware: "No such device" counts, since the kernel calls
   a module's init only after accepting its signature and symbols. Modules
   that depend on one of those (nvidia-drm on nvidia) are checked by
   `depmod -e` against the headers' `Module.symvers`, and every module's
   vermagic and signer by `modinfo`.
5. When all of it passes, it asks Repo Management, through its promote API,
   to move to stable in one request exactly the versions testing holds of the
   series, with each metapackage whose `linux-big*` dependencies stable holds
   after the move. Stable never lacks a `linux-big*` package one of its
   packages depends on: a `linux-big` that points to a series stable does not
   have yet waits in testing, and each run prints what it waits for.
   `linux-big` and `linux-big-lts` also wait while Manjaro stable has the 390xx
   or 470xx driver: they replace our modules of both, and a driver without its
   module still blocks nouveau. The move is all or nothing:
   a newer build that reached testing after the test stays there, and the next
   run tests it.

Metapackages that need nothing of the series under test (a `linux-big`
rebuild while the kernel waits for its modules or failed) move on their own,
without a boot; `linux-big-lts` always waits for one.

A failure is recorded in `~/.local/state/lts-gate/state.json` and not
retested until testing holds other versions of the series; the service stays
failed until then. Each boot's serial console is in `~/.local/state/lts-gate/logs/`, and
the lines that matter start with `GATE:`. To test the same versions again,
delete `state.json`.

## The machine

- KVM (`/dev/kvm` readable and writable by the user) and 25 GB of disk.
- `qemu-system-x86_64`, `swtpm`, edk2 with Secure Boot (`edk2-ovmf` on Arch
  and Fedora, `ovmf` on Debian), podman or docker, Python 3.11 or newer
  (`python3-venv` on Debian), git.
- 8 GB of RAM: the disk image is built in memory (about 3.5 GB), then the VM
  takes 2 GB.
- [virt-firmware](https://gitlab.com/kraxel/virt-firmware), which writes the
  keys into the UEFI variables. The distribution's package is often too old
  for `--microsoft-kek`; the venv below is the tested one.

In an LXC container, `/dev/kvm` has to be passed in and nesting enabled for
podman. No GPU is needed.

As the user that runs the tests:

```bash
git clone https://github.com/biglinux/big-kernel ~/big-kernel
python3 -m venv ~/.local/share/lts-gate/venv
# crypt_r, one of its dependencies, compiles C; virt-fw-vars does not use it
~/.local/share/lts-gate/venv/bin/pip install --no-deps virt-firmware
~/.local/share/lts-gate/venv/bin/pip install cryptography pefile pyyaml requests
install -Dm600 /dev/null ~/.config/lts-gate/repo-adm-token
# paste the token into that file with an editor, never on a command line
mkdir -p ~/.config/systemd/user
ln -s ~/big-kernel/lts-gate/lts-gate.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now lts-gate.timer
loginctl enable-linger "$USER"   # runs without anyone logged in
```

The token is created in Repo Management under Settings → Automation, for the
BigLinux distro, with the patterns `linux-big73* linux-big linux-big-*`.
Repo Management refuses a request with any name outside the patterns, the
tested kernel included. When `linux-big-lts` moves to another series, the
token needs that series' pattern too. A new series reaches stable by hand,
since the image installs the series from stable; `linux-big-lts` then moves
to it after the VM boots it.

To update: `git -C ~/big-kernel pull`. What it did:
`journalctl --user -u lts-gate`.

### Telegram notices

Each new failure, of the gate or of the run itself (a promotion Repo
Management refused, an error), is sent once to a Telegram chat. A failure
that stands is not sent again on the next runs. Without these two files the
gate runs the same and says in the journal that no notice was sent:

```bash
install -Dm600 /dev/null ~/.config/lts-gate/telegram-token
# paste the token @BotFather gave the bot into that file, with an editor
echo -1001234567890 > ~/.config/lts-gate/telegram-chat   # the chat or channel id
```

The bot has to be a member of the chat, or an admin of the channel, that it
posts to.

Neither unit is sandboxed, and `systemd-exposure.json` pins their exposure
where it is: `lts-gate-stage.service` runs as root inside a VM that exists to
be thrown away, installing kernels and loading modules, and `lts-gate.service`
starts rootless podman, which needs the user namespaces and setuid helpers a
sandbox would take away.

## Tests

```bash
python3 -m unittest discover -s lts-gate
```

The tests cover what the gate decides from the databases and from the
console. The VM itself is tested by running it: `run_gate()` on the packages
stable already holds goes through all three boots and promotes nothing.
