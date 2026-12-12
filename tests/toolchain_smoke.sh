#!/usr/bin/env bash
# Run after the gcc, llvm and arm scopes, in a disposable Fedora install.
set -euo pipefail
directory=$(mktemp -d)
trap 'rm -rf -- "$directory"' EXIT
cd -- "$directory"
printf '%s\n' 'int main(void) { return 0; }' > hello.c
gcc -Wall -Werror hello.c -o native-gcc
./native-gcc
g++ -Wall -Werror -x c++ hello.c -o native-gxx
./native-gxx
clang -Wall -Werror -fuse-ld=lld hello.c -o native-clang
./native-clang
llvm-config --version | grep -E '^23\.'
arm-none-eabi-gcc -mcpu=cortex-m4 -mthumb -ffreestanding -c hello.c -o arm.o
aarch64-linux-gnu-gcc -ffreestanding -c hello.c -o aarch64.o
readelf -h arm.o | grep -E 'Machine:.*ARM'
readelf -h aarch64.o | grep -E 'Machine:.*AArch64'
/usr/bin/gdb --batch -ex 'set architecture arm' -ex 'set architecture aarch64'
