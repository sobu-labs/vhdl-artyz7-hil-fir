# design_1.tcl
# Vivado project script for the FIR filter Hardware-in-the-Loop (HiL) setup
# on a Digilent Arty Z7.
#
# Usage (from Vivado Tcl console or batch mode):
#   source <path_to>/vitis_vivado/design_1.tcl
#
# The script:
#   1. Packages fir.vhdl as a standalone IP (fir/fir_ip/) via packageip_fir.tcl
#   2. Creates a Vivado project with the FIR sources and emulation interface
#   3. Builds the block design (PS7 + AXI-GPIO + fir_emulation_interface)
#   4. Runs synthesis, implementation, and bitstream generation

set script_dir  [file dirname [info script]]
set repo_root   [file normalize "$script_dir/.."]
set proj_dir    [file normalize "$script_dir/proj"]
set proj_name   "fir_hil"

# 1. Package the FIR IP (also makes it available for external use)
source [file normalize "$repo_root/fir/packageip_fir.tcl"]

# 2. Create project
create_project $proj_name $proj_dir -part xc7z020clg400-1 -force
set_property target_language VHDL [current_project]

# Board part is needed for the PS7 DDR preset (Arty Z7 DDR3 config).
# If the Digilent board files are not installed, synthesis will still succeed
# but the DDR controller may not be configured correctly for the hardware.
# Install board files with:
#   xhub::refresh_catalog [xhub::get_xstores xilinx_board_store]
#   xhub::install [xhub::get_xitems *arty-z7*]
# or download from https://github.com/Digilent/vivado-boards
set board_preset_available 0
if {[catch {
    set_property board_part digilentinc.com:arty-z7-20:part0:1.1 [current_project]
    set board_preset_available 1
} err]} {
    puts "WARNING: Digilent board files not found - board preset (DDR config) will be skipped."
    puts "         Install them from the Vivado Tcl console:"
    puts "           xhub::refresh_catalog \[xhub::get_xstores xilinx_board_store\]"
    puts "           xhub::install \[xhub::get_xitems *arty-z7-20*\]"
    puts "         or download from https://github.com/Digilent/vivado-boards"
}

# Add the FIR IP repository produced by the packaging step
set_property ip_repo_paths [file normalize "$repo_root/fir/fir_ip"] [current_project]
# (path is repo_root/fir/fir_ip - matches pkg_ip_dir set in packageip_fir.tcl)
update_ip_catalog

# Add HDL sources: FIR filter core + emulation interface
add_files [file normalize "$repo_root/fir/fir.vhdl"]
add_files [file normalize "$script_dir/fir_emulation_interface.vhdl"]
set_property file_type VHDL [get_files fir.vhdl]
set_property file_type VHDL [get_files fir_emulation_interface.vhdl]
update_compile_order -fileset sources_1

# 3. Build block design
create_bd_design "design_1"

# PS7 - Zynq processing system
create_bd_cell -type ip -vlnv xilinx.com:ip:processing_system7:5.5 processing_system7_0

# Apply board preset if board files are installed (sets DDR, MIO, PLL config for Arty Z7)
set preset [expr {$board_preset_available ? "1" : "0"}]
apply_bd_automation -rule xilinx.com:bd_rule:processing_system7 \
    -config "make_external {FIXED_IO, DDR} apply_board_preset $preset" \
    [get_bd_cells processing_system7_0]

# Always apply these settings explicitly so they are correct regardless of preset
set_property -dict [list \
    CONFIG.PCW_FPGA0_PERIPHERAL_FREQMHZ  {62.5} \
    CONFIG.PCW_USE_M_AXI_GP0             {1} \
    CONFIG.PCW_USE_S_AXI_HP0             {0} \
    CONFIG.PCW_USE_FABRIC_INTERRUPT      {0} \
    CONFIG.PCW_UART0_PERIPHERAL_ENABLE   {1} \
    CONFIG.PCW_UART0_UART0_IO            {MIO 14 .. 15} \
    CONFIG.PCW_EN_CLK0_PORT              {1} \
    CONFIG.PCW_EN_RST0_PORT              {1} \
] [get_bd_cells processing_system7_0]

# Processor system reset
create_bd_cell -type ip -vlnv xilinx.com:ip:proc_sys_reset:5.0 rst_ps7_0

# AXI Interconnect: 1 master (PS M_AXI_GP0) - 7 slaves (GPIOs)
create_bd_cell -type ip -vlnv xilinx.com:ip:axi_interconnect:2.1 ps7_0_axi_periph
set_property CONFIG.NUM_MI {7} [get_bd_cells ps7_0_axi_periph]

# 7 × AXI GPIO instances
# gpio_ctrl  : 3-bit PS-PL  [0]=wr_en [1]=rd_en [2]=ack
# gpio_status: 2-bit PL-PS  [0]=done  [1]=busy
foreach {name width dir} {
    gpio_data_in    16  out
    gpio_data_out   16  in
    gpio_ctrl        3  out
    gpio_status      2  in
    gpio_resetn      1  out
    gpio_coeff      32  out
    gpio_coeff_we    1  out
} {
    create_bd_cell -type ip -vlnv xilinx.com:ip:axi_gpio:2.0 $name
    set_property CONFIG.C_GPIO_WIDTH $width [get_bd_cells $name]
    set_property CONFIG.C_ALL_OUTPUTS [expr {$dir eq "out" ? 1 : 0}] [get_bd_cells $name]
    set_property CONFIG.C_ALL_INPUTS  [expr {$dir eq "in"  ? 1 : 0}] [get_bd_cells $name]
}

# fir_emulation_interface module reference
create_bd_cell -type module -reference fir_emulation_interface fir_emu_0

# 4. Connect clocks and resets
# Clock: PS FCLK_CLK0 - interconnect, GPIOs, reset, emulation interface
connect_bd_net [get_bd_pins processing_system7_0/FCLK_CLK0] \
    [get_bd_pins processing_system7_0/M_AXI_GP0_ACLK] \
    [get_bd_pins ps7_0_axi_periph/ACLK] \
    [get_bd_pins ps7_0_axi_periph/S00_ACLK] \
    [get_bd_pins ps7_0_axi_periph/M00_ACLK] \
    [get_bd_pins ps7_0_axi_periph/M01_ACLK] \
    [get_bd_pins ps7_0_axi_periph/M02_ACLK] \
    [get_bd_pins ps7_0_axi_periph/M03_ACLK] \
    [get_bd_pins ps7_0_axi_periph/M04_ACLK] \
    [get_bd_pins ps7_0_axi_periph/M05_ACLK] \
    [get_bd_pins ps7_0_axi_periph/M06_ACLK] \
    [get_bd_pins gpio_data_in/s_axi_aclk] \
    [get_bd_pins gpio_data_out/s_axi_aclk] \
    [get_bd_pins gpio_ctrl/s_axi_aclk] \
    [get_bd_pins gpio_status/s_axi_aclk] \
    [get_bd_pins gpio_resetn/s_axi_aclk] \
    [get_bd_pins gpio_coeff/s_axi_aclk] \
    [get_bd_pins gpio_coeff_we/s_axi_aclk] \
    [get_bd_pins rst_ps7_0/slowest_sync_clk] \
    [get_bd_pins fir_emu_0/clk]

# Reset: PS FCLK_RESET0_N - rst block - active-low resets for AXI
connect_bd_net [get_bd_pins processing_system7_0/FCLK_RESET0_N] \
    [get_bd_pins rst_ps7_0/ext_reset_in]
connect_bd_net [get_bd_pins rst_ps7_0/interconnect_aresetn] \
    [get_bd_pins ps7_0_axi_periph/ARESETN] \
    [get_bd_pins ps7_0_axi_periph/S00_ARESETN] \
    [get_bd_pins ps7_0_axi_periph/M00_ARESETN] \
    [get_bd_pins ps7_0_axi_periph/M01_ARESETN] \
    [get_bd_pins ps7_0_axi_periph/M02_ARESETN] \
    [get_bd_pins ps7_0_axi_periph/M03_ARESETN] \
    [get_bd_pins ps7_0_axi_periph/M04_ARESETN] \
    [get_bd_pins ps7_0_axi_periph/M05_ARESETN] \
    [get_bd_pins ps7_0_axi_periph/M06_ARESETN]
connect_bd_net [get_bd_pins rst_ps7_0/peripheral_aresetn] \
    [get_bd_pins gpio_data_in/s_axi_aresetn] \
    [get_bd_pins gpio_data_out/s_axi_aresetn] \
    [get_bd_pins gpio_ctrl/s_axi_aresetn] \
    [get_bd_pins gpio_status/s_axi_aresetn] \
    [get_bd_pins gpio_resetn/s_axi_aresetn] \
    [get_bd_pins gpio_coeff/s_axi_aresetn] \
    [get_bd_pins gpio_coeff_we/s_axi_aresetn]

# 5. Connect PS M_AXI_GP0 - interconnect - GPIOs
connect_bd_intf_net [get_bd_intf_pins processing_system7_0/M_AXI_GP0] \
    [get_bd_intf_pins ps7_0_axi_periph/S00_AXI]
connect_bd_intf_net [get_bd_intf_pins ps7_0_axi_periph/M00_AXI] [get_bd_intf_pins gpio_data_in/S_AXI]
connect_bd_intf_net [get_bd_intf_pins ps7_0_axi_periph/M01_AXI] [get_bd_intf_pins gpio_data_out/S_AXI]
connect_bd_intf_net [get_bd_intf_pins ps7_0_axi_periph/M02_AXI] [get_bd_intf_pins gpio_ctrl/S_AXI]
connect_bd_intf_net [get_bd_intf_pins ps7_0_axi_periph/M03_AXI] [get_bd_intf_pins gpio_status/S_AXI]
connect_bd_intf_net [get_bd_intf_pins ps7_0_axi_periph/M04_AXI] [get_bd_intf_pins gpio_resetn/S_AXI]
connect_bd_intf_net [get_bd_intf_pins ps7_0_axi_periph/M05_AXI] [get_bd_intf_pins gpio_coeff/S_AXI]
connect_bd_intf_net [get_bd_intf_pins ps7_0_axi_periph/M06_AXI] [get_bd_intf_pins gpio_coeff_we/S_AXI]

# 6. Connect GPIO ports - fir_emulation_interface
connect_bd_net [get_bd_pins gpio_data_in/gpio_io_o]   [get_bd_pins fir_emu_0/data_in]
connect_bd_net [get_bd_pins gpio_ctrl/gpio_io_o]      [get_bd_pins fir_emu_0/ctrl_in]
connect_bd_net [get_bd_pins gpio_resetn/gpio_io_o]    [get_bd_pins fir_emu_0/resetn]
connect_bd_net [get_bd_pins fir_emu_0/data_out]       [get_bd_pins gpio_data_out/gpio_io_i]
connect_bd_net [get_bd_pins fir_emu_0/status_out]     [get_bd_pins gpio_status/gpio_io_i]
connect_bd_net [get_bd_pins gpio_coeff/gpio_io_o]     [get_bd_pins fir_emu_0/coeff_gpio]
connect_bd_net [get_bd_pins gpio_coeff_we/gpio_io_o]  [get_bd_pins fir_emu_0/coeff_we]

# 7. Assign AXI addresses
foreach seg {
    gpio_data_in/S_AXI/Reg
    gpio_data_out/S_AXI/Reg
    gpio_ctrl/S_AXI/Reg
    gpio_status/S_AXI/Reg
    gpio_resetn/S_AXI/Reg
    gpio_coeff/S_AXI/Reg
    gpio_coeff_we/S_AXI/Reg
} { assign_bd_address [get_bd_addr_segs $seg] }

set addr_map {
    SEG_gpio_data_in_Reg    0x41200000
    SEG_gpio_data_out_Reg   0x41210000
    SEG_gpio_ctrl_Reg       0x41220000
    SEG_gpio_status_Reg     0x41230000
    SEG_gpio_resetn_Reg     0x41240000
    SEG_gpio_coeff_Reg      0x41250000
    SEG_gpio_coeff_we_Reg   0x41260000
}
foreach {seg offset} $addr_map {
    set_property offset $offset \
        [get_bd_addr_segs "processing_system7_0/Data/$seg"]
    set_property range 64K \
        [get_bd_addr_segs "processing_system7_0/Data/$seg"]
}

# 8. Validate, save, generate wrapper
validate_bd_design
save_bd_design

make_wrapper -files [get_files design_1.bd] -top
add_files -norecurse "$proj_dir/${proj_name}.srcs/sources_1/bd/design_1/hdl/design_1_wrapper.vhd"
set_property top design_1_wrapper [current_fileset]
update_compile_order -fileset sources_1

# 9. Synthesis, implementation, bitstream
launch_runs synth_1 -jobs 4
wait_on_run synth_1

launch_runs impl_1 -to_step write_bitstream -jobs 4
wait_on_run impl_1

puts "Bitstream generation complete."
puts "XSA export (for Vitis):"
write_hw_platform -fixed -include_bit -force \
    -file "$proj_dir/design_1_wrapper.xsa"
puts "XSA written to: $proj_dir/design_1_wrapper.xsa"
