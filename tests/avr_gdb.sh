#!/usr/bin/env bash
set -euo pipefail
work=$(mktemp -d)
trap 'rm -r -- "$work"' EXIT
cd -- "$work"
cat > main.c <<'EOF'
int main(void) {
    volatile unsigned char test = 42;
    for (;;) {
        if (test == 0) return 1;
    }
}
EOF
avr-gcc -g -mmcu=atmega328p main.c -o avr.elf
avr-gdb -batch -nx avr.elf \
  -ex 'set architecture avr:5' \
  -ex 'target sim' -ex load -ex 'break main' -ex run \
  -ex 'python import gdb; assert gdb.selected_frame().name() == "main"; print("AVR simulator reached main with Python-enabled GDB " + gdb.VERSION)' \
  | tee avr-output
grep -F 'AVR simulator reached main with Python-enabled GDB' avr-output
