#!/usr/bin/env python3
# vitis_justloadprog.py - (re)program the Zynq with the already‑built artefacts
#
# Usage (after sourcing Vitis settings64.sh):
#   hw_server -d & vitis -s vitis_justloadprog.py
#
import os, sys, glob, tempfile, subprocess

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
WS        = os.path.join(REPO_ROOT, "vitis_vivado", "ws")
APP_NAME  = "appcomp"

# locate build artifacts
ELF = os.path.abspath(f"{WS}/{APP_NAME}/build/{APP_NAME}.elf")
if not os.path.isfile(ELF):
    sys.exit(f"ELF not found: {ELF}")

bit_files = glob.glob(f"{WS}/{APP_NAME}/_ide/bitstream/*.bit")
BIT = bit_files[0] if bit_files else None

ps_init_dir = f"{WS}/{APP_NAME}/_ide/psinit"
PS7_INIT = os.path.join(ps_init_dir, "ps7_init.tcl")
PS7_POST = None
for cand in ("ps7_post_init.tcl", "ps7_post_config.tcl"):
    p = os.path.join(ps_init_dir, cand)
    if os.path.isfile(p):
        PS7_POST = p
        break

# XSDB batch call
t = [
    "connect -url tcp:127.0.0.1:3121",
    'targets -set -filter {name =~ "xc7z020*"}',
]
if BIT:
    t.append(f'fpga -file "{BIT}"')

# check and load PS7 initialization file
if os.path.isfile(PS7_INIT):
    t += [
        'targets -set -filter {name =~ "APU*"}',
        f'source "{PS7_INIT}"',
        "ps7_init",
    ]
    if PS7_POST:
        t += [f'source "{PS7_POST}"', "ps7_post_init"]

# reset processor and load ELF
t += [
    'targets -set -filter {name =~ "ARM Cortex-A9 MPCore #0"}',
    "rst -processor",
    f'dow "{ELF}"',
    "con",
    "exit",
]

# write XSDB batch call to temporary file
with tempfile.NamedTemporaryFile("w", suffix=".tcl", delete=False) as tf:
    tf.write("\n".join(t))
    tcl_file = tf.name

print("► PROGRAMMING FPGA + downloading ELF …")
try:
    subprocess.run(["xsdb", tcl_file], check=True)
except subprocess.CalledProcessError:
    sys.exit(
        "\nERROR: xsdb failed – board not detected.\n"
        "Check:\n"
        "  1. Arty Z7 is connected and powered (USB cable to PROG/UART port)\n"
        "  2. Xilinx JTAG cable drivers are installed (one-time sudo, see readme)\n"
        "  3. hw_server is running (start with: hw_server -d &)\n"
    )
print("✓ done")
