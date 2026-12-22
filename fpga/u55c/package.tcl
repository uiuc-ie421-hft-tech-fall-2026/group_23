# Run from a dedicated build directory. Vitis selects the actual shell at link time.
set src [file dirname [file normalize [info script]]]
set fpga [file dirname $src]
set pkg [file join [pwd] pfb_ip]
set parts [get_parts -quiet xcu55c*]
if {![llength $parts]} { error "Install the U55C device files for this Vivado version" }
create_project -force pfb_package [file join [pwd] project] -part [lindex $parts 0]
add_files -norecurse [list [file join $fpga pfb_fft_stage.sv] \
    [file join $fpga pfb_channelizer.sv] [file join $src pfb_stream.v] \
    [file join $fpga pfb_taps.mem] [file join $fpga pfb_twiddles.mem]]
set_property file_type {Memory Initialization Files} [get_files *.mem]
set_property top pfb_stream [current_fileset]
update_compile_order -fileset sources_1

ipx::package_project -root_dir $pkg -vendor ie421.local -library RTLKernel \
    -taxonomy /KernelIP -import_files -set_current true
set core [ipx::current_core]
set_property sdx_kernel true $core
set_property sdx_kernel_type rtl $core
foreach bus {s_axis m_axis} {
    if {![llength [ipx::get_bus_interfaces $bus -of_objects $core]]} {
        error "Missing AXI stream interface $bus"
    }
    ipx::associate_bus_interfaces -busif $bus -clock ap_clk $core
}
set_property supported_families {} $core
set_property auto_family_support_level level_2 $core
ipx::create_xgui_files $core
ipx::update_checksums $core
ipx::save_core $core
package_xo -force -kernel_name pfb_stream -ctrl_protocol ap_ctrl_none \
    -xo_path [file join [pwd] pfb_stream.xo] -ip_directory $pkg \
    -output_kernel_xml [file join [pwd] pfb_stream.xml]
close_project
