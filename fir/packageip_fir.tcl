# packageip_fir.tcl
# Packages fir.vhdl as a reusable Vivado IP (sobulabs:sobulabs:fir:1.0).
# Can be sourced standalone from the Vivado Tcl console, from batch mode, or
# from the main project TCL (design_1.tcl) to make the IP available during build.
#
# An in-memory project is created internally so that ipx::package_project always
# runs in project mode (avoids the non-project mode critical warning/block).

# Use pkg_-prefixed variables to avoid polluting the caller's namespace when sourced
set pkg_script_dir [file dirname [info script]]
set pkg_fir_src    [file normalize "$pkg_script_dir/fir.vhdl"]
set pkg_ip_dir     [file normalize "$pkg_script_dir/fir_ip"]

# Create a temporary in-memory project solely for packaging
create_project -in_memory -part xc7z020clg400-1
set_property target_language VHDL [current_project]
read_vhdl $pkg_fir_src
set_property file_type VHDL [get_files $pkg_fir_src]
update_compile_order -fileset sources_1

# Package the IP into pkg_ip_dir
ipx::package_project \
    -root_dir    $pkg_ip_dir \
    -taxonomy    /UserIP \
    -import_files \
    -force

set_property vendor              sobulabs                     [ipx::current_core]
set_property library             sobulabs                     [ipx::current_core]
set_property name                fir                          [ipx::current_core]
set_property version             1.0                          [ipx::current_core]
set_property display_name       {FIR Filter}                  [ipx::current_core]
set_property description        {Symmetric pipelined FIR filter with run-time configurable coefficients.} [ipx::current_core]
set_property vendor_display_name {sobu labs}                  [ipx::current_core]
set_property company_url         https://sobulabs.com         [ipx::current_core]
set_property supported_families  {zynq Production}            [ipx::current_core]

# Expose generics as user parameters
foreach {param default} {
    FILTER_TAPS  19
    INPUT_WIDTH  16
    COEFF_WIDTH  16
    OUTPUT_WIDTH 16
} {
    set hdl_param [ipx::get_hdl_parameters $param -of_objects [ipx::current_core]]
    if {$hdl_param ne ""} {
        ipx::add_user_parameter $param [ipx::current_core]
        set_property value_resolve_type user \
            [ipx::get_user_parameters $param -of_objects [ipx::current_core]]
        set_property value $default \
            [ipx::get_user_parameters $param -of_objects [ipx::current_core]]
    }
}

ipx::create_xgui_files  [ipx::current_core]
ipx::update_checksums   [ipx::current_core]
ipx::check_integrity    [ipx::current_core]
ipx::save_core          [ipx::current_core]
ipx::unload_core "$pkg_ip_dir/component.xml"

# Close the temporary packaging project - caller creates the real project next
close_project

puts "FIR IP packaged into: $pkg_ip_dir"
