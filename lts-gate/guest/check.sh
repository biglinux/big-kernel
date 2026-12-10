#!/bin/bash
# shellcheck disable=SC2154 # the host prepends kernel_pkg=linux-bigNN
# Third boot, Secure Boot on, the testing kernel: checks the signed chain still
# holds, then each module package's modules, one directory of .ko files at a
# time (the NVIDIA packages carry one per driver, and drivers of one package
# conflict). The VM has none of their hardware, so a module that refuses with
# "No such device" counts: the kernel runs a module's init only after checking
# its signature and resolving its symbols. Modules that depend on one of those
# never load; depmod against the headers' Module.symvers checks their symbols,
# and modinfo their vermagic and signer.
set -euo pipefail
pkgs=/var/lib/lts-gate/pkgs
kver=$(uname -r)
symvers=/usr/lib/modules/$kver/build/Module.symvers
dest=/usr/lib/modules/$kver/updates/lts-gate
failed=0
say() { printf 'GATE: %s\n' "$*"; }
fail() {
  say "FAIL $*"
  failed=1
}

if [[ $(<"/usr/lib/modules/$kver/pkgbase") == "$kernel_pkg" ]]; then
  say "check kernel ok $kver"
else
  fail "running $kver is not $kernel_pkg"
fi
if big-secureboot status >/dev/null; then
  say "check status ok"
else
  fail "big-secureboot status"
  big-secureboot status || true
fi
[[ -r $symvers ]] || fail "no $symvers: $kernel_pkg-headers missing"

declare -A signers=()
accepted=
# Arguments: the package name, the directory holding its .ko files.
test_set() {
  local name=$1 dir=$2 ko module out result log line
  local -a modules=()
  for ko in "$dir"/*.ko*; do
    module=${ko##*/}
    module=${module%%.ko*}
    modules+=("$module")
    out=$(modinfo -F vermagic "$ko")
    [[ $out == "$kver "* ]] || fail "$name $module: vermagic $out"
    out=$(modinfo -F signer "$ko")
    if [[ -n $out ]]; then
      signers[$out]=1
    else
      fail "$name $module: unsigned"
    fi
  done
  mkdir -p "$dest"
  cp "$dir"/*.ko* "$dest"/
  out=$(depmod -e -E "$symvers" "$kver" 2>&1)
  while IFS= read -r line; do
    if [[ $line == *"/updates/lts-gate/"* ]]; then
      fail "$name: $line"
    fi
  done <<<"$out"
  dmesg --clear
  for module in "${modules[@]}"; do
    # The 390xx blob has no IBT landing pads (ENDBR): on a CPU that enforces
    # them, as linux-big's config asks, its init oopses with no GPU at all.
    # Its users boot with ibt=off; here it gets the checks above alone.
    if [[ $name == "$kernel_pkg-nvidia-390xx" ]]; then
      say "module $name ${dir##*/} $module not loaded"
      continue
    fi
    if out=$(modprobe "$module" 2>&1); then
      result=ok
      accepted=$(modinfo -F signer "$module")
    elif [[ $out == *"No such device"* ]]; then
      result=nohw
    # Built without Mellanox OFED's peer memory API, its init returns EINVAL.
    elif [[ $module == nvidia-peermem && $out == *"Invalid argument"* ]]; then
      result=nohw
    else
      result=failed
      failed=1
    fi
    say "module $name ${dir##*/} $module $result${out:+: $out}"
  done
  # Dependents first: a pass removes what nothing uses any more.
  for _ in 1 2 3 4; do
    for module in "${modules[@]}"; do
      if [[ -e /sys/module/${module//-/_} ]]; then
        modprobe -r "$module" 2>/dev/null || true
      fi
    done
  done
  for module in "${modules[@]}"; do
    if [[ -e /sys/module/${module//-/_} ]]; then
      fail "$name $module: still loaded after modprobe -r"
    fi
  done
  log=$(dmesg)
  while IFS= read -r line; do
    case $line in
    *"Key was rejected"* | *"module verification failed"* | *"Unknown symbol"* | \
      *"disagrees about version"* | *"BUG:"* | *"Oops"* | *"Call Trace"*)
      fail "$name dmesg: $line"
      ;;
    esac
  done <<<"$log"
  rm -rf "$dest"
  depmod "$kver"
}

work=$(mktemp -d)
for file in "$pkgs/$kernel_pkg"-*.pkg.tar.zst; do
  name=$(pacman -Qqp "$file")
  if [[ $name == "$kernel_pkg" || $name == "$kernel_pkg-headers" ]]; then
    continue
  fi
  rm -rf "${work:?}"/*
  if ! bsdtar -xf "$file" -C "$work" usr/lib/modules; then
    fail "$name: no usr/lib/modules"
    continue
  fi
  mapfile -t dirs < <(find "$work" -name '*.ko*' -printf '%h\n' | sort -u)
  if ((${#dirs[@]} == 0)); then
    fail "$name: no kernel module"
  fi
  for dir in "${dirs[@]}"; do
    test_set "$name" "$dir"
  done
done
rm -rf "$work"

if [[ -z $accepted ]]; then
  fail "no module loaded, so no signer was seen accepted"
elif ((${#signers[@]} != 1)) || [[ -z ${signers[$accepted]-} ]]; then
  fail "modules signed by: ${!signers[*]}; the kernel accepted: $accepted"
else
  say "modules signer $accepted"
fi
exit "$failed"
