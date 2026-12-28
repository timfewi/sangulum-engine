#!/bin/sh
set -eu
case "$1" in
'' | *[!0-9]*) exit 2 ;;
esac
test "$1" -le 125
cat >tiny.c <<'EOF'
#define STRINGIFY_(x) #x
#define STRINGIFY(x) STRINGIFY_(x)
void _start(void) {
    __asm__("mov $60, %rax\nmov $" STRINGIFY(VALUE) ", %rdi\nsyscall");
}
EOF
tcc -nostdlib -static "-DVALUE=$1" tiny.c -o tiny
result=0
./tiny || result=$?
test "$result" = "$1"
printf 'result=%s\n' "$result"
