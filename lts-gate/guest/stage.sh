#!/bin/bash
# Runs at every boot of the test VM: reports the boot's state, runs the script
# the host passed through fw_cfg (opt/lts-gate), then the unit powers off. The
# host reads the "GATE:" lines from the serial console.
exec 2>&1
script=/sys/firmware/qemu_fw_cfg/by_name/opt/lts-gate/raw
for _ in {1..50}; do
  [[ -e $script ]] && break
  sleep 0.1
done
say() { printf 'GATE: %s\n' "$*"; }
say "boot kernel=$(uname -r)"
say "boot secureboot=$(mokutil --sb-state 2>&1 | tr '\n' ' ')"
say "boot lockdown=$(</sys/kernel/security/lockdown)"
if [[ -r $script ]]; then
  bash "$script"
  say "script rc=$?"
else
  say "script missing"
fi
sync
say "end"
