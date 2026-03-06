#!/usr/bin/env python3
# vitis_buildws_loadprog.py - builds and loads the ELF the same way the Vitis GUI does
#
# Usage (after sourcing Vitis settings64.sh):
#   hw_server -d & vitis -s vitis_buildws_loadprog.py
#
import os, sys, glob, shutil, tempfile, subprocess, vitis

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
WS        = os.path.join(REPO_ROOT, "vitis_vivado", "ws")
XSA       = os.path.join(REPO_ROOT, "vitis_vivado", "proj", "design_1_wrapper.xsa")
EXT_MAIN  = os.path.join(REPO_ROOT, "vitis_vivado", "main.c")
PLAT_NAME = "platform"
APP_NAME  = "appcomp"
DOMAIN    = "standalone_ps7_cortexa9_0"
CPU       = "ps7_cortexa9_0"

cli = vitis.create_client()
cli.set_workspace(path=WS)

# 1. create and build platform
try:
    plat = cli.get_platform_component(name=PLAT_NAME)
except Exception:
    plat = None

if not plat:
    plat = cli.create_platform_component(name=PLAT_NAME,
                                         hw=XSA, os="standalone", cpu=CPU)

print("► BUILDING platform …")
assert plat.build() == 0, "platform build failed"

XP = f"{WS}/{PLAT_NAME}/export/{PLAT_NAME}/{PLAT_NAME}.xpfm"

# 2. create and build application
try:
    app = cli.get_component(name=APP_NAME)
except Exception:
    app = None

if not app:
    app = cli.create_app_component(name=APP_NAME, platform=XP,
                                   domain=DOMAIN, template="hello_world")

# copy main.c to application source directory
src_dir = f"{WS}/{APP_NAME}/src"
hello_c = os.path.join(src_dir, "helloworld.c")
main_c  = os.path.join(src_dir, "main.c")

# if helloworld.c exists, rename it to main.c and copy the external main.c file
# (this is just to match the behavior of the Vitis GUI where the project template got created with helloworld.c)
if os.path.exists(hello_c) and not os.path.exists(main_c):
    os.rename(hello_c, main_c)
shutil.copyfile(EXT_MAIN, main_c)
if os.path.exists(hello_c):
    os.remove(hello_c)

print("► CLEAN + BUILD application …")
try:
    app.clean()
except AttributeError:
    shutil.rmtree(os.path.join(WS, APP_NAME, "build"), ignore_errors=True)

assert app.build() == 0, "application build failed"

ELF = os.path.abspath(f"{WS}/{APP_NAME}/build/{APP_NAME}.elf")
if not os.path.isfile(ELF):
    sys.exit("ELF not produced where expected – build must have failed")

# 3. locate build artifacts
bit_files = glob.glob(f"{WS}/{APP_NAME}/_ide/bitstream/*.bit")
BIT = bit_files[0] if bit_files else None

# locate PS7 initialization files
ps_init_dir = f"{WS}/{APP_NAME}/_ide/psinit"
PS7_INIT = os.path.join(ps_init_dir, "ps7_init.tcl")
PS7_POST = None
for cand in ("ps7_post_init.tcl", "ps7_post_config.tcl"):
    p = os.path.join(ps_init_dir, cand)
    if os.path.isfile(p):
        PS7_POST = p
        break

# XSDB batch call
tcl_cmds = [
    "connect -url tcp:127.0.0.1:3121",
    'targets -set -filter {name =~ "xc7z020*"}',
]

if BIT:
    tcl_cmds.append(f'fpga -file "{BIT}"')

# check and load PS7 initialization file
if os.path.isfile(PS7_INIT):
    tcl_cmds += [
        'targets -set -filter {name =~ "APU*"}',
        f'source "{PS7_INIT}"',
        "ps7_init",
    ]
    if PS7_POST:
        tcl_cmds += [f'source "{PS7_POST}"', "ps7_post_init"]

# reset processor and load ELF
tcl_cmds += [
    'targets -set -filter {name =~ "ARM Cortex-A9 MPCore #0"}',
    "rst -processor",
    f'dow "{ELF}"',
    "con",
    "exit",
]
print("")
print("")
print(tcl_cmds)
print("")
print("")
# write XSDB batch call to temporary file
with tempfile.NamedTemporaryFile("w", suffix=".tcl", delete=False) as tf:
    tf.write("\n".join(tcl_cmds))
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
