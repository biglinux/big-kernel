<p align="center">
  <img src=".github/assets/banner.png" alt="linux-big — the BigLinux kernel" width="100%">
</p>

# linux-big — the BigLinux kernel

**linux-big** is the kernel of [BigLinux](https://www.biglinux.com.br). It is
built from the official [kernel.org](https://www.kernel.org) sources, keeps the
configuration and hardware patches of the Manjaro kernel BigLinux already
ships, and adds what can only be gained at compile time: a faster idle CPU
selector, an adaptive I/O scheduler, working-set protection under memory
pressure, a Clang/LLVM ThinLTO build ready for profile-guided optimization, and
BigLinux's own fixes for Intel graphics.

The goal is simple: a kernel that feels faster under load, whether you are
gaming or not, on the hardware our users actually have.

> **Status:** 7.3 is the current series (`linux-big` brings it) and the
> long-term one for this year (`linux-big-lts`). 7.4 is in testing and
> installs by name (`linux-big74`). Each kernel series is a package of its
> own and they install side by side.
> See [Kernel series](#kernel-series) and the [roadmap](#roadmap).

---

## Contents

- [What is inside](#what-is-inside)
- [How it differs from the Manjaro kernel](#how-it-differs-from-the-manjaro-kernel)
- [Patches](#patches)
- [Installing](#installing)
- [Kernel series](#kernel-series)
- [Checking that it works](#checking-that-it-works)
- [Kernel updates](#kernel-updates)
- [NVIDIA and other kernel modules](#nvidia-and-other-kernel-modules)
- [External modules (DKMS)](#external-modules-dkms)
- [Secure Boot and anti-cheat](#secure-boot-and-anti-cheat)
- [System tuning stays in BigLinux](#system-tuning-stays-in-biglinux)
- [Building it yourself](#building-it-yourself)
- [Roadmap](#roadmap)
- [Credits and licenses](#credits-and-licenses)

---

## What is inside

| | Where it comes from |
|---|---|
| **Kernel source** | [kernel.org](https://www.kernel.org), stable series, and the current series' release candidates until its release; verified by checksum |
| **Base configuration** | the Manjaro kernel configuration used by BigLinux |
| **Hardware patches** | Manjaro's set: AMD display fixes, USB suspend, handhelds |
| **BORE CPU scheduler**, 7.2 only | [firelzrd/bore-scheduler](https://github.com/firelzrd/bore-scheduler), by Masahito Suzuki |
| **POC idle CPU selector** | [firelzrd/poc-selector](https://github.com/firelzrd/poc-selector), by Masahito Suzuki |
| **ADIOS I/O scheduler** | [firelzrd/adios](https://github.com/firelzrd/adios), by Masahito Suzuki |
| **le9uo working-set protection** | [firelzrd/le9uo](https://github.com/firelzrd/le9uo), by Masahito Suzuki, as [XanMod](https://xanmod.org) carries it |
| **evdev close without waiting** | [Zen kernel](https://github.com/zen-kernel/zen-kernel), by Kenny Levinsen |
| **Intel Xe / i915 fixes** | BigLinux, sent upstream and reviewed on the kernel mailing lists |
| **Handheld and gaming laptop support** | [Open Gaming Collective](https://github.com/OpenGamingCollective/linux): patches posted to the kernel mailing lists, not yet merged |
| **Compiler** | Clang/LLVM with ThinLTO and AutoFDO support |

### CPU scheduler: sched_ext, with EEVDF behind it

BigLinux runs the sched_ext scheduler `scx_cosmos` (`scx-scheds-biglinux`),
which replaces the fair scheduler while it is loaded; the kernel's own EEVDF
takes over if it stops. 7.3 and 7.4 leave out BORE, the
**B**urst-**O**riented **R**esponse **E**nhancer that 7.2 still carries and
BigLinux switches off (`kernel.sched_bore=0`, set by `scx-scheds-biglinux`).
Measured on a Ryzen laptop with `cargo build -j16` beside a fullscreen
1080p60 video decoded in software, the video dropped 227-310 frames a minute
with BORE, 77-93 with plain EEVDF and 7-12 with `scx_cosmos`, and no BORE
setting brought it near EEVDF.

### POC — finding a free CPU faster

Every time a task wakes up — a game thread, an audio buffer, an input event —
the scheduler has to find an idle CPU to run it on, and the kernel does that by
scanning. The **P**iece-**O**f-**C**ake selector keeps a bitmap of idle CPUs and
answers in constant time instead. It does not change which task runs or how
fairly; it only shortens the path to getting it running, which matters most on
machines with many cores and workloads with many threads.

### ADIOS — adaptive I/O latency

The **A**daptive **D**eadline **I/O** **S**cheduler learns the latency of each
disk and adjusts its scheduling to it. It matters when the disk is contended — a
game loading while Steam downloads an update or the system indexes files — which
is when loading hitches appear. It shares the disk between programs and keeps
only about 2 ms of work inside an SSD or NVMe drive (up to 8 ms where single
requests take longer than 1 ms), so a program that opens
beside a heavy copy or download does not wait behind it; a large write gets less
of the disk while others read. It is the kernel's default I/O scheduler in
linux-big (see [System tuning stays in BigLinux](#system-tuning-stays-in-biglinux)).

### le9uo — the desktop stays in memory

Under memory pressure the kernel reclaims whatever looks oldest, and on a
desktop that is often what the person is looking at: the video player's
libraries, the compositor's pages, the file cache of the app in front. le9uo
spares clean page cache while it is under 15% of the node's RAM and other memory
can still be freed (`vm.clean_low_ratio`), and keeps anonymous memory under its
own 15% floor (`vm.anon_min_ratio`), so a build or a large download pays for its
own memory instead of the desktop's. Upstream's hard floor
(`vm.clean_min_ratio`) is left out: once swap is full it leaves nothing to
reclaim, kswapd gives up, and every program reclaims for itself. Measured on a
4-core laptop with 4 GB, a video beside six compilers waited for the disk about
half as long as without le9uo, and the desktop's own programs about a third as
long; the build did about 16% less work in the same minute. On a 34 GB machine,
protecting only the page cache took file refaults nearly to zero at no cost to
the build.

Without swap, the OOM killer still ends a runaway job at the same point: on the
same laptop, at about 2.9 GB with le9uo on and off alike.
`sudo sysctl vm.workingset_protection=0` turns le9uo off.

### Clang ThinLTO — a faster binary

The whole kernel is compiled with Clang and linked with **ThinLTO** (link-time
optimization): the compiler sees across source files, inlines and removes code
it could not otherwise touch. The build targets generic **x86-64**, so the same
package runs on every 64-bit PC, not only on the machine that built it.

It is also built with **AutoFDO** support (`CONFIG_AUTOFDO_CLANG`). AutoFDO
recompiles the kernel from a profile of what it actually executes — collected
with `perf` on real gaming and desktop workloads — so the hot paths are laid out
and optimized for how the kernel is really used. The first profile is being
collected; until it ships, the kernel runs as a regular ThinLTO build.

The optimization level stays at the kernel's default `-O2`. `-O3` was measured
by Phoronix across 230 tests at a 1.3% overall gain, with no measurable benefit
for gaming or desktop workloads, and it is the level upstream has declined to
support because of the miscompilations it has caused
([Phoronix](https://www.phoronix.com/review/linux-kernel-o3/9),
[Linux 6.0](https://www.phoronix.com/news/Linux-6.0-Drops-O3-Kconfig)).
Profile-guided optimization is where the measurable gain is.

### Intel Xe fixes — for Arrow Lake and Meteor Lake

BigLinux found and fixed a bug on Intel Arrow Lake / Meteor Lake graphics:
on the media GT, the CPU could read stale data the graphics firmware had
already written, which showed up as **TLB invalidation stalls of ~2.3 s** and,
on some machines, as freezes under video workloads. The fix implements
hardware workaround `Wa_22016122933`, which the older i915 driver had and the
Xe driver never inherited.

The series was sent upstream and reviewed by the Xe maintainers
([issue 8678](https://gitlab.freedesktop.org/drm/xe/kernel/-/work_items/8678));
the workaround is in 7.3.4 and 7.4. linux-big carries a follow-up by Navon
John Lukose that removes the boot and resume slowdown the workaround causes.

---

## How it differs from the Manjaro kernel

The Manjaro configuration already has most of what a desktop kernel needs:
1000 Hz timer, full dynamic preemption, `NO_HZ_FULL`, RCU boosting, transparent
huge pages, MGLRU, `sched_ext` and `ntsync`. linux-big keeps all of it and
changes only this:

| Option | Manjaro | linux-big |
|---|---|---|
| Compiler | GCC | **Clang/LLVM** |
| Link-time optimization | none | **ThinLTO** (`CONFIG_LTO_CLANG_THIN`) |
| Idle CPU selection | linear scan | **POC** (`CONFIG_SCHED_POC_SELECTOR`) |
| Profile-guided optimization | no | **ready** (`CONFIG_AUTOFDO_CLANG`) |
| Default I/O scheduler | — | **ADIOS** (`CONFIG_MQ_IOSCHED_DEFAULT_ADIOS`) |
| Working-set protection | no | **le9uo** (`vm.workingset_protection`) |
| Slab hardening | caches merged | **kmalloc split by type, no merging** (`CONFIG_KMALLOC_PARTITION_TYPED`, `CONFIG_SLAB_MERGE_DEFAULT` off) |
| Intel Xe TLB workaround | no | **yes** (`Wa_22016122933`) |
| Kernel name | `-MANJARO` | `-big` |

These options are checked at build time: if a future kernel release silently
drops one of them, the build fails instead of shipping without it.

---

## Patches

Each series has its own patches, in its directory —
[`linux-big74/`](linux-big74), [`linux-big73/`](linux-big73),
[`linux-big72/`](linux-big72) — applied in the order its PKGBUILD lists them.
The tables describe the current series, 7.4; where 7.3 differs, it says so.

**BigLinux — Intel graphics**

| Patch | What it does |
|---|---|
| `0101` `drm/xe: Capture devcoredump on TLB invalidation timeout` | records the firmware state when a TLB invalidation times out (7.3; merged in 7.4) |
| `0102` `drm/xe: Log when a timed out TLB invalidation ack finally arrives` | tells a lost acknowledgement from a late one (7.3; merged in 7.4) |
| `0104` `drm/xe: Map Wa_22016122933 buffers WC on the CPU side` | maps the GuC-shared memory of the media GT write-combined on the CPU, as i915 does, instead of uncached: boot and resume are ~3 s and ~2.5 s faster (by Navon John Lukose) |
| `drm/xe/mcr: Keep GT forcewake during MCR steering` | ports i915's MCR locking; removes a warning on resume |
| `drm/xe/mcr: Sanitize steering semaphore on GT resume` | releases a semaphore left held across suspend |
| `drm/i915/vrr: Check TRANS_PUSH_SEND after DSB commit` | removes the `DSB poll error` at boot on Arrow Lake |
| `0106` `drm/i915/dp: On DPCD init wake the DPRx for eDP` | wakes an Intel laptop's built-in screen that is asleep when the driver starts, which left it dark (by Arun R Murthy; 7.3 only, merged in 7.4) |

**Schedulers**

| Patch | Version |
|---|---|
| `0201-block-adios` | ADIOS 4.0.0-rc1 (3.3.0r2 on 7.2) |
| `0210-adios-credit-readers-at-the-read-rate` | a program that starts reading does not hold back all the others (BigLinux) |
| `0211-adios-do-not-charge-device-pauses` | a pause of the drive is not charged to the program whose request completes next (BigLinux) |
| `0212-adios-keep-flows-in-order` | light readers are not queued behind heavy ones, and a busy program's threads do not line up for a single request slot (BigLinux) |
| `0213-adios-two-millisecond-window` | 2 ms of work in flight on SSD and NVMe instead of 16 (BigLinux) |
| `0214-adios-give-each-flow-its-own-slot` | each program has a slot of its own, so it does not pay for the writes of another (BigLinux) |
| `0215-adios-keep-a-paused-drive-supplied` | an SSD that pauses still gets several requests at once, which it serves together (BigLinux) |
| `0216-adios-learn-from-sound-samples` | one odd request no longer distorts how long ADIOS expects the next ones to take (BigLinux) |
| `0217-adios-window-follows-latency` | a virtual or network disk that takes more than about 1 ms per request keeps its throughput (BigLinux) |
| `0218-block-keep-queued-discards-in-the-scheduler` | adjacent TRIM requests no longer crash or hang the kernel under `mq-deadline`, BFQ or ADIOS (BigLinux) |
| `0219-adios-order-without-statistics` | ADIOS keeps its order when I/O statistics are off (BigLinux) |
| `0220-adios-keep-small-saves-going` | a small save beside a big writer and readers no longer hangs for seconds on SSD and NVMe (BigLinux) |
| `0222-adios-trace-insertion` | `blktrace` and `bpftrace` see how long a request waits in ADIOS (BigLinux) |
| `0223-adios-do-not-hold-back-idle-metadata` | a program with idle I/O priority no longer stops the saves of all others for up to 10 seconds on Btrfs (BigLinux) |
| `0236-bfq-leave-the-bio-with-its-cgroup` | under BFQ (hard disks, eMMC and SD cards), the last writes of an application that closed while the desktop was waiting for the disk no longer hang, and with them saves, new mounts and the shutdown (BigLinux) |
| `0202-sched-poc-selector` | POC 3.0.2 (2.6.3 on 7.2) |

**Memory, disk writes and input**

| Patch | What it does |
|---|---|
| `0205-le9uo-working-set-protection` | keeps clean page cache and anonymous memory from reclaim under their floors (XanMod) |
| `0206-evdev-call-rcu-detach` | frees a closed input-device client after the RCU grace period instead of waiting for it: closing 1000 evdev handles takes 0.013 s instead of 4.1 s (Zen) |
| `0208-le9uo-compute-floors-per-node` | computes le9uo's floors from each node's own RAM on every reclaim pass, so concurrent reclaim on two NUMA nodes never uses the other node's floors (BigLinux) |
| `0209-le9uo-only-for-the-whole-machine` | keeps the floors out of a cgroup's own reclaim: a service with `MemoryMax=` that read a large file was OOM killed while the machine had free memory (BigLinux) |
| `0224-kswapd-comes-back-after-progress` | kswapd, which frees memory ahead of the programs, works again as soon as memory can be freed; once stopped, it stayed so while programs were busy (David Stevens, posted to linux-mm) |
| `0225-mglru-move-past-a-barren-cgroup` | one small service whose memory is all in use no longer makes kswapd stop while gigabytes of file cache could be freed (BigLinux) |
| `0226-dirty-limit-spares-light-writers` | an application that writes little, such as a browser, no longer waits behind another one that writes more than the disk can take, such as a build; its window froze for as long as that lasted. On Btrfs, ext4, XFS and F2FS, between separate applications: two programs of one terminal window count as one (BigLinux) |
| `0227-background-flush-spares-light-writers` | an application that keeps changing a few pages of a file no longer waits for them to be written each time while another one writes a lot. Without a sync those pages reach the disk after about 35 s, as on an idle system; same file systems (BigLinux) |
| `0228-light-writers-flush-goes-first` | the pages of an application that writes little no longer wait behind all that another one still has to write; a program that changed one of them again, or saved a file over the old one, stood still for seconds. On a disk with ADIOS; same file systems, between separate applications (BigLinux) |
| `0229-dm-crypt-background-writes-queue-apart` | on an encrypted disk, opening a file or saving one no longer waits behind everything that is still to be encrypted; beside a build on a SATA SSD a small read took up to 10 s and a small save more than 10 s. The program that saves now encrypts its own data, on one processor core: only one large save at a time, to a drive faster than about 1 GB/s, gets slower (BigLinux) |
| `0230-btrfs-rewrite-waits-do-not-write-first` | on Btrfs, part of what a linker writes no longer goes level with the small saves of other applications; beside linkers on a SATA SSD nine of ten saves are done within 0.5 s, before within 0.8 to 1.1 s (BigLinux) |
| `0231-btrfs-uncompressed-data-keeps-its-urgency` | on Btrfs with compression, a copy of files that do not compress no longer goes level with the small saves and reads of other applications; beside it, on an SSD, nine of ten saves are done within 0.2 s, before within 0.4 to 1.1 s (BigLinux) |
| `0232-blk-cgroup-first-writes-submitted-apart` | on Btrfs with compression, an application that writes a lot no longer waits for all of it when it saves something small, as a browser may during a download (BigLinux) |

**From the Manjaro kernel** — AMD brightness curve check, USB VHCI suspend,
unprivileged user namespaces sysctl, `simpledrm` with NVIDIA, and handheld
support: ASUS ROG Ally and Ally X, Zotac Zone, Steam Deck and OrangePi NEO.
`0022-HID-asus-ally` (BigLinux) makes the Ally driver bind only to USB
devices, so a virtual HID device with the Ally's IDs cannot crash the
kernel, and tear down only the interface being removed. `0023` and `0024`
(Open Gaming Collective) give the Ally's joystick rings every color, not only
blue, and keep the ROG Ally and Xbox Ally X asleep when a stick moves. `0025`
(BigLinux) fixes the Ally's button names, limits, stick curves, mouse mode
and saved LED color; `0026` (BigLinux) fixes the Zotac Zone's LEDs, fan
curve and driver removal; `0027` (BigLinux) fixes a failed battery limit
read and a missed USB cable on the Steam Deck. None of the three was tried
on the device.

**From the Open Gaming Collective** — patches for handhelds and gaming
laptops that were posted to the kernel mailing lists and are not yet merged,
taken from the [OGC kernel](https://github.com/OpenGamingCollective/linux),
grouped by topic. Each file names where its changes come from. In
`0403`, the power handling of the card reader is from CachyOS.

| Patch | What it does |
|---|---|
| `0400-ayaneo-ec` | SuiPlay0X1, AYANEO NEXT 2 and KONKR FIT in the AYANEO embedded controller driver: fans, charge limit; on 7.3 also the AYANEO 2S charge limit (merged in 7.4) |
| `0401-bmi270` | the motion sensor of the OneXPlayer X1 Pro |
| `0402-btusb` | 7.3 only (merged in 7.4). Bluetooth of a Realtek RTL8821CE card (USB ID `13d3:3556`) |
| `0403-card-reader` | Realtek PCIe SD card readers: the card stays powered on the ASUS, Lenovo and MSI gaming handhelds listed in the patch, a longer wait after an SD card powers on, and hot-removal of the reader |
| `0404-msi-wmi-platform` | MSI laptops and the MSI Claw: fan curves, platform profiles, CPU power limits, battery charge limit |
| `0405-msi-claw-quirks` | MSI Claw: the card reader keeps its ID, and the Wi-Fi card and the controller come back from suspend |
| `0406-hid-msi` | MSI Claw controller: suspend and resume fixes, RGB LED fixes |
| `0412-hid-msi` | BigLinux: MSI Claw settings can be saved after a failed RGB write, changing the gamepad mode or the M keys keeps the other, and a color or brightness set during a resume is not lost |
| `0407-oxpec` | more OneXPlayer models, and tablet mode on the detachable ones, in the OneXPlayer embedded controller driver |
| `0408-panel-orientation` | the built-in screen the right way up on more AYANEO, AOKZOE, GPD, OneXPlayer, Tectoy Zeenix and SuiPlay0X1 handhelds |
| `0409-hdmi-vrr-freesync` | 7.4 only. AMD HDMI 2.1 VRR: the fixes the Open Gaming Collective has on top of what 7.4 merged (invalid per-mode timings rejected, `VRR_EN` kept set while VRR is inactive, the CH7218 HDMI adapter), and a BigLinux fix for a 7.4 regression that turned HF-VSDB VRR off on TVs without an MCCS VCP code. HDMI 2.1 FRL is in 7.4 already |
| `0411-oxpec-check-usb-event` | BigLinux: keeps the OneXPlayer driver from reading a USB bus event as a device |

Not taken yet: the Collective's VRR through DisplayPort-to-HDMI adapters, its
`VRRmax=0` handling and its debugfs override, which conflict with how 7.4
rewrote the same code.

7.4 removed the C Android Binder, so Waydroid needs the Rust one, and with it
`CONFIG_RUST`, which upstream does not allow together with BTF and ThinLTO
because pahole mishandled the merged LTO units. `0500-rust-allow-lto-with-btf`
lifts that restriction, and `prepare()` builds pahole 1.32 with the two
`dwarf_loader` fixes that make it safe (`pahole-*.diff`, posted upstream and
carried by CachyOS). Drop the pahole build once the system pahole has them.

With them, 7.3 and 7.4 also build the drivers its own tree has for these machines but
the Manjaro configuration leaves out: the Steam Deck sensors, LEDs and USB
role switch (`SENSORS_STEAMDECK`, `LEDS_STEAMDECK`, `EXTCON_STEAMDECK`), the
MSI Claw and OneXPlayer controllers (`HID_MSI`, `HID_OXP`) and the Realtek
RTL8922A Wi-Fi 7 cards on USB and PCIe (`RTW89_8922AU`, `RTW89_8922DE`).

`0105-media-i2c-intel-cvs` (7.3 only) builds the Intel CVS camera bridge, as
7.4 does: on Lunar Lake, Arrow Lake and Panther Lake laptops whose camera goes
through a CVS chip, the camera does not stream without it.

`0107-mt7921-reload-firmware-after-power-loss` (BigLinux) is for laptops with a
MediaTek MT7921 or MT7922 Wi-Fi card that loses its power in suspend: they
respond about 3 s sooner after waking up.

`0108-tsc-survive-a-reference-clock-stop` (BigLinux) keeps the processor's own
clock on a laptop whose reference clock stops for some milliseconds during boot,
as an Acer with a Ryzen 7 5700U does. The kernel took the processor's clock for
the faulty one and fell back to one that is 30 times slower to read.

`0109-ftrace-speed-up-module-enable`, from the maintainer's queue for the next
kernel, removes a search that took most of the time to load a large module:
`amdgpu` took 4 s of the boot of that same Ryzen 7, and 20 s on an old Core i3.

`0110` to `0121` are fixes that the stable releases do not have yet; drop each one
when a stable release fixes the same fault. `0114` and `0119` come from CachyOS,
`0113`, `0120` and `0121` are ours:

| Patch | What it fixes |
|---|---|
| `0110-amd-display-phantom-streams` | a kernel crash when the refresh rate changes on a Radeon RX 9000 |
| `0111-bluetooth-intel-hfp` | the microphone of Bluetooth headsets on Intel 7265, 3165, 8260, 8265 and 3168 cards |
| `0112-rtsx-let-the-machine-suspend` | Plasma could not suspend a machine with a Realtek PCIe card reader |
| `0113-nvme-keep-lists-from-the-page-end` | 7.4 only. Some NVMe drives, among them Kingston NV2 and NV3 and Intel 670p, read past their transfer lists: IOMMU faults, and checksum errors on Btrfs. Applied to every drive, as the list of models keeps growing |
| `0114-iommu-amd-renoir-page-tables` | 7.4 only. No picture from some graphics cards on Ryzen 4000 desktops |
| `0115-ath10k-reconnect-after-firmware-restart` | Qualcomm Atheros Wi-Fi (QCA6174, QCA9377 and others) stayed connected without data after the card's firmware restarted |
| `0116-r8152-link-detection` | USB network adapters with a Realtek RTL8156B (2.5 Gbit/s) showed no connection |
| `0117-ntfs-partial-last-cluster` | some Windows volumes could be read but not written |
| `0118-rtw89-rx-frequency` | 7.4 only. Realtek RTL8922AE and RTL8922DE Wi-Fi stayed connected without receiving data |
| `0119-acer-nitro-v15-profile` | 7.4 only. The performance profile of the Acer Nitro V 15 (ANV15-51) failed and took the processor's setting with it |
| `0120-btrfs-unlink-orphan-reloc-root` | mounting a Btrfs disk after an interrupted balance could write to memory already freed |
| `0121-btrfs-killed-balance-stays-writable` | a balance that was killed while it waited for metadata space, or did not get it there, turned a nearly full Btrfs disk read-only |

---

## Installing

linux-big is published in the BigLinux repositories and installs next to
your current kernel — it does not replace it.

```bash
sudo pacman -S linux-big linux-big-headers
```

`linux-big` brings the series BigLinux recommends — 7.3 today — and keeps
following it: when the next one is approved, the update installs it next to
the one you have. A series still in testing is installed by name, and goes
next to the one you have:

```bash
sudo pacman -S linux-big74 linux-big74-headers
```

Each series boots from its own image, `/boot/vmlinuz-linux-big74`,
`/boot/vmlinuz-linux-big73`, with its own GRUB entry. Keep another kernel
installed as a fallback.

---

## Kernel series

Each kernel series is a package of its own, as in Manjaro (`linux72`,
`linux73`):

| Package | What it is |
|---|---|
| `linux-big74`, `linux-big74-headers` | the 7.4 series, in testing |
| `linux-big73`, `linux-big73-headers` | the 7.3 series |
| `linux-big72`, `linux-big72-headers` | the 7.2 series, kept for the machines that boot it |
| `linux-big74-nvidia`, `linux-big72-zfs`, … | each series' modules |
| `linux-big`, `linux-big-headers`, `linux-big-<module>` | metapackages for the current series: they depend on the same package of the one series in `_series` — today `linux-big73` |
| `linux-big-lts`, `linux-big-lts-headers`, `linux-big-lts-<module>` | the same metapackages for the long-term series, kept for a whole year — today `linux-big73` |

Every series has its own boot image, initramfs, `/usr/src/linux-bigNN` and
modules, so a new series never takes away the one that was working.

The metapackages are what the ISOs and users ask for, and how a machine moves
on. Each ISO installs one set: the LTS ISO `linux-big-lts`, which brings only
long-term series, and the ISO with the newest kernel `linux-big`, which follows
the current series. When a set moves to its next series, that series replaces
the old one in its `_series`, and the metapackage goes to testing and then to
stable as any update. Machines get the new series and keep the old one; both
show up in GRUB, each with its own modules. The metapackages' pacman hook
marks every installed series as explicitly installed
([`keep-series`](linux-big/keep-series)), so the series a metapackage left is
no orphan: it stays until its user removes it. For each module installed
for the series a kernel metapackage follows (`linux-big73-broadcom-wl`,
however it was installed), it also installs that metapackage's module
metapackage (`linux-big-lts-broadcom-wl`), so the next series gets its
modules in the update that brings it. The work runs in a service once
pacman's transaction ends, and again at boot until it succeeds.

A series in the repository but in no `_series` (one in testing) reaches only
who installs it by name. `linux-big` moves to a series only once every module
in its `_modules` builds for it: a machine with ZFS or an older NVIDIA card
would otherwise boot the new series without its driver. 7.4 builds 20 of the
21; ZFS waits for a release that supports 7.4 (OpenZFS supports up to 7.3).

`linux-big72` is 7.2.15-**2**, the same 7.2.15 as the old package: with the
old release, `/usr/lib/modules/7.2.15-1-big` would only change owner, and
mkinitcpio would leave `/boot/vmlinuz-linux-big` behind as a third GRUB
entry.

`linux-big-lts` ([`linux-big-lts/PKGBUILD`](linux-big-lts/PKGBUILD)) stays
on one series while `linux-big` moves to the newest: 7.3 is the long-term
series, and `linux-big` moves to 7.4 once every module builds for it. When a later series becomes
long-term, it goes in `linux-big-lts`'s `_series` and `pkgver`, once approved
for everyone, as for `linux-big`. The long-term series reaches stable on its
own: [`lts-gate/`](lts-gate/README.md) boots each new build in a VM with
Secure Boot, loads every module package, and promotes it when all of that
passes.

The metapackages are published only after everything they depend on is in
the branch — before that, `pacman -Syu` could not update. The module watcher
does that by itself for testing.

---

## Checking that it works

```bash
uname -r                                  # 7.3.x-N-big
cat /sys/kernel/sched_ext/root/ops       # the sched_ext scheduler loaded, if any
sysctl kernel.sched_poc_selector          # 1 = enabled
sysctl vm.workingset_protection           # 1 = le9uo enabled
cat /sys/block/*/queue/scheduler          # adios is listed, the active one in [brackets]
zgrep LTO_CLANG_THIN /proc/config.gz      # CONFIG_LTO_CLANG_THIN=y
```

POC can be switched off at runtime, for comparison, with
`sudo sysctl kernel.sched_poc_selector=0`.

---

## Kernel updates

Each series follows its kernel.org series by itself. Every six hours the
[kernel watcher](.github/workflows/watch-kernel.yml) checks kernel.org for
every `linux-bigNN` directory, and when a new release of a series is out
(7.4-rc7, 7.4, 7.4.1, …) it:

1. moves the PKGBUILD to it — new `pkgver`, `pkgrel` back to 1, the sources
   of that release and their checksums. A release candidate is built from
   Linus Torvalds' tarball, with `_rc` set and `pkgver` named as Manjaro does
   (`7.4.0rc6`, which pacman sorts below `7.4.0`); the release from its
   tarball, and from x.y.1 on with the stable patch on top. A module built
   for a release candidate gets a pkgrel below the release's
   (`7.4.0rc6-1` → `7040000.601`, `7.4.0-1` → `7040001`);
2. drops the patches that release already contains. They are applied in order
   on the new tree, as the build does, and one that no longer applies but
   applies in reverse is already in the kernel;
3. runs the package's own `prepare()`, in the same container the packages are
   built in: every patch must apply and every option linux-big exists for
   (ADIOS, POC, Clang ThinLTO, AutoFDO, …) must survive the configuration;
4. commits the update. The module watcher, which compares the PKGBUILD with
   what is published every 30 minutes, then sends the kernel to be built for
   **testing**, and the modules once it is published. Building is decided from
   what is published, so a dispatch that fails is simply retried. Every build
   the watcher sends is followed until it is published or fails, and then the
   watcher runs again, without waiting for GitHub's schedule (which can be
   hours late): the modules follow the kernel, a failed build is sent again
   half an hour later (three attempts in all), and the `linux-big`
   metapackage follows its modules.

When a patch no longer fits or an option is lost, nothing is committed or
built: the watcher opens an issue naming the patch or the option, once. It
does the same when kernel.org marks the current series end of life; an older
series at its end of life is the one kept for the machines that boot it, and
is left as it is. A release that already has part of a patch is committed,
and an issue names the patch to trim: `patch` adds a table entry a second time
without complaint.

Last, the watcher compares each series' `config` with the one Manjaro
unstable builds that series with (`linuxNN-headers`). It keeps one issue open
per series for a difference that `linux-bigNN/config.manjaro-delta` does not
list, or for a line there whose difference is gone; it comments when that list
changes and closes the issue once it is empty. Each line of that file is a
difference kept on purpose: symbol, Manjaro's value, ours and why, separated by
tabs. Symbols the compiler and linker decide are left out, since Manjaro builds
with GCC. By hand, from the repository root:

```bash
python3 .github/scripts/compare_manjaro_config.py --cache DIR --result issues.json
```

`--cache` keeps Manjaro's configs by package SHA-256 between runs, `--result`
gets the issue of each series as JSON, and `--root` points at another checkout.

Three decisions stay with a person: moving a kernel from testing to stable,
moving to the next series, and refreshing a patch that stopped applying.

### Moving to the next series

1. Copy the current series' directory and modules to the next number
   (`linux-big74`, `linux-big74-nvidia`, …). In each module PKGBUILD only the
   `_kernel_pkg=` line changes; a test checks that the copies stay the same
   PKGBUILD.
2. In the kernel: `pkgbase`, `_basekernel`, `_rc`, `pkgver`, the config and
   the patches. A series can start at a release candidate: the watcher then
   follows its candidates and its release.
3. When it is approved for everyone, in [`linux-big/PKGBUILD`](linux-big/PKGBUILD):
   make it the one entry of `_series` and set `pkgver` to it. Until then it
   is only in testing, installed by name. Machines keep the series they had,
   which the hook already marked as explicitly installed.
4. Once a year, when the next long-term series is chosen, do the same in
   [`linux-big-lts/PKGBUILD`](linux-big-lts/PKGBUILD); until then it keeps
   its series whatever `linux-big` follows.
5. A series no metapackage follows stays installed on the machines that had
   it, with its modules, and its NVIDIA modules pin the `nvidia-utils`
   versions they were built for. Deleting its directories stops those
   builds, so decide first: keep building them for new NVIDIA releases, or
   ask its users to move to a newer series. A last release without the upper
   bound keeps `pacman -Syu` working, but its NVIDIA driver stops loading
   after the next `nvidia-utils` update.

The watchers pick the new directories up by themselves.

### Moving a kernel to stable

Move the kernel, its headers and all its modules together (Repo-Management's
"move" moves the files as they are, nothing is rebuilt), and the `linux-big*`
metapackages with them or after them — never before: they depend on every
series being there. After that:

- testing is seen as its users see it, with stable underneath: the watcher
  does not take the kernel's absence from testing for a missing build;
- the next kernel still goes to testing by itself, over stable's;
- stable's modules keep following Manjaro stable's drivers. When stable's
  kernel is older than the PKGBUILD on main, the watcher finds the commit
  that described it, points that series' `linux-bigNN-stable` branch there
  and builds the modules from it.

## NVIDIA and other kernel modules

Like the Manjaro kernels, linux-big has prebuilt modules, named
`<kernel>-<module>` (`linux-big73-nvidia-open` and so on). On BigLinux they
are chosen and installed by
[big-driver-manager-cli](https://github.com/biglinux/big-driver-manager-cli),
which replaced mhwd: on the live system (`big-driver-manager-live.service`), in the
Calamares installer and in the Big Driver Manager interface. For each kernel
installed it looks for the module package named after that kernel's pkgbase,
and picks the NVIDIA branch from NVIDIA's own `supported-gpus.json`. When a
kernel has no module package for a driver, it installs the `-dkms` driver with
the kernel headers instead, and when there is none of those either, the GPU
stays on nouveau.

Two things in this repository are a contract with big-driver-manager-cli and
must not change: the `pkgbase` file each kernel PKGBUILD writes to
`/usr/lib/modules/<version>/pkgbase` (it reads `linux-big73` there), and the
`<kernel>-<module>` names of the module packages.

Every series has the same set; the table names the modules of 7.3.

| Package | For |
|---|---|
| `linux-big73-nvidia-open` | NVIDIA, Turing (GTX 16xx, RTX 20) and newer, open modules |
| `linux-big73-nvidia` | NVIDIA, Turing and newer, proprietary modules |
| `linux-big73-nvidia-580xx-open`, `linux-big73-nvidia-580xx` | NVIDIA 580xx: Maxwell, Pascal and Volta (GTX 750, 900, 10xx) |
| `linux-big73-nvidia-390xx` | NVIDIA 390xx: Fermi (GTX 400, 500) |
| `linux-big73-virtualbox-host-modules` | running VirtualBox virtual machines |
| `linux-big73-zfs` | the ZFS file system |
| `linux-big73-vhba-module` | virtual CD/DVD drives (CDEmu) |
| `linux-big73-v4l2loopback` | virtual cameras (BigCam, OBS) |
| `linux-big73-broadcom-wl` | Broadcom BCM43xx Wi-Fi |
| `linux-big73-r8168` | Realtek RTL8168 Ethernet |
| `linux-big73-rtl8723bu` | Realtek RTL8723BU USB Wi-Fi |
| `linux-big73-acpi_call` | ACPI calls for power and battery tools (TLP) |
| `linux-big73-tp_smapi` | battery and sensors on older ThinkPads |
| `linux-big73-openrazer` | Razer keyboards, mice and other peripherals (OpenRazer) |
| `linux-big73-tuxedo-drivers` | TUXEDO and other Clevo and Uniwill laptops: keyboard backlight, fans, hotkeys |
| `linux-big73-xone` | Xbox One and Series controllers on the Xbox Wireless USB adapter |
| `linux-big73-xpadneo` | Xbox One and Series controllers over Bluetooth |
| `linux-big73-evdi` | DisplayLink USB docks and adapters |
| `linux-big73-nct6687d` | sensors and fans of the Nuvoton NCT6687 chip on MSI and ASRock boards |
| `linux-big73-hid-tmff2` | force feedback of Thrustmaster wheels (T300RS, T248, T128, TX, TS-XW, TS-PC) |

Down to `tp_smapi`, this is the set Manjaro builds for each of its kernels, less two:

- **`bbswitch`**, which switched off the discrete GPU of Optimus laptops in the
  Bumblebee days. The NVIDIA driver does that now, with RTD3 and PRIME.
- **`nvidia-470xx`**, for Kepler (GTX 600 and 700, GT 710 and 730): X11 only,
  and out of NVIDIA's support since 2024. Those cards stay on nouveau, or take
  `nvidia-470xx-dkms` from the Big Driver Manager interface.

`linux-big-bbswitch` and `linux-big-nvidia-470xx` were published before they
were dropped. Each depends on one exact linux-big, so on a machine that has
either one installed it holds every later linux-big back: remove it (on a
Kepler card, replace `linux-big-nvidia-470xx` with `nvidia-470xx-dkms`) to keep
getting linux-big updates.

The openrazer and tuxedo-drivers modules stand in for the
`openrazer-driver-dkms` and `tuxedo-drivers-dkms` packages that openrazer-daemon
and TUXEDO Control Center depend on, so DKMS does not build an unsigned copy.
A few of the modules need something more:

- **xone** needs the adapter's firmware, which Microsoft does not let anyone
  redistribute: the `xone-dongle-firmware` package from the AUR fetches it.
  Its package also blacklists `mt76x2u`, the in-kernel driver that would take
  the adapter; a USB Wi-Fi card with an MT76x2U chip then needs that file
  removed.
- **evdi** is the kernel half of DisplayLink: the DisplayLink driver itself
  (`displaylink` from the AUR) brings the rest.
- **nct6687d** and **hid-tmff2** blacklist the in-kernel driver they replace
  (`nct6683`, `hid_thrustmaster`).
- **nvidia-390xx** does not load on a processor with Indirect Branch Tracking
  (IBT: Intel 11th generation and newer) unless the kernel starts with
  `ibt=off`. NVIDIA's closed code predates IBT, so the kernel stops it and logs
  `Missing ENDBR`. `grep -w ibt /proc/cpuinfo` prints something when the
  processor has it. In that case add `ibt=off` to `GRUB_CMDLINE_LINUX_DEFAULT`
  in `/etc/default/grub`, run `sudo update-grub` and restart. This turns that
  protection off for the whole kernel, so do not add `ibt=off` on other machines.
  **broadcom-wl** also carries closed code from before IBT and may need the
  same; that has not been tested on a Broadcom card.

They are built with dkms from the driver packages in Manjaro's repositories —
no driver code lives here — and each one depends on one exact kernel and
one exact driver version. Six follow their GitHub repositories instead of a
Manjaro package:

| Module | Source | Follows |
|---|---|---|
| xone | [OpenGamingCollective/xonedo](https://github.com/OpenGamingCollective/xonedo), the Open Gaming Collective's fork of xone | its highest version tag |
| xpadneo | [atar-axis/xpadneo](https://github.com/atar-axis/xpadneo) | its latest release |
| r8168 | [mtorromeo/r8168](https://github.com/mtorromeo/r8168), a copy of Realtek's driver | its latest release |
| evdi | [DisplayLink/evdi](https://github.com/DisplayLink/evdi) | its latest release |
| nct6687d | [Fred78290/nct6687d](https://github.com/Fred78290/nct6687d) | its newest commit, which has no releases |
| hid-tmff2 | [Kimplul/hid-tmff2](https://github.com/Kimplul/hid-tmff2), with hid-tminit | its latest release |

Their version is written in their PKGBUILDs.
[`bump_modules.py`](.github/scripts/bump_modules.py), run by the
[kernel watcher](.github/workflows/watch-kernel.yml) every six hours, moves
it to each new upstream release, in every series at once, and commits; the
module watcher below then builds them. That is what keeps an update from breaking graphics:
if a new kernel or a new NVIDIA driver is published before its module, pacman
holds that update back instead of booting without a driver.

Nobody rebuilds them by hand. The [watcher](.github/workflows/watch-manjaro.yml)
compares, every 30 minutes, for every series and for both the testing and
stable branches, what the modules should be — the driver users get, on that
series' kernel — with
what BigLinux has published, and dispatches a build of every module that is
behind. A build that does not get published, usually because of the network, is
dispatched again once it is no longer running and at least half an hour has
passed since the last dispatch, up to three attempts in all; after the third the
watcher run fails once, so GitHub mails it. The driver version is resolved the
way pacman does it: from the first repository in the users' order that has it —
BigLinux priority, then Manjaro, then BigLinux — so a driver BigLinux publishes ahead
of Manjaro is followed too. Both branches follow the drivers of Manjaro
**stable**, the branch every package is built against.

Which NVIDIA driver a machine has is decided by its Manjaro branch, not by
BigLinux's. So while Manjaro testing has a newer NVIDIA driver than stable,
the `nvidia-open`, `nvidia`, `nvidia-580xx-open` and `nvidia-580xx` modules
carry a build for each — the version names both, stable's first, as in
`610.57.04+615.71.09` — and a pacman hook points the system at the build of
the installed `nvidia-utils` (or `nvidia-580xx-utils`), through
`/etc/depmod.d/linux-bigNN-nvidia*.conf`, one per series, each for its own
kernel only. Moving between Manjaro branches
switches the build by itself; nothing is compiled on the user's machine. Once
both branches have the same driver, the package carries one build again.
VirtualBox needs no such thing: its modules keep working across the 7.2
releases.

The kernel build itself checks the other direction: in the CI, `check()` builds
the NVIDIA open driver against the new kernel, and a kernel it does not build
against is not published.

## External modules (DKMS)

A kernel built with Clang and LTO needs its external modules built with the same
toolchain. `linux-big-headers` depends on `clang`, `llvm` and `lld` and sets
`LLVM=1` in its build Makefile, so DKMS modules are compiled with Clang
automatically — the NVIDIA DKMS packages were tested this way too. No action is
needed; an explicit `LLVM=` on the command line still overrides it.

## Secure Boot and anti-cheat

The kernel image, every module package and the GRUB of `big-secureboot` are
signed after the build, by the CI, with a signing key the BigLinux Secure Boot
CA certifies; users enroll the CA, once. Every linux-big has the signing
certificate built in, so the module packages load under lockdown whichever
Secure Boot chain started it. No PKGBUILD holds or uses the key: biglinux/build-package
signs the packages in a job of its own (`scripts/secureboot-sign.sh` there).
`secureboot/README.md` has the keys and how to create and replace them. A
local build is unsigned; with Secure Boot off the signature is ignored and
nothing changes. `.github/scripts/test_secureboot.py` fails if a PKGBUILD
signs again or a kernel stops trusting the signing key.

Secure Boot itself is optional, through the `big-secureboot` package, which
nothing depends on. Installing it enables it: biglinux-driver-manager
installs it, or by hand:

```bash
sudo pacman -S big-secureboot # then reboot and confirm the key on the blue screen (password: big)
sudo big-secureboot enable    # if it was installed where it could not enable (a chroot, an ISO build)
big-secureboot status         # what is in place, and the Easy Anti-Cheat checks
sudo big-secureboot disable   # take it out of the boot (turn Secure Boot off first)
sudo big-secureboot tpm enable  # an encrypted install: the TPM opens the disk (secureboot/TPM.md)
```

The package brings:

- Fedora's shim, signed by Microsoft with both the 2011 and the 2023 CA.
- A GRUB signed with the BigLinux key, with every module built in.
- The CA certificate, which the user enrolls as a MOK, and the keys enrolled
  before it, whose removal an upgrade requests on the same blue screen.
- `big-secureboot-status.service`, which records the state at each boot for
  the driver manager, sandboxed.
- `big-secureboot-tpm.service`, enabled by `big-secureboot tpm enable`, which
  seals the disk key again for the installed shim and GRUB when the boot
  chain changed (`secureboot/TPM.md`), sandboxed.
- What Easy Anti-Cheat Linux v2 checks besides Secure Boot, on the kernel
  command line, where the boot measurements record it: `lockdown=integrity`,
  `sysctl.kernel.kexec_load_disabled=1`, `intel_iommu=on` and
  `iommu.passthrough=0`. GRUB adds them to the entries of the installed
  kernels, only when it started under Secure Boot
  (`/etc/grub.d/05_big-secureboot`, `/etc/default/grub.d/90-big-secureboot.cfg`);
  snapshot entries go without them. The live ISO's two start entries get them
  the same way, from the GRUB of `big-secureboot-live`.

It installs in its own ESP directory, `\EFI\big-secureboot`, with its own
firmware boot entry, which the grub package's hooks never touch. They do
copy their unsigned GRUB over the fallback path, `\EFI\BOOT\BOOTX64.EFI`,
so a pacman hook of its own puts shim back there after them. Its GRUB
reads the usual `/boot/grub/grub.cfg`, so the menu and its theme stay as they
are. The key goes into shim's own list (MokList). The firmware keys (PK,
KEK, db, dbx) are not touched, Microsoft's included, which the firmware of
GPUs and other devices needs.

Booted with Secure Boot, linux-big locks itself down to integrity mode
(`0300-efi-lock-down-the-kernel-in-Secure-Boot-mode.patch`,
`CONFIG_LOCK_DOWN_IN_EFI_SECURE_BOOT`), as Fedora, Ubuntu and Debian do.
Only signed modules load then: the packaged ones (`linux-bigNN-nvidia*`, …)
are signed, while a module built locally by DKMS is not. Hibernation is not
available either. The initramfs and the command line are not signed, so
under any lockdown, `lockdown=` included, ACPI tables from the initramfs and
`acpi_rsdp=` are refused, and under Secure Boot `microcode.amd_sha_check=off`
is ignored (`0301-x86-microcode-amd-keep-the-SHA-check-under-Secure-Boot.patch`).
With Secure Boot off and no `lockdown=`, nothing changes. Under Secure Boot,
only linux-big boots, since it is the kernel signed with the BigLinux key.

---

## System tuning stays in BigLinux

BigLinux already tunes the running system — sysctl values for gaming and
memory, I/O scheduler rules per disk type (`auto-rules-io`). linux-big does not
override any of that: it works at the level only a kernel build can reach.

That includes the I/O scheduler. ADIOS is the kernel's default, and
`auto-rules-io` picks one per disk: ADIOS for NVMe and SSDs, BFQ for disks
that report as rotational, eMMC and SD cards. To try another on a disk until
udev sets it again:

```bash
echo bfq | sudo tee /sys/block/nvme0n1/queue/scheduler
```

---

## Building it yourself

### Requirements

- An Arch-based system (BigCommunity, BigLinux, Manjaro, Arch).
- About **30 GB** of free disk space and **16 GB of RAM** or more; the ThinLTO
  link is the memory-hungry step.
- A few hours of CPU: about 50 minutes on a 14-core desktop, much longer on a
  laptop.

### Build and install the kernel

```bash
git clone https://github.com/biglinux/big-kernel
cd big-kernel/linux-big73
makepkg -s
```

`makepkg -s` installs the build dependencies (Clang, LLVM, Rust, ...), downloads
the kernel from kernel.org, applies the patches and builds. On a machine with
little memory, or to keep it usable while it builds, limit the parallel jobs:

```bash
MAKEFLAGS=-j8 nice makepkg -s
```

Then install both packages; they go next to your current kernel:

```bash
sudo pacman -U linux-big73-*.pkg.tar.zst
```

Boot **linux-big73** from the GRUB menu, and remove another kernel only once it
has booted fine.

### Build a module

With the kernel's headers of the same version installed:

```bash
cd big-kernel/linux-big73-nvidia-open   # or any linux-big73-* directory
makepkg -s
sudo pacman -U linux-big73-nvidia-open-*.pkg.tar.zst
```

The module reads the kernel version from `../linux-big73/PKGBUILD` and the
driver version from your repositories, so it builds for the kernel and driver
you have.

### Notes

- A local build does not run the NVIDIA check the CI runs; it would install
  the NVIDIA driver on your machine.
- To tweak the configuration, edit `linux-big73/config`. The options listed in
  `_required_options` in the PKGBUILD must stay: the build refuses to go on
  without them.
- [`systemd-exposure.json`](systemd-exposure.json) records the reviewed
  exposure (`systemd-analyze security`) of each systemd unit shipped here; a
  change to a unit that scores higher is reviewed and recorded there.

### How the official packages are built

Official packages are built by the BigLinux CI
([build-package](https://github.com/biglinux/build-package)). The repository
holds one directory per package, and the CI builds the one it is asked for.

```
big-kernel/
├── linux-big/                  # the metapackages: linux-big, linux-big-headers, linux-big-<module>
├── linux-big-lts/              # the same for the long-term series: linux-big-lts, ...
├── linux-big74/                # the 7.4 kernel: PKGBUILD, config, patches
├── linux-big74-nvidia*/        # its NVIDIA modules
├── linux-big74-broadcom-wl/    # its Broadcom Wi-Fi module, and so on
├── linux-big74-xone/           # a module built from its GitHub repository
├── linux-big73/, linux-big73-*/  # the 7.3 kernel, the long-term one, and its modules
├── linux-big72/, linux-big72-*/  # the 7.2 kernel and its modules
├── lts-gate/                   # tests the long-term series in a VM and promotes it to stable
└── .github/
    ├── workflows/              # the kernel and module watchers
    ├── scripts/                # the watchers and their tests
    └── assets/                 # images for this page
```

---

## Roadmap

- [x] linux-big 7.2 — BORE, ADIOS, POC, Clang ThinLTO, Intel Xe fixes
- [x] One package per kernel series, side by side
- [x] Built ready for AutoFDO
- [ ] Validation on Intel (Arrow Lake) and AMD (Zen 2) machines, and with NVIDIA DKMS
- [x] **linux-big-lts**: the long-term series, kept for a year (7.3), tested in a Secure Boot VM and promoted to stable automatically
- [x] The 15 kernel modules Manjaro builds for its kernels, kept in step automatically
- [x] Handheld and gaming laptop patches from the Open Gaming Collective, and seven more modules: OpenRazer, TUXEDO, xone, xpadneo, evdi, nct6687d, hid-tmff2
- [x] HDMI 2.1 VRR and FRL (merged in 7.4, with the Open Gaming Collective's fixes), in the current series only, never in the long-term one
- [ ] The Open Gaming Collective's VRR through DisplayPort-to-HDMI adapters, once ported to 7.4
- [x] New releases of the kernel series picked up, checked and built for testing automatically
- [ ] Selectable in the BigLinux ISO builder
- [ ] **AutoFDO profile** from real gaming and desktop workloads, shipped in the package
- [ ] **Propeller** on top of AutoFDO
- [ ] Published benchmarks: scheduler latency, frame times and build times, side by side with other kernels on the same hardware

Claims about speed will be made here with numbers, once the benchmarks exist.

---

## Credits and licenses

- The Linux kernel and its patches are licensed under the
  [GPL-2.0](https://www.kernel.org/doc/html/latest/process/license-rules.html).
- BORE, ADIOS and the POC selector are the work of Masahito Suzuki, GPL-2.0.
- The hardware patches come from the Manjaro kernel team and their upstream
  authors, named in each patch.
- The Intel Xe fixes are by Tales A. Mendonça, with review by Matthew Brost and
  testing by Navon John Lukose; the workaround approach was suggested by
  Daniele Ceraolo Spurio.
- The packaging in this repository is under the [MIT license](LICENSE).

Maintained by [BigLinux](https://www.biglinux.com.br).
