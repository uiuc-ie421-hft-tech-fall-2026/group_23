# vivado -mode batch -source fpga/synth_pfb.tcl -tclargs /tmp/pfb-ooc
if {$argc < 1 || $argc > 2} { error "usage: synth_pfb.tcl output_dir ?part?" }
set out [file normalize [lindex $argv 0]]
set part xc7z020clg400-1
if {$argc == 2} { set part [lindex $argv 1] }
file mkdir $out
set src [file dirname [file normalize [info script]]]

# Read ROM initializers from the same directory in standalone/non-project mode.
cd $src
read_verilog -sv [list pfb_fft_stage.sv pfb_channelizer.sv]
set constraint [file join $out pfb_clock.xdc]
set fd [open $constraint w]
puts $fd {create_clock -name pfb_clk -period 8.000 [get_ports clk]}
close $fd
read_xdc $constraint
synth_design -top pfb_channelizer -part $part -mode out_of_context
opt_design
place_design
route_design
report_utilization -hierarchical -file [file join $out utilization.rpt]
report_timing_summary -file [file join $out timing.rpt]
write_checkpoint -force [file join $out pfb_routed.dcp]
