/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors */
/* SPDX-License-Identifier: MIT */

/* See fim_zephyr.h. noinline keeps both as real symbols in the ELF. */
#include "fim_zephyr.h"

#include <zephyr/init.h>
#include <zephyr/kernel.h>
#include <zephyr/kernel_structs.h>

#ifdef CONFIG_SMP
/* fim_cpu_hart[i] is the hart Zephyr's CPU i runs on. Zephyr lays out its
 * per-CPU memory (interrupt stacks, idle threads) by CPU number, which
 * follows the boot hart (CONFIG_RV_BOOT_HART) and the devicetree, not the
 * hart number. The golden run reads this array, and a memory_per_core
 * campaign uses it to put each fault in the slice of the hart it drew.
 * Filled before main(), so outside the injection window. */
volatile uint32_t fim_cpu_hart[CONFIG_MP_MAX_NUM_CPUS];

static int fim_record_cpu_harts(void)
{
	for (int i = 0; i < CONFIG_MP_MAX_NUM_CPUS; i++) {
		fim_cpu_hart[i] = (uint32_t)_kernel.cpus[i].arch.hartid;
	}
	return 0;
}

SYS_INIT(fim_record_cpu_harts, APPLICATION, 0);
#endif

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
