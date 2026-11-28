#!/bin/sh
# Portable checks for the Heddle 2 base: reference machine, then the engine in
# RTL and as a synthesized gate netlist, each compared write for write.
# Two different models run on the same engine. Set HEDDLE_LIBERTY to a
# standard-cell Liberty file to also report mapped area.
set -eu
cd "$(dirname "$0")"
here=$(pwd)
build=$(mktemp -d)
trap 'rm -rf "$build"' EXIT
python3 test_heddle2.py
python3 tables.py "$build"
cd "$build"
run() {  # directory, simulator binary sources...
    dir=$1; shift
    iverilog -g2012 -I. -I"$dir" -s core_tb -o "$dir/sim" "$@" "$here/core_tb.sv"
    (cd "$dir" && vvp -n sim | grep -v '\$finish')
}
echo "untrained model of a different shape, RTL:"
python3 "$here/trace.py" random --random 11 --tokens 400
run random "$here/heddle2_core.v"
echo "trained model, RTL:"
python3 "$here/trace.py" trained --tokens 16
run trained "$here/heddle2_core.v"
echo "untrained byte-level model, 425,984 weights, RTL:"
python3 "$here/trace.py" large --random 7 --large --tokens 3
run large "$here/heddle2_core.v"
yosys -Q -T -q -p "read_verilog -I. $here/heddle2_core.v; synth -top heddle2_core -flatten; check -assert; tee -o stat.txt stat; write_verilog -noattr gates.v"
grep -E 'Number of cells' stat.txt | tail -n 1
echo "untrained model, gate netlist:"
python3 "$here/trace.py" gates --random 11 --tokens 120
run gates gates.v
if [ -n "${HEDDLE_LIBERTY:-}" ]; then
    yosys -Q -T -q -p "read_verilog -I. $here/heddle2_core.v; synth -top heddle2_core -flatten; dfflibmap -liberty $HEDDLE_LIBERTY; abc -liberty $HEDDLE_LIBERTY; opt_clean; tee -o area.txt stat -liberty $HEDDLE_LIBERTY"
    grep -E 'Chip area' area.txt
fi
