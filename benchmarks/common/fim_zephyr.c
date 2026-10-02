/* See fim_zephyr.h. noinline keeps both as real symbols in the ELF. */
#include "fim_zephyr.h"

__attribute__((noinline)) void fim_init(void)
{
	__asm__ volatile("" ::: "memory");
}

__attribute__((noinline, noreturn)) void fim_exit(int code)
{
	(void)code;
	__asm__ volatile("" ::: "memory");
	for (;;) {
		__asm__ volatile("wfi");
	}
}
