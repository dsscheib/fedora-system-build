#!/usr/bin/env bash
set -euo pipefail
work=$(mktemp -d)
trap 'rm -r -- "$work"' EXIT
cd -- "$work"
[[ $(riscv64-unknown-elf-gcc -dumpmachine) == riscv64-unknown-elf ]]
specs=/usr/lib/picolibc/riscv64-unknown-elf/picolibc.specs
cat > main.c <<'EOF'
#include <string.h>
int main(int argc, char **argv) {
    return argc > 1 && strcmp(argv[0], argv[1]) == 0;
}
EOF
cat > language.cc <<'EOF'
#include <stdint.h>
constexpr uint32_t value = 42;
static_assert(value * 2 == 84);
uint32_t test() { return value; }
EOF
for target in 'rv64imac lp64 ELF64' 'rv32imac ilp32 ELF32'; do
  read -r isa abi elfclass <<< "$target"
  common=("--specs=$specs" "-march=$isa" "-mabi=$abi" -O2)
  riscv64-unknown-elf-gcc "${common[@]}" -flto -fno-builtin-strcmp \
    --oslib=semihost --crt0=semihost main.c -o "$isa.elf"
  riscv64-unknown-elf-g++ "${common[@]}" -ffreestanding -c language.cc -o "$isa.o"
  for binary in "$isa.elf" "$isa.o"; do
    riscv64-unknown-elf-readelf -h "$binary" > "$binary.header"
    grep -E "Class:.*$elfclass" "$binary.header"
    grep -E 'Machine:.*RISC-V' "$binary.header"
  done
  riscv64-unknown-elf-nm "$isa.elf" > "$isa.symbols"
  grep -E ' [Tt] strcmp$' "$isa.symbols"
done
